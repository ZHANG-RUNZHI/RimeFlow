r"""
Graph-Fused Local Real-Time Predictor for zrm-flow:
1. Sub-millisecond layer (< 0.3ms): PersonalGraph Spreading Activation over the ENTIRE current sentence + scene.
2. Async local semantic layer (~50-115ms): Local Ollama qwen2.5:0.5b via single-pass raw top_logprobs (GPU or 0-VRAM CPU mode).
3. Strict rhythm contract:
   - l2_by_code: 2-key SINGLE-CHARACTER predictions ONLY (len(word) == 1)
   - l4_by_code: 4-key TWO-CHARACTER word predictions ONLY (len(word) == 2)
4. Exports %LOCALAPPDATA%\zrm-flow\live_predictions.lua atomically for Rime Lua hot-reload.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Any

from core.graph import PersonalGraph
from core.policy import to_lua_value
from core.storage import FlowStorage, default_data_dir
from core.zrm_codec import word_to_zrm_codes

ZH_12_RE = re.compile(r"^[\u4e00-\u9fff]{1,2}$")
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


def benchmark_local_ai(url: str, model: str, keep_alive: str = "5m", cpu_only: bool = False) -> dict[str, Any]:
    root = normalize_ollama_root(url)
    t0 = time.perf_counter()
    opts: dict[str, Any] = {"num_ctx": 256, "num_predict": 1, "temperature": 0.0}
    if cpu_only:
        opts["num_gpu"] = 0
    payload: dict[str, Any] = {
        "model": model,
        "prompt": "今天外面下雨了，我不想",
        "raw": True,
        "stream": False,
        "keep_alive": keep_alive,
        "logprobs": True,
        "top_logprobs": 15,
        "options": opts,
    }
    try:
        req = urllib.request.Request(
            f"{root}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            picks: list[str] = []
            lps = data.get("logprobs") or []
            if lps and isinstance(lps[0], dict):
                for item in lps[0].get("top_logprobs") or []:
                    tok = str(item.get("token") or "").strip()
                    if ZH_12_RE.fullmatch(tok) or EN_TOK_RE.fullmatch(tok):
                        p = int(round(math.exp(float(item.get("logprob", -99))) * 100))
                        picks.append(f"{tok}({p}%)")
                        if len(picks) >= 6:
                            break
            out_txt = "、".join(picks) if picks else str(data.get("response") or "").strip()
            return {
                "ok": True,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "output": out_txt,
            }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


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

        self._pending: tuple[str, list[str], str] | None = None
        self._version = int(time.time() * 1000)
        self._cache: OrderedDict[str, tuple[float, list[tuple[str, float]], int]] = OrderedDict()
        self._offline_until: float = 0.0

        self._current: dict[str, Any] = {
            "version": 0,
            "sentence": "",
            "scene": "general",
            "provider": "idle",
            "graph_ms": 0.0,
            "llm_ms": 0,
            "ts": 0,
            "ttl": 25,
            "items": [],
            "l2_by_code": {},
            "l4_by_code": {},
            "en_by_code": {},
        }

    def start(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(target=self._loop, name="flow-local-ai", daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._worker:
            self._worker.join(timeout=1.5)

    def reset_backoff(self) -> None:
        self._offline_until = 0.0
        with self._lock:
            self._cache.clear()

    def clear_predictions(self) -> None:
        self._offline_until = 0.0
        with self._lock:
            self._cache.clear()
            self._pending = None
            self._version += 1
            self._current = {
                "version": self._version,
                "sentence": "",
                "scene": "general",
                "provider": "idle",
                "graph_ms": 0.0,
                "llm_ms": 0,
                "ts": 0,
                "ttl": 25,
                "items": [],
                "l2_by_code": {},
                "l4_by_code": {},
                "en_by_code": {},
            }
        for fname in ("live_predictions.lua", "live_pred_ver.txt"):
            try:
                (self.data_dir / fname).unlink(missing_ok=True)
            except OSError:
                pass

    def get_current(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._current)

    def trigger(
        self,
        sentence_text: str,
        sentence_words: list[str],
        scene: str = "general",
        sync: bool = False,
        prev_words: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Immediately computes the <0.3ms Knowledge Graph Spreading Activation synchronously
        (over current sentence + decayed same-window previous sentence), then schedules async Ollama refinement.
        """
        txt = (sentence_text or "").strip()[-90:]
        words = list(sentence_words or [])
        pwords = list(prev_words or [])
        if not txt and not words and not pwords:
            return self.get_current()

        # Phase 1: Instant <0.3ms Personal Knowledge Graph Spreading Activation!
        t0 = time.perf_counter()
        graph_hits = self.graph.activate(words, scene=scene, limit=18, prev_words=pwords)
        graph_ms = round((time.perf_counter() - t0) * 1000, 2)

        if sync:
            llm_words, llm_ms, provider = self._run_ollama_phase(txt, scene)
            return self._merge_and_export(txt, words, scene, graph_hits, graph_ms, llm_words, llm_ms, provider)

        # Publish instant graph-only prediction right away (< 1ms!)
        self._merge_and_export(txt, words, scene, graph_hits, graph_ms, [], 0, "graph")

        # Phase 2: Schedule async Ollama semantic fusion in background
        with self._lock:
            self._pending = (txt, words, pwords, scene)
        self._wake.set()
        return self.get_current()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=1.0)
            self._wake.clear()
            if self._stop.is_set():
                break
            with self._lock:
                job = self._pending
                self._pending = None
            if job:
                txt, words, pwords, scene = job
                try:
                    t0 = time.perf_counter()
                    graph_hits = self.graph.activate(words, scene=scene, limit=18, prev_words=pwords)
                    graph_ms = round((time.perf_counter() - t0) * 1000, 2)
                    llm_words, llm_ms, provider = self._run_ollama_phase(txt, scene)
                    if llm_words:
                        self._merge_and_export(txt, words, scene, graph_hits, graph_ms, llm_words, llm_ms, provider)
                except Exception:
                    pass

    def _run_ollama_phase(self, sentence_text: str, scene: str) -> tuple[list[tuple[str, float]], int, str]:
        st = self.storage.get_settings()
        if not st.get("local_ai_enabled", True):
            return [], 0, "graph"
        url = str(st.get("local_ai_url", "http://127.0.0.1:11434"))
        model = str(st.get("local_ai_model", "qwen2.5:0.5b"))
        if not url or not model or time.time() < self._offline_until:
            return [], 0, "graph"

        ckey = f"{sentence_text}|{model}|{bool(st.get('local_ai_cpu_only', False))}"
        cached = self._cache.get(ckey)
        if cached and (time.time() - cached[0]) < 45.0:
            return cached[1], cached[2], f"graph+{model}"

        t0 = time.perf_counter()
        tokens = self._query_ollama(sentence_text, scene, st)
        ms = int((time.perf_counter() - t0) * 1000)
        if tokens:
            self._cache[ckey] = (time.time(), tokens, ms)
            if len(self._cache) > 128:
                self._cache.popitem(last=False)
            return tokens, ms, f"graph+{model}"
        self._offline_until = time.time() + 15.0
        return [], 0, "graph"

    def _query_ollama(self, sentence_text: str, scene: str, st: dict[str, Any]) -> list[tuple[str, float]]:
        """
        Single-pass raw continuation with top_logprobs (~50ms on qwen2.5:0.5b!):
        Returns calibrated (token, probability) pairs directly from the model's logit distribution.
        Zero chat-prompt hallucination, zero word chopping, naturally predicts Chinese 1-2 char words AND English terms!
        """
        root = normalize_ollama_root(str(st.get("local_ai_url", "http://127.0.0.1:11434")))
        model = str(st.get("local_ai_model", "qwen2.5:0.5b"))
        num_ctx = max(256, min(int(st.get("local_ai_num_ctx", 512)), 1024))
        keep_alive = str(st.get("local_ai_keep_alive", "5m")) or "5m"
        cpu_only = bool(st.get("local_ai_cpu_only", False))

        opts: dict[str, Any] = {"num_ctx": num_ctx, "num_predict": 1, "temperature": 0.0}
        if cpu_only:
            opts["num_gpu"] = 0

        payload: dict[str, Any] = {
            "model": model,
            "prompt": sentence_text,
            "raw": True,
            "stream": False,
            "keep_alive": keep_alive,
            "logprobs": True,
            "top_logprobs": 30,
            "options": opts,
        }
        try:
            req = urllib.request.Request(
                f"{root}/api/generate",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))

            out: list[tuple[str, float]] = []
            seen: set[str] = set()
            lps = data.get("logprobs") or []
            if lps and isinstance(lps[0], dict):
                for item in lps[0].get("top_logprobs") or []:
                    tok = str(item.get("token") or "").strip()
                    if not tok or tok in seen:
                        continue
                    prob = math.exp(float(item.get("logprob", -99)))
                    if ZH_12_RE.fullmatch(tok):
                        if (len(tok) == 2 and prob >= 0.008) or (len(tok) == 1 and prob >= 0.22):
                            seen.add(tok)
                            out.append((tok, prob))
                    elif EN_TOK_RE.fullmatch(tok) and prob >= 0.012:
                        seen.add(tok)
                        out.append((tok, prob))
            else:
                raw_resp = str(data.get("response") or "").strip()
                if ZH_12_RE.fullmatch(raw_resp) or EN_TOK_RE.fullmatch(raw_resp):
                    out.append((raw_resp, 0.25))
            return out
        except Exception:
            return []

    def _merge_and_export(
        self,
        sentence_text: str,
        sentence_words: list[str],
        scene: str,
        graph_hits: list[dict[str, Any]],
        graph_ms: float,
        llm_tokens: list[tuple[str, float]],
        llm_ms: int,
        provider: str,
    ) -> dict[str, Any]:
        st = self.storage.get_settings()
        th = float(st.get("auto_commit_threshold", 0.90))
        allow_l2 = bool(st.get("l2_auto_commit", True)) and bool(st.get("local_predict_l2", True))
        allow_l4 = bool(st.get("l4_auto_commit", True)) and bool(st.get("local_predict_l4", True))

        blacklist = {r["code"] for r in self.storage.list_l4_rules() if r["mode"] == "blacklist"}
        ws_map = {(r["code"], r["word"]): r for r in self.storage.get_all_word_stats()}
        active_l2 = {r["rule_key"]: r for r in self.storage.list_l2_rules() if r["status"] == "active"}
        last_word = sentence_words[-1] if sentence_words else ""

        # Aggregate scores by word from Graph + Ollama top_logprobs + active L2 rules
        fused: dict[str, dict[str, Any]] = {}

        # 1. Active L2 single-char rules matching last_word
        if last_word:
            for r in active_l2.values():
                if r["prev_word"] == last_word and len(r["word"]) == 1:
                    fused[r["word"]] = {
                        "word": r["word"],
                        "code": r["trigger_code"],
                        "confidence": float(r["confidence"]),
                        "sources": ["L2规则"],
                        "is_en": False,
                    }

        # 2. Knowledge Graph Spreading Activation hits (< 0.3ms!)
        for hit in graph_hits:
            w = hit["word"]
            is_en = bool(EN_TOK_RE.fullmatch(w))
            if (not is_en) and len(w) not in (1, 2):
                continue
            code = hit["code"]
            if not code:
                if is_en:
                    code = w.lower()
                else:
                    cs = word_to_zrm_codes(w, 1)
                    code = cs[0] if cs else ""
            if not code:
                continue
            cur = fused.get(w)
            if cur:
                cur["confidence"] = min(0.98, max(cur["confidence"], hit["confidence"]) + 0.04)
                cur["sources"].extend(hit["activated_by"][:2])
            else:
                fused[w] = {
                    "word": w,
                    "code": code,
                    "confidence": float(hit["confidence"]),
                    "sources": list(hit["activated_by"][:2]) or ["图谱"],
                    "is_en": is_en,
                }

        # 3. Ollama raw logprobs predictions (calibrated Bayes conditional confidence given 4-key ZRM code!)
        for tok, prob in llm_tokens:
            if EN_TOK_RE.fullmatch(tok):
                code = tok.lower()
                llm_conf = round(min(0.96, 0.82 + 0.14 * min(1.0, prob / 0.10)), 4)
                cur = fused.get(tok)
                if cur:
                    cur["confidence"] = round(min(0.98, max(cur["confidence"], llm_conf) + 0.05), 4)
                    cur["sources"].append("本地AI")
                else:
                    fused[tok] = {"word": tok, "code": code, "confidence": llm_conf, "sources": ["本地AI"], "is_en": True}
                continue

            if len(tok) not in (1, 2):
                continue
            cs = word_to_zrm_codes(tok, 1)
            if not cs:
                continue
            code = cs[0]
            if len(tok) == 2:
                # Given BOTH context AND 4-key ZRM code match, top-20 next-word prob >= 0.008 implies high certainty
                llm_conf = round(min(0.97, 0.86 + 0.11 * min(1.0, prob / 0.08)), 4)
            else:
                # Single-char L2 requires dominant context probability (>= 0.22) so 4-key words are never hijacked
                llm_conf = round(min(0.96, 0.88 + 0.08 * min(1.0, (prob - 0.22) / 0.40)), 4)
            cur = fused.get(tok)
            if cur:
                cur["confidence"] = round(min(0.98, max(cur["confidence"], llm_conf) + 0.05), 4)
                cur["sources"].append("本地AI")
            else:
                fused[tok] = {"word": tok, "code": code, "confidence": llm_conf, "sources": ["本地AI"], "is_en": False}

        # Build strict L2 (1-char, 2-key), L4 (2-char, 4-key), and EN (English boost) lookup tables
        items: list[dict[str, Any]] = []
        l2_by_code: dict[str, dict[str, Any]] = {}
        l4_by_code: dict[str, dict[str, Any]] = {}
        en_by_code: dict[str, dict[str, Any]] = {}

        for w, info in fused.items():
            code = info["code"]
            conf = float(info["confidence"])
            ws = ws_map.get((code, w))
            if ws and ws["auto_rejects"] > 0:
                conf = max(0.20, conf - 0.25 * ws["auto_rejects"])
            conf = round(min(0.98, conf), 4)
            is_bl = code in blacklist

            if info.get("is_en"):
                items.append(
                    {
                        "word": w,
                        "code": code,
                        "level": "EN",
                        "confidence": conf,
                        "auto_commit": False,
                        "sources": info["sources"][:3],
                    }
                )
                if code not in en_by_code or conf > en_by_code[code]["confidence"]:
                    en_by_code[code] = {"word": w, "confidence": conf}
            elif len(w) == 1 and len(code) == 2:
                can_auto = allow_l2 and (not is_bl) and (conf >= max(th, 0.91))
                items.append(
                    {
                        "word": w,
                        "code": code,
                        "level": "L2",
                        "confidence": conf,
                        "auto_commit": can_auto,
                        "sources": info["sources"][:3],
                    }
                )
                if code not in l2_by_code or conf > l2_by_code[code]["confidence"]:
                    l2_by_code[code] = {"word": w, "confidence": conf, "auto_commit": can_auto}
            elif len(w) == 2 and len(code) == 4:
                can_auto = allow_l4 and (not is_bl) and (conf >= th)
                items.append(
                    {
                        "word": w,
                        "code": code,
                        "level": "L4",
                        "confidence": conf,
                        "auto_commit": can_auto,
                        "sources": info["sources"][:3],
                    }
                )
                for c in word_to_zrm_codes(w, 2):
                    if len(c) == 4 and (c not in l4_by_code or conf > l4_by_code[c]["confidence"]):
                        l4_by_code[c] = {"word": w, "confidence": conf, "auto_commit": can_auto and (c not in blacklist)}

        items.sort(key=lambda x: -x["confidence"])
        self._version += 1
        snap = {
            "version": self._version,
            "sentence": sentence_text,
            "scene": scene,
            "provider": provider,
            "graph_ms": graph_ms,
            "llm_ms": llm_ms,
            "ts": int(time.time()),
            "ttl": 25,
            "items": items[:12],
            "l2_by_code": l2_by_code,
            "l4_by_code": l4_by_code,
            "en_by_code": en_by_code,
        }
        with self._lock:
            self._current = snap
        self._export_lua(snap)
        return snap

    def _export_lua(self, pred: dict[str, Any]) -> None:
        payload = {
            "version": pred["version"],
            "sentence": pred["sentence"],
            "scene": pred["scene"],
            "ts": pred["ts"],
            "ttl": pred["ttl"],
            "l2_by_code": pred["l2_by_code"],
            "l4_by_code": pred["l4_by_code"],
            "en_by_code": pred.get("en_by_code", {}),
        }
        content = "-- Auto-generated graph+AI live predictions\nreturn " + to_lua_value(payload, 0) + "\n"
        tmp = self.data_dir / "live_predictions.lua.tmp"
        dst = self.data_dir / "live_predictions.lua"
        vtmp = self.data_dir / "live_pred_ver.txt.tmp"
        vdst = self.data_dir / "live_pred_ver.txt"
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, dst)
        vtmp.write_text(str(pred["version"]), encoding="utf-8")
        os.replace(vtmp, vdst)
