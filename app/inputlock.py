"""执行期间锁住键鼠：吞掉人工输入，只放行 ESC 和我们自己注入的事件。

用户需求（2026-12-12 明确）：脚本跑的时候把鼠标键盘锁住，除非报错或按 ESC 才解除。

为什么不用 `BlockInput`：
1. 它要管理员权限，标准用户账户下直接失败；
2. 它把**所有**输入挡在系统层，连我们自己的 `GetAsyncKeyState` 也读不到 ——
   ESC 取消就永远检测不出来了，等于把用户真锁死；
3. 进程若被强杀，输入可能一直被封，那是最坏的事故。
   （微软文档只承诺「调用的那个线程负责解除」，并不保证进程死亡后一定恢复。）

改用低级钩子 `WH_KEYBOARD_LL` / `WH_MOUSE_LL`：
· 钩子活在**本进程内**，进程一消失钩子立刻失效，输入自动恢复 —— 绝不会永久锁死；
· 回调里按 `dwExtraInfo` 区分「人操作的」和「我们注入的」，我们的点击/按键照常通过；
· ESC 单独放行，让 `esc` 模块能读到并触发取消；
· 不需要管理员权限。

兜底：`max_hold` 秒后自动放行（默认 20 分钟，每个阶段开始时 `kick()` 续期）。
万一主流程卡在某处不动了，用户最多等 20 分钟就能拿回鼠标，不用重启电脑。
"""
import ctypes
import threading
import time

from app.hid import EXTRA_INFO as MAGIC      # 与 hid 里注入事件用的标记保持同一个值
from app.logger import get_logger

# 我们注入的事件带的标记。mouse_event / keybd_event 的 dwExtraInfo 参数写这个值，
# 钩子看到它就放行；人操作的事件这个字段是 0（或驱动自定义值），一律吞掉。

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
VK_ESCAPE = 0x1B

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                               ctypes.c_size_t, ctypes.c_ssize_t)


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT),
                ("mouseData", ctypes.c_ulong),
                ("flags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", ctypes.c_ulong),
                ("scanCode", ctypes.c_ulong),
                ("flags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p),
                ("message", ctypes.c_uint),
                ("wParam", ctypes.c_size_t),
                ("lParam", ctypes.c_ssize_t),
                ("time", ctypes.c_ulong),
                ("pt", POINT),
                ("lPrivate", ctypes.c_ulong)]


_user32.SetWindowsHookExW.restype = ctypes.c_void_p
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC,
                                      ctypes.c_void_p, ctypes.c_uint]
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_size_t, ctypes.c_ssize_t]
_user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
_user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), ctypes.c_void_p,
                                 ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
_kernel32.GetModuleHandleW.restype = ctypes.c_void_p


class InputLock:
    """一个进程内只用一个实例；在交互阶段 start，阶段结束 stop。"""

    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self._active = False
        self._swallowed_kb = 0
        self._swallowed_mouse = 0
        self._deadline = 0.0
        self._max_hold = 1200.0
        self._mouse_hook = None
        self._kbd_hook = None
        self._proc_mouse = None
        self._proc_kbd = None
        self._log = None

    # ---------- 对外 ----------

    @property
    def active(self) -> bool:
        return self._active

    def start(self, max_hold=1200.0, log=None):
        """开始吞输入。返回是否真的装上了钩子。"""
        if self._active:
            self.kick()
            return True
        if self._thread and self._thread.is_alive():
            return True
        self._log = log or get_logger()
        self._max_hold = float(max_hold)
        self._deadline = time.time() + self._max_hold
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="input-lock")
        self._thread.start()
        for _ in range(60):                      # 最多等 1.2s 让钩子装好
            if self._active:
                break
            time.sleep(0.02)
        return self._active

    def kick(self):
        """每个阶段开始时调用，续期。防止长流程被 max_hold 误放行。"""
        self._deadline = time.time() + self._max_hold

    def stop(self):
        """解除锁定。重复调用安全。"""
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._unhook()
        if self._active:
            self._active = False
            try:
                self._log.info(f"键鼠已解锁（锁定期间拦下 键盘 {self._swallowed_kb} 次 / "
                               f"鼠标 {self._swallowed_mouse} 次）")
            except Exception:
                pass

    # ---------- 钩子线程 ----------

    def _run(self):
        try:
            self._proc_kbd = _HOOKPROC(self._on_key)
            self._proc_mouse = _HOOKPROC(self._on_mouse)
            hmod = _kernel32.GetModuleHandleW(None)
            self._kbd_hook = _user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._proc_kbd, hmod, 0)
            self._mouse_hook = _user32.SetWindowsHookExW(
                WH_MOUSE_LL, self._proc_mouse, hmod, 0)
            if not self._kbd_hook or not self._mouse_hook:
                err = ctypes.get_last_error()
                try:
                    self._log.warning(f"键鼠锁定没装上（钩子注册失败，错误码 {err}），"
                                      f"本次不锁，靠点击落点校验吸收干扰")
                except Exception:
                    pass
                self._unhook()
                return
            self._active = True
            try:
                self._log.info("键鼠已锁定（ESC 可随时解除）")
            except Exception:
                pass

            msg = MSG()
            while not self._stop.is_set():
                # LL 钩子的回调是在**装钩子的线程**处理消息时被调用的，
                # 所以这里必须有消息泵，否则回调永远不会触发。
                handled = False
                for _ in range(20):
                    if not _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                        break
                    _user32.TranslateMessage(ctypes.byref(msg))
                    _user32.DispatchMessageW(ctypes.byref(msg))
                    handled = True
                if time.time() > self._deadline:
                    try:
                        self._log.warning(f"锁定超过 {int(self._max_hold)}s 仍未结束，"
                                          f"自动放行（防止把用户锁死）")
                    except Exception:
                        pass
                    break
                if not handled:
                    time.sleep(0.01)
        finally:
            self._unhook()
            self._active = False

    def _unhook(self):
        for attr in ("_kbd_hook", "_mouse_hook"):
            h = getattr(self, attr, None)
            if h:
                try:
                    _user32.UnhookWindowsHookEx(h)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _pass(self, nCode, wParam, lParam):
        return _user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _on_key(self, nCode, wParam, lParam):
        if nCode < 0:
            return self._pass(nCode, wParam, lParam)
        try:
            kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            extra = int(kb.dwExtraInfo) & 0xFFFFFFFF
            if extra == MAGIC:                 # 我们自己注入的按键
                return self._pass(nCode, wParam, lParam)
            if int(kb.vkCode) == VK_ESCAPE:    # ESC 放行，让 esc 模块能取消
                return self._pass(nCode, wParam, lParam)
            self._swallowed_kb += 1
            return 1                           # 吞掉
        except Exception:
            return self._pass(nCode, wParam, lParam)

    def _on_mouse(self, nCode, wParam, lParam):
        if nCode < 0:
            return self._pass(nCode, wParam, lParam)
        try:
            ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            extra = int(ms.dwExtraInfo) & 0xFFFFFFFF
            if extra == MAGIC:                 # 我们自己的点击/移动
                return self._pass(nCode, wParam, lParam)
            self._swallowed_mouse += 1
            return 1                           # 吞掉：光标不动、点击无效
        except Exception:
            return self._pass(nCode, wParam, lParam)


_lock = InputLock()

# 任何一处调用 hid.release_all()（报错、ESC、退出）都会顺带解锁，
# 不会出现「已经报错了但鼠标还锁着」。
try:
    import app.hid as _hid
    _hid.on_release(_lock.stop)
except Exception:
    pass


def start(max_hold=1200.0, log=None) -> bool:
    return _lock.start(max_hold=max_hold, log=log)


def kick():
    _lock.kick()


def stop():
    _lock.stop()


def active() -> bool:
    return _lock.active


def get() -> InputLock:
    return _lock
