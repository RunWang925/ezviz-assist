"""Windows 层：DPI、进程启动(WMI)、窗口查找、前台切换、版本读取。"""
import ctypes
import os
import subprocess
import time

import win32api
import win32con
import win32gui
import win32process

USER32 = ctypes.windll.user32


def ensure_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            USER32.SetProcessDPIAware()
        except Exception:
            pass


ensure_dpi_aware()


# ---------------- 进程 ----------------

def is_process_running(exe_name="ESEzvizClient.exe") -> bool:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/NH"],
            creationflags=0x08000000, stderr=subprocess.DEVNULL,
        ).decode("mbcs", "ignore")
        return exe_name.lower() in out.lower()
    except Exception:
        return False


def launch_via_wmi(exe_path: str, args: str = "") -> bool:
    """用 WMI Win32_Process.Create 启动，脱离当前进程树（父进程退出不会被回收）。

    ExecMethod 不能传 CommandLine= 关键字（pywin32 的签名是
    (object_path, method, in_params, path, flags, ctx)），必须自己构造
    InParameters 实例后按位置传进去。之前那种关键字写法会抛 TypeError，
    然后悄悄落到 subprocess 兜底 —— 表面能启动，实际父进程就是助手本身，
    助手退出时客户端可能被 Job Object 一起回收。客户机上这会是真故障。
    """
    if not os.path.exists(exe_path):
        return False
    workdir = os.path.dirname(exe_path)
    cmd = f'"{exe_path}"'
    if args:
        cmd += " " + args
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
        svc = locator.ConnectServer(".", "root\\cimv2")
        svc.Security_.ImpersonationLevel = 3
        svc.Security_.AuthenticationLevel = 2
        cls = svc.Get("Win32_Process")
        in_params = cls.Methods_("Create").InParameters.SpawnInstance_()
        in_params.Properties_.Item("CommandLine").Value = cmd
        in_params.Properties_.Item("CurrentDirectory").Value = workdir
        res = svc.ExecMethod("Win32_Process", "Create", in_params)
        rc = int(res.ReturnValue)
        if rc != 0:
            raise OSError(f"WMI Create 返回 {rc}")
        return True
    except Exception:
        # 兜底：DETACHED_PROCESS，尽量脱离父进程
        try:
            subprocess.Popen([exe_path], cwd=workdir, close_fds=True,
                             creationflags=0x00000008 | 0x00000200)  # DETACHED | NEW_PROCESS_GROUP
            return True
        except Exception:
            return False


def file_version(path: str) -> str:
    try:
        info = win32api.GetFileVersionInfo(path, "\\")
        ms, ls = info["FileVersionMS"], info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return ""


# ---------------- 窗口 ----------------

def enum_windows(cls: str = None):
    out = []

    def cb(h, _):
        if not win32gui.IsWindowVisible(h):
            return
        c = win32gui.GetClassName(h)
        if cls and c != cls:
            return
        r = win32gui.GetWindowRect(h)
        out.append((h, c, win32gui.GetWindowText(h), r, r[2] - r[0], r[3] - r[1]))

    win32gui.EnumWindows(cb, None)
    return out


def find_login_window():
    """登录窗口：Qt5QWindow，约 320x502（窄小），且进程是 ESEzvizClient。"""
    best = None
    for h, c, t, r, w, hh in enum_windows():
        if c != "Qt5QWindow":
            continue
        if not (260 <= w <= 420 and 420 <= hh <= 600):
            continue
        if not _is_client_pid(h):
            continue
        best = (h, r)
    return best


def find_main_window():
    """主窗口：Qt5QWindowIcon，宽>=1000 高>=600（真正渲染 UI 的那个）。"""
    cands = []
    for h, c, t, r, w, hh in enum_windows():
        if c != "Qt5QWindowIcon":
            continue
        if w < 1000 or hh < 600:
            continue
        if not _is_client_pid(h):
            continue
        cands.append((h, r, w * hh))
    if not cands:
        return None
    cands.sort(key=lambda x: x[2], reverse=True)
    return (cands[0][0], cands[0][1])


def _is_client_pid(hwnd) -> bool:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        h = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        try:
            name = win32process.GetModuleFileNameEx(h, 0)
        finally:
            win32api.CloseHandle(h)
        return "esezvizclient" in name.lower()
    except Exception:
        return False


def _same_owner(win_a, win_b) -> bool:
    """两个窗口是否属于同一个进程（Qt 客户端有多个顶层 hwnd）。"""
    if not win_a or not win_b:
        return False
    if win_a == win_b:
        return True
    try:
        return win32process.GetWindowThreadProcessId(win_a)[1] == \
            win32process.GetWindowThreadProcessId(win_b)[1]
    except Exception:
        return False


def focus_window(hwnd) -> bool:
    """把窗口切到最前面。

    判定必须放宽到「同进程的窗口在前台」：实测每轮登录后都会连报 3 次
    「切前台没成功」，其实客户端早就在最前面了 —— GetForegroundWindow()
    返回的是 Qt 的另一个顶层 hwnd（输入法候选、浮层之类），严格相等永远
    不成立。假失败本身无害，但会白等 1.8 秒，而且真失败时又被淹没在噪声里。
    """
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    if _same_owner(win32gui.GetForegroundWindow(), hwnd):
        return True

    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    except Exception:
        pass

    fg = win32gui.GetForegroundWindow()
    try:
        if fg:
            # 前台锁：把自己的输入队列挂到当前前台线程，SetForegroundWindow 才生效
            fg_tid = win32process.GetWindowThreadProcessId(fg)[0]
            cur_tid = win32api.GetCurrentThreadId()
            if fg_tid and fg_tid != cur_tid:
                win32process.AttachThreadInput(fg_tid, cur_tid, True)
                try:
                    win32gui.SetForegroundWindow(hwnd)
                finally:
                    win32process.AttachThreadInput(fg_tid, cur_tid, False)
            else:
                win32gui.SetForegroundWindow(hwnd)
        else:
            win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass

    time.sleep(0.12)
    return _same_owner(win32gui.GetForegroundWindow(), hwnd)


def window_rect(hwnd):
    return win32gui.GetWindowRect(hwnd)
