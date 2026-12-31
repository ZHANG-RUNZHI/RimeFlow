"""
Sentence Context Tracker with Per-Window Draft Resume & Staging Buffer (Bronze Layer).

Key improvements over naive immediate writes:
1. Per-window soft draft parking (default 60s TTL):
   If you type half a sentence in WeChat, Alt+Tab to Chrome, and come back within 60s,
   your active sentence resumes seamlessly instead of fragmenting into two noisy halves!
2. Zero direct graph pollution:
   Completed or expired fragments go ONLY to `staging_sentences` (中转区), never directly
   to permanent `sentences` or `PersonalGraph` — waiting for Cloud AI / denoiser to stitch,
   deduplicate, and filter noise before committing to Gold memory!
3. Mouse left-click send detection + punctuation/Enter + idle expiry.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Any, Callable

from core.graph import PersonalGraph
from core.storage import FlowStorage

IS_WINDOWS = sys.platform == "win32"

SENTENCE_END_CHARS = set("。！？；!?\n")
CLAUSE_PUNCT_CHARS = set("，、,：:")

SCENE_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("chat", ("wechat", "weixin", "qq.exe", "tim.exe", "telegram", "dingtalk", "feishu", "lark", "discord", "slack")),
    ("code", ("code.exe", "cursor", "windsurf", "idea64", "pycharm", "devenv", "windowsterminal", "wt.exe", "powershell", "cmd.exe", "antigravity")),
    ("writing", ("winword", "wps.exe", "obsidian", "typora", "notion", "notepad", "onenote")),
]

if IS_WINDOWS:
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _VK_LBUTTON = 0x01
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def get_foreground_window_info() -> tuple[int, str, str]:
        hwnd = int(_user32.GetForegroundWindow() or 0)
        if not hwnd:
            return 0, "", ""
        buf = ctypes.create_unicode_buffer(256)
        _user32.GetWindowTextW(hwnd, buf, 256)
        title = buf.value or ""
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            hproc = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if hproc:
                try:
                    pbuf = ctypes.create_unicode_buffer(260)
                    sz = wintypes.DWORD(260)
                    if _kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(sz)):
                        proc_name = pbuf.value.rsplit("\\", 1)[-1].lower()
                finally:
                    _kernel32.CloseHandle(hproc)
        return hwnd, title, proc_name

    def is_lbutton_down() -> bool:
        return bool(_user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000)
else:
    def get_foreground_window_info() -> tuple[int, str, str]:
        return 0, "", ""

    def is_lbutton_down() -> bool:
        return False


def classify_scene(proc_name: str, title: str) -> str:
    combined = f"{proc_name} {title}".lower()
    for scene, keywords in SCENE_RULES:
        if any(k in combined for k in keywords):
            return scene
    return "general"


class SentenceTracker:
    def __init__(
        self,
        storage: FlowStorage,
        graph: PersonalGraph,
        on_staged: Callable[[], None] | None = None,
        on_sentence_ended: Callable[[dict[str, Any]], None] | None = None,
        enable_os_watch: bool = True,
    ) -> None:
        self.storage = storage
        self.graph = graph
        self.on_staged = on_staged
        self.on_sentence_ended = on_sentence_ended
        self.enable_os_watch = enable_os_watch

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self.words: list[str] = []
        self.text: str = ""
        self.scene: str = "general"
        self.window_title: str = ""
        self.active_hwnd: int = 0
        self.last_activity_ts: float = 0.0
        self._lbutton_prev: bool = False

        # Parked per-window drafts: (hwnd, title) -> {words, text, scene, parked_at}
        self._parked_drafts: dict[tuple[int, str], dict[str, Any]] = {}
        # Per-window short-term RAM working-memory of last 2 sentences: (hwnd, title) -> [(ts, text, words)]
        self._recent_by_window: dict[tuple[int, str], list[tuple[float, str, list[str]]]] = {}

    def start(self) -> None:
        if not self.enable_os_watch or not IS_WINDOWS:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch_loop, name="flow-context-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    def _watch_loop(self) -> None:
        while not self._stop.is_set():
            try:
                now = time.time()
                hwnd, title, proc = get_foreground_window_info()
                st = self.storage.get_settings()
                idle_sec = float(st.get("sentence_idle_sec", 25.0))
                draft_ttl = float(st.get("window_draft_ttl_sec", 60.0))
                mouse_flush = bool(st.get("mouse_click_flush", True))

                # 1. Window switch: PARK current draft instead of breaking the sentence prematurely!
                if hwnd and (hwnd != self.active_hwnd or title != self.window_title):
                    self.switch_window(hwnd, title, classify_scene(proc, title), proc)

                # 2. Expire old parked drafts into staging buffer
                self._expire_parked_drafts(now, draft_ttl)

                # 3. Mouse left-click send detection (e.g. clicking WeChat "发送")
                # Require >= 2 chars & 0.5s idle so clicking a candidate or repositioning cursor doesn't slice sentences
                down = is_lbutton_down()
                if mouse_flush and self._lbutton_prev and (not down):
                    with self._lock:
                        has_pending = (
                            bool(self.words)
                            and len(self.text.strip()) >= 2
                            and (now - self.last_activity_ts) >= 0.50
                        )
                    if has_pending:
                        self.flush_to_staging("mouse_click")
                self._lbutton_prev = down

                # 4. Idle timeout -> move to staging buffer
                with self._lock:
                    is_idle = bool(self.words) and self.last_activity_ts > 0 and (now - self.last_activity_ts) >= idle_sec
                if is_idle:
                    self.flush_to_staging("idle")
            except Exception:
                pass
            self._stop.wait(0.045)

    def switch_window(self, hwnd: int, title: str, new_scene: str, proc: str = "") -> dict[str, Any]:
        """Park current unfinished draft for old window and resume any recent draft for target window."""
        now = time.time()
        with self._lock:
            if self.active_hwnd and self.words:
                self._parked_drafts[(self.active_hwnd, self.window_title)] = {
                    "words": list(self.words),
                    "text": self.text,
                    "scene": self.scene,
                    "parked_at": now,
                    "hwnd": self.active_hwnd,
                    "title": self.window_title,
                }
            self.active_hwnd = hwnd
            self.window_title = title
            if proc and not proc.startswith("msedge"):
                self.scene = new_scene
            elif not proc:
                self.scene = new_scene

            resumed = self._parked_drafts.pop((hwnd, title), None)
            ttl = float(self.storage.get_settings().get("window_draft_ttl_sec", 60.0))
            if resumed and (now - resumed["parked_at"]) <= ttl:
                self.words = resumed["words"]
                self.text = resumed["text"]
                self.scene = resumed["scene"]
                self.last_activity_ts = now
            else:
                self.words = []
                self.text = ""
                self.last_activity_ts = 0.0
        return self.snapshot()

    def _expire_parked_drafts(self, now: float, ttl: float) -> None:
        expired: list[dict[str, Any]] = []
        with self._lock:
            dead_keys = [k for k, v in self._parked_drafts.items() if (now - v["parked_at"]) > ttl]
            for k in dead_keys:
                expired.append(self._parked_drafts.pop(k))
        for item in expired:
            self.storage.enqueue_staging(
                text=item["text"],
                words=item["words"],
                scene=item["scene"],
                end_reason="window_switch",
                hwnd=item["hwnd"],
                window_title=item["title"],
            )
            if self.on_staged:
                self.on_staged()

    def set_scene(self, scene: str) -> None:
        if scene in ("general", "chat", "code", "writing"):
            with self._lock:
                self.scene = scene

    def append_word(self, word: str, code: str = "") -> dict[str, Any]:
        """Buffer word in active sentence ONLY — never pollute permanent graph before staging/cleaning!"""
        w = word.strip()
        if not w:
            return self.snapshot()
        with self._lock:
            self.words.append(w)
            self.text += w
            self.last_activity_ts = time.time()
        return self.snapshot()

    def append_punct(self, ch: str) -> dict[str, Any]:
        if ch in SENTENCE_END_CHARS:
            with self._lock:
                if ch != "\n" and self.text.strip():
                    self.text += ch
            self.flush_to_staging("enter" if ch == "\n" else "punct")
        elif ch in CLAUSE_PUNCT_CHARS:
            with self._lock:
                if self.text.strip() and self.text[-1] not in CLAUSE_PUNCT_CHARS:
                    self.text += ch
                    self.last_activity_ts = time.time()
        return self.snapshot()

    def on_backspace(self, count: int = 1) -> dict[str, Any]:
        with self._lock:
            for _ in range(max(1, count)):
                if self.text:
                    self.text = self.text[:-1]
                if self.words:
                    last = self.words[-1]
                    if len(last) <= 1:
                        self.words.pop()
                    else:
                        self.words[-1] = last[:-1]
            self.last_activity_ts = time.time()
        return self.snapshot()

    def replace_last_word(self, old_word: str, new_word: str) -> dict[str, Any]:
        with self._lock:
            prev = self.words[-2] if len(self.words) >= 2 else ""
            if self.words and self.words[-1] == old_word:
                self.words[-1] = new_word
            if self.text.endswith(old_word):
                self.text = self.text[: -len(old_word)] + new_word
            self.last_activity_ts = time.time()
        if prev and old_word:
            self.graph.penalize_edge(prev, old_word, "seq", penalty=0.7)
        return self.snapshot()

    def flush_to_staging(self, reason: str = "manual") -> dict[str, Any] | None:
        """Move current sentence into staging_sentences (中转区) for later AI stitching, denoising & dedup."""
        with self._lock:
            if not self.words:
                self.text = ""
                return None
            text = self.text.strip().lstrip("，、,：:；;。！？!? ")
            words = list(self.words)
            scene = self.scene
            hwnd = self.active_hwnd
            title = self.window_title
            self.words = []
            self.text = ""
            self.last_activity_ts = 0.0

        if reason == "reset" or not text:
            return None

        if len(text) >= 2:
            now = time.time()
            wkey = (hwnd, title)
            with self._lock:
                for k in list(self._recent_by_window.keys()):
                    kept = [item for item in self._recent_by_window[k] if (now - item[0]) <= 300.0]
                    if kept:
                        self._recent_by_window[k] = kept
                    else:
                        self._recent_by_window.pop(k, None)
                hist = self._recent_by_window.get(wkey, [])
                hist.append((now, text[-45:], list(words[-16:])))
                self._recent_by_window[wkey] = hist[-2:]

        stg_id = self.storage.enqueue_staging(text, words, scene, reason, hwnd, title)
        if self.on_staged:
            try:
                self.on_staged()
            except Exception:
                pass
        if reason in ("punct", "enter", "mouse_click") and self.on_sentence_ended:
            try:
                self.on_sentence_ended(self.snapshot())
            except Exception:
                pass
        return {"id": stg_id, "text": text, "words": words, "scene": scene, "end_reason": reason}

    def reset_all(self) -> None:
        with self._lock:
            self.words = []
            self.text = ""
            self.last_activity_ts = 0.0
            self._parked_drafts.clear()
            self._recent_by_window.clear()

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            wkey = (self.active_hwnd, self.window_title)
            entries = [item for item in self._recent_by_window.get(wkey, []) if (now - item[0]) <= 300.0]
            recent_texts = [t for _, t, _ in entries if t.strip()]
            prev_words: list[str] = []
            for _, _, ws in entries:
                prev_words.extend(ws)
            prev_words = prev_words[-16:]

            if self.text:
                parts = [*recent_texts, self.text]
                prompt_ctx = "。".join(p.rstrip("。！？!? ") for p in parts if p.strip())
                if self.text[-1] in ("，", ",", " "):
                    prompt_ctx += self.text[-1]
            elif recent_texts:
                prompt_ctx = "。".join(p.rstrip("。！？!? ") for p in recent_texts if p.strip()) + "。"
            else:
                prompt_ctx = ""

            return {
                "text": self.text,
                "prompt_context": prompt_ctx[-90:],
                "words": list(self.words),
                "prev_words": prev_words,
                "last_word": self.words[-1] if self.words else "",
                "scene": self.scene,
                "window_title": self.window_title,
                "parked_count": len(self._parked_drafts),
            }
