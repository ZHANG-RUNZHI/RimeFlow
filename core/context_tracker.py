"""Window-local input buffers, transient drafts and explicit sentence boundaries."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import uuid
from typing import Any, Callable

from core.graph import PersonalGraph
from core.storage import FlowStorage

IS_WINDOWS = sys.platform == "win32"

SENTENCE_END_CHARS = set("。！？；!?;.\n")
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
    class _GUIThreadInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                    ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                    ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                    ("rcCaret", wintypes.RECT)]

    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUIThreadInfo)]
    _user32.GetGUIThreadInfo.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def is_password_edit(field: int) -> bool:
        # Only class/style metadata. Do not retrieve contents of a focused field.
        name = ctypes.create_unicode_buffer(96)
        if field and _user32.GetClassNameW(field,name,len(name)):
            cls = name.value.lower()
            if cls=="edit" or cls.startswith("richedit"):
                return bool(_user32.GetWindowLongW(field,-16) & 0x20)  # GWL_STYLE, ES_PASSWORD
        return False

    def focus_info(hwnd: int) -> tuple[int,bool]:
        if not hwnd:
            return 0,False
        thread_id = _user32.GetWindowThreadProcessId(hwnd,None)
        info = _GUIThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        if not thread_id or not _user32.GetGUIThreadInfo(thread_id,ctypes.byref(info)):
            return 0,False
        if info.hwndActive != hwnd:
            return 0,False
        field = int(info.hwndFocus or 0)
        return field,is_password_edit(field)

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
    def focus_info(hwnd: int) -> tuple[int,bool]:
        return 0,False

    def get_foreground_window_info() -> tuple[int, str, str]:
        return 0, "", ""

    def is_lbutton_down() -> bool:
        return False


def sensitive_window(proc: str, title: str) -> bool:
    """Best-effort exclusion for known credential windows, independent of app scene."""
    return (proc.casefold() in {"keepass.exe", "keepassxc.exe", "1password.exe", "bitwarden.exe",
                                "credentialuibroker.exe", "logonui.exe"}
            or any(keyword in title.casefold() for keyword in
                   ("输入密码", "更改密码", "重置密码", "支付密码", "验证码", "password", "私钥", "助记词")))


def classify_scene(proc_name: str, title: str) -> str:
    combined = f"{proc_name} {title}".lower()
    for scene, keywords in SCENE_RULES:
        if any(k in combined for k in keywords):
            return scene
    return "general"


class SentenceTracker:
    """Keep unconfirmed drafts in RAM. A boundary is never proof of delivery."""

    MAX_DRAFT_CHARS = 1024
    MAX_WINDOWS = 32
    RECENT_TTL = 300.0

    def __init__(
        self,
        storage: FlowStorage,
        graph: PersonalGraph,
        on_staged: Callable[[], None] | None = None,
        on_sentence_ended: Callable[[dict[str, Any]], None] | None = None,
        enable_os_watch: bool = True,
        on_invalidated: Callable[[], None] | None = None,
    ) -> None:
        self.storage, self.graph = storage, graph
        self.on_staged, self.on_sentence_ended = on_staged, on_sentence_ended
        self.on_invalidated = on_invalidated
        self.enable_os_watch = enable_os_watch
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.scene = "general"
        self.active_hwnd = 0
        self.window_title = ""
        self._field = 0
        self._sensitive = False
        self._scope = uuid.uuid4().hex
        self._lbutton_prev = False
        self._parked_drafts: dict[tuple[int, str, int], dict[str, Any]] = {}
        self._recent_by_window: dict[tuple[int, str, int], list[tuple[float, str, list[str]]]] = {}
        self._clear_draft()

    def event_lock(self):
        """Keep the scope check and tracker update in the same focus."""
        return self._lock

    def _key(self) -> tuple[int, str, int]:
        return self.active_hwnd, self.window_title, self._field

    def _clear_draft(self) -> None:
        self.choices: list[dict] = []
        self.words: list[str] = []
        self.text = ""
        self.last_activity_ts = 0.0
        self._learnable = True

    def _rotate(self) -> None:
        # Opaque lifetime, independent of the text revision. No HWND, title or user text on disk.
        self._scope = uuid.uuid4().hex

    def _notify_invalidated(self) -> None:
        if self.on_invalidated:
            self.on_invalidated()

    def start(self) -> None:
        if not self.enable_os_watch or not IS_WINDOWS or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch_loop, name="flow-context-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    def _watch_loop(self) -> None:
        next_settings = 0.0
        settings: dict[str, Any] = {}
        while not self._stop.is_set():
            try:
                now = time.time()
                if now >= next_settings:
                    settings = self.storage.get_settings()
                    next_settings = now + 1.0
                hwnd, title, proc = get_foreground_window_info()
                field, password = focus_info(hwnd)
                switched = (hwnd,title,field) != self._key() or self._sensitive != (password or sensitive_window(proc,title))
                if switched:
                    self.switch_window(hwnd, title, classify_scene(proc, title), proc, field, password=password)
                # A mouse release could be caret movement or selection. Never certify a send.
                if settings.get("mouse_click_flush", False):
                    down = is_lbutton_down()
                    if self._lbutton_prev and not down and not switched and (self.words or self._key() in self._recent_by_window):
                        self.invalidate_position("mouse")
                    self._lbutton_prev = down and not switched
                self.expire_inactive(now, settings)
            except (OSError, ValueError):
                pass
            self._stop.wait(0.045)

    def switch_window(
        self, hwnd: int, title: str, new_scene: str, proc: str = "", field_id: int = 0, *, password: bool = False
    ) -> dict[str, Any]:
        now = time.time()
        ttl = float(self.storage.get_settings().get("window_draft_ttl_sec", 60.0))
        key = (hwnd, title, field_id)
        with self._lock:
            private = password or sensitive_window(proc,title)
            if key == self._key() and self._sensitive==private:
                return self.snapshot()
            if self.active_hwnd and not self._sensitive and (self.words or not self._learnable):
                self._parked_drafts[self._key()] = {
                    "words": self.words, "text": self.text, "scene": self.scene,
                    "parked_at": now, "learnable": self._learnable, "choices": self.choices,
                }
            self.active_hwnd, self.window_title, self._field = key
            self._sensitive = private
            self.scene = new_scene
            self._clear_draft()
            resumed = self._parked_drafts.pop(key, None)
            if private:
                self._recent_by_window.pop(key,None)
            elif resumed and now - resumed["parked_at"] <= ttl:
                self.choices = resumed["choices"]
                self.words = resumed["words"]
                self.text = resumed["text"]
                self.scene = resumed["scene"]
                self._learnable = resumed["learnable"]
                self.last_activity_ts = now
            elif resumed:
                self._recent_by_window.pop(key, None)
            while len(self._parked_drafts) > self.MAX_WINDOWS:
                expired = next(iter(self._parked_drafts))
                del self._parked_drafts[expired]
                self._recent_by_window.pop(expired, None)
            self._rotate()
        self._notify_invalidated()
        return self.snapshot()

    def _expire_parked_drafts(self, now: float, ttl: float) -> None:
        with self._lock:
            for key, draft in list(self._parked_drafts.items()):
                if now - draft["parked_at"] > ttl:
                    del self._parked_drafts[key]
                    self._recent_by_window.pop(key, None)

    def expire_inactive(self, now: float | None = None, settings: dict[str, Any] | None = None) -> None:
        if now is None:
            now = time.time()
        if settings is None:
            settings = self.storage.get_settings()
        self._expire_parked_drafts(now, float(settings.get("window_draft_ttl_sec", 60.0)))
        invalid = False
        with self._lock:
            for key, history in list(self._recent_by_window.items()):
                current = [entry for entry in history if now - entry[0] <= self.RECENT_TTL]
                if len(current) != len(history):
                    invalid |= key == self._key()
                    if current:
                        self._recent_by_window[key] = current
                    else:
                        del self._recent_by_window[key]
            idle = float(settings.get("sentence_idle_sec", 25.0))
            if self.last_activity_ts and now - self.last_activity_ts >= idle:
                self._clear_draft()
                self._recent_by_window.pop(self._key(), None)
                invalid = True
            if invalid:
                self._rotate()
        if invalid:
            self._notify_invalidated()

    def invalidate_position(self, reason: str = "edit") -> dict[str, Any]:
        """A lost caret/selection ends continuity. Do not learn the next orphan fragment."""
        with self._lock:
            self._clear_draft()
            self._recent_by_window.pop(self._key(), None)
            self._learnable = False
            self.last_activity_ts = time.time()
            self._rotate()
        self._notify_invalidated()
        return self.snapshot()

    def set_scene(self, scene: str) -> None:
        if scene in ("general", "chat", "code", "writing"):
            with self._lock:
                self.scene = scene

    def append_word(self, word: str, code: str = "") -> dict[str, Any]:
        w = word.strip()
        if not w:
            return self.snapshot()
        if w in SENTENCE_END_CHARS or w in CLAUSE_PUNCT_CHARS:
            return self.append_punct(w)
        if len(self.text) + len(w) > self.MAX_DRAFT_CHARS:
            return self.invalidate_position("length")
        with self._lock:
            self.words.append(w)
            self.text += w
            self.last_activity_ts = time.time()
            return self.snapshot()

    def append_punct(self, ch: str) -> dict[str, Any]:
        if ch in SENTENCE_END_CHARS:
            self.flush_to_staging("enter" if ch == "\n" else "punct", ending=ch)
        elif ch in CLAUSE_PUNCT_CHARS:
            with self._lock:
                if self.text and self.text[-1] not in CLAUSE_PUNCT_CHARS:
                    self.text += ch
                    self.last_activity_ts = time.time()
        return self.snapshot()

    def on_backspace(self, count: int = 1) -> dict[str, Any]:
        with self._lock:
            for _ in range(max(1, count)):
                if not self.text:
                    # The deletion crosses a boundary we can no longer reconstruct.
                    self._recent_by_window.pop(self._key(), None)
                    self._learnable = False
                    break
                ch = self.text[-1]
                self.text = self.text[:-1]
                if ch in CLAUSE_PUNCT_CHARS:
                    continue
                if self.words and self.words[-1].endswith(ch):
                    last = self.words.pop()[:-1]
                    if last:
                        self.words.append(last)
                else:
                    self._clear_draft()
                    self._learnable = False
                    break
            for row in reversed(self.choices):
                if row["outcome"] == "pending" and row["end"] > len(self.text):
                    row["outcome"] = "edited"
                    row["edit_time"] = time.time()
            self.last_activity_ts = time.time()
            # Keep the focus token for further backspaces/retyping in this same batch.
            # The callback still discards all in-flight predictions.
        self._notify_invalidated()
        return self.snapshot()

    def replace_last_word(self, old_word: str, new_word: str) -> dict[str, Any]:
        with self._lock:
            if old_word and new_word and self.words and self.words[-1] == old_word and self.text.endswith(old_word):
                prev = self.words[-2] if len(self.words) >= 2 else ""
                prefix = self.text[:-len(old_word)]
                self.words[-1] = new_word
                self.text = prefix + new_word
                self.last_activity_ts = time.time()
                self._rotate()
                valid = True
            else:
                valid = False
        if not valid:
            return self.invalidate_position("replacement")
        self._notify_invalidated()
        if prev and prefix.endswith(prev) and prev != old_word and old_word != new_word:
            self.graph.penalize_edge(prev, old_word, "seq", penalty=0.7)
        return self.snapshot()

    def flush_to_staging(self, reason: str = "manual", *, ending: str = "") -> dict[str, Any] | None:
        # Only explicit application/simulator actions use mouse_click. The watcher cannot infer one.
        if reason not in {"manual", "enter", "punct", "mouse_click", "confirmed"}:
            with self._lock:
                self._clear_draft()
                self._recent_by_window.pop(self._key(), None)
                self._rotate()
            self._notify_invalidated()
            return None
        with self._lock:
            if self._sensitive or not self._learnable or not self.words:
                self._clear_draft()
                return None
            text = self.text.strip()
            if ending and ending != "\n" and not text.endswith(ending):
                text = text.rstrip("，、,：:") + ending
            words, scene, hwnd = list(self.words), self.scene, self.active_hwnd
            self._clear_draft()
            now = time.time()
            key = self._key()
            hist = self._recent_by_window.pop(key, [])
            hist = [item for item in hist if now - item[0] <= self.RECENT_TTL]
            hist.append((now, text[-45:], words[-16:]))
            self._recent_by_window[key] = hist[-2:]
            while len(self._recent_by_window) > self.MAX_WINDOWS:
                del self._recent_by_window[next(iter(self._recent_by_window))]
            ended = self.snapshot()
        # Window titles are private, transient routing information.
        stg_id = self.storage.enqueue_staging(text, words, scene, reason, hwnd, "")
        if self.on_staged:
            self.on_staged()
        if self.on_sentence_ended and ended["scope"] == self.snapshot()["scope"]:
            self.on_sentence_ended(ended)
        return {"id": stg_id, "text": text, "words": words, "scene": scene, "end_reason": reason}

    def reset_all(self) -> None:
        with self._lock:
            self._clear_draft()
            self._parked_drafts.clear()
            self._recent_by_window.clear()
            self._rotate()
        self._notify_invalidated()

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            entries = [e for e in self._recent_by_window.get(self._key(), []) if now - e[0] <= self.RECENT_TTL]
            prev_words = [word for _, _, ws in entries for word in ws]
            prompt = "".join(text if text[-1] in SENTENCE_END_CHARS else text + "。" for _, text, _ in entries)
            prompt += self.text
            return {
                "text": self.text,
                "prompt_context": prompt[-90:],
                "words": list(self.words),
                "prev_words": prev_words[-16:],
                "last_word": self.words[-1] if self.words and self.text[-1] not in CLAUSE_PUNCT_CHARS else "",
                "scene": self.scene,
                "window_title": "",
                "parked_count": len(self._parked_drafts),
                "scope": self._scope,
                "learnable": self._learnable and not self._sensitive,
                "sensitive": self._sensitive,
            }
