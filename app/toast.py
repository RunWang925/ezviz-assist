"""桌面提示条：告诉客户「助手在运行」，并显示当前阶段。

设计要求（决定了它必须是 Win32 原生，不能用普通窗口）：
1. **点击穿透**：WS_EX_TRANSPARENT —— 客户点它不会变成点客户端，也不会挡住任何操作。
2. **不抢焦点**：WS_EX_NOACTIVATE —— 抢焦点会让 Qt 客户端暂停渲染，全屏画面变黑。
3. **不进任务栏、不进 Alt+Tab**：WS_EX_TOOLWINDOW。
4. **置顶但不干扰截图判定**：固定在右下角，避开轮巡图标（左下）和全屏按钮（底部中偏右）。
5. **半透明**：WS_EX_LAYERED + LWA_ALPHA，看得见但不刺眼。

它跑在独立线程里，主流程调 set() 改文字即可，不会被阻塞。
"""
import ctypes
import threading
import time
from ctypes import wintypes as wt

from .winui import WNDCLASSW, WNDPROC, LRESULT, gdi32, kernel32, user32

WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
LWA_ALPHA = 0x00000002
WM_PAINT, WM_ERASEBKGND, WM_CLOSE, WM_DESTROY = 0x000F, 0x0014, 0x0010, 0x0002
WM_LBUTTONDOWN, WM_SETCURSOR = 0x0201, 0x0020
IDC_HAND = 32649
GWL_EXSTYLE = -20
WM_APP_REFRESH = 0x8000 + 1
DT_LEFT, DT_SINGLELINE, DT_VCENTER = 0x0000, 0x0020, 0x0004
DT_CENTER = 0x0001
DT_WORDBREAK, DT_NOPREFIX = 0x0010, 0x0800


def _gwlp(hwnd, idx):
    fn = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    fn.restype = ctypes.c_ssize_t
    fn.argtypes = [wt.HWND, ctypes.c_int]
    return fn(hwnd, idx)


def _swlp(hwnd, idx, val):
    fn = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    fn.restype = ctypes.c_ssize_t
    fn.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    return fn(hwnd, idx, val)
SPI_GETWORKAREA = 0x0030
FW_NORMAL, FW_BOLD = 400, 700
DEFAULT_CHARSET, CLEARTYPE_QUALITY = 1, 5


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", wt.RECT),
        ("fRestore", wt.BOOL), ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT]
user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.DWORD, ctypes.c_ubyte, wt.DWORD]
user32.InvalidateRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT), wt.BOOL]
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.MoveWindow.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.BOOL]
user32.SetCursor.argtypes = [wt.HANDLE]
user32.SetCursor.restype = wt.HANDLE
user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wt.HANDLE
gdi32.SetTextColor.argtypes = [wt.HDC, wt.DWORD]   # SetTextColor 在 gdi32，不在 user32
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.CreateSolidBrush.argtypes = [wt.DWORD]
gdi32.CreateFontW.restype = wt.HFONT

LEVEL_COLOR = {
    "info": 0xFFFFFF,      # 白
    "run": 0x8CE6A0,       # 绿（正常推进）
    "warn": 0x5CC8FF,      # 橙黄（BGR）
    "error": 0x5C5CFF,     # 红（BGR）
}

# 第三行常驻提示：从启动第一秒就显示，让客户一眼知道「可以按 ESC 停」
HINT_DEFAULT = "按 ESC 键可随时取消本次自动操作"
# 锁定鼠标期间替换成这条：说清「不是死机、键盘能用、怎么把鼠标拿回来」。
# 用户 2026-12-12 要求：鼠标不能动要说明是防误触，需要鼠标按 ESC。
HINT_MOUSE_LOCKED = "鼠标已锁定防误触 · 键盘正常，按 ESC 解锁鼠标"
HINT_CANCELED = "已取消。需要再跑请重新打开本程序"
CLR_HINT = 0xC8C8C8        # 浅灰（BGR）
CLR_SEP = 0x3C3C3C         # 分隔线（BGR）


class Toast:
    # 三行：标题 / 状态 / 常驻 ESC 提示。H 从 74 加到 86 容纳第三行 + 分隔线。
    # 出错时切到 LONG 高，第二行变成 3 行文字，足以放下一条完整的错误原因，
    # 这样就不需要中间弹窗逼客户点「确定」了。
    W, H = 400, 86
    H_LONG = 152

    def __init__(self):
        self.hwnd = None
        self._ready = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._line1 = "萤石云商业居自动助手"
        self._line2 = ""
        self._hint = HINT_DEFAULT
        self._color = LEVEL_COLOR["info"]
        self._long = False
        self._closable = False        # 错误态才给右上角 ✕，普通态保持点击穿透
        self._close_rect = None
        self._hover_close = False
        self.on_close = None          # 点 ✕ 时回调（main 里用它让程序退出）
        self._proc = WNDPROC(self._wndproc)
        self._font = None
        self._font_s = None
        self._font_xs = None
        self._brush = None
        self._brush_sep = None
        self._cls = f"WBToast{id(self) & 0xFFFF}"
        self._hinst = kernel32.GetModuleHandleW(None)

    # ---------------- 生命周期 ----------------

    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._thread = threading.Thread(target=self._run, daemon=True, name="toast")
        self._thread.start()
        self._ready.wait(3.0)
        return self

    def _run(self):
        s = max(1.0, user32.GetDpiForSystem() / 96.0)
        w, h = int(self.W * s), int(self.H * s)
        self._font = gdi32.CreateFontW(-int(15 * s), 0, 0, 0, FW_BOLD, 0, 0, 0,
                                       DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Microsoft YaHei UI")
        self._font_s = gdi32.CreateFontW(-int(13 * s), 0, 0, 0, FW_NORMAL, 0, 0, 0,
                                         DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Microsoft YaHei UI")
        self._font_xs = gdi32.CreateFontW(-int(12 * s), 0, 0, 0, FW_NORMAL, 0, 0, 0,
                                          DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Microsoft YaHei UI")
        self._brush = gdi32.CreateSolidBrush(0x1E1E1E)   # 深灰底（BGR）
        self._brush_sep = gdi32.CreateSolidBrush(CLR_SEP)

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = self._hinst
        wc.hbrBackground = self._brush
        wc.lpszClassName = self._cls
        user32.RegisterClassW(ctypes.byref(wc))

        r = wt.RECT()
        user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0)
        x = r.right - w - int(16 * s)
        y = r.bottom - h - int(12 * s)

        ex = (WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_TRANSPARENT
              | WS_EX_LAYERED | WS_EX_NOACTIVATE)
        self.hwnd = user32.CreateWindowExW(ex, self._cls, "助手状态", WS_POPUP,
                                           x, y, w, h, None, None, self._hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, 0, 232, LWA_ALPHA)
        user32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
        self._ready.set()

        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def close(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    # ---------------- 对外 ----------------

    def set(self, line1=None, line2=None, level="info", hint=None, long=None, closable=None):
        resize = False
        style_changed = False
        with self._lock:
            if line1 is not None:
                self._line1 = line1
            if line2 is not None:
                self._line2 = line2
            if hint is not None:
                self._hint = hint
            if long is not None and bool(long) != self._long:
                self._long = bool(long)
                resize = True
            if closable is not None and bool(closable) != self._closable:
                self._closable = bool(closable)
                style_changed = True
            self._color = LEVEL_COLOR.get(level, LEVEL_COLOR["info"])
        if self.hwnd:
            if resize:
                self._resize(self._long)
            if style_changed:
                self._apply_closable(self._closable)
            user32.InvalidateRect(self.hwnd, None, True)

    def _apply_closable(self, on: bool):
        """✕ 要能点，就必须去掉 WS_EX_TRANSPARENT；普通态再加回去保持穿透。"""
        try:
            ex = _gwlp(self.hwnd, GWL_EXSTYLE)
            new = (ex & ~WS_EX_TRANSPARENT) if on else (ex | WS_EX_TRANSPARENT)
            if new != ex:
                _swlp(self.hwnd, GWL_EXSTYLE, new)
        except Exception:
            pass

    def _resize(self, long: bool):
        """普通态 86px 高，错误态 152px 高（第二行换成 3 行文字）。"""
        s = max(1.0, user32.GetDpiForSystem() / 96.0)
        w = int(self.W * s)
        h = int((self.H_LONG if long else self.H) * s)
        r = wt.RECT()
        user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0)
        x = r.right - w - int(16 * s)
        y = r.bottom - h - int(12 * s)
        user32.MoveWindow(self.hwnd, x, y, w, h, True)

    def status(self, text, level="run"):
        """只改第二行（业务回调直接用这个）。"""
        self.set(line2=text, level=level)

    # ---------------- 绘制 ----------------

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_PAINT:
                self._paint(hwnd)
                return 0
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_SETCURSOR and self._closable:
                if self._hover_close:
                    user32.SetCursor(user32.LoadCursorW(None, IDC_HAND))
                    return 1
            if msg == WM_LBUTTONDOWN and self._closable:
                x = lparam & 0xFFFF
                y = (lparam >> 16) & 0xFFFF
                if x >= 0x8000:
                    x -= 0x10000
                if y >= 0x8000:
                    y -= 0x10000
                r = self._close_rect
                if r and r[0] <= x <= r[2] and r[1] <= y <= r[3]:
                    self._on_close_clicked()
                    return 0
            if msg == 0x0200 and self._closable:      # WM_MOUSEMOVE：只为换手型光标
                x = lparam & 0xFFFF
                y = (lparam >> 16) & 0xFFFF
                r = self._close_rect
                hover = bool(r and r[0] <= x <= r[2] and r[1] <= y <= r[3])
                if hover != self._hover_close:
                    self._hover_close = hover
                    user32.InvalidateRect(hwnd, None, True)
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_close_clicked(self):
        """客户点了 ✕：先通知主流程收尾，再把自己销毁。"""
        cb = self.on_close
        if callable(cb):
            try:
                cb()
            except Exception:
                pass
        self.close()

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            rc = wt.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rc))
            user32.FillRect(hdc, ctypes.byref(rc), self._brush)

            s = max(1.0, user32.GetDpiForSystem() / 96.0)
            pad = int(14 * s)
            with self._lock:
                l1, l2, hint, col = self._line1, self._line2, self._hint, self._color
                long = self._long
                closable = self._closable

            # 第 1 行：标题（白、粗体）。可关闭时右边给 ✕ 让位
            title_r = rc.right - pad - (int(28 * s) if closable else 0)
            r1 = wt.RECT(pad, int(5 * s), title_r, int(27 * s))
            gdi32.SelectObject(hdc, self._font)
            gdi32.SetTextColor(hdc, 0xFFFFFF)
            gdi32.SetBkMode(hdc, 1)
            user32.DrawTextW(hdc, l1, -1, ctypes.byref(r1), DT_LEFT | DT_SINGLELINE | DT_VCENTER)

            # 右上角 ✕：点了才关，不自动消失
            if closable:
                bx1 = rc.right - int(9 * s)
                bx0 = bx1 - int(22 * s)
                self._close_rect = (bx0 - int(4 * s), int(1 * s), bx1 + int(3 * s), int(30 * s))
                dr = wt.RECT(*self._close_rect)
                gdi32.SelectObject(hdc, self._font)
                gdi32.SetTextColor(hdc, 0xFFFFFF if self._hover_close else 0x8C8C8C)
                user32.DrawTextW(hdc, "×", -1, ctypes.byref(dr),
                                 DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
            else:
                self._close_rect = None

            if long:
                # 错误态：第二行给 3 行高度，自动换行，完整显示错误原因
                if l2:
                    r2 = wt.RECT(pad, int(29 * s), rc.right - pad, int(118 * s))
                    gdi32.SelectObject(hdc, self._font_xs)
                    gdi32.SetTextColor(hdc, col)
                    user32.DrawTextW(hdc, l2, -1, ctypes.byref(r2),
                                     DT_LEFT | DT_WORDBREAK | DT_NOPREFIX)
                sep_y = 124
                hint_y0, hint_y1 = 126, 150
            else:
                # 第 2 行：当前阶段（彩色）
                if l2:
                    r2 = wt.RECT(pad, int(27 * s), rc.right - pad, int(49 * s))
                    gdi32.SelectObject(hdc, self._font_s)
                    gdi32.SetTextColor(hdc, col)
                    user32.DrawTextW(hdc, l2, -1, ctypes.byref(r2),
                                     DT_LEFT | DT_SINGLELINE | DT_VCENTER)
                sep_y = 55
                hint_y0, hint_y1 = 57, 81

            # 分隔线：把「阶段」和「怎么取消」分开，视觉上更醒
            sep = wt.RECT(pad, int(sep_y * s), rc.right - pad, int((sep_y + 1) * s))
            user32.FillRect(hdc, ctypes.byref(sep), self._brush_sep)

            # 第 3 行：常驻 ESC 提示（启动就在，取消/出错后换成对应文案）
            if hint:
                r3 = wt.RECT(pad, int(hint_y0 * s), rc.right - pad, int(hint_y1 * s))
                gdi32.SelectObject(hdc, self._font_xs)
                gdi32.SetTextColor(hdc, CLR_HINT)
                user32.DrawTextW(hdc, hint, -1, ctypes.byref(r3),
                                 DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))


_inst = None


def get() -> Toast:
    global _inst
    if _inst is None:
        _inst = Toast()
    return _inst
