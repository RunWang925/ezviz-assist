"""极简 Win32 原生控件封装（纯 ctypes，零第三方依赖）。

为什么不用 tkinter：
1. 本机开发环境 Python 3.13 不带 tkinter，而带 tkinter 的 3.14 又缺 cv2/numpy。
2. 打包成 exe 时 tkinter 要把整个 tcl/tk 目录塞进去（+8MB），启动多 100ms。
   客户机开机后要 8 秒内出提示条，这个开销不划算。
3. 后面的桌面提示条必须做成点击穿透（WS_EX_TRANSPARENT + WS_EX_LAYERED）的置顶层，
   tkinter 做不到，只能走 Win32。

只封装项目真正用到的：窗口、STATIC、EDIT、BUTTON（含复选框/单选）、消息循环。
"""
import ctypes
from ctypes import wintypes as wt

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---- 常量 ----
WS_CHILD, WS_VISIBLE, WS_TABSTOP, WS_BORDER = 0x40000000, 0x10000000, 0x00010000, 0x00800000
WS_CAPTION, WS_SYSMENU, WS_MINIMIZEBOX = 0x00C00000, 0x00080000, 0x00020000
WS_EX_CLIENTEDGE, WS_EX_TOPMOST, WS_EX_CONTROLPARENT = 0x00000200, 0x00000008, 0x00010000
# 注意：WS_GROUP 是 0x00020000。别写成 0x20 —— 在 BUTTON 类里 0x20 是 BS_LEFTTEXT，
# 会把复选框的方框挪到文字右边去（踩过，第一个复选框的框跑到了行尾）。
WS_GROUP = 0x00020000
ES_PASSWORD, ES_AUTOHSCROLL = 0x0020, 0x0080
BS_PUSHBUTTON, BS_DEFPUSHBUTTON = 0x0000, 0x0001
BS_AUTOCHECKBOX, BS_AUTORADIOBUTTON, BS_FLAT = 0x0003, 0x0009, 0x8000
SS_RIGHT, SS_ETCHEDHORZ = 0x00000002, 0x00000010
SS_ICON = 0x00000003
STM_SETICON, WM_SETICON = 0x0170, 0x0080
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x0010, 0x0040
ICON_SMALL, ICON_BIG = 0, 1
WM_SETFONT, WM_COMMAND, WM_CLOSE, WM_DESTROY, WM_ERASEBKGND = 0x0030, 0x0111, 0x0010, 0x0002, 0x0014
WM_CTLCOLORSTATIC, WM_CTLCOLOREDIT, WM_GETMINMAXINFO = 0x0138, 0x0133, 0x0024
BN_CLICKED = 0
BM_GETCHECK, BM_SETCHECK = 0x00F0, 0x00F1
BST_CHECKED = 1
SW_SHOW, SW_CENTER = 5, 3
IDC_ARROW = 32512
COLOR_WINDOW = 5
FW_NORMAL, FW_BOLD = 400, 700
DEFAULT_CHARSET, CLEARTYPE_QUALITY = 1, 5
TRANSPARENT = 1

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR),
    ]


user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = LRESULT
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.IsDialogMessageW.argtypes = [wt.HWND, ctypes.POINTER(wt.MSG)]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetDpiForSystem.restype = wt.UINT
# 下面这些如果不声明 argtypes，64 位下 HWND 会被截成 32 位，窗口直接创建失败
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.UpdateWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.LoadCursorW.restype = wt.HANDLE
user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
user32.AdjustWindowRectEx.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
gdi32.CreateFontW.restype = wt.HFONT
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]


def dpi_scale() -> float:
    try:
        return max(1.0, user32.GetDpiForSystem() / 96.0)
    except Exception:
        return 1.0


def make_font(px: int, bold=False, name="Microsoft YaHei UI") -> wt.HFONT:
    return gdi32.CreateFontW(
        -int(px), 0, 0, 0, FW_BOLD if bold else FW_NORMAL, 0, 0, 0,
        DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, name,
    )


def load_icon(path, size=32):
    """从 .ico 文件加载图标。LR_LOADFROMFILE 必须给，否则当成资源名找不到。"""
    try:
        user32.LoadImageW.restype = wt.HANDLE
        user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT,
                                      ctypes.c_int, ctypes.c_int, wt.UINT]
        return user32.LoadImageW(None, str(path), IMAGE_ICON, int(size), int(size),
                                 LR_LOADFROMFILE)
    except Exception:
        return None


def set_window_icon(hwnd, ico_path):
    """把图标挂到窗口标题栏 / 任务栏。大小图标分开给，任务栏才清晰。"""
    for size, which in ((16, ICON_SMALL), (32, ICON_BIG), (256, ICON_BIG)):
        hi = load_icon(ico_path, size)
        if hi:
            user32.SendMessageW(hwnd, WM_SETICON, which, hi)


class Win32Window:
    """一个顶层窗口 + 一堆子控件 + 消息循环。

    控件 id 由 add_* 自动分配，事件回调通过 on_command(ctl_id) 或在 add_* 时传 cmd 指定。
    """

    _cls_seq = 0

    def __init__(self, title, width, height, center=True, topmost=False):
        self.s = dpi_scale()
        self.W, self.H = int(width * self.s), int(height * self.s)
        self.controls = {}
        self._handlers = {}
        self._next_id = 1000
        self.exit_code = 0
        self.hwnd = None
        # 右上角 ✕ / Alt+F4 走的回调。设了它，关窗口前先问一遍（首次运行没填账号密码
        # 时不能默默退出）；回调自己调 close() 才真的关。
        self.on_close = None
        self._font = make_font(int(13 * self.s))
        self._font_bold = make_font(int(19 * self.s), bold=True)
        self._font_small = make_font(int(12 * self.s))
        self._brush_white = gdi32.CreateSolidBrush(0xFFFFFF)

        hinst = kernel32.GetModuleHandleW(None)
        Win32Window._cls_seq += 1
        cls = f"WBUI{Win32Window._cls_seq}"

        self._proc = WNDPROC(self._wndproc)
        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        wc.hbrBackground = self._brush_white
        wc.lpszClassName = cls
        user32.RegisterClassW(ctypes.byref(wc))
        self._cls = cls
        self._hinst = hinst

        ex = WS_EX_CONTROLPARENT | (WS_EX_TOPMOST if topmost else 0)
        style = WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX

        # 把「客户区尺寸」换成「窗口外框尺寸」——不换算的话标题栏会吃掉 30 多像素
        r = wt.RECT(0, 0, self.W, self.H)
        try:
            user32.AdjustWindowRectExForDpi(ctypes.byref(r), style, False, ex, int(96 * self.s))
        except AttributeError:
            user32.AdjustWindowRectEx(ctypes.byref(r), style, False, ex)
        win_w, win_h = r.right - r.left, r.bottom - r.top

        x = y = 0
        if center:
            sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
            x = (sw - win_w) // 2
            y = max(0, (sh - win_h) // 2 - int(40 * self.s))

        self.hwnd = user32.CreateWindowExW(
            ex, cls, title, style, x, y, win_w, win_h, None, None, hinst, None
        )
        self._title = title

    # ---------------- 控件 ----------------

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _mk(self, cls, text, x, y, w, h, style, ex=0, ctl_id=0, font=None):
        hwnd = user32.CreateWindowExW(
            ex, cls, text, WS_CHILD | WS_VISIBLE | style,
            int(x * self.s), int(y * self.s), int(w * self.s), int(h * self.s),
            self.hwnd, wt.HMENU(ctl_id), self._hinst, None,
        )
        user32.SendMessageW(hwnd, WM_SETFONT, (font or self._font), 1)
        return hwnd

    def add_title(self, text, x, y, w, h=24, size=None):
        h = self._mk("STATIC", text, x, y, w, h, 0, font=self._font_bold)
        return h

    def add_label(self, text, x, y, w, h=20, right=False, small=False, color=None):
        st = SS_RIGHT if right else 0
        f = self._font_small if small else None
        return self._mk("STATIC", text, x, y, w, h, st, font=f)

    def add_line(self, x, y, w):
        return self._mk("STATIC", "", x, y, w, 2, SS_ETCHEDHORZ)

    def add_progress(self, x, y, w, h=10):
        """进度条（comctl32 的 PROGRESS_CLASS，Win7 起系统自带，不需要额外运行库）。"""
        return self._mk("msctls_progress32", "", x, y, w, h, 0)

    def set_progress(self, hwnd, percent):
        """0~100。安装解压时靠它告诉客户「还在动」，不然大文件展开像卡死。"""
        if not hwnd:
            return
        PBM_SETPOS = 0x0402
        user32.SendMessageW(hwnd, PBM_SETPOS, int(max(0, min(100, percent))), 0)

    def add_icon(self, ico_path, x, y, size=44):
        """窗口里画一个图标（左上角品牌位）。"""
        h = self._mk("STATIC", "", x, y, size, size, SS_ICON)
        hi = load_icon(ico_path, int(size * self.s))
        if hi:
            user32.SendMessageW(h, STM_SETICON, hi, 0)
        return h

    def set_icon(self, ico_path):
        set_window_icon(self.hwnd, ico_path)

    def enable(self, hwnd, on=True):
        user32.EnableWindow(hwnd, 1 if on else 0)

    def set_visible(self, hwnd, on=True):
        user32.ShowWindow(hwnd, SW_SHOW if on else 0)

    def add_edit(self, x, y, w, h, value="", password=False, readonly=False):
        cid = self._new_id()
        st = ES_AUTOHSCROLL | WS_TABSTOP | ES_PASSWORD if password else ES_AUTOHSCROLL | WS_TABSTOP
        if readonly:
            st |= 0x0800  # ES_READONLY
        hwnd = self._mk("EDIT", value, x, y, w, h, st, ex=WS_EX_CLIENTEDGE, ctl_id=cid)
        self.controls[cid] = hwnd
        return hwnd

    def add_button(self, text, x, y, w, h, cmd=None, default=False, flat=False):
        cid = self._new_id()
        st = (BS_DEFPUSHBUTTON if default else BS_PUSHBUTTON) | WS_TABSTOP
        if flat:
            st |= BS_FLAT
        hwnd = self._mk("BUTTON", text, x, y, w, h, st, ctl_id=cid)
        self.controls[cid] = hwnd
        if cmd:
            self._handlers[cid] = cmd
        return hwnd

    def add_check(self, text, x, y, w, h, checked=False, cmd=None, group_start=False):
        cid = self._new_id()
        st = BS_AUTOCHECKBOX | WS_TABSTOP | (WS_GROUP if group_start else 0)
        hwnd = self._mk("BUTTON", text, x, y, w, h, st, ctl_id=cid)
        self.controls[cid] = hwnd
        if checked:
            user32.SendMessageW(hwnd, BM_SETCHECK, BST_CHECKED, 0)
        if cmd:
            self._handlers[cid] = cmd
        return hwnd

    def add_radio(self, text, x, y, w, h, checked=False, group_start=False):
        cid = self._new_id()
        st = BS_AUTORADIOBUTTON | WS_TABSTOP | (WS_GROUP if group_start else 0)
        hwnd = self._mk("BUTTON", text, x, y, w, h, st, ctl_id=cid)
        self.controls[cid] = hwnd
        if checked:
            user32.SendMessageW(hwnd, BM_SETCHECK, BST_CHECKED, 0)
        return hwnd

    # ---------------- 值 ----------------

    def get_text(self, hwnd) -> str:
        n = user32.GetWindowTextLengthW(hwnd) + 2
        buf = ctypes.create_unicode_buffer(n)
        user32.GetWindowTextW(hwnd, buf, n)
        return buf.value

    def set_text(self, hwnd, text):
        user32.SetWindowTextW(hwnd, text)

    def is_checked(self, hwnd) -> bool:
        return user32.SendMessageW(hwnd, BM_GETCHECK, 0, 0) == BST_CHECKED

    def check(self, hwnd):
        user32.SendMessageW(hwnd, BM_SETCHECK, BST_CHECKED, 0)

    def uncheck(self, hwnd):
        user32.SendMessageW(hwnd, BM_SETCHECK, 0, 0)

    # ---------------- 消息 ----------------

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_COMMAND:
                cid = wparam & 0xFFFF
                code = (wparam >> 16) & 0xFFFF
                if code == BN_CLICKED and cid in self._handlers:
                    self._handlers[cid]()
                    return 0
            elif msg == WM_CTLCOLORSTATIC or msg == WM_CTLCOLOREDIT:
                gdi32.SetBkMode(wparam, TRANSPARENT)
                return self._brush_white
            elif msg == WM_CLOSE:
                if self.on_close is not None:
                    try:
                        self.on_close()      # 由回调决定关还是不关
                    except Exception:
                        self.close(0)
                    return 0
                self.close(0)
                return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def close(self, code=0):
        self.exit_code = code
        user32.DestroyWindow(self.hwnd)

    def show(self):
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.UpdateWindow(self.hwnd)
        user32.SetForegroundWindow(self.hwnd)

    def run(self) -> int:
        """显示并进入消息循环，返回 close() 传入的退出码。"""
        self.show()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if not user32.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        return self.exit_code


# ---------------- 消息框 ----------------
MB_OK, MB_YESNO = 0x0, 0x4
MB_ICONWARNING, MB_ICONERROR, MB_ICONQUESTION, MB_ICONINFO = 0x30, 0x10, 0x20, 0x40
MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
IDYES, IDOK = 6, 1


def msgbox(text, title="提示", flags=MB_OK | MB_ICONINFO | MB_TOPMOST, parent=None):
    user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
    return int(user32.MessageBoxW(parent, text, title, flags))
