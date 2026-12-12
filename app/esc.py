"""ESC 取消监控（全局、单击、立即生效）。

已与用户确认的规则：
1. 从助手进程启动到流程结束，任意时刻按 ESC 都取消本次自动流程。
2. 不设长按 / 双击门槛，不判断误触。
3. 只在两次点击之间的空隙检查，绝不在鼠标按下与抬起之间中断
   （否则会留下没抬起的键，整机失去输入能力）。
4. 不拦截按键：客户端照常收到 ESC。全屏时客户端自己会退出全屏并停止轮巡，
   正好符合取消后的收尾需求。

GetAsyncKeyState 的两个位都必须看：
  0x8000 = 当前正按住
  0x0001 = 自上次查询以来按下过（能捕获 <50ms 的快速点按）
"""
import ctypes
import threading
import time

VK_ESCAPE = 0x1B
_USER32 = ctypes.windll.user32


class Cancelled(Exception):
    """用户按 ESC 取消了本次流程。"""


class EscMonitor:
    def __init__(self, poll_ms=50):
        self.poll_ms = poll_ms
        self._event = threading.Event()
        self._thread = None
        self._stop = False
        # 按键被捕获的精确时刻（time.time()），用于量测响应延迟
        self.t_cancel = 0.0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop = False
        self._thread = threading.Thread(target=self._loop, daemon=True, name="esc-monitor")
        self._thread.start()

    def _loop(self):
        while not self._stop:
            try:
                st = _USER32.GetAsyncKeyState(VK_ESCAPE)
            except Exception:
                return
            if st & 0x8001:  # 0x8000 | 0x0001
                self.t_cancel = time.time()
                self._event.set()
                return
            time.sleep(self.poll_ms / 1000.0)

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self):
        """流程中随时调用；已取消则抛 Cancelled。"""
        if self._event.is_set():
            raise Cancelled()

    def wait(self, seconds: float) -> bool:
        """可取消等待。返回 True=被取消，False=正常等完。"""
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            if self._event.is_set():
                return True
            time.sleep(min(0.05, max(0.0, end - time.time())))
        return self._event.is_set()

    def sleep(self, seconds: float):
        """可取消等待；被取消直接抛 Cancelled。"""
        if self.wait(seconds):
            raise Cancelled()

    def stop(self):
        self._stop = True

    def reset(self):
        """清掉「已取消」状态，重新开始监听（用户改完设置想再跑一次时用）。"""
        self._stop = True
        time.sleep(0.06)
        self._event.clear()
        self.t_cancel = 0.0
        self._stop = False
        self._thread = None
        self.start()


# 全局单例：整个程序只有一个 ESC 观察者，避免多处重复查询把 0x0001 位“读掉”
_monitor = EscMonitor()


def start() -> EscMonitor:
    _monitor.start()
    return _monitor


def get() -> EscMonitor:
    return _monitor
