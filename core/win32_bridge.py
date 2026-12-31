"""
Pure-ctypes Windows Win32 SendInput bridge for zrm-flow.
Handles millisecond-level:
- undo_normal4 (v key): delete auto-committed word, restore typed prefix (2-code or 4-code) into Rime
  with normal-4-key lock active so the user continues typing cleanly without interruption.
- undo_replace (u/i key): delete auto-committed word and inject candidate #2/#3 directly.
"""

from __future__ import annotations

import ctypes
import sys
import time
from typing import Any

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    VK_BACK = 0x08

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = (
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        )

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = (
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        )

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = (
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        )

    class _INPUTunion(ctypes.Union):
        _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))

    class INPUT(ctypes.Structure):
        _fields_ = (("type", wintypes.DWORD), ("union", _INPUTunion))

    def _send(inputs: list[INPUT]) -> int:
        if not inputs:
            return 0
        arr = (INPUT * len(inputs))(*inputs)
        return int(user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))

    def _vk_pair(vk: int) -> list[INPUT]:
        d = INPUT(type=INPUT_KEYBOARD)
        d.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
        u = INPUT(type=INPUT_KEYBOARD)
        u.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        return [d, u]

    def _unicode_pair(unit: int) -> list[INPUT]:
        d = INPUT(type=INPUT_KEYBOARD)
        d.union.ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
        u = INPUT(type=INPUT_KEYBOARD)
        u.union.ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        return [d, u]

    def send_backspaces(count: int) -> int:
        sent = 0
        for _ in range(max(0, min(int(count), 32))):
            sent += _send(_vk_pair(VK_BACK))
            time.sleep(0.004)
        return sent

    def send_unicode_text(text: str) -> int:
        if not text:
            return 0
        raw = text.encode("utf-16-le")
        batch: list[INPUT] = []
        for i in range(0, len(raw), 2):
            batch.extend(_unicode_pair(int.from_bytes(raw[i : i + 2], "little")))
        return _send(batch)

    def send_ascii_keys(code: str) -> int:
        sent = 0
        for ch in code.lower():
            if "a" <= ch <= "z":
                sent += _send(_vk_pair(ord(ch.upper())))
                time.sleep(0.004)
        return sent
else:
    def send_backspaces(count: int) -> int:
        return 0

    def send_unicode_text(text: str) -> int:
        return 0

    def send_ascii_keys(code: str) -> int:
        return 0


def execute_urgent_cmd(cmd: dict[str, Any]) -> dict[str, Any]:
    action = str(cmd.get("cmd", ""))
    delete_chars = int(cmd.get("delete_chars", 0))
    if not IS_WINDOWS:
        return {"ok": False, "reason": "non_windows", "action": action}

    if action == "undo_replace":
        repl = str(cmd.get("replace_text", ""))
        send_backspaces(delete_chars)
        time.sleep(0.012)
        send_unicode_text(repl)
        return {"ok": True, "action": action, "deleted": delete_chars, "replaced_with": repl}

    if action in ("undo_normal4", "undo_reopen"):
        prefix = str(cmd.get("restore_code", ""))
        send_backspaces(delete_chars)
        time.sleep(0.012)
        send_ascii_keys(prefix)
        return {"ok": True, "action": action, "deleted": delete_chars, "restored": prefix}

    return {"ok": False, "reason": "unknown_cmd", "action": action}
