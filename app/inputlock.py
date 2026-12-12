"""执行期间只锁鼠标：吞掉人工鼠标输入，键盘完全不动。

用户需求（2026-12-12 二次修订，覆盖第一版「键鼠全锁」）：
    只需要锁定鼠标。从运行到结束不超过 3 分钟，单次锁定最长 3 分钟（用户 17:40 定：5 分钟太长）。
    键盘可以正常动 —— 任务管理器能打开、能用键盘操作。
    提示条下面要写明「鼠标不能动是防误触，需要鼠标请按 ESC」。

为什么只锁鼠标（第一版锁键盘的三个坑）：
1. 键盘被吞 = 任务管理器按不出来。程序真卡住时，客户连「结束进程」都做不到，
   只能长按电源键，这是现场事故级的问题；
2. 键盘被吞 = Alt+Tab / Win 键 / 输入法全失效，客户会以为整机死机；
3. 键盘被吞并不带来额外收益 —— 我们唯一的键盘用途是「粘贴账号密码」，
   而那是程序自己注入的事件（带 EXTRA_INFO 标记，钩子本来就会放行）。

为什么不用 `BlockInput`：
1. 它要管理员权限，标准用户账户下直接失败；
2. 它把**所有**输入挡在系统层，连我们自己的 `GetAsyncKeyState` 也读不到 ——
   ESC 解锁就永远检测不出来了，等于把用户真锁死；
3. 进程若被强杀，输入可能一直被封，那是最坏的事故。

改用低级鼠标钩子 `WH_MOUSE_LL`：
· 钩子活在**本进程内**，进程一消失钩子立刻失效，鼠标自动恢复 —— 绝不会永久锁死；
· 回调里按 `dwExtraInfo` 区分「人操作的」和「我们注入的」，我们自己的移动/点击照常通过；
· 不需要管理员权限；
· 键盘完全不碰，ESC 必然能传到系统，`esc` 模块读得到。

三层兜底（任何一层都能把鼠标还回去）：
1. **ESC**：用户按一下就解锁 + 取消本次流程（键盘没被锁，一定收得到）；
2. **阶段续期 + 硬上限**：`kick()` 只续到 `hard_cap` 为止，从 start 起算最多锁
   `lock_hard_cap`（默认 180s = 3 分钟），到点无条件放行，kick 多少次都突破不了；
3. **异常/退出**：`hid.release_all()` 挂着 on_release 钩子，报错、取消、进程退出
   任何一条路径都会解锁。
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

DEFAULT_MAX_HOLD = 180.0      # 单次锁定最长 180s（3 分钟）
DEFAULT_HARD_CAP = 180.0      # 整场锁定会话的绝对上限，kick 也突破不了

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
        self._deadline = 0.0        # 阶段续期后的到期时刻
        self._hard_deadline = 0.0   # 本次会话的绝对到期时刻（kick 不可越过）
        self._max_hold = DEFAULT_MAX_HOLD
        self._hard_cap = DEFAULT_HARD_CAP
        self._block_kb = False      # 默认只锁鼠标；True 才额外装键盘钩子
        self._mouse_hook = None
        self._kbd_hook = None
        self._proc_mouse = None
        self._proc_kbd = None
        self._log = None

    # ---------- 对外 ----------

    @property
    def active(self) -> bool:
        return self._active

    @property
    def keyboard_locked(self) -> bool:
        return bool(self._kbd_hook)

    def start(self, max_hold=DEFAULT_MAX_HOLD, hard_cap=None,
              log=None, block_keyboard=False):
        """开始吞鼠标。返回是否真的装上了钩子。

        max_hold      阶段续期窗口（kick 后重新计时这么久）
        hard_cap      本次会话绝对上限，从 start 起算，默认 = max_hold
        block_keyboard 默认 False：键盘一律不碰
        """
        if self._active:
            self.kick()
            return True
        if self._thread and self._thread.is_alive():
            # 上一轮线程正在退，给它一点时间再起新的，避免钩子重复注册
            self._thread.join(timeout=1.5)
        self._log = log or get_logger()
        self._max_hold = max(1.0, float(max_hold))
        cap = float(hard_cap) if hard_cap else self._max_hold
        self._hard_cap = max(1.0, cap)
        self._hard_deadline = time.time() + self._hard_cap
        self._deadline = min(time.time() + self._max_hold, self._hard_deadline)
        self._block_kb = bool(block_keyboard)
        self._swallowed_kb = 0
        self._swallowed_mouse = 0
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
        """每个阶段开始时调用，续期。但绝不超过 hard_cap —— 硬上限才是真兜底。"""
        self._deadline = min(time.time() + self._max_hold, self._hard_deadline)

    def stop(self):
        """解除锁定。重复调用安全。"""
        was = self._active or bool(self._mouse_hook)
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._unhook()
        self._active = False
        if was:
            try:
                self._log.info(f"鼠标已解锁（锁定期间拦下 {self._swallowed_mouse} 次人工鼠标事件）")
            except Exception:
                pass

    # ---------- 钩子线程 ----------

    def _run(self):
        try:
            self._proc_mouse = _HOOKPROC(self._on_mouse)
            hmod = _kernel32.GetModuleHandleW(None)
            self._mouse_hook = _user32.SetWindowsHookExW(
                WH_MOUSE_LL, self._proc_mouse, hmod, 0)
            if not self._mouse_hook:
                err = ctypes.get_last_error()
                try:
                    self._log.warning(f"鼠标锁定没装上（钩子注册失败，错误码 {err}），"
                                      f"本次不锁，靠点击落点校验吸收干扰")
                except Exception:
                    pass
                self._unhook()
                return
            # 可选：只有配置显式要求时才额外锁键盘（默认关，见模块头注释）
            if self._block_kb:
                self._proc_kbd = _HOOKPROC(self._on_key)
                self._kbd_hook = _user32.SetWindowsHookExW(
                    WH_KEYBOARD_LL, self._proc_kbd, hmod, 0)
                if not self._kbd_hook:
                    try:
                        self._log.warning("键盘钩子没装上，本次只锁鼠标（不影响流程）")
                    except Exception:
                        pass
            self._active = True
            try:
                scope = "鼠标+键盘" if self._kbd_hook else "鼠标"
                self._log.info(f"{scope}已锁定（键盘{'不可用' if self._kbd_hook else '不受影响'}，"
                               f"ESC 解锁；最长 {int(self._hard_deadline - time.time())}s 后自动放行）")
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
                now = time.time()
                if now > self._deadline:
                    if now >= self._hard_deadline:
                        why = f"鼠标锁定已到 {self._hard_cap:.0f}s 硬上限"
                    else:
                        why = f"鼠标锁定超过 {self._max_hold:.0f}s 未结束"
                    try:
                        self._log.warning(f"{why}，自动放行鼠标（防止把用户锁死）")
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
        """只在 block_keyboard=True 时才会挂上；默认这条路径不存在。"""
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


def start(max_hold=DEFAULT_MAX_HOLD, hard_cap=None, log=None,
          block_keyboard=False) -> bool:
    return _lock.start(max_hold=max_hold, hard_cap=hard_cap, log=log,
                       block_keyboard=block_keyboard)


def kick():
    _lock.kick()


def stop():
    _lock.stop()


def active() -> bool:
    return _lock.active


def keyboard_locked() -> bool:
    return _lock.keyboard_locked


def get() -> InputLock:
    return _lock
