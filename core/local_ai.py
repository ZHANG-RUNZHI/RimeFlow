"""Scoped, asynchronous ranking hints. Predictions never authorize a commit."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from core.context_tracker import CLAUSE_PUNCT_CHARS, SENTENCE_END_CHARS
from core.graph import PersonalGraph
from core.policy import to_lua_value, warm_file
from core.storage import FlowStorage, context_suffixes, default_data_dir
from core.zrm_codec import word_to_zrm_codes

ZH_WORD_RE = re.compile(r"^[\u4e00-\u9fff]{1,4}$")
EN_TOK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,19}$")


def normalize_ollama_root(url: str) -> str:
    u = (url or "http://127.0.0.1:11434").strip().rstrip("/")
    return u[:-3] if u.endswith("/v1") else u


def check_local_ai_status(url: str, model: str) -> dict[str, Any]:
    root = normalize_ollama_root(url)
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{root}/api/tags"), timeout=1.5) as resp:
            models = [m.get("name", "") for m in json.loads(resp.read().decode("utf-8")).get("models", [])]
            has = any(m == model or m.startswith(model + ":") or model in m for m in models)
        vram_mb = 0
        loaded = False
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{root}/api/ps"), timeout=1.0) as pr:
                for pm in json.loads(pr.read().decode("utf-8")).get("models", []):
                    pname = pm.get("name", "")
                    if pname == model or pname.startswith(model + ":") or model in pname:
                        loaded = True
                        vram_mb = int((pm.get("size_vram") or 0) / (1024 * 1024))
                        break
        except Exception:
            pass
        return {
            "reachable": True,
            "has_model": has,
            "loaded": loaded,
            "vram_mb": vram_mb,
            "model": model,
            "installed_models": models[:12],
        }
    except Exception:
        return {"reachable": False, "has_model": False, "loaded": False, "vram_mb": 0, "model": model, "installed_models": []}


DEFAULT_MODEL = "qwen2.5:0.5b"
TOP_LOGPROBS = 20
PREDICTION_TTL = 25
COLD_TIMEOUT = 20.0
WARM_TIMEOUT = 2.5
# Tuning constants are ranking heuristics. They are not correctness probabilities.
MIN_PROMOTION_SCORE = 0.10
MIN_PROMOTION_MARGIN = 0.02


def _generate_payload(
    prompt: str, model: str, keep_alive: str, cpu_only: bool, num_ctx: int
) -> dict[str, Any]:
    options = {"num_ctx": max(256, min(int(num_ctx), 1024)), "num_predict": 1, "temperature": 0.0}
    if cpu_only:
        options["num_gpu"] = 0
    return {
        "model": model, "prompt": prompt, "raw": True, "stream": False,
        "keep_alive": keep_alive or "5m", "logprobs": True,
        "top_logprobs": TOP_LOGPROBS, "options": options,
    }


def _generate(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{normalize_ollama_root(url)}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("本地模型没有返回有效的预测响应")
    return data


def _tokens(data: dict[str, Any]) -> list[tuple[str, float]]:
    """Read one token step only. A valid yet unusable response is not an outage."""
    steps = data.get("logprobs")
    if not isinstance(steps, list) or not steps or not isinstance(steps[0], dict):
        return []
    output: dict[str, float] = {}
    choices = steps[0].get("top_logprobs")
    if not isinstance(choices, list):
        return []
    for item in choices[:TOP_LOGPROBS]:
        if not isinstance(item, dict):
            continue
        word = str(item.get("token") or "").strip()
        try:
            logp = float(item["logprob"])
        except (KeyError, ValueError, TypeError):
            continue
        if logp > 0 or not math.isfinite(logp):
            continue
        if not (ZH_WORD_RE.fullmatch(word) or EN_TOK_RE.fullmatch(word)):
            continue
        probability = math.exp(logp)
        if probability > 0:
            output[word] = max(output.get(word, 0.0), probability)
    return list(output.items())


def benchmark_local_ai(
    url: str, model: str, keep_alive: str = "5m", cpu_only: bool = False, num_ctx: int = 512
) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        payload = _generate_payload("今天外面下雨了，我不想", model, keep_alive, cpu_only, num_ctx)
        data = _generate(url, payload, COLD_TIMEOUT)
        tokens = _tokens(data)
        return {
            "ok": True,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "output": "、".join(f"{w}({p:.2%})" for w, p in tokens[:6]) or "本次无可用候选",
            "usable_tokens": len(tokens),
            "top_logprobs": TOP_LOGPROBS,
            "num_ctx": payload["options"]["num_ctx"],
        }
    except (OSError, ValueError, TypeError) as exc:
        return {"ok": False, "error": str(exc)}


@dataclass(frozen=True)
class _Job:
    revision: int
    scope: str
    prompt: str
    last_word: str
    scene: str
    graph_hits: list[dict[str, Any]]
    graph_ms: float
    created: float

    @property
    def previous(self) -> str:
        # The words list omits punctuation. A comma breaks a learned adjacency.
        if self.prompt and self.prompt[-1] in CLAUSE_PUNCT_CHARS | SENTENCE_END_CHARS:
            return ""
        return self.last_word


@dataclass
class _Evidence:
    graph: float = 0.0
    model: float = 0.0
    rule: float = 0.0
    accepted: int = 0
    rejected: int = 0

    def rank(self, stats: dict[str, Any]) -> tuple[float, list[str]]:
        """Bounded, monotone ranking score, with separate raw model probability."""
        sources: list[str] = []
        # Graph emits a transformed score with a 0.62 floor even for a very weak edge.
        graph = max(0.0, min(1.0, (self.graph - 0.62) / 0.35))
        if graph:
            sources.append("图谱")
        if self.rule:
            sources.append("单字规则")
        if self.model:
            sources.append("本地AI")
        # Smooth boost, preserving order above 8%. Weak evidence can only add a
        # fraction of the remaining headroom instead of a fixed agreement bonus.
        model = (3.0 * self.model) / (1.0 + 2.0 * self.model)
        score = 1.0 - (1.0 - max(graph, self.rule)) * (1.0 - model)
        if self.accepted or self.rejected:
            sources.append("个人搭配")
            support = self.accepted / (self.accepted + self.rejected + 1.0)
            score += (1.0 - score) * 0.85 * support
        # Overall frequency is a weak prior. An implicit approval does not add
        # another manual vote. Explicit rejections reduce scores immediately.
        rejects = int(stats.get("auto_rejects", 0))
        manual = max(0, int(stats.get("commits", 0)) - int(stats.get("auto_accepts", 0)) - rejects)
        if manual or rejects:
            sources.append("个人用词")
            score += (1.0 - score) * 0.12 * manual / (manual + 4)
        score /= 1.0 + 0.65 * rejects + 0.5 * self.rejected
        return round(score, 8), sources


def _empty_snapshot(version: int, scope: str) -> dict[str, Any]:
    return {
        "version": version, "scope": scope, "sentence": "", "scene": "general",
        "provider": "idle", "graph_ms": 0.0, "llm_ms": 0, "ts": 0, "ttl": 0,
        "items": [], "l2_by_code": {}, "l4_by_code": {}, "en_by_code": {},
    }


class LocalAIPredictor:
    def __init__(self, storage: FlowStorage, graph: PersonalGraph, data_dir: Path | None = None) -> None:
        self.storage = storage
        self.graph = graph
        self.data_dir = data_dir or default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._pending: _Job | None = None
        # Revisions order requests. Versions order files (two per request at most).
        self._revision = 0
        self._version = time.time_ns() // 1000
        self._offline_until = 0.0
        self._warm_until = 0.0
        self._current = _empty_snapshot(0, "")
        self._cache: OrderedDict[tuple, tuple[float, list[tuple[str, float]]]] = OrderedDict()

    def start(self) -> None:
        with self._lock:
            if self._worker and self._worker.is_alive():
                return
            self._stop.clear()
            self._worker = threading.Thread(target=self._loop, name="flow-local-ai", daemon=True)
            self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.clear_predictions()
        if self._worker:
            self._worker.join(timeout=1.5)

    def reset_backoff(self) -> None:
        with self._lock:
            self._offline_until = 0.0
            self._warm_until = 0.0
            self._cache.clear()

    def clear_predictions(self, scope: str = "") -> None:
        with self._lock:
            self._revision += 1
            self._pending = None
            self._cache.clear()
            self._version += 1
            self._current = _empty_snapshot(self._version, scope)
            # A new version with no candidates also invalidates the in-process
            # Lua cache. Deleting only the files leaves an old table alive.
            self._export_lua(self._current)

    def get_current(self) -> dict[str, Any]:
        with self._lock:
            snap = self._current
            if snap["ts"] and abs(time.time() - snap["ts"]) > snap["ttl"]:
                return _empty_snapshot(snap["version"], snap["scope"])
            return dict(snap)

    def trigger(
        self,
        sentence_text: str,
        sentence_words: list[str],
        scene: str = "general",
        sync: bool = False,
        prev_words: list[str] | None = None,
        scope: str = "",
        use_model: bool = True,
    ) -> dict[str, Any]:
        """Publish local evidence first. An optional model may refine only this revision."""
        txt = (sentence_text or "").strip()[-90:]
        words = list(sentence_words or [])
        if not txt and not words and not prev_words:
            self.clear_predictions(scope)
            return self.get_current()
        revision = self._begin(scope)
        created = time.time()
        t0 = time.perf_counter()
        graph_hits = self.graph.activate(words, scene=scene, limit=18, prev_words=list(prev_words or []))
        graph_ms = round((time.perf_counter() - t0) * 1000, 2)
        job = _Job(revision, scope, txt, words[-1] if words else "", scene, graph_hits, graph_ms, created)
        if sync and use_model:
            self._refine(job, sync=True)
        else:
            self._publish(job, [], 0, "graph")
            if use_model and txt and self.storage.get_settings().get("local_ai_enabled", True):
                with self._lock:
                    if self._valid(job):
                        self._pending = job
                        self._wake.set()
        return self.get_current()

    def _begin(self, scope: str) -> int:
        with self._lock:
            if scope != self._current["scope"]:
                self.clear_predictions(scope)
            self._revision += 1
            self._pending = None
            return self._revision

    def _merge_and_export(
        self, sentence_text: str, sentence_words: list[str], scene: str,
        graph_hits: list[dict[str, Any]], graph_ms: float,
        llm_tokens: list[tuple[str, float]], llm_ms: int, provider: str,
        scope: str = "",
    ) -> dict[str, Any]:
        """Synchronous entry point for offline replay with supplied evidence."""
        job = _Job(self._begin(scope), scope, sentence_text[-90:],
                   sentence_words[-1] if sentence_words else "", scene,
                   graph_hits, graph_ms, time.time())
        self._publish(job, llm_tokens, llm_ms, provider)
        return self.get_current()

    def _valid(self, job: _Job) -> bool:
        return (
            job.revision == self._revision
            and not self._stop.is_set()
            and abs(time.time() - job.created) <= PREDICTION_TTL
        )

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=1.0)
            self._wake.clear()
            with self._lock:
                job = self._pending
                self._pending = None
            if job and not self._stop.is_set():
                try:
                    self._refine(job)
                except Exception as exc:
                    # Do not log prompts or user words, even on malformed model responses.
                    logging.getLogger(__name__).warning("Prediction skipped (%s)", type(exc).__name__)
                finally:
                    job = None

    def _refine(self, job: _Job, sync: bool = False) -> None:
        with self._lock:
            if not self._valid(job):
                return
        tokens, ms, provider = self._run_ollama_phase(job.prompt, job.scene, job)
        if sync or tokens:
            self._publish(job, tokens, ms, provider)

    def _run_ollama_phase(
        self, sentence_text: str, scene: str, job: _Job | None = None
    ) -> tuple[list[tuple[str, float]], int, str]:
        st = self.storage.get_settings()
        if not sentence_text or not st.get("local_ai_enabled", True):
            return [], 0, "graph"
        url = str(st.get("local_ai_url", "http://127.0.0.1:11434"))
        model = str(st.get("local_ai_model", DEFAULT_MODEL))
        if not url or not model:
            return [], 0, "graph"
        # Only keep digests of recent prompts in the bounded in-memory cache.
        key = (job.scope if job else "", url, model, st.get("local_ai_cpu_only", False),
               st.get("local_ai_num_ctx", 512), hashlib.sha256(sentence_text.encode()).digest())
        with self._lock:
            now = time.monotonic()
            if (job and not self._valid(job)) or now < self._offline_until:
                return [], 0, "graph"
            cached = self._cache.get(key)
            if cached and now - cached[0] < 45:
                self._cache.move_to_end(key)
                return cached[1], 0, f"graph+{model}"
        started = time.perf_counter()
        try:
            tokens = self._query_ollama(sentence_text, scene, st)
        except (OSError, ValueError, TypeError) as exc:
            # A slow model load is distinct from connection refusal or invalid JSON.
            timed_out = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
            with self._lock:
                if job is None or self._valid(job):
                    self._warm_until = 0.0
                    if not timed_out:
                        self._offline_until = time.monotonic() + 15.0
            return [], 0, "graph"
        ms = int((time.perf_counter() - started) * 1000)
        with self._lock:
            if job is not None and not self._valid(job):
                return [], 0, "graph"
            self._warm_until = time.monotonic() + 60.0
            if tokens:
                self._cache[key] = (time.monotonic(), tokens)
                if len(self._cache) > 16:
                    self._cache.popitem(last=False)
                return tokens, ms, f"graph+{model}"
        return [], ms, "graph"

    def _query_ollama(self, sentence_text: str, scene: str, st: dict[str, Any]) -> list[tuple[str, float]]:
        payload = _generate_payload(
            sentence_text, str(st.get("local_ai_model", DEFAULT_MODEL)),
            str(st.get("local_ai_keep_alive", "5m")), bool(st.get("local_ai_cpu_only", False)),
            int(st.get("local_ai_num_ctx", 512)),
        )
        timeout = WARM_TIMEOUT if time.monotonic() < self._warm_until else COLD_TIMEOUT
        data = _generate(str(st.get("local_ai_url", "http://127.0.0.1:11434")), payload, timeout)
        return _tokens(data)

    def _rank(
        self, job: _Job, tokens: list[tuple[str, float]]
    ) -> tuple[list[dict[str, Any]], dict[str, dict]]:
        """Only look up personal counts for codes actually recalled in this context."""
        st = self.storage.get_settings()
        signals: dict[tuple[str, str], _Evidence] = {}

        def collect(word: str, code: str = "") -> Iterator[_Evidence]:
            english = bool(EN_TOK_RE.fullmatch(word))
            if english:
                codes = [word.lower()]
            elif ZH_WORD_RE.fullmatch(word):
                if not st.get("local_predict_l2" if len(word) == 1 else "local_predict_l4", True):
                    return
                codes = [code] if code else word_to_zrm_codes(word, 2)
            else:
                return
            for candidate_code in codes:
                if not english and not (
                    candidate_code.isascii() and candidate_code.isalpha() and len(candidate_code) == len(word) * 2
                ):
                    continue
                yield signals.setdefault((candidate_code, word), _Evidence())

        for hit in job.graph_hits:
            word = hit["word"]
            for signal in collect(word, hit.get("code", "") if len(word) == 1 else ""):
                signal.graph = max(signal.graph, float(hit["confidence"]))
        for word, probability in tokens:
            if not 0.0 < probability <= 1.0:
                continue
            for signal in collect(word):
                signal.model = max(signal.model, probability)

        if job.previous:
            for rule in self.storage.active_l2_for_context(job.previous):
                if len(rule["word"]) == 1:
                    for signal in collect(rule["word"], rule["trigger_code"]):
                        signal.rule = min(1.0, max(0.0, float(rule["confidence"])))
            resolved: set[str] = set()
            for context in [*context_suffixes(job.prompt, job.previous), job.previous]:
                matched = set()
                for row in self.storage.transitions_for_context(context):
                    code, word = row["code"], row["word"]
                    if code in resolved or (context != job.previous and len(code) < 4):
                        continue
                    if row["accepts"] - row["rejects"] < 2:
                        if context != job.previous or (code, word) not in signals:
                            continue
                    for signal in collect(word, code):
                        signal.accepted = row["accepts"]
                        signal.rejected = row["rejects"]
                        matched.add(code)
                resolved.update(matched)

        codes = sorted({c for c, _ in signals})
        stats = {(r["code"], r["word"]): r for r in self.storage.word_stats_for_codes(codes)} if codes else {}
        # Never collapse homophones before comparing their evidence.
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        items: list[dict[str, Any]] = []
        for (code, word), signal in signals.items():
            score, sources = signal.rank(stats.get((code, word), {}))
            if score <= 0:
                continue
            level = "EN" if EN_TOK_RE.fullmatch(word) else f"L{len(code)}"
            row = {"word": word, "confidence": score, "model_probability": signal.model, "auto_commit": False}
            grouped.setdefault((level, code), []).append(row)
            items.append({**row, "sources": sources, "level": level, "code": code})

        tables: dict[str, dict] = {"l2_by_code": {}, "l4_by_code": {}, "en_by_code": {}}
        for (level, code), rows in grouped.items():
            rows.sort(key=lambda row: (-row["confidence"], row["word"]))
            top = rows[0]
            margin = round(top["confidence"] - (rows[1]["confidence"] if len(rows) > 1 else 0.0), 8)
            # Legacy field name retained for all multi-syllable predictions.
            table = "l4_by_code" if level in {"L4", "L6", "L8"} else level.lower() + "_by_code"
            tables[table][code] = {
                **top, "margin": margin, "candidates": rows[:6],
                "promote": top["confidence"] >= MIN_PROMOTION_SCORE and margin >= MIN_PROMOTION_MARGIN,
            }
        items.sort(key=lambda row: (-row["confidence"], row["word"], row["code"]))
        return items[:12], tables

    def _publish(self, job: _Job, tokens: list[tuple[str, float]], llm_ms: int, provider: str) -> None:
        with self._lock:
            if not self._valid(job):
                return
        items, tables = self._rank(job, tokens)
        # Ranking may wait on SQLite. Check again before serializing a version.
        with self._lock:
            if not self._valid(job):
                return
            self._version += 1
            snap = {
                "version": self._version, "scope": job.scope, "sentence": "",
                "scene": job.scene, "provider": provider, "graph_ms": job.graph_ms,
                "llm_ms": llm_ms, "ts": int(job.created), "ttl": PREDICTION_TTL,
                "items": items, **tables,
            }
            self._export_lua(snap)
            self._current = snap

    def _export_lua(self, pred: dict[str, Any]) -> None:
        # No raw prompt, window title, graph activation source or past sentence
        # is needed by the IME. The version file is always the last write.
        payload = {key: pred[key] for key in (
            "version", "scope", "ts", "ttl", "l2_by_code", "l4_by_code", "en_by_code"
        )}
        content = "-- Generated ranking hints only\nreturn " + to_lua_value(payload) + "\n"
        for name, text in (("live_predictions.lua", content), ("live_pred_ver.txt", str(pred["version"]))):
            temp_path = self.data_dir / (name + ".tmp")
            temp_path.write_text(text, encoding="utf-8")
            os.replace(temp_path, self.data_dir / name)
            warm_file(self.data_dir / name)
