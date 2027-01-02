"""RimeFlow developer console and prediction service."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.cloud_ai import CloudHabitAnalyzer, test_cloud_connection
from core.context_tracker import CLAUSE_PUNCT_CHARS, SentenceTracker
from core.graph import PersonalGraph
from core.rhythm import Rhythm
from core.conditional import ConditionalWorker
from core.local_ai import LocalAIPredictor, benchmark_local_ai, check_local_ai_status
from core.policy import PolicyCompiler, warm_file
from core.sandbox import FlowSandbox
from core.storage import FlowStorage, default_data_dir
from core.zrm_codec import pinyin_phrase_to_zrm, word_to_zrm_codes

WEB_DIR = ROOT_DIR / "web"
FONTS_DIR = WEB_DIR / "fonts"


class FlowApp:
    def __init__(
        self,
        data_dir: Path | None = None,
        enable_win32_exec: bool = True,
        enable_os_watch: bool = True,
        preview: bool = False,
        gguf: str = "",
    ) -> None:
        self.data_dir = data_dir or (ROOT_DIR / ".preview" if preview else default_data_dir())
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.preview = preview

        self.storage = FlowStorage(self.data_dir / "zrm_flow.db")
        self.graph = PersonalGraph(self.storage)
        self.rhythm = Rhythm()
        self._sentences_since_cloud = 0
        self._analyze_lock = threading.Lock()

        self.tracker = SentenceTracker(
            self.storage,
            self.graph,
            on_staged=self._on_staged,
            on_sentence_ended=self._on_sentence_ended,
            enable_os_watch=enable_os_watch and not preview,
        )
        self.policy = PolicyCompiler(self.storage, self.graph, self.tracker, self.data_dir)
        self.local_ai = LocalAIPredictor(self.storage, self.graph, self.data_dir)
        self.conditional = ConditionalWorker(
            self.data_dir, gguf, cpu_only=bool(self.storage.get_settings()["local_ai_cpu_only"])
        ) if gguf else None
        self.policy.conditional_enabled = self.conditional is not None and not preview
        self.cloud_ai = CloudHabitAnalyzer(self.storage, self.graph, self.policy)
        self._sim_dir = tempfile.TemporaryDirectory(prefix="sim-", dir=self.data_dir)
        sim_dir = Path(self._sim_dir.name)
        self.sim_storage = FlowStorage(sim_dir / "sim.db")
        sim_graph = PersonalGraph(self.sim_storage)
        self.sim_tracker = SentenceTracker(self.sim_storage, sim_graph, enable_os_watch=False)
        sim_policy = PolicyCompiler(self.sim_storage, sim_graph, self.sim_tracker, sim_dir)
        self.sim_predictor = LocalAIPredictor(self.sim_storage, sim_graph, sim_dir)
        self.sandbox = FlowSandbox(self.sim_storage, sim_policy, self.sim_predictor, self.sim_tracker)
        self._sync_sim_settings()
        self._scope_dirty = threading.Event()
        self.tracker.on_invalidated = self._invalidate
        self._invalidate()

        self._policy_dirty = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._events_offset = 0
        self._sim_lock = threading.Lock()
        self._local_status_cache: tuple[float, dict[str, Any]] = (0.0, {"reachable": False, "has_model": False})

        self.policy.export_lua()
        ev_file = self.data_dir / "events.jsonl"
        if ev_file.exists():
            self._events_offset = ev_file.stat().st_size

    def _sync_sim_settings(self) -> None:
        # Simulations have no network access, personal samples or API credentials.
        settings = {k: v for k, v in self.storage.get_settings().items()
                    if not k.startswith(("cloud_", "local_ai_"))}
        self.sim_storage.update_settings(dict(settings, local_ai_enabled=False, cloud_ai_enabled=False))
        if self.preview and self.conditional:
            self.conditional.context("", "", reset=True)
            enabled = (settings.get("enabled") and self.storage.get_settings()["local_ai_enabled"]
                       and (settings.get("local_predict_l2") or settings.get("local_predict_l4")))
            self.sandbox.ranker = self.conditional if enabled else None
            self.sandbox.request = ""

    def _invalidate(self) -> None:
        with self.tracker.event_lock():
            snap = self.tracker.snapshot()
            scope = snap["scope"]
            if not snap["learnable"] or scope != self.rhythm.scope:
                self.rhythm.reset()
            if self.conditional and not self.preview:
                settings = self.storage.get_settings()
                pairs = (snap["learnable"] and settings["enabled"] and settings["local_ai_enabled"]
                         and settings["local_predict_l4"])
                self.conditional.context(scope,"",reset=True,allow_pairs=pairs)
            # A concurrent Windows reader can briefly block os.replace.
            # Cancel stale results first and retry the current scope, never
            # the previously queued one, even if no more focus changes occur.
            tmp, dst = self.data_dir / "scope.tmp", self.data_dir / "scope.txt"
            self._scope_dirty.set()
            try:
                tmp.write_text("" if snap["sensitive"] else scope, encoding="ascii")
                os.replace(tmp, dst)
                warm_file(dst)
            except OSError:
                try:
                    dst.write_text("",encoding="ascii")
                except OSError:
                    pass
                return
            self.local_ai.clear_predictions(scope=scope)
            self._scope_dirty.clear()
            if snap["learnable"] and snap["prompt_context"]:
                self._on_sentence_ended(snap)

    def start(self) -> None:
        self.local_ai.start()
        if self.conditional:
            self.conditional.start()
        self.tracker.start()
        self._threads = [
            threading.Thread(target=self._heartbeat_loop, name="flow-hb", daemon=True),
            threading.Thread(target=self._policy_loop, name="flow-policy", daemon=True),
            threading.Thread(target=self._tail_loop, name="flow-tail", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        self.tracker.stop()
        for t in self._threads:
            t.join(timeout=2.0)
        if self.conditional:
            self.conditional.stop()
        self.local_ai.stop()
        (self.data_dir / "scope.txt").write_text("", encoding="ascii")
        self.sim_predictor.stop()
        self.sim_storage.close()
        self._sim_dir.cleanup()
        self.storage.close()

    def _on_sentence_ended(self, snap: dict[str, Any]) -> None:
        ctx = snap.get("prompt_context") or ""
        pwords = snap.get("prev_words") or []
        if ctx or pwords:
            if self.conditional and not self.preview:
                settings = self.storage.get_settings()
                chars, words = settings["local_predict_l2"], settings["local_predict_l4"]
                on = settings["enabled"] and settings["local_ai_enabled"] and (chars or words)
                self.conditional.context(snap["scope"], ctx if on and snap["learnable"] else "",
                                         allow_chars=chars, allow_words=words)
            self.local_ai.trigger(ctx, snap.get("words") or [], scene=snap.get("scene", "general"),
                                  prev_words=pwords, scope=snap["scope"], use_model=self.conditional is None)

    def _on_staged(self) -> None:
        interval = int(self.storage.get_settings().get("cloud_auto_interval_sentences", 15))
        if interval <= 0:
            return
        if self.storage.count_pending_staging() >= interval:
            threading.Thread(target=self._run_bg_analysis, name="flow-cloud-bg", daemon=True).start()

    def _run_bg_analysis(self) -> None:
        if not self._analyze_lock.acquire(blocking=False):
            return
        try:
            # A queued job must respect a switch to manual mode.
            if int(self.storage.get_settings()["cloud_auto_interval_sentences"]) > 0:
                self.cloud_ai.run_analysis(apply_changes=True)
        except Exception:
            pass
        finally:
            self._analyze_lock.release()

    def _heartbeat_loop(self) -> None:
        tmp, dst = self.data_dir / "heartbeat.tmp", self.data_dir / "heartbeat.txt"
        while not self._stop.is_set():
            try:
                tmp.write_text(str(int(time.time())), encoding="utf-8")
                os.replace(tmp, dst)
            except OSError:
                pass
            self._stop.wait(2.5)

    def _policy_loop(self) -> None:
        # Debounce bulk Lua serialization on its own thread. A new event during
        # export leaves the flag set for the next pass.
        while not self._stop.wait(0.35):
            if self._policy_dirty.is_set():
                self._policy_dirty.clear()
                try:
                    self.policy.export_lua()
                except OSError:
                    self._policy_dirty.set()

    def _read_events(self) -> None:
        ev_file = self.data_dir / "events.jsonl"
        if not ev_file.exists():
            return
        size = ev_file.stat().st_size
        if size < self._events_offset:
            self._events_offset = 0
        if size == self._events_offset:
            return
        with ev_file.open("rb") as f:
            f.seek(self._events_offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break  # append still in progress, including a possible split UTF-8 character
                self._events_offset += len(line)
                try:
                    ev = json.loads(line)
                    if not isinstance(ev, dict):
                        continue
                    with self.tracker.event_lock():
                        before = self.tracker.snapshot()
                        if ev.get("scope") != before["scope"]:
                            continue
                        if ev.get("type") != "flow_signal" and self.policy.ingest_event(ev, defer_export=True):
                            self._policy_dirty.set()
                        st = self.tracker.snapshot()
                        if (ev.get("type") in {"auto_push", "manual_select", "manual_commit", "semantic_typo_pick",
                                               "raw_backspace", "editorial_backspace", "implicit_backspace"}
                                or (ev.get("type") == "sentence_boundary" and ev.get("char") in CLAUSE_PUNCT_CHARS)):
                            if st["learnable"] and st["words"]:
                                self._on_sentence_ended(st)
                        if not self.preview:
                            self.storage.add_rhythm(self.rhythm.observe(ev, before, st))
                except (ValueError, TypeError, UnicodeError):
                    continue

    def _tail_loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self._scope_dirty.is_set():
                    self._invalidate()
                if not self.preview:
                    self._read_events()
                if self.conditional and not self.preview:
                    self.conditional.poll()
            except OSError:
                pass
            self._stop.wait(0.012 if self.conditional else 0.025)

    def get_local_ai_status(self, force: bool = False) -> dict[str, Any]:
        if self.conditional:
            worker = self.conditional
            return dict(reachable=worker.ready.is_set(), has_model=worker.ready.is_set(),
                        model=Path(worker.model).name, loaded=worker.ready.is_set(), vram_mb=0,
                        mode="gguf", device=worker.device, fallback=worker.fallback, threads=worker.threads,
                        restart_needed=worker.cpu_only != bool(self.storage.get_settings()["local_ai_cpu_only"]),
                        error=worker.last_error, installed_models=[])
        now = time.time()
        if not force and (now - self._local_status_cache[0]) < 8.0:
            return self._local_status_cache[1]
        st = self.storage.get_settings()
        info = check_local_ai_status(str(st.get("local_ai_url", "")), str(st.get("local_ai_model", "qwen2.5:0.5b")))
        self._local_status_cache = (now, info)
        return info

    def get_system_status(self) -> dict[str, Any]:
        appdata = os.environ.get("APPDATA", "")
        rime_dir = Path(appdata) / "Rime" if appdata else None
        weasel_installed = any(
            (Path(base) / "Rime").exists()
            for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""))
            if base
        )
        rime_deployed = bool(rime_dir and (rime_dir / "lua" / "zrm_flow_processor.lua").exists())
        startup_lnk = (
            Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "zrm-flow-daemon.lnk"
            if appdata
            else None
        )
        st = self.storage.get_settings()
        return {
            "project_root": str(ROOT_DIR),
            "preview": self.preview,
            "weasel_installed": weasel_installed,
            "rime_deployed": rime_deployed,
            "incremental_policy": True,
            "autostart_enabled": bool(startup_lnk and startup_lnk.exists()),
            "cloud_configured": bool(st.get("cloud_ai_enabled") and st.get("cloud_ai_api_key")),
            "cloud_model": st.get("cloud_ai_model", ""),
        }

    def get_state(self, verdict: str = "", level: str = "", graph_q: str = "", graph_view: str = "topic") -> dict[str, Any]:
        with self._sim_lock:
            sb = self.sandbox.snapshot()
        metrics = self.storage.get_metrics()
        return {
            "system": self.get_system_status(),
            "local_ai": self.get_local_ai_status(),
            "metrics": metrics,
            "rhythm": Rhythm.summary(metrics),
            "typing_speed": self.storage.get_typing_speed_stats(),
            "settings": self.storage.get_settings(),
            "auto_commits": self.storage.list_auto_commits(80, verdict=verdict, level=level),
            "l2_rules": self.storage.list_l2_rules(),
            "l4_rules": self.storage.list_l4_rules(),
            "l68_rules": self.storage.list_l68_rules(),
            "typos": self.storage.list_typos(),
            "key_confusions": self.storage.list_key_confusions(min_hits=1),
            "single_push_overview": self.policy.list_single_push_overview(),
            "single_push_exemptions": self.storage.list_single_push_exemptions(),
            "pseudo_splits": self.storage.list_pseudo_splits(),
            "staging": self.storage.list_staging(status="", limit=40),
            "pending_staging_count": self.storage.count_pending_staging(),
            "sentences": self.storage.list_sentences(30),
            "graph": self.graph.snapshot_for_ui(query=graph_q, graph_view=graph_view),
            "reports": self.storage.list_reports(10),
            "sandbox": sb,
        }


def make_handler(app: FlowApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length", "0") or "0")
            if n <= 0:
                return {}
            try:
                v = json.loads(self.rfile.read(n).decode("utf-8"))
                return v if isinstance(v, dict) else {}
            except json.JSONDecodeError:
                return {}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                dist_idx = WEB_DIR / "dist" / "index.html"
                html = (dist_idx if dist_idx.exists() else (WEB_DIR / "index.html")).read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if path.startswith("/assets/"):
                rel = Path(urllib.parse.unquote(path[len("/assets/") :])).name
                fpath = WEB_DIR / "dist" / "assets" / rel
                if fpath.exists() and fpath.is_file():
                    mime = {
                        ".js": "application/javascript; charset=utf-8",
                        ".css": "text/css; charset=utf-8",
                        ".svg": "image/svg+xml",
                        ".png": "image/png",
                        ".woff2": "font/woff2",
                        ".woff": "font/woff",
                        ".ttf": "font/ttf",
                    }.get(fpath.suffix.lower(), "application/octet-stream")
                    raw = fpath.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self._json({"error": "asset_not_found"}, HTTPStatus.NOT_FOUND)
                return

            if path.startswith("/fonts/"):
                fname = Path(urllib.parse.unquote(path[len("/fonts/") :])).name
                fpath = FONTS_DIR / fname
                if fpath.exists() and fpath.suffix.lower() in (".ttf", ".woff", ".woff2", ".otf"):
                    raw = fpath.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "font/ttf")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self._json({"error": "font_not_found"}, HTTPStatus.NOT_FOUND)
                return

            if path == "/api/health":
                self._json({"ok": True, "app": "zrm-flow", "version": "2.1-dev", "preview": app.preview, "ts": time.time()})
                return

            if path == "/api/state":
                self._json(
                    app.get_state(
                        verdict=(qs.get("verdict") or [""])[0],
                        level=(qs.get("level") or [""])[0],
                        graph_q=(qs.get("graph_q") or [""])[0],
                        graph_view=(qs.get("graph_view") or ["topic"])[0],
                    )
                )
                return

            if path == "/api/graph":
                self._json(
                    app.graph.snapshot_for_ui(
                        query=(qs.get("q") or [""])[0],
                        graph_view=(qs.get("view") or ["topic"])[0],
                    )
                )
                return

            if path == "/api/prune/preview":
                days = int((qs.get("days") or [app.storage.get_settings().get("prune_inactive_days", 90)])[0])
                self._json(app.storage.preview_prune(days))
                return

            self._json({"error": "not_found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            body = self._body()

            if path == "/api/feedback":
                ev_id, verdict, corr = str(body.get("event_id", "")), str(body.get("verdict", "")), str(body.get("corrected_to", "")).strip()
                if not ev_id or verdict not in ("approved", "rejected", "blacklisted"):
                    self._json({"error": "invalid_feedback"}, HTTPStatus.BAD_REQUEST)
                    return
                rec = app.storage.apply_verdict(ev_id, verdict, "dashboard", corr)
                if not rec:
                    self._json({"error": "not_found"}, HTTPStatus.NOT_FOUND)
                    return
                app.policy.export_lua()
                self._json({"ok": True, "record": rec})
                return

            if path == "/api/l2-rules":
                pw, w = str(body.get("prev_word", "")).strip(), str(body.get("word", "")).strip()
                trig = str(body.get("trigger_code", "")).strip().lower()
                if not trig and w:
                    cs = word_to_zrm_codes(w, 1)
                    trig = cs[0] if cs else ""
                if len(w) != 1 or len(trig) != 2 or not pw:
                    self._json({"error": "L2 规则严格仅限单字（2 码 = 1 字）"}, HTTPStatus.BAD_REQUEST)
                    return
                app.storage.upsert_l2_rule(pw, trig, w, 0.96, str(body.get("status", "active")), "user", "手动添加")
                app.policy.export_lua()
                self._json({"ok": True, "l2_rules": app.storage.list_l2_rules()})
                return

            if path == "/api/l2-rules/status":
                rk, st = str(body.get("rule_key", "")), str(body.get("status", ""))
                if not rk or st not in ("active", "pending", "downgraded"):
                    self._json({"error": "invalid_status"}, HTTPStatus.BAD_REQUEST)
                    return
                app.storage.set_l2_status(rk, st)
                app.policy.export_lua()
                self._json({"ok": True})
                return

            if path == "/api/l4-rules":
                code, w, mode = str(body.get("code", "")).strip().lower(), str(body.get("word", "")).strip(), str(body.get("mode", "whitelist"))
                if " " in code:
                    code = pinyin_phrase_to_zrm(code)
                if not code and w:
                    cs = word_to_zrm_codes(w, 1)
                    code = cs[0] if cs else ""
                if not code or mode not in ("whitelist", "blacklist", "domain", "pin"):
                    self._json({"error": "invalid_l4_rule"}, HTTPStatus.BAD_REQUEST)
                    return
                app.storage.upsert_l4_rule(code, mode, w, 0.0 if mode == "blacklist" else 0.98, "user_locked", "")
                app.policy.export_lua()
                self._json({"ok": True, "code": code})
                return

            if path == "/api/l68-rules":
                w = str(body.get("word", "")).strip()
                code = str(body.get("code", "")).strip().lower()
                if " " in code:
                    code = pinyin_phrase_to_zrm(code)
                if not code and w:
                    cs = word_to_zrm_codes(w, 1)
                    code = cs[0] if cs else ""
                if not app.storage.upsert_l68_rule(code, w, 0.97, "user_locked", "手动添加"):
                    self._json({"error": "仅支持不可拆三字(6码)或四字(8码)整体词"}, HTTPStatus.BAD_REQUEST)
                    return
                app.policy.export_lua()
                self._json({"ok": True, "code": code})
                return

            if path == "/api/prune/execute":
                days = int(body.get("days") or app.storage.get_settings().get("prune_inactive_days", 90))
                res = app.storage.execute_prune(days)
                app.graph.reload()
                app.policy.export_lua(rebuild=True)
                self._json({"ok": True, "pruned": res, "state": app.get_state()})
                return

            if path == "/api/rime/export-slim":
                appdata = os.environ.get("APPDATA", "")
                rime_dir = Path(appdata) / "Rime" if not app.preview and appdata and (Path(appdata) / "Rime").exists() else app.data_dir
                res = app.policy.export_slim_rime_dict(rime_dir)
                self._json(res)
                return

            if path == "/api/system/reset":
                keep_ai = bool(body.get("keep_ai_config", True))
                app.storage.reset_all_learning(keep_ai_config=keep_ai)
                app.graph.reload()
                app.tracker.reset_all()
                app.rhythm.reset()
                with app._sim_lock:
                    app.sim_storage.reset_all_learning(keep_ai_config=False)
                    app._sync_sim_settings()
                    app.sandbox.reset()
                ev_path = app.data_dir / "events.jsonl"
                try:
                    ev_path.write_text("", encoding="utf-8")
                    app._events_offset = 0
                except OSError:
                    pass
                app.policy.export_lua(rebuild=True)
                self._json({"ok": True, "state": app.get_state()})
                return

            if path == "/api/typos":
                wc, cc, w = str(body.get("wrong_code", "")).strip().lower(), str(body.get("correct_code", "")).strip().lower(), str(body.get("word", "")).strip()
                if not wc or not w:
                    self._json({"error": "invalid_typo"}, HTTPStatus.BAD_REQUEST)
                    return
                app.storage.upsert_typo(wc, cc, w, 0.91, bool(body.get("auto_commit", False)), True, "user", False)
                app.policy.export_lua()
                self._json({"ok": True})
                return

            if path == "/api/single-push":
                code = str(body.get("code", "")).strip().lower()
                word = str(body.get("word", "")).strip()
                mode = str(body.get("mode", "allow")).strip().lower()
                if not code and len(word) == 1:
                    cs = word_to_zrm_codes(word, 1)
                    code = cs[0] if cs else ""
                if not app.storage.upsert_single_push_rule(code, word, mode, "user"):
                    self._json({"error": "invalid_single_push"}, HTTPStatus.BAD_REQUEST)
                    return
                app.policy.export_lua()
                self._json({"ok": True})
                return

            if path == "/api/single-push-exemptions":
                p3 = str(body.get("prefix3", "")).strip().lower()
                if not app.storage.record_single_push_exemption(p3, "user"):
                    self._json({"error": "invalid_prefix3"}, HTTPStatus.BAD_REQUEST)
                    return
                app.policy.export_lua()
                self._json({"ok": True})
                return

            if path == "/api/pseudo-splits":
                c4 = str(body.get("code4", "")).strip().lower()
                hw = str(body.get("head_word", "")).strip()
                if not app.storage.record_pseudo_split(c4, hw, "user"):
                    self._json({"error": "invalid_pseudo_split"}, HTTPStatus.BAD_REQUEST)
                    return
                app.policy.export_lua()
                self._json({"ok": True})
                return

            if path == "/api/graph/edges":
                src, dst, et = str(body.get("src", "")).strip(), str(body.get("dst", "")).strip(), str(body.get("edge_type", "topic"))
                wgt = float(body.get("weight", 1.2))
                if not src or not dst or et not in ("seq", "topic", "scene"):
                    self._json({"error": "invalid_edge"}, HTTPStatus.BAD_REQUEST)
                    return
                app.graph.add_edge(src, dst, et, delta=wgt)
                self._json({"ok": True, "graph": app.graph.snapshot_for_ui()})
                return

            if path == "/api/graph/edges/delete":
                app.graph.delete_edge(str(body.get("src", "")), str(body.get("dst", "")), str(body.get("edge_type", "topic")))
                self._json({"ok": True, "graph": app.graph.snapshot_for_ui()})
                return

            if path == "/api/policy/rebuild":
                try:
                    policy = app.policy.export_lua(rebuild=True)
                except OSError:
                    app._policy_dirty.set()
                    self._json({"error": "策略文件暂时无法写入，请稍后重试"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self._json({"ok": True, "version": policy["version"]})
                return

            if path == "/api/settings":
                if "cloud_auto_interval_sentences" in body:
                    interval = body["cloud_auto_interval_sentences"]
                    if type(interval) is not int or not 0 <= interval <= 200:
                        self._json({"error": "整理间隔应为 0 到 200 之间的整数"}, HTTPStatus.BAD_REQUEST)
                        return
                updated = app.storage.update_settings(body)
                if set(body) == {"cloud_auto_interval_sentences"}:
                    # Scheduling changes must not interrupt an in-flight prediction.
                    self._json({"ok": True, "interval": updated["cloud_auto_interval_sentences"]})
                    return
                with app._sim_lock:
                    app._sync_sim_settings()
                app.local_ai.reset_backoff()
                app._invalidate()
                app._local_status_cache = (0.0, {})
                app.policy.export_lua()
                self._json({"ok": True, "settings": updated})
                return

            if path == "/api/local-ai/benchmark":
                st = app.storage.get_settings()
                cpu_only = bool(body.get("cpu_only")) if "cpu_only" in body else bool(st.get("local_ai_cpu_only", False))
                self._json(
                    benchmark_local_ai(
                        str(body.get("url") or st.get("local_ai_url", "http://127.0.0.1:11434")),
                        str(body.get("model") or st.get("local_ai_model", "qwen2.5:0.5b")),
                        str(st.get("local_ai_keep_alive", "5m")),
                        cpu_only=cpu_only,
                        num_ctx=int(body.get("num_ctx") or st.get("local_ai_num_ctx", 512)),
                    )
                )
                return

            if path == "/api/cloud-ai/test":
                st = app.storage.get_settings()
                self._json(
                    test_cloud_connection(
                        str(body.get("base_url") or st.get("cloud_ai_base_url", "")),
                        str(body.get("api_key") or st.get("cloud_ai_api_key", "")),
                        str(body.get("model") or st.get("cloud_ai_model", "")),
                    )
                )
                return

            if path == "/api/cloud-ai/analyze":
                report = app.cloud_ai.run_analysis(apply_changes=True)
                self._json({"ok": True, "report": report, "state": app.get_state()})
                return

            if path == "/api/staging/discard":
                sid = int(body.get("id", 0))
                if sid > 0:
                    app.storage.mark_staging([sid], "discarded", "手动丢弃")
                self._json({"ok": True, "state": app.get_state()})
                return

            if path == "/api/staging/clear":
                app.storage.clear_pending_staging()
                self._json({"ok": True, "state": app.get_state()})
                return

            if path == "/api/sandbox/key":
                with app._sim_lock:
                    snap = app.sandbox.process_key(str(body.get("key", "")))
                self._json({"ok": True, "sandbox": snap, "metrics": app.storage.get_metrics()})
                return

            if path == "/api/sandbox/mouse-send":
                with app._sim_lock:
                    snap = app.sandbox.mouse_send()
                self._json({"ok": True, "sandbox": snap, "state": app.get_state()})
                return

            if path == "/api/sandbox/scene":
                with app._sim_lock:
                    app.sim_tracker.set_scene(str(body.get("scene", "general")))
                    snap = app.sandbox.snapshot()
                self._json({"ok": True, "sandbox": snap})
                return

            if path == "/api/sandbox/reset":
                with app._sim_lock:
                    snap = app.sandbox.reset()
                self._json({"ok": True, "sandbox": snap})
                return

            self._json({"error": "not_found"}, HTTPStatus.NOT_FOUND)

        def do_DELETE(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path.startswith("/api/l2-rules/"):
                app.storage.delete_l2_rule(urllib.parse.unquote(path[len("/api/l2-rules/") :]))
                app.policy.export_lua()
                self._json({"ok": True})
                return
            if path.startswith("/api/l4-rules/"):
                app.storage.delete_l4_rule(urllib.parse.unquote(path[len("/api/l4-rules/") :]))
                app.policy.export_lua()
                self._json({"ok": True})
                return
            if path.startswith("/api/l68-rules/"):
                app.storage.delete_l68_rule(urllib.parse.unquote(path[len("/api/l68-rules/") :]))
                app.policy.export_lua()
                self._json({"ok": True})
                return
            if path.startswith("/api/typos/"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query, keep_blank_values=True)
                app.storage.delete_typo(urllib.parse.unquote(path[len("/api/typos/") :]),
                                        qs.get("correct_code", [None])[0], qs.get("word", [None])[0])
                app.policy.export_lua()
                self._json({"ok": True})
                return
            if path.startswith("/api/key-confusions/"):
                parts = urllib.parse.unquote(path[len("/api/key-confusions/") :]).split("/")
                if len(parts) == 3:
                    app.storage.delete_key_confusion(parts[0], parts[1], parts[2])
                    app.policy.export_lua()
                    self._json({"ok": True})
                    return
            if path.startswith("/api/single-push/"):
                app.storage.delete_single_push_rule(urllib.parse.unquote(path[len("/api/single-push/") :]))
                app.policy.export_lua()
                self._json({"ok": True})
                return
            if path.startswith("/api/single-push-exemptions/"):
                app.storage.delete_single_push_exemption(urllib.parse.unquote(path[len("/api/single-push-exemptions/") :]))
                app.policy.export_lua()
                self._json({"ok": True})
                return
            if path.startswith("/api/pseudo-splits/"):
                app.storage.delete_pseudo_split(urllib.parse.unquote(path[len("/api/pseudo-splits/") :]))
                app.policy.export_lua()
                self._json({"ok": True})
                return
            self._json({"error": "not_found"}, HTTPStatus.NOT_FOUND)

    return Handler


class ExclusiveHTTPServer(ThreadingHTTPServer):
    """Prevents Windows SO_REUSEADDR dual-bind where two processes share the same port."""

    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class InstanceLock:
    """OS-level single-instance lock keyed by resolved data_dir to prevent duplicate daemons."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.resolve()
        self.pid_file = self.data_dir / "daemon.pid"
        self._handle: Any = None
        self._fp: Any = None

    def acquire(self) -> bool:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            import ctypes

            key = hashlib.sha1(str(self.data_dir).lower().encode("utf-8")).hexdigest()[:16]
            mutex_name = f"Local\\RimeFlowDaemon_{key}"
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int

            handle = kernel32.CreateMutexW(None, 0, mutex_name)
            err = ctypes.get_last_error()
            if not handle:
                return False
            if err == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
        else:
            import fcntl

            fp = (self.data_dir / "daemon.lock").open("a+", encoding="utf-8")
            try:
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fp.close()
                return False
            self._fp = fp

        try:
            self.pid_file.write_text(str(os.getpid()), encoding="utf-8")
        except OSError:
            pass
        return True

    def release(self) -> None:
        if self._handle is not None:
            try:
                import ctypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        if self._fp is not None:
            try:
                self._fp.close()
            except Exception:
                pass
            self._fp = None
        try:
            if self.pid_file.exists() and self.pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                self.pid_file.unlink(missing_ok=True)
        except OSError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="RimeFlow Daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--preview", action="store_true", help="Isolated console, no desktop watcher")
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--gguf", default="", help="Optional local GGUF or installed qwen2.5:0.5b, automatic GPU selection")
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args()

    if args.port is None:
        args.port = 18930 if args.preview else 18928
    url = f"http://{args.host}:{args.port}"
    data_dir = Path(args.data_dir) if args.data_dir else (ROOT_DIR / ".preview" if args.preview else default_data_dir())
    lock = InstanceLock(data_dir)
    if not lock.acquire():
        print(f"[RimeFlow] Daemon already running for {data_dir}; skipping duplicate start.")
        if args.open_browser:
            webbrowser.open(url)
        return

    app: FlowApp | None = None
    server: ExclusiveHTTPServer | None = None
    try:
        app = FlowApp(data_dir=data_dir, enable_win32_exec=False, enable_os_watch=not args.preview, preview=args.preview, gguf=args.gguf)
        server = ExclusiveHTTPServer((args.host, args.port), make_handler(app))
        app.start()
        print(f"[RimeFlow] Running at {url}")

        if args.open_browser:
            threading.Timer(0.5, lambda: webbrowser.open(url)).start()

        server.serve_forever()
    except OSError as exc:
        print(f"[RimeFlow] Failed to bind {url}: {exc}")
    except KeyboardInterrupt:
        pass
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if app is not None:
            app.stop()
        lock.release()


if __name__ == "__main__":
    main()
