"""鼠标键盘。所有输入都带扫描码，且提供全局安全释放。

这里踩过的坑（务必保留）：
1. Qt WebEngine 输入框不吃逐字符 keybd_event / SendInput Unicode，只能剪贴板 Ctrl+V。
2. Ctrl+V 的 V 必须带扫描码，否则一次粘贴翻倍（11位变22位）。
3. 修饰键 keyup 不带扫描码会卡死 Shift/Alt/Win，导致用户无法打字。
4. 孤立的 MOUSEEVENTF_LEFTUP 落在复选框上会被 Qt 当成一次点击（勾上又取消）；
   释放前必须先把光标移开，且只释放真正按下的键。
"""
import ctypes
import time

import win32api
import win32con

USER32 = ctypes.windll.user32
KERNEL32 = ctypes.windll.kernel32

_MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)
_SAFE_CURSOR = (5, 5)

_last_action_ts = 0.0


def _sc(vk: int) -> int:
    return USER32.MapVirtualKeyW(vk, 0)


def mark_action():
    global _last_action_ts
    _last_action_ts = time.time()


def last_action_age() -> float:
    return time.time() - _last_action_ts if _last_action_ts else 9999.0


# ---------------- 鼠标 ----------------

def move(x: int, y: int, settle=0.12):
    win32api.SetCursorPos((int(x), int(y)))
    time.sleep(settle)
    mark_action()


def click(x: int, y: int, hold=0.06, after=0.10):
    move(x, y)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(hold)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(after)
    mark_action()


def double_click(x: int, y: int):
    move(x, y)
    for _ in range(2):
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.03)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(0.05)
    time.sleep(0.15)
    mark_action()


def park_cursor():
    """把光标挪到角落：既避免误触控件，也让孤立的 UP 事件不落在复选框上。"""
    try:
        win32api.SetCursorPos(_SAFE_CURSOR)
    except Exception:
        pass


# ---------------- 键盘 ----------------

def key_down(vk: int):
    win32api.keybd_event(vk, _sc(vk), 0, 0)


def key_up(vk: int):
    win32api.keybd_event(vk, _sc(vk), win32con.KEYEVENTF_KEYUP, 0)


def key_tap(vk: int, hold=0.03):
    key_down(vk)
    time.sleep(hold)
    key_up(vk)
    time.sleep(0.02)


def chord(mods, vk: int):
    for m in mods:
        key_down(m)
        time.sleep(0.02)
    key_tap(vk)
    for m in reversed(mods):
        key_up(m)
        time.sleep(0.02)
    time.sleep(0.05)


# ---------------- 剪贴板（ctypes，不用 win32clipboard） ----------------

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def set_clipboard_text(text: str) -> bool:
    data = text.encode("utf-16-le") + b"\x00\x00"
    if not USER32.OpenClipboard(0):
        return False
    try:
        USER32.EmptyClipboard()
        h = KERNEL32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        p = KERNEL32.GlobalLock(h)
        if not p:
            KERNEL32.GlobalFree(h)
            return False
        ctypes.memmove(p, data, len(data))
        KERNEL32.GlobalUnlock(h)
        if not USER32.SetClipboardData(CF_UNICODETEXT, h):
            KERNEL32.GlobalFree(h)
            return False
        return True
    finally:
        USER32.CloseClipboard()


def paste_text(text: str, settle=0.25) -> bool:
    if not set_clipboard_text(text):
        return False
    time.sleep(0.05)
    chord((win32con.VK_CONTROL,), 0x56)  # V，带扫描码，见文件头坑2
    time.sleep(settle)
    mark_action()
    return True


def select_all_and_clear(settle=0.2):
    chord((win32con.VK_CONTROL,), 0x41)  # Ctrl+A
    time.sleep(0.05)
    key_tap(win32con.VK_DELETE)
    time.sleep(settle)
    mark_action()


# ---------------- 安全释放 ----------------

def release_all():
    """无条件释放鼠标三键 + 所有修饰键。任何异常路径、程序退出前都必须调用。"""
    park_cursor()
    time.sleep(0.1)
    try:
        for mk in (0x01, 0x02, 0x04):
            if USER32.GetAsyncKeyState(mk) & 0x8000:
                USER32.mouse_event(mk | 0x0004, 0, 0, 0, 0)
    except Exception:
        pass
    for vk in _MODIFIER_VKS:
        try:
            if USER32.GetAsyncKeyState(vk) & 0x8000:
                key_up(vk)
        except Exception:
            pass
    time.sleep(0.05)


def is_any_modifier_down() -> bool:
    return any(USER32.GetAsyncKeyState(vk) & 0x8000 for vk in _MODIFIER_VKS)
