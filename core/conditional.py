"""Optional local whole-word likelihoods. No network, prompt template or generation."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Callable

from core.compute import select_backend
from core.keymap import canonical
from core.zrm_codec import load_syllable_chars, word_to_zrm_codes

# Candidate log likelihoods are comparable only within one spelling/length.
# Use natural logs. Never promote a repair, or jump over an unscored first choice.
MIN_GAP = 1.5
MAX_PREFIX_AGE = .45
MAX_WORDS = 6
CHAR_LIMIT = 8
CHAR_GAP = 2.0
CHAR_FLOOR = -9.0


def model_file(name: str) -> Path:
    """Accept a local GGUF or the model layer of a named, already installed Qwen."""
    if name not in ("qwen2.5:0.5b", "qwen2.5:1.5b"):
        p = Path(name).resolve()
    else:
        root = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
        manifest = root / "manifests/registry.ollama.ai/library/qwen2.5" / name.split(":")[1]
        layers = json.loads(manifest.read_bytes())["layers"]
        digest = next(x["digest"] for x in layers if x["mediaType"] == "application/vnd.ollama.image.model")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("Invalid local model name")
        p = root / "blobs" / digest.replace(":", "-")
    with p.open("rb") as f:
        if f.read(4) != b"GGUF":
            raise ValueError("Expected GGUF")
    return p


class WordScorer:
    """Single worker owns a causal model and shares the unchanged prefix between branches."""
    def __init__(self, model: str, *, threads: int = 4, cpu_only: bool = False):
        weights = model_file(model)
        self.name = model if model.startswith("qwen2.5:") else Path(model).name
        self.device, self.fallback = select_backend(weights, cpu_only)
        from llama_cpp import Llama, llama_supports_gpu_offload
        if self.device == "cuda" and not llama_supports_gpu_offload():
            self.device, self.fallback = "cpu", "offload_unavailable"

        def load(gpu):
            n = 1 if gpu else threads
            return Llama(model_path=str(weights), n_ctx=192, n_batch=96, n_threads=n,
                         n_threads_batch=n, n_gpu_layers=-1 if gpu else 0,
                         offload_kqv=gpu, logits_all=True, verbose=False)

        try:
            self.engine = load(self.device == "cuda")
        except (ValueError, RuntimeError, OSError, MemoryError):
            if self.device != "cuda":
                raise
            self.device, self.fallback = "cpu", "gpu_load_failed"
            self.engine = load(False)
        self.threads = 1 if self.device == "cuda" else threads
        self.prefix: list[int] = []
        self.cache: dict[str, float] = {}
        self.prompt = ""
        self.rows = {}
        self.paths = {}

    def close(self):
        self.engine.close()

    def reset(self):
        self.prefix = []
        self.cache.clear()
        self.engine.reset()
        self.prompt = ""
        self.rows.clear()
        self.paths.clear()

    def prepare(self, prompt: str):
        prompt = prompt[-90:]
        tokens = self.engine.tokenize(prompt.encode(), add_bos=False, special=False)
        while len(tokens)>160:
            prompt=prompt[8:]
            tokens=self.engine.tokenize(prompt.encode(), add_bos=False, special=False)
        if not tokens:
            self.reset()
            return
        common = 0
        for a,b in zip(self.prefix,tokens):
            if a != b:
                break
            common += 1
        if tokens != self.prefix:
            self.cache.clear()
            self.paths.clear()
            self.rows.clear()
        self.prompt = prompt
        self.engine.n_tokens = common
        if common < len(tokens):
            self.engine.eval(tokens[common:])
        self.prefix = tokens

    @staticmethod
    def log_probs(row):
        import numpy as np
        centered = row - row.max()
        return centered - np.log(np.exp(centered).sum())

    def _row(self, count):
        if count not in self.rows:
            self.rows[count] = self.log_probs(self.engine.scores[count-1])
        return self.rows[count]

    def _path(self, word):
        # BPE can merge the end of the context with a new word ("的时间").
        # Score the full continuation, subtract the replaced context suffix,
        # and compare only candidates of the same code and character length.
        if word not in self.paths:
            ids = self.engine.tokenize((self.prompt+word).encode(), add_bos=False, special=False)
            common = 0
            for x,y in zip(self.prefix,ids):
                if x!=y:
                    break
                common += 1
            if common==0 or len(self.prefix)-common>8:
                # No previous logits to predict position zero.
                common = len(self.prefix)
                ids = self.prefix + self.engine.tokenize(word.encode(),add_bos=False,special=False)
            tail=ids[common:]
            if not tail or len(tail)>24:
                raise ValueError("Unsupported tokenization")
            offset = sum(float(self._row(i)[self.prefix[i]]) for i in range(common,len(self.prefix)))
            bound = float(self._row(common)[tail[0]]) - offset
            self.paths[word] = common, tuple(tail), bound
        return self.paths[word]

    def rank_groups(self, options, cancelled):
        """Share continuation branches across spellings. Publish a spelling only
        after every competing word has a complete score, even under cancellation."""
        paths=defaultdict(list)
        urgency={}
        waiting = {}
        for rank,(code, words) in enumerate(options):
            if cancelled():
                return
            # Keep the first page intact. Expand at most one alternative from
            # the next page if its first-token bound beats every leader.
            # A high bound alone is never enough to publish a promotion.
            leaders = words[:3]
            best=max(self._path(w)[2] for w in leaders)
            if len(words)>3:
                extra=max(words[3:],key=lambda w:self._path(w)[2])
                if self._path(extra)[2]>best:
                    leaders=leaders+[extra]
                    best=self._path(extra)[2]
            waiting[code]=leaders
            for word in leaders:
                start, ids, _ = self._path(word)
                if word not in self.cache:
                    key=start,ids[:-1]
                    paths[key].append(word)
                    urgency[key]=max(urgency.get(key,-math.inf),best-0.25*rank)
        def priority(key):
            ws = paths[key]
            return (not key[1], urgency[key], len(ws), max(self._path(w)[2] for w in ws))
        for branch in [None] + sorted(paths,key=priority,reverse=True):
            if cancelled():
                return
            if branch is not None:
                self.score(paths[branch],cancelled)
            for code,words in list(waiting.items()):
                if all(w in self.cache for w in words):
                    del waiting[code]
                    yield code,{w:self.cache[w] for w in words}

    def score(self, words, cancelled: Callable[[],bool] = lambda: False) -> dict[str,float]:
        """Return natural-log joint score differences, including cross-boundary BPE merges."""
        if not self.prefix:
            return {}
        words = list(dict.fromkeys(words))
        groups = defaultdict(list)
        for word in words:
            if cancelled():
                return {}
            if word in self.cache or not re.fullmatch(r"[\u3400-\u9fff]{1,4}", word):
                continue
            common, ids, bound = self._path(word)
            groups[common,ids[:-1]].append((word,ids,bound))
        n = len(self.prefix)
        for (common,tail), batch in groups.items():
            if cancelled():
                return {}
            probs = []
            if tail:
                self.engine.n_tokens = common
                self.engine.eval(list(tail))
                probs = [self.log_probs(self.engine.scores[common+i]) for i in range(len(tail))]
                if common < n:
                    self.engine.n_tokens = common
                    self.engine.eval(self.prefix[common:])
            for word, ids, bound in batch:
                score = bound + sum(float(dist[token]) for dist,token in zip(probs,ids[1:]))
                if math.isfinite(score):
                    self.cache[word] = round(score, 5)
        return {word: self.cache[word] for word in words if word in self.cache}


class Lexicon:
    """Load the exact same compact index as Lua, without rebuilding the full dictionary."""
    def __init__(self, path: Path):
        self.shards = {}
        self.initials = defaultdict(list)
        for code, chars in load_syllable_chars().items():
            if len(chars) >= 2:
                self.initials[code[0]].append((code, chars[:CHAR_LIMIT]))
        if not path.exists():
            return
        with path.open("rb") as f:
            if f.readline() != b"RimeFlow-2\n":
                raise ValueError("Unrecognized RimeFlow index")
            while header := f.readline():
                key, size = header.split()
                if not 0 < int(size) <= 4_194_304:
                    raise ValueError("Unexpected lexicon block size")
                self.shards[key.decode()] = f.read(int(size))

    def exact(self, code: str) -> list[str]:
        data = self.shards.get(code[:2], b"")
        key = b"\n" + code.encode() + b"\t"
        pos = data.find(key)
        if pos < 0:
            return []
        start = pos + len(key)
        return [pair.partition(":")[0] for pair in data[start:data.index(b"\n", start)].decode().split(",")]

    def pair_groups(self, prefix: str, visible: list[str]) -> tuple[str, list[tuple[str, list[str]]]]:
        """Key seven can preview a second word without seeing key eight.
        Bind the left word to the current Rime reading, never to a guess about the next key.
        """
        if len(prefix) != 7 or not visible:
            return "", []
        left = visible[0][:2]
        if len(left) != 2 or left not in self.exact(prefix[:4]):
            return "", []
        # Use dictionary order for the suffix. Partial Rime completions may
        # have a different final, and must not displace one of its top three.
        groups = [(prefix[:4]+suffix, words) for suffix,words in self.groups(prefix[4:], [])
                  if not self.exact(prefix[:4]+suffix)]
        three = [w[-1] for w in self.exact(prefix[:6])[:2] if w.startswith(left)]
        if three:
            for code, words in groups:
                last = load_syllable_chars().get(code[6:])
                if last:
                    native = three[0] + last[0]
                    if native not in words:
                        words.insert(2, native)
        return left, groups

    def _strong_entry(self, code: str) -> bool:
        data = self.shards.get(code[:2], b"")
        marker = b"\n"+code.encode()+b"\t"
        at = data.find(marker)
        if at < 0:
            return False
        start = at + len(marker)
        row = data[start:data.find(b"\n", start)].split(b",", 1)[0]
        return int(row.rsplit(b":", 1)[1]) >= 100

    def continuations(self, prefix: str, visible: list[str]):
        """Only expand overlapping dictionary readings, e.g. 要喝 + 喝茶.
        Key five or seven is known. No access to a future keystroke.
        """
        if len(prefix) not in (5, 7) or not visible:
            return []
        prev = self.exact(prefix[:-1])[:3]
        width = len(prefix)//2 - 1
        if not prev:
            return []
        leads = (load_syllable_chars().get(prefix[:2], [])[:8] if width == 1
                 else self.exact(prefix[:4])[:3])
        anchors = [w for w in leads if any(p.startswith(w) for p in prev)]
        if not anchors:
            return []
        rows = []
        shard = self.shards.get(prefix[-3:-1], b"")
        for m in re.finditer(rb"\n("+prefix[-3:].encode()+rb"[a-z])\t([^\n]+)", shard):
            code = prefix + chr(m[1][-1])
            last = load_syllable_chars().get(code[-2:], [])
            if not last or self._strong_entry(code):
                continue
            tails = [item.split(":") for item in m[2].decode().split(",")[:3]]
            overlaps = [(p+tail[-1], int(freq)) for tail, freq in tails for p in prev
                        if p[-1]==tail[0] and p[:-1] in anchors and int(freq)>=3000]
            if not overlaps:
                continue
            options = [w for w,_ in overlaps[:2]]
            options.extend(p+last[0] for p in prev[:2])
            options.extend(self.exact(code)[:2])
            options.extend(w for w in visible[:4] if len(w)==width+2 and
                           re.fullmatch(r"[\u3400-\u9fff]+",w) and code in word_to_zrm_codes(w, 8))
            options = list(dict.fromkeys(options))[:5]
            if len(options)<2:
                continue
            # Prefer a different reading over a completion already headed
            # by the native prefix. Avoid spending the budget on dead ends.
            priority = 0 if any(w in visible[:6] for w in options) else 1
            if not any(w[:-1]!=prev[0] and w[0]==anchors[0][0] for w,_ in overlaps):
                priority += 1
            if not any(w[:-1]!=prev[0] or w[-1]!=last[0] for w,_ in overlaps):
                priority += 2
            rows.append((priority, -max(f for _,f in overlaps), code, options))
        return [(c, words) for _, _, c, words in sorted(rows)[:4]]

    def groups(self, prefix: str, visible: list[str]) -> list[tuple[str,list[str]]]:
        """Prefer codes represented by the native partial menu. Do not use the future key."""
        if not re.fullmatch(r"[a-z]{3}(?:[a-z]{2}){0,2}", prefix):
            return []
        prefix = canonical(prefix)
        data = self.shards.get(prefix[:2], b"")
        words = defaultdict(list)
        order = {}
        for rank,w in enumerate(visible[:8]):
            if len(w)*2 != len(prefix)+1 or not re.fullmatch(r"[\u3400-\u9fff]{2,4}", w):
                continue
            for code in word_to_zrm_codes(w, 12):
                if code.startswith(prefix):
                    words[code].append(w)
                    order.setdefault(code, rank)
        pattern = rb"\n(" + prefix.encode() + rb"[a-z])\t([^\n]+)"
        weights = {}
        for match in re.finditer(pattern, data):
            code = match[1].decode()
            for pair in match[2].decode().split(","):
                word, weight = pair.split(":")
                words[code].append(word)
                weights[code] = max(weights.get(code,0), int(weight))
        eligible = [(code, list(dict.fromkeys(ws))[:MAX_WORDS]) for code, ws in words.items()]
        return sorted([(c, ws) for c,ws in eligible if len(ws)>=2],
                      key=lambda item: (order.get(item[0],99),-weights.get(item[0],0),item[0]))[:8]


@dataclass(frozen=True)
class Request:
    scope: str
    nonce: str
    prefix: str
    words: tuple[str,...]
    created: float


class ConditionalWorker:
    """One pending prefix, one model thread. The keyboard never waits for a result."""
    def __init__(self, data_dir: Path, model: str, scorer_factory=WordScorer, *, cpu_only=False):
        self.root, self.model, self.factory = data_dir, model, scorer_factory
        self.cpu_only = cpu_only
        self.device, self.fallback, self.threads = "", "", 0
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.done = threading.Event()
        self.ready = threading.Event()
        self.worker = None
        self.scope, self.prompt, self.version = "", "", 0
        self.allow_pairs = False
        self.allow_chars = self.allow_words = True
        self.pending: Request | None = None
        self.last_error = ""
        self.latest = None
        self.path = self.root / "conditional.tsv"
        self.mailbox = self.root / "conditional.req"
        self.seen = None
        self.reset_pending = False

    def start(self):
        self.mailbox.unlink(missing_ok=True)
        self.worker = threading.Thread(target=self._run, name="flow-gguf", daemon=True)
        self.worker.start()

    def stop(self):
        self.done.set()
        self.context("", "", reset=True)
        if self.worker:
            self.worker.join(timeout=3)
        self.mailbox.unlink(missing_ok=True)

    def context(self, scope: str, prompt: str, *, reset=False, allow_pairs=False,
                allow_chars=True, allow_words=True):
        with self.lock:
            self.reset_pending |= reset or self.scope != scope or not prompt
            self.scope, self.prompt = scope, prompt[-90:]
            self.allow_chars, self.allow_words = allow_chars, allow_words
            self.allow_pairs = bool(allow_words and scope and (allow_pairs or prompt))
            self.version += 1
            self.latest = None
            self.pending = None
            # Responses use unique request and scope tokens. Never unlink
            # an open stream on Windows when the context changes.
            self.wake.set()

    def _accept(self, prefix):
        if not re.fullmatch(r"[a-z](?:[a-z]{2}){0,3}", prefix):
            return False
        if len(prefix) == 1:
            return self.allow_chars and bool(self.prompt)
        return self.allow_words and (bool(self.prompt) or (len(prefix) in (5, 7) and self.allow_pairs))

    def preview(self, scope: str, prefix: str, words: list[str]) -> str:
        """In-memory request, only used in the isolated preview process."""
        now=time.monotonic()
        with self.lock:
            if self.done.is_set() or self.scope!=scope or not self._accept(prefix):
                return ""
            nonce=str(time.monotonic_ns())
            self.latest=None
            self.pending=Request(scope,nonce,prefix,tuple(words),now)
            self.wake.set()
            return nonce

    def preview_result(self, scope, nonce, code):
        with self.lock:
            r=self.latest
            if r and r["nonce"]==nonce and r["scope"]==scope and abs(time.time()-r["ts"])<=1:
                return r["groups"].get(code,{})
            return {}

    def poll(self):
        # Consume only the latest request, not a permanent log of incomplete input.
        if not self.ready.is_set():
            return
        try:
            stat = self.mailbox.stat()
            tag = (stat.st_mtime_ns,stat.st_size)
            if tag == self.seen:
                return
            if stat.st_size > 4096:
                return
            raw = self.mailbox.read_bytes()
            if not raw.endswith(b"\n"):
                return
            obj = json.loads(raw)
            req = Request(obj["scope"],obj["nonce"],obj["prefix"],tuple(obj.get("words") or ()),time.monotonic())
            if not all(isinstance(k,str) for k in (req.scope,req.nonce,req.prefix,*req.words)):
                return
        except (OSError, ValueError, TypeError, KeyError):
            return
        with self.lock:
            self.seen = tag
            if not self._accept(req.prefix):
                return
            if not req.scope or req.scope != self.scope or abs(time.time()-stat.st_mtime)>MAX_PREFIX_AGE:
                return
            if not re.fullmatch(r"[0-9]+-[0-9]+-[0-9]+", req.nonce):
                return
            self.pending = req
            self.wake.set()

    @staticmethod
    def _prepare(scorer, text):
        # Preserve a sentence boundary for very short prompts. A bare token
        # at position zero can give radically different continuation scores.
        scorer.prepare("\n"+text if 0 < len(text) <= 3 else text)

    def _scores(self, scorer, index, prompt, req, cancelled):
        prefix = canonical(req.prefix)
        visible = list(req.words)
        if prompt:
            self._prepare(scorer, prompt)
            options = index.groups(prefix, visible)
            if scorer.prefix:
                yield from scorer.rank_groups(options, cancelled)
        if len(prefix)!=7 or cancelled():
            return
        left, options = index.pair_groups(prefix, visible)
        if not options or cancelled():
            return
        self._prepare(scorer, prompt+left)
        if scorer.prefix:
            for code, scores in scorer.rank_groups(options, cancelled):
                yield code, {left+word: score for word, score in scores.items()}

    def _batches(self, scorer, index, prompt, req, cancelled):
        if len(req.prefix) != 1:
            for code, scores in self._scores(scorer, index, prompt, req, cancelled):
                if len(scores) >= 2:
                    yield {code: scores}
            if len(req.prefix) not in (5, 7) or cancelled():
                return
            paths = index.continuations(canonical(req.prefix), list(req.words))
            if not paths or cancelled():
                return
            # Share repeated token branches across all candidate codes.
            self._prepare(scorer, prompt or "\n")
            if scorer.prefix:
                for code, scores in scorer.rank_groups(paths, cancelled):
                    yield {"l"+code: scores}
            return
        # The first letter after a commit is enough to gather possible
        # syllables. Use one shared context evaluation and one small IPC frame.
        if not prompt or cancelled():
            return
        self._prepare(scorer, prompt)
        options = index.initials.get(req.prefix, ())
        if not scorer.prefix or not options:
            return
        scores = scorer.score([ch for _, chars in options for ch in chars], cancelled)
        batch = {}
        for code, chars in options:
            if cancelled():
                return
            if not all(ch in scores for ch in chars):
                continue
            first, runner = sorted(chars, key=scores.get, reverse=True)[:2]
            if scores[first] < CHAR_FLOOR or scores[first] - scores[runner] < CHAR_GAP:
                continue
            # The model sees characters, not readings. A likely 哪 (na)
            # must not displace 呢 just because 哪 also has a rare ne reading.
            if word_to_zrm_codes(first, 1) != [code]:
                continue
            batch[code] = {ch: scores[ch] for ch in chars}
        if batch:
            yield batch

    def _run(self):
        scorer = None
        stream = None
        try:
            index = Lexicon(self.root/"lexicon/zrm.idx")
            if self.factory is WordScorer:
                scorer = self.factory(self.model, cpu_only=self.cpu_only)
                # Pay first-evaluation CUDA and tokenizer costs before the first keystroke.
                if scorer.device == "cuda":
                    scorer.prepare("\n")
                    scorer.score(["输入法"])
                    scorer.reset()
                    word_to_zrm_codes("输入法")
            else:
                scorer = self.factory(self.model)
            self.device = getattr(scorer, "device", "cpu")
            self.fallback = getattr(scorer, "fallback", "")
            self.threads = getattr(scorer, "threads", 0)
            self.ready.set()
            while not self.done.is_set():
                self.wake.wait(.25)
                if not self.wake.is_set() or self.done.is_set():
                    continue
                with self.lock:
                    self.wake.clear()
                    version, prompt, req = self.version, self.prompt, self.pending
                    self.pending = None
                    reset, self.reset_pending = self.reset_pending, False
                if reset:
                    scorer.reset()
                if not req:
                    if prompt:
                        self._prepare(scorer, prompt)
                    continue
                def cancelled():
                    return (self.done.is_set() or version != self.version or self.wake.is_set()
                            or time.monotonic()-req.created>MAX_PREFIX_AGE)
                groups = {}
                for batch in self._batches(scorer,index,prompt,req,cancelled):
                    if cancelled():
                        break
                    groups.update(batch)
                    result = dict(scope=req.scope,nonce=req.nonce,ts=time.time(),model=scorer.name,
                                  gap=CHAR_GAP if len(req.prefix)==1 else MIN_GAP, groups=groups, ms=round(1000*(time.monotonic()-req.created),2))
                    if req.nonce.isdecimal():
                        with self.lock:
                            if not cancelled():
                                self.latest={**result, "groups":dict(groups)}
                        continue
                    # Reuse one small file handle. Two identical, length-prefixed
                    # copies defend against reads while a new frame is being written.
                    header=[req.scope,req.nonce,str(int(result["ts"])),scorer.name.replace("\t"," "),
                            str(result["gap"]),str(result["ms"])]
                    lines=["\t".join(header)]+[f"{c}\t{word}\t{v}" for c,group in groups.items()
                                                 for word,v in group.items()]
                    frame=("\n".join(lines)+"\n").encode()
                    if len(frame)>4000:
                        continue
                    with self.lock:
                        if not cancelled():
                            try:
                                if stream is None:
                                    stream=self.path.open("w+b",buffering=0)
                                stream.seek(0)
                                stream.write((f"{len(frame):04d}".encode()+frame+frame).ljust(8192,b"\0"))
                            except OSError:
                                pass
        except Exception as exc:
            self.last_error = type(exc).__name__
            logging.getLogger(__name__).warning("Whole-word scoring unavailable (%s)",self.last_error)
        finally:
            self.ready.clear()
            if stream is not None:
                try:
                    stream.truncate(0)
                except OSError:
                    pass
                stream.close()
            if scorer is not None:
                scorer.close()
