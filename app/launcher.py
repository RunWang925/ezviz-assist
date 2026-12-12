"""启动段：等系统就绪 → 查重 → 拉起客户端 → 等窗口出现。

时序（2026-12-12 与用户确认，全部可配）：
  T+0    用户登录 Windows
  T+8s   计划任务触发助手（startup_delay），提示条立刻出现
  T+8s~  每 0.5s 检查「桌面就绪」，就绪就立刻启动客户端
         典型开机 9~11s 就绪，13s 左右客户端在启动
  就绪后  用 WMI 拉起客户端（脱离助手进程树，助手退出不会带走它）
  90s 内  等 Qt 窗口出现
"""
import ctypes
import os
import time
from ctypes import wintypes as wt

import psutil

from . import esc as escmod
from . import winapi
from .logger import get_logger

user32 = ctypes.windll.user32


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
kernel32 = ctypes.windll.kernel32
kernel32.GetTickCount64.restype = ctypes.c_ulonglong


class LaunchError(RuntimeError):
    pass


def last_input_idle_ms() -> int:
    """距最后一次键鼠输入过了多少毫秒。防开机时有人在动鼠标被我们抢。"""
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 999999
    now = kernel32.GetTickCount64() & 0xFFFFFFFF
    return int((now - li.dwTime) & 0xFFFFFFFF)


def desktop_ready(cfg) -> bool:
    """四条全过才叫「系统就绪」。任何一条不过都只多等半秒，不阻塞。"""
    if not win32gui_FindWindow_tray():
        return False
    w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    if w < 1024 or h < 720:
        return False  # 分辨率还在过渡态
    if last_input_idle_ms() < int(cfg.get("input_idle_ms", 1500)):
        return False  # 有人在操作，让一下
    return True


def win32gui_FindWindow_tray() -> bool:
    import win32gui
    return bool(win32gui.FindWindow("Shell_TrayWnd", None))


def wait_desktop_ready(cfg, esc, log, status=None) -> bool:
    """返回 True=就绪；False=超时（超时也继续，硬启客户端）。"""
    timeout = float(cfg.get("ready_timeout", 45))
    poll = max(0.1, int(cfg.get("ready_poll_ms", 500)) / 1000.0)
    t0 = time.time()
    while time.time() - t0 < timeout:
        esc.check()
        if desktop_ready(cfg):
            log.info(f"系统就绪（等了 {time.time() - t0:.1f}s）")
            return True
        if status:
            status(f"正在等待系统就绪 · {int(time.time() - t0)}s")
        esc.sleep(poll)
    log.warning(f"等 {timeout:.0f}s 系统仍未完全就绪，强行继续")
    return False


# ---------------- 客户端进程 ----------------

def find_client_pid():
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() == "esezvizclient.exe":
                return p.pid
        except Exception:
            continue
    return None


def _kill(pid, wait=10.0):
    try:
        p = psutil.Process(pid)
        p.kill()
        p.wait(timeout=wait)
        return True
    except Exception:
        return False


def wait_any_window(pid, timeout, esc):
    """等登录窗或主窗出现。返回 (kind, hwnd, rect) 或 None。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        esc.check()
        mw = winapi.find_main_window()
        if mw:
            return ("main", mw[0], mw[1])
        lw = winapi.find_login_window()
        if lw:
            return ("login", lw[0], lw[1])
        esc.sleep(0.6)
    return None


def ensure_client(cfg, esc, log, status=None):
    """先查再启。返回 (pid, launched_by_us)。

    已经在跑就不重启 —— 客户机可能有人自己双击开过，杀掉会显得很粗暴。
    """
    exe = cfg.get("client_exe", "")
    if not os.path.isfile(exe):
        raise LaunchError(f"客户端不存在：{exe}\n请检查安装路径，或重新安装客户端。")

    pid = find_client_pid()
    if pid:
        log.info(f"客户端已在运行 pid={pid}，直接接管")
        if status:
            status("客户端已在运行，正在接管")
        got = wait_any_window(pid, 60, esc)
        if got:
            return pid, False
        log.warning(f"pid={pid} 有进程但 {60}s 没窗口，判定僵尸进程，杀掉重来")
        _kill(pid)
        esc.sleep(1.0)

    if status:
        status("正在启动客户端…")
    log.info(f"启动客户端 {exe}")
    ok = winapi.launch_via_wmi(exe)
    if not ok:
        raise LaunchError(f"启动客户端失败：{exe}")

    # 等进程出现
    pid = None
    t0 = time.time()
    while time.time() - t0 < 15:
        esc.check()
        pid = find_client_pid()
        if pid:
            break
        esc.sleep(0.4)
    if not pid:
        raise LaunchError("已发出启动命令，但 15s 内没看到客户端进程")
    log.info(f"客户端进程已起来 pid={pid}")
    return pid, True


def wait_client_ui(cfg, esc, log, status=None, timeout=None):
    """等客户端界面可用。返回 ("login", hwnd, rect) 或 ("main", hwnd, rect)。"""
    timeout = timeout or float(cfg.get("launch_timeout", 90))
    t0 = time.time()
    while time.time() - t0 < timeout:
        esc.check()
        mw = winapi.find_main_window()
        if mw:
            log.info(f"主界面已出现 {mw[1]}")
            return ("main", mw[0], mw[1])
        lw = winapi.find_login_window()
        if lw:
            log.info(f"登录窗口已出现 {lw[1]}")
            return ("login", lw[0], lw[1])
        if status:
            status(f"等待客户端界面 · {int(time.time() - t0)}s")
        esc.sleep(0.6)
    raise LaunchError(f"客户端 {timeout:.0f}s 内没出现可用窗口")


def ensure_version(cfg, log):
    """版本校验：只记录，不阻断。升级后坐标可能漂，所以要留痕。"""
    exe = cfg.get("client_exe", "")
    want = cfg.get("client_version", "")
    got = winapi.file_version(exe)
    if want and got and got != want:
        log.warning(f"客户端版本 {got} ≠ 预期 {want}，坐标可能已变化，留意后续步骤")
    else:
        log.info(f"客户端版本 {got or '未知'}")
    return got
