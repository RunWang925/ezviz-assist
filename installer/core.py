"""安装器底层动作：环境检测、解压、快捷方式、注册表、开机自启。

为什么自己写而不用 Inno Setup / NSIS：本机没有这两套工具链，而且它们会把
安装逻辑写成脚本、出问题只能看日志猜。用 Python 写的好处是——安装流程和主
程序共用同一套路径约定（branding.data_dir、计划任务的 XML），升级、卸载、
自启三件事永远是同一份真相。代价是安装器本身要用 PyInstaller 打成单文件。

关键取舍（都是踩过或想过坑才这么定的）：
  · 默认装到 %LOCALAPPDATA%\\Programs：**不需要管理员**。装到 Program Files
    虽然"正规"，但普通账户装不了、而且之后每次在线更新都要 UAC 提权，
    robocopy 覆盖 exe 会被拒。用户级目录能让自动更新全程无感。
  · 快捷方式用 ctypes 直接调 COM（IShellLink + IPersistFile），不依赖 pywin32
    的 win32com——少一层依赖，安装器体积小、也不容易在客户机上 COM 注册出错。
  · 开机自启用计划任务（能设登录后延迟 8 秒 + 失败重启），失败再退回注册表
    Run 项（不延迟、但兼容性最好）。
"""
import ctypes
import os
import shutil
import subprocess
import sys
import winreg
import zipfile
from ctypes import wintypes as wt

APP_NAME = "萤石云商业居自动助手"
APP_ID = "ESEzvizAssist"
PUBLISHER = "RunWang925"
TASK_NAME = "ESEzvizAssist"
UNINSTALL_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}"

ole32 = ctypes.WinDLL("ole32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


# ---------------------------------------------------------------- 路径

def default_install_dir() -> str:
    """默认 C:\\Program Files\\ESEzvizAssist。

    客户机普遍只有一个 C 盘，且「装在系统软件目录」符合正式软件的认知。
    代价是需要管理员权限，配套做了三件事：
      · 安装器带 UAC manifest，双击即提权；
      · 开机自启的计划任务设 HighestAvailable，日常运行就是管理员身份，
        在线更新时能直接覆盖 Program Files 里的文件，不弹 UAC；
      · 客户手动双击启动的实例是普通权限，那种情况点「检查更新」会用
        runas 重新提权启动更新器（弹一次 UAC，升级是少见操作，可接受）。
    """
    drive = os.environ.get("SystemDrive", "C:")
    return os.path.join(drive + os.sep, "Program Files", APP_ID)


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def fmt_space(mb) -> str:
    if mb is None or mb < 0:
        return "无法读取"
    if mb >= 1024:
        return f"可用 {mb / 1024:.1f} GB"
    return f"可用 {mb} MB"


def desktop_dir() -> str:
    try:
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_DESKTOPDIRECTORY = 0x10
        if shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def start_menu_dir() -> str:
    try:
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_PROGRAMS = 0x2
        if shell32.SHGetFolderPathW(None, 0x02, None, 0, buf) == 0:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.environ.get("APPDATA", ""),
                        r"Microsoft\Windows\Start Menu\Programs")


# ---------------------------------------------------------------- 环境检测

def win_version():
    v = sys.getwindowsversion()
    text = f"Windows {v.major}.{v.minor}"
    build = getattr(v, "build", 0)
    if build:
        text += f" Build {build}"
    return v.major, v.minor, build, text


def screen_size():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def free_space_mb(path):
    """目标盘剩余空间（MB）。路径可能还不存在，逐级往上找。"""
    p = os.path.abspath(path)
    while p and not os.path.isdir(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        free = shutil.disk_usage(p).free
        return free // 1048576
    except Exception:
        return -1


CLIENT_CANDIDATES = (
    r"C:\Program Files (x86)\ESEzvizClient\ESEzvizClient.exe",
    r"C:\Program Files\ESEzvizClient\ESEzvizClient.exe",
    r"C:\Program Files (x86)\EZVIZ\ESEzvizClient\ESEzvizClient.exe",
    r"C:\Program Files\EZVIZ\ESEzvizClient\ESEzvizClient.exe",
)


def client_path():
    """找萤石云客户端。先按常见路径，再翻注册表卸载项。

    客户机的安装位置五花八门（有的装在 D 盘、有的装进 EZVIZ 子目录），
    只认一个硬编码路径会导致「明明装了却说没装」。
    """
    for c in CLIENT_CANDIDATES:
        if os.path.isfile(c):
            return c

    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    views = ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
             (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
             (winreg.HKEY_CURRENT_USER, winreg.KEY_WOW64_32KEY))
    for hive, view in views:
        try:
            root = winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view)
        except OSError:
            continue
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
                i += 1
            except OSError:
                break
            low = sub.lower()
            if ("szviz" not in low and "ezviz" not in low) or "assist" in low:
                continue
            try:
                sk = winreg.OpenKey(root, sub)
            except OSError:
                continue
            for field in ("DisplayIcon", "InstallLocation"):
                try:
                    val = str(winreg.QueryValueEx(sk, field)[0]).strip('"').split(",")[0]
                except OSError:
                    continue
                if val.lower().endswith(".exe") and os.path.isfile(val):
                    return val
                cand = os.path.join(val, "ESEzvizClient.exe")
                if os.path.isfile(cand):
                    return cand
    return ""


def probe(install_dir) -> list:
    """返回 [(名称, 通过, 详情, 致命)]。致命项不通过就不许装。"""
    out = []

    major, _, build, text = win_version()
    out.append(("操作系统", major >= 10, text, True))

    w, h = screen_size()
    ok = w >= 1920 and h >= 1080
    out.append(("屏幕分辨率", True, f"{w}×{h}" + ("" if ok else "  (低于 1920×1080，模板可能匹配不上)"),
                False))

    free = free_space_mb(install_dir)
    out.append(("磁盘空间", free < 0 or free >= 800, fmt_space(free), True))

    cli = client_path()
    out.append(("萤石云客户端", bool(cli), cli or "未检测到，请先安装萤石云客户端", False))
    return out


# ---------------------------------------------------------------- 解压

def _zip_prefix(names):
    """zip 顶层如果只有一个目录（ESEzvizAssist/），返回它，解压时要剥掉。

    发布包是 pack_release.py 打的，顶层固定带 ESEzvizAssist/；安装器要的是
    直接铺到目标目录，所以这里自动识别。两种布局都能吃。
    """
    roots = {n.split("/")[0] for n in names if n}
    if len(roots) != 1:
        return ""
    root = roots.pop()
    if all(n == root or n.startswith(root + "/") for n in names):
        return root
    return ""


def extract(payload_zip, dest, progress=None, total_hint=135):
    """解压安装包到 dest，保留已有的 config.json 与 logs。

    为什么必须保留：config.json 里的密码是 DPAPI 加密、绑本机和当前用户，
    被覆盖掉客户就得重新输一遍；logs 是排障唯一的线索，升级时冲掉等于毁尸灭迹。
    """
    os.makedirs(dest, exist_ok=True)
    keep = {}
    for name in ("config.json", "logs"):
        src = os.path.join(dest, name)
        if not os.path.exists(src):
            continue
        tmp = os.path.join(dest, f"__keep_{name}")
        if os.path.exists(tmp):
            if os.path.isdir(tmp):
                shutil.rmtree(tmp, ignore_errors=True)
            else:
                os.remove(tmp)
        shutil.move(src, tmp)
        keep[name] = tmp

    with zipfile.ZipFile(payload_zip) as z:
        files = [i for i in z.infolist() if not i.is_dir()]
        strip = _zip_prefix([i.filename for i in files])
        total = max(1, len(files))
        for idx, info in enumerate(files, 1):
            rel = info.filename
            if strip:
                rel = rel[len(strip) + 1:]
            if not rel:
                continue
            out = os.path.join(dest, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out) or dest, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            if progress and (idx % 5 == 0 or idx == total):
                progress(idx * 100 // total, f"正在展开文件 {idx}/{total}")
    if progress:
        progress(100, "文件展开完成")

    for name, tmp in keep.items():
        target = os.path.join(dest, name)
        if os.path.exists(target):
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)
            else:
                os.remove(target)
        shutil.move(tmp, target)


def payload_path():
    """安装包内的 payload.zip。PyInstaller 单文件运行时会解到 _MEIPASS。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(base, "payload.zip")
    if os.path.isfile(p):
        return p
    # 开发调试：允许直接用 dist 里现成的 zip
    for cand in (os.path.join(base, "..", "dist", f"{APP_ID}-dev.zip"),):
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    raise FileNotFoundError("安装包损坏：找不到 payload.zip")


# ---------------------------------------------------------------- 快捷方式（纯 ctypes COM）

class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    g = GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
    return g


CLSID_SHELLLINK = "{00021401-0000-0000-C000-000000000046}"
IID_SHELLLINK_W = "{000214F9-0000-0000-C000-000000000046}"
IID_PERSISTFILE = "{0000010B-0000-0000-C000-000000000046}"
CLSCTX_INPROC_SERVER = 1


def _vtbl_call(ptr, index, restype, argtypes, *args):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtbl[index])(ptr, *args)


def make_shortcut(lnk_path, target, args="", workdir="", icon="", desc=""):
    """创建 .lnk。返回 (成功, 错误信息)。"""
    ole32.CoInitialize(None)
    link = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(_guid(CLSID_SHELLLINK)), None,
                                CLSCTX_INPROC_SERVER,
                                ctypes.byref(_guid(IID_SHELLLINK_W)),
                                ctypes.byref(link))
    if hr != 0 or not link:
        return False, f"CoCreateInstance 失败 hr=0x{hr & 0xFFFFFFFF:08X}"

    HRESULT = ctypes.c_long
    try:
        # IShellLinkW::SetPath(3+... ) 索引：20 = SetPath, 9 = SetWorkingDirectory
        _vtbl_call(link, 20, HRESULT, [ctypes.c_wchar_p], target)
        if args:
            _vtbl_call(link, 11, HRESULT, [ctypes.c_wchar_p], args)      # SetArguments
        if workdir:
            _vtbl_call(link, 9, HRESULT, [ctypes.c_wchar_p], workdir)    # SetWorkingDirectory
        if desc:
            _vtbl_call(link, 7, HRESULT, [ctypes.c_wchar_p], desc)       # SetDescription
        if icon and os.path.isfile(icon):
            _vtbl_call(link, 17, HRESULT, [ctypes.c_wchar_p, ctypes.c_int],
                       icon, 0)                                          # SetIconLocation

        persist = ctypes.c_void_p()
        hr = _vtbl_call(link, 0, HRESULT,
                        [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                        ctypes.byref(_guid(IID_PERSISTFILE)), ctypes.byref(persist))
        if hr != 0 or not persist:
            return False, f"QueryInterface(IPersistFile) 失败 hr=0x{hr & 0xFFFFFFFF:08X}"

        os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
        hr = _vtbl_call(persist, 6, HRESULT, [ctypes.c_wchar_p, wt.BOOL],
                        lnk_path, True)                                   # IPersistFile::Save
        _vtbl_call(persist, 2, ctypes.c_ulong, [])                        # Release
        if hr != 0:
            return False, f"IPersistFile::Save 失败 hr=0x{hr & 0xFFFFFFFF:08X}"
        return True, ""
    finally:
        _vtbl_call(link, 2, ctypes.c_ulong, [])


def make_all_shortcuts(install_dir, want_desktop=True, want_menu=True) -> list:
    """建快捷方式，返回已创建的路径列表。手动双击不带 --auto，会弹主窗口。"""
    exe = os.path.join(install_dir, f"{APP_ID}.exe")
    icon = os.path.join(install_dir, "_internal", "assets", "app.ico")
    if not os.path.isfile(icon):
        icon = exe
    made = []
    targets = []
    if want_desktop:
        targets.append(os.path.join(desktop_dir(), f"{APP_NAME}.lnk"))
    if want_menu:
        folder = os.path.join(start_menu_dir(), APP_NAME)
        targets.append(os.path.join(folder, f"{APP_NAME}.lnk"))
        targets.append(os.path.join(folder, f"卸载 {APP_NAME}.lnk"))
    for lnk in targets:
        is_uninst = os.path.basename(lnk).startswith("卸载")
        ok, err = make_shortcut(lnk, exe, "--uninstall" if is_uninst else "",
                                install_dir, icon,
                                f"卸载{APP_NAME}" if is_uninst else APP_NAME)
        if ok:
            made.append(lnk)
        else:
            print(f"  快捷方式失败 {lnk}: {err}")
    return made


def remove_shortcuts():
    for lnk in (os.path.join(desktop_dir(), f"{APP_NAME}.lnk"),):
        try:
            os.remove(lnk)
        except OSError:
            pass
    folder = os.path.join(start_menu_dir(), APP_NAME)
    shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- 注册表

def write_uninstall(install_dir, version, est_kb=155000):
    exe = os.path.join(install_dir, f"{APP_ID}.exe")
    vals = {
        "DisplayName": APP_NAME,
        "DisplayIcon": f"{exe},0",
        "DisplayVersion": version,
        "Publisher": PUBLISHER,
        "InstallLocation": install_dir,
        "UninstallString": f'"{exe}" --uninstall',
        "InstallDate": "",
        "NoModify": 1,
        "NoRepair": 1,
        "EstimatedSize": est_kb,
    }
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0,
                            winreg.KEY_WRITE) as k:
        for name, v in vals.items():
            if name == "InstallDate":
                continue
            if isinstance(v, int):
                winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, v)
            else:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, v)


def read_install_dir():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            return winreg.QueryValueEx(k, "InstallLocation")[0]
    except OSError:
        return ""


def read_version():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            return winreg.QueryValueEx(k, "DisplayVersion")[0]
    except OSError:
        return ""


def remove_uninstall():
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass


# ---------------------------------------------------------------- 开机自启

TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{desc}</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <Delay>PT{delay}S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <!-- HighestAvailable：程序装在 Program Files 里，只有管理员身份才能在线
           更新时覆盖自己的 exe。InteractiveToken 保证跑在用户会话里（Session 0
           看不到桌面、截不到图）。标准用户账户会退化为普通权限，不影响主流程。 -->
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _current_user():
    dom = os.environ.get("USERDOMAIN", "")
    usr = os.environ.get("USERNAME", "")
    return f"{dom}\\{usr}" if dom else usr


def enable_autostart(install_dir, delay=8) -> tuple:
    """优先计划任务（能延迟、能失败重启），失败退回 Run 注册表项。返回 (方式, 详情)。"""
    exe = os.path.join(install_dir, f"{APP_ID}.exe")
    xml = TASK_XML.format(desc=f"{APP_NAME}（登录后自动接管萤石云客户端）",
                          delay=int(delay), user=_current_user(),
                          command=f'"{exe}" --auto', workdir=install_dir)
    tmp = os.path.join(os.environ.get("TEMP", install_dir), f"{APP_ID}_task.xml")
    try:
        with open(tmp, "w", encoding="utf-16") as f:
            f.write(xml)
        r = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", tmp, "/F"],
                           capture_output=True, text=True, timeout=30,
                           creationflags=0x08000000)
        if r.returncode == 0:
            return "计划任务", "已设置登录后 8 秒自动启动"
    except Exception as e:
        print(f"  计划任务创建失败：{e}")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    # 退回 Run 项：不延迟，但任何权限都能写
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Run",
                                0, winreg.KEY_WRITE) as k:
            winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, f'"{exe}" --auto')
        return "注册表启动项", "计划任务被策略禁止，已改用 Run 项（开机立即启动）"
    except Exception as e:
        return "", f"开机自启设置失败：{e}"


def disable_autostart():
    """关掉自启。两种情况都会静默跳过，绝不往外抛：
    客户机可能被组策略禁用了 schtasks，抛异常会把整个卸载流程拦腰打断，
    结果是「点了卸载、程序没了、目录和快捷方式全留着」。
    """
    try:
        subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                       capture_output=True, timeout=20,
                       creationflags=0x08000000)
    except Exception as e:
        print(f"  删除计划任务失败（忽略）：{e}")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, APP_ID)
    except OSError:
        pass


# ---------------------------------------------------------------- 进程检查

def exe_running(path) -> bool:
    """目标目录里的程序是否在跑（在跑就覆盖不了 exe）。"""
    name = os.path.basename(path).lower()
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {os.path.basename(path)}",
                              "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=15,
                             creationflags=0x08000000).stdout.lower()
        return name in out
    except Exception:
        return False


def kill_running(install_dir):
    subprocess.run(["taskkill", "/IM", f"{APP_ID}.exe", "/F"],
                   capture_output=True, timeout=20, creationflags=0x08000000)


# ---------------------------------------------------------------- 卸载

UNINSTALL_BAT = """@echo off
rem 由 ESEzvizAssist.exe --uninstall 生成：等进程退出后删目录，最后自删。
rem 为什么要重试：exe 刚退出时文件句柄可能还被系统释放中，一次 rmdir 常失败。
setlocal
set "DST=%~1"
set /a n=0
:retry
ping -n 2 127.0.0.1 >nul
rmdir /s /q "%DST%" 2>nul
if not exist "%DST%\\ESEzvizAssist.exe" goto gone
set /a n+=1
if %n% lss 12 goto retry
:gone
del "%~f0" >nul 2>nul
"""


def schedule_self_delete(install_dir):
    """进程还活着时删不掉自己的目录，交给一个延时的 bat。"""
    bat = os.path.join(os.environ.get("TEMP", "."), f"{APP_ID}_uninst.bat")
    with open(bat, "w", encoding="ascii", errors="ignore") as f:
        f.write(UNINSTALL_BAT)
    subprocess.Popen(["cmd", "/c", bat, install_dir],
                     creationflags=0x08000000, close_fds=True)
