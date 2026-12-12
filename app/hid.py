"""鼠标键盘。所有输入都带扫描码，且提供全局安全释放。

这里踩过的坑（务必保留）：
1. Qt WebEngine 输入框不吃逐字符 keybd_event / SendInput Unicode（2026-12-12 在真客户端
   登录框上复验，仍然打不进去）。首选剪贴板 Ctrl+V；剪贴板被别的程序占住时，改用
   PostMessage WM_CHAR 直投焦点窗口——这条实测有效（占位提示消失、号码出现）。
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

# pywin32 的 mouse_event/keybd_event 把 dwExtraInfo 当 C long，传满 32 位会 OverflowError。
# 直接声明原型：dwExtraInfo 用 ULONG_PTR（c_size_t），两个函数都能收下完整标记值。
USER32.mouse_event.argtypes = [ctypes.c_uint, ctypes.c_long, ctypes.c_long,
                              ctypes.c_ulong, ctypes.c_size_t]
USER32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte,
                               ctypes.c_ulong, ctypes.c_size_t]

_MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)

# 我们自己注入的事件都带这个标记。app/inputlock.py 的低级钩子靠它区分
# 「人操作的」和「程序发的」——锁定期间只放行带标记的。改这个值必须同步那边。
EXTRA_INFO = 0x61A55A17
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
#
# 关键前提：mouse_event 按下/抬起时作用于**当时的光标位置**，不是我们想点的那个点。
# SetCursorPos 和 mouse_event 之间只要有人挪一下鼠标，down/up 就落在别处 ——
# 轻则点了没反应，重则点到别的按钮（关掉面板、切走页面、勾掉复选框）。
# 所以每次点击必须「放好 → 回读确认 → 才按下」，放不住就放弃这次，交给上层重试。
# 踩过的坑：客户机上人工动鼠标导致流程报错，就是这里没有回读确认。

_interference = 0          # 被人工操作抢走光标的次数（只统计，用于日志和重试判断）


def cursor_pos():
    try:
        return win32api.GetCursorPos()
    except Exception:
        return (-1, -1)


def interference_count() -> int:
    return _interference


def reset_interference():
    global _interference
    _interference = 0


def _place(x, y, tolerance=6, tries=3) -> bool:
    """把光标放到 (x, y) 并确认真的在那儿。返回 False = 一直被人抢走。"""
    global _interference
    tx, ty = int(x), int(y)
    for i in range(tries):
        try:
            win32api.SetCursorPos((tx, ty))
        except Exception:
            return False
        time.sleep(0.02)
        cx, cy = cursor_pos()
        if abs(cx - tx) <= tolerance and abs(cy - ty) <= tolerance:
            return True
        if i < tries - 1:
            time.sleep(0.06)
    _interference += 1
    return False


def move(x: int, y: int, settle=0.12):
    _place(x, y)
    time.sleep(settle)
    mark_action()


def _click_here(hold=0.06, after=0.10) -> None:
    USER32.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, EXTRA_INFO)
    time.sleep(hold)
    USER32.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, EXTRA_INFO)
    time.sleep(after)
    mark_action()


def click(x: int, y: int, hold=0.06, after=0.10) -> bool:
    """点 (x, y)。返回 False 表示光标被别的操作抢走，这次没点（不要当成点成功）。"""
    if not _place(x, y):
        return False
    time.sleep(0.09)                 # 原来是 move 的 settle，保留以免 Qt 吃掉点击
    if not _place(x, y):             # 这 90ms 里可能又被人挪走
        return False
    _click_here(hold, after)
    return True


def double_click(x: int, y: int) -> bool:
    if not _place(x, y):
        return False
    time.sleep(0.09)
    if not _place(x, y):
        return False
    for _ in range(2):
        USER32.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, EXTRA_INFO)
        time.sleep(0.03)
        USER32.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, EXTRA_INFO)
        time.sleep(0.05)
    time.sleep(0.15)
    mark_action()
    return True


# ---------------- 可选：把光标限制在客户端窗口内 ----------------
#
# 不是 BlockInput。BlockInput 要管理员权限，且我们进程若被强杀，用户的键鼠会一起被
# 冻住——那是最糟的事故。ClipCursor 只是限制光标活动范围，进程消失时系统自动解除，
# 键盘完全不受影响。默认关闭（lock_input=false），只在明确要「轮巡期间别碰电脑」时开。

def clip_to(rect) -> bool:
    """把光标限制在 rect 内。返回是否设置成功。"""
    try:
        l, t, r, b = (int(v) for v in rect)
        if r - l < 50 or b - t < 50:
            return False
        box = (ctypes.c_long * 4)(l, t, r, b)
        return bool(USER32.ClipCursor(box))
    except Exception:
        return False


def clip_release():
    try:
        USER32.ClipCursor(None)
    except Exception:
        pass


def park_cursor():
    """把光标挪到角落：既避免误触控件，也让孤立的 UP 事件不落在复选框上。"""
    try:
        win32api.SetCursorPos(_SAFE_CURSOR)
    except Exception:
        pass


# ---------------- 键盘 ----------------

def key_down(vk: int):
    USER32.keybd_event(vk, _sc(vk), 0, EXTRA_INFO)


def key_up(vk: int):
    USER32.keybd_event(vk, _sc(vk), win32con.KEYEVENTF_KEYUP, EXTRA_INFO)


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

# OpenClipboard 失败 = ERROR_ACCESS_DENIED(5)：别的进程正持有剪贴板没关。
# 客户机第一台实测就撞上了（远控软件的剪贴板同步、剪贴板历史、企业终端管控、
# 输入法候选窗口都会持有）。这是**临时**占用，等几十毫秒就好，必须重试。
_CLIP_RETRY = 8
_clip_bad_until = 0.0   # 剪贴板最近失败的时间戳+120s，期间直接走降级

# 64 位下 HGLOBAL 和指针都是 8 字节。不声明 restype 时 ctypes 按 C int 返回，
# 高 32 位被截掉 —— GlobalLock 返回的指针一旦被截断，memmove 会写坏别的内存。
USER32.OpenClipboard.argtypes = [ctypes.c_void_p]
USER32.OpenClipboard.restype = ctypes.c_int
USER32.CloseClipboard.restype = ctypes.c_int
KERNEL32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
KERNEL32.GlobalAlloc.restype = ctypes.c_void_p
KERNEL32.GlobalLock.argtypes = [ctypes.c_void_p]
KERNEL32.GlobalLock.restype = ctypes.c_void_p
KERNEL32.GlobalUnlock.argtypes = [ctypes.c_void_p]
KERNEL32.GlobalUnlock.restype = ctypes.c_int
KERNEL32.GlobalFree.argtypes = [ctypes.c_void_p]
KERNEL32.GlobalFree.restype = ctypes.c_void_p
USER32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
USER32.SetClipboardData.restype = ctypes.c_void_p
USER32.EmptyClipboard.restype = ctypes.c_int


def _open_clipboard(retries=_CLIP_RETRY, delay=0.07) -> bool:
    for i in range(retries):
        if USER32.OpenClipboard(0):
            return True
        time.sleep(delay * (1 + i * 0.6))   # 0.07 → 0.07 递增到 ~0.36，总计约 1.4s
    return False


def clipboard_openable() -> tuple:
    """当前能不能拿到剪贴板（只开不写，避免清掉用户复制的内容）。返回 (ok, 原因)。"""
    if _open_clipboard(retries=3, delay=0.08):
        USER32.CloseClipboard()
        return True, ""
    return False, "被其它程序占用"


def set_clipboard_text(text: str):
    """写入剪贴板。返回 (ok, 原因)。"""
    global _clip_bad_until
    if time.time() < _clip_bad_until:
        # 刚失败过：这台机器的剪贴板正被别的程序占着，别再等 1.4 秒重试一遍，
        # 直接走降级。120 秒后重新试一次剪贴板（占用一般是暂时的）。
        return False, "剪贴板刚失败过，本次直接走直输"
    data = text.encode("utf-16-le") + b"\x00\x00"
    if not _open_clipboard():
        _clip_bad_until = time.time() + 120
        return False, "打开剪贴板被拒绝（被其它程序占用）"
    try:
        if not USER32.EmptyClipboard():
            return False, "清空剪贴板失败"
        h = KERNEL32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False, "分配剪贴板内存失败"
        p = KERNEL32.GlobalLock(h)
        if not p:
            KERNEL32.GlobalFree(h)
            return False, "锁定剪贴板内存失败"
        ctypes.memmove(p, data, len(data))
        KERNEL32.GlobalUnlock(h)
        if not USER32.SetClipboardData(CF_UNICODETEXT, h):
            KERNEL32.GlobalFree(h)
            return False, "写入剪贴板数据被拒绝"
        return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    finally:
        USER32.CloseClipboard()


# ---------------- 不经剪贴板的输入（剪贴板被锁死时的降级） ----------------
#
# 为什么需要：账号密码首选剪贴板粘贴，但客户机上剪贴板可能长期被别的程序占着
# （远控的剪贴板同步、贴板历史工具、终端管控），重试也拿不到。这时候整条流程
# 不能直接放弃。两条降级路径，2026-12-12 在真客户端登录框上实测过：
#   1. 真实按键序列（VK + 扫描码，等价于用户手打）—— 最稳，排第一；
#   2. PostMessage WM_CHAR 直达焦点窗口 —— 不经过键盘驱动层，安全软件拦按键时还能用。
#   3. 已废弃：SendInput + KEYEVENTF_UNICODE。Qt 的 QWindowsKeyMapper 直接忽略
#      VK_PACKET，实测 11 个字符发出去、占位提示一动不动。别再捡回来。

VK_SHIFT = 0x10
WM_CHAR = 0x0102


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("flags", ctypes.c_ulong),
                ("hwndActive", ctypes.c_void_p), ("hwndFocus", ctypes.c_void_p),
                ("hwndCapture", ctypes.c_void_p), ("hwndMenuOwner", ctypes.c_void_p),
                ("hwndMoveSize", ctypes.c_void_p), ("hwndCaret", ctypes.c_void_p),
                ("rcCaret", ctypes.c_long * 4)]


def _vk_shift(ch: str):
    """问系统要这个字符对应的虚拟键与 Shift 状态。返回 (vk, need_shift) 或 None。

    用 VkKeyScanW 而不是自己写字符表：客户机键盘布局可能不是美式，自己写表
    在非美式布局上会打错符号。
    """
    r = USER32.VkKeyScanW(ord(ch))
    if r == -1:
        return None
    return r & 0xFF, bool((r >> 8) & 1)


def type_keys(text: str, interval=0.012) -> int:
    """用真实按键序列逐字符输入（等价于用户手打）。返回成功按下的字符数。"""
    n = 0
    for ch in text:
        kv = _vk_shift(ch)
        if not kv:
            break
        vk, shift = kv
        if shift:
            key_down(VK_SHIFT)
            time.sleep(0.01)
        key_tap(vk)
        if shift:
            key_up(VK_SHIFT)
            time.sleep(0.01)
        n += 1
        time.sleep(interval)
    mark_action()
    return n


# 句柄是 64 位，不声明 argtypes 时 ctypes 会按 C int 传参，把句柄截断成 32 位。
USER32.OpenClipboard.restype = ctypes.c_int
USER32.CloseClipboard.restype = ctypes.c_int
USER32.VkKeyScanW.argtypes = [ctypes.c_short]
USER32.VkKeyScanW.restype = ctypes.c_short
USER32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                ctypes.c_size_t, ctypes.c_ssize_t]
USER32.PostMessageW.restype = ctypes.c_int
USER32.GetForegroundWindow.restype = ctypes.c_void_p
USER32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
USER32.GetWindowThreadProcessId.restype = ctypes.c_uint
USER32.GetGUIThreadInfo.argtypes = [ctypes.c_uint, ctypes.c_void_p]
USER32.GetGUIThreadInfo.restype = ctypes.c_int


def focused_hwnd():
    """取前台窗口线程的键盘焦点窗口（Qt / Chromium 的输入控件各自是独立 HWND）。"""
    try:
        fg = USER32.GetForegroundWindow()
        tid = USER32.GetWindowThreadProcessId(fg, None)
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if USER32.GetGUIThreadInfo(tid, ctypes.byref(gti)):
            return gti.hwndFocus or fg
        return fg
    except Exception:
        return 0


def type_wm_char(text: str, hwnd: int = 0, interval=0.008) -> int:
    """WM_CHAR 直投焦点窗口。返回成功投递的字符数。"""
    hwnd = hwnd or focused_hwnd()
    if not hwnd:
        return 0
    n = 0
    for ch in text:
        try:
            if USER32.PostMessageW(hwnd, WM_CHAR, ord(ch), 1):
                n += 1
        except Exception:
            break
        time.sleep(interval)
    mark_action()
    return n


def paste_text(text: str, settle=0.25):
    """把 text 打进当前焦点输入框。返回 (ok, 方式或失败原因)。

    方式：clip=剪贴板 / wmchar=WM_CHAR 直投 / unicode=SendInput 直输。

    降级顺序是实测定的（2026-12-12 在真客户端登录框上验过）：
      · SendInput + KEYEVENTF_UNICODE → 打不进去，占位提示原样不动（已删除该路径）；
      · 真实按键序列 / PostMessage WM_CHAR → 能打进去（占位提示消失、号码出现）。
    所以先试真实按键，再试 WM_CHAR。都不成才报失败，交给上层重来。
    """
    ok, why = set_clipboard_text(text)
    if ok:
        time.sleep(0.05)
        chord((win32con.VK_CONTROL,), 0x56)  # V，带扫描码，见文件头坑2
        time.sleep(settle)
        mark_action()
        return True, "clip"

    n = type_keys(text)
    if n >= len(text):
        time.sleep(settle)
        return True, "keys"
    if n == 0:
        m = type_wm_char(text)
        if m >= len(text):
            time.sleep(settle)
            return True, "wmchar"
        return False, f"剪贴板：{why}；按键：{n}/{len(text)}；WM_CHAR：{m}/{len(text)}"
    return False, f"剪贴板：{why}；按键只打进 {n}/{len(text)}"


def select_all_and_clear(settle=0.2):
    chord((win32con.VK_CONTROL,), 0x41)  # Ctrl+A
    time.sleep(0.05)
    key_tap(win32con.VK_DELETE)
    time.sleep(settle)
    mark_action()


# ---------------- 安全释放 ----------------

# 异常路径统一收口在 release_all()。输入锁定（app/inputlock.py）注册到这里，
# 任何一处调 release_all 都会顺带解锁 —— 不会出现「报错了但鼠标还锁着」。
_release_hooks = []


def on_release(fn):
    """注册一个随 release_all() 执行的清理函数（幂等、异常吞掉）。"""
    if fn not in _release_hooks:
        _release_hooks.append(fn)


def release_all():
    """无条件释放鼠标三键 + 所有修饰键。任何异常路径、程序退出前都必须调用。"""
    for fn in list(_release_hooks):
        try:
            fn()
        except Exception:
            pass
    clip_release()          # 先解除光标范围限制，否则用户鼠标被困在窗口里
    park_cursor()
    time.sleep(0.1)
    try:
        for mk in (0x01, 0x02, 0x04):
            if USER32.GetAsyncKeyState(mk) & 0x8000:
                USER32.mouse_event(mk | 0x0004, 0, 0, 0, EXTRA_INFO)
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
