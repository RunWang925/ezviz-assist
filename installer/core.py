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
import stat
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

_TASK_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"

# 踩过的坑（1.0.3，客户机装完不自启，任务结果 0x80070002 = 系统找不到指定的文件）：
# <Command> 里绝不能带引号、也不能把命令行参数写进去 —— 任务计划程序把整个
# 字符串当成一个可执行文件路径去找，于是把 `"C:\Program Files\...\x.exe" --auto`
# 当作文件名，永远找不到文件。正确写法是 Command 只放裸路径（路径有空格不用
# 引号，XML 元素值本来就是整体），参数放 <Arguments>。
TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{desc}</Description>
    <URI>\\{task}</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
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
      <Command>{exe}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _current_user():
    dom = os.environ.get("USERDOMAIN") or os.environ.get("COMPUTERNAME", "")
    usr = os.environ.get("USERNAME", "")
    return f"{dom}\\{usr}" if dom else usr


def _task_file() -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", "Tasks", TASK_NAME)


def _task_file_xml() -> bytes:
    """磁盘上的任务定义（C:\\Windows\\System32\\Tasks\\<名字>），读不到返回空。"""
    try:
        with open(_task_file(), "rb") as f:
            return f.read()
    except OSError:
        return b""


def _task_api_xml() -> bytes:
    """通过任务计划程序的查询接口拿任务定义。

    为什么不能只读文件：任务定义有时只存在于服务的缓存里（比如刚刚用 API
    注册、或者文件被手工删过），磁盘上反而没有。多一条路，少一次误判。
    """
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"],
                           capture_output=True, timeout=20, creationflags=0x08000000)
        if r.returncode == 0 and r.stdout:
            return r.stdout
    except Exception:
        pass
    return b""


def _parse_task_xml(data: bytes):
    """把任务定义解析成 Element，解析不了返回 None。

    编码不做假设：schtasks 输出可能带 BOM、可能是 UTF-16、也可能已被转成本地
    代码页。逐个试，去 XML 声明再解析，避免 "encoding declaration" 直接报错。
    """
    if not data:
        return None
    import xml.etree.ElementTree as ET
    try:
        return ET.fromstring(data)
    except Exception:
        pass
    for enc in ("utf-16", "utf-8-sig", "gbk"):
        try:
            s = data.decode(enc, errors="ignore")
        except Exception:
            continue
        if s.startswith("<?xml"):
            i = s.find("?>")
            if i > 0:
                s = s[i + 2:]
        try:
            return ET.fromstring(s.strip())
        except Exception:
            continue
    return None


def _task_root():
    """(Element|None, 是否有任务定义可读)。"""
    data = _task_file_xml()
    root = _parse_task_xml(data)
    if root is not None:
        return root, True
    data = _task_api_xml()
    root = _parse_task_xml(data)
    if root is not None:
        return root, True
    return None, bool(data)


def _cmd_target(cmd: str) -> str:
    """从 Command 值里取出可执行文件路径。

    老版本（1.0.3 及以前）把 `"C:\\...\\x.exe" --auto` 整串塞进 Command，这里
    按 .exe 截断，好让校验能识别出「这条任务是坏的」而不是误判成正常。
    """
    s = (cmd or "").strip()
    if s.startswith('"'):
        end = s.find('"', 1)
        return s[1:end] if end > 0 else s.strip('"')
    low = s.lower()
    i = low.find(".exe")
    return s[:i + 4] if i >= 0 else s


def task_state(exe: str = ""):
    """判断任务能不能把程序拉起来。返回 (ok, detail)，ok 可以是 None。

    三种结论，缺一不可：
      True  —— 任务里的 exe 存在、是我们自己的、带 --auto；
      False —— 读到了定义但确实是坏的（1.0.3 的 Command 写错、指向别的程序）；
      None  —— 拿不到任务定义，**不知道**。这种情况绝不能当「坏」去修：无权限
               读任务时反复重建，会在每次启动都往注册表里塞一条 Run 项。

    只信 `schtasks /Create` 的返回码是不够的：1.0.3 就是返回码 0、任务也建出来了，
    但 Command 写错，登录时触发直接 0x80070002，客户看到的就是「不自启」。
    """
    root, readable = _task_root()
    if root is None:
        return (False, "任务定义无法解析") if readable else (None, "读不到任务定义")

    enabled = (root.findtext(f"{_TASK_NS}Settings/{_TASK_NS}Enabled") or "true").strip()
    if enabled.lower() == "false":
        return False, "开机自启任务被禁用"

    cmd = (root.findtext(f".//{_TASK_NS}Command") or "").strip()
    args = (root.findtext(f".//{_TASK_NS}Arguments") or "").strip()
    # 1.0.3 的坏任务：整个 `"C:\...\x.exe" --auto` 塞进了 Command。任务计划
    # 程序据此找不到文件（0x80070002）。裸路径的合法形态只有一种：以 .exe 结尾。
    if '"' in cmd or not cmd.lower().endswith(".exe"):
        return False, f"任务命令格式错误：{cmd[:90]}"
    target = _cmd_target(cmd)
    if not target or not os.path.isfile(target):
        return False, f"任务指向的文件不存在：{target or cmd}"
    if exe and os.path.normcase(os.path.abspath(target)) != os.path.normcase(os.path.abspath(exe)):
        return False, f"任务指向别的程序：{target}"
    if "--auto" not in args.lower():
        return False, "任务没带 --auto 参数（启动后会弹主窗口）"
    return True, f"计划任务 → {target} --auto"


def _run_value(root, sub) -> str:
    try:
        with winreg.OpenKey(root, sub) as k:
            v, _ = winreg.QueryValueEx(k, APP_ID)
            return v if isinstance(v, str) else ""
    except OSError:
        return ""


def run_state(exe: str = "") -> tuple:
    """注册表 Run 项是否有效。返回 (ok, detail)。"""
    sub = r"Software\Microsoft\Windows\CurrentVersion\Run"
    for root, tag in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
        raw = _run_value(root, sub)
        if not raw:
            continue
        target = _cmd_target(raw)
        if not os.path.isfile(target):
            return False, f"{tag} Run 项指向的文件不存在：{target or raw}"
        if exe and os.path.normcase(os.path.abspath(target)) != os.path.normcase(os.path.abspath(exe)):
            return False, f"{tag} Run 项指向别的程序：{target}"
        return True, f"{tag} Run 项 → {target}"
    return False, "没有注册表启动项"


def autostart_state(exe: str = "") -> tuple:
    """综合判断自启是否真的可用。返回 (ok, kind, detail)，kind ∈ task/run/none。

    顺序固定成 (ok, kind, detail) —— 和 task_state/run_state 一样把「结论」放第一位。
    曾经写成 (kind, ok, detail)，调用方按 (ok, kind, ...) 解包，`ok` 拿到的是
    字符串 "task"/"none"（恒为真），自愈逻辑永远不会触发。
    """
    ok, detail = task_state(exe)
    if ok is True:
        return True, "task", detail
    ok2, detail2 = run_state(exe)
    if ok2:
        return True, "run", detail2
    if ok is None:
        return None, "unknown", detail
    return False, ("task" if _task_file_xml() else "none"), detail


def enable_autostart(install_dir, delay=8) -> tuple:
    """建开机自启：计划任务优先（能延迟、能失败重启），注册表 Run 兜底。

    建完一定回读校验 —— 建了但坏的，等于没建，而且客户机上看不出来，只能靠
    重新登录去发现。校验不过就删掉坏任务、退回 Run 项。
    """
    exe = os.path.join(install_dir, f"{APP_ID}.exe")
    xml = TASK_XML.format(desc=f"{APP_NAME}（登录后自动接管萤石云客户端）",
                          task=TASK_NAME, delay=int(delay), user=_current_user(),
                          exe=exe, args="--auto", workdir=install_dir)
    tmp = os.path.join(os.environ.get("TEMP", install_dir), f"{APP_ID}_task.xml")
    try:
        with open(tmp, "w", encoding="utf-16") as f:
            f.write(xml)
        r = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", tmp, "/F"],
                           capture_output=True, text=True, timeout=30,
                           creationflags=0x08000000)
        if r.returncode == 0:
            ok, detail = task_state(exe)
            if ok is True:
                return "计划任务", "已设置登录后 8 秒自动启动"
            if ok is None:
                # 任务建成了，但本机读不回定义（权限/策略）。不当失败处理：
                # 退回去写 Run 项反而会让开机启动两个实例。
                return "计划任务", "已创建（本机读不到任务定义，无法当场校验）"
            print(f"  计划任务校验未通过（{detail}），改为注册表启动项")
        else:
            print(f"  计划任务创建返回 {r.returncode}：{(r.stderr or r.stdout).strip()[:200]}")
    except Exception as e:
        print(f"  计划任务创建失败：{e}")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    # 坏任务必须先删掉，否则它会一直以 0x80070002 失败，还可能和 Run 项抢着启动
    try:
        subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                       capture_output=True, timeout=20, creationflags=0x08000000)
    except Exception:
        pass

    # 退回注册表：先 HKLM（对所有用户生效，标准用户账户也不会因为提权装到别人
    # 的 HKCU 里而失效），失败再退当前用户 HKCU。
    cmd = f'"{exe}" --auto'
    for root, tag in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
        try:
            with winreg.CreateKeyEx(root, r"Software\Microsoft\Windows\CurrentVersion\Run",
                                    0, winreg.KEY_WRITE) as k:
                winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, cmd)
        except OSError:
            continue
        ok, detail = run_state(exe)
        if ok:
            return "注册表启动项", f"计划任务不可用，已改用 {tag} Run 项（开机立即启动）"
    ok, _kind, detail = autostart_state(exe)
    return "", f"开机自启设置失败：{detail}"


def repair_autostart(install_dir, delay=8) -> tuple:
    """把自启修到可用状态：先清干净，再按最优方式重装一遍。"""
    disable_autostart()
    return enable_autostart(install_dir, delay)


def _remove_task_file() -> bool:
    """直接删任务定义文件 —— schtasks 被组策略禁用时的兜底。

    `C:\\Windows\\System32\\Tasks` 只有管理员能写，没权限就静默放弃：残留一条
    指向已删 exe 的任务不会真的启动什么，最多是每次登录在事件日志里留一条失败。
    但能删就删干净 —— 卸载后打开「任务计划程序」还看到一条残骸，很不专业。
    """
    p = _task_file()
    if not os.path.isfile(p):
        return True
    try:
        os.chmod(p, stat.S_IWRITE)
        os.remove(p)
        return True
    except OSError:
        return False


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
    # schtasks 被组策略禁用 / 被沙箱拦截时，上面那句什么也没删掉，这里补一刀
    if not _remove_task_file():
        print("  计划任务文件删不掉（权限不足），下次安装会覆盖它")
    # Run 项可能落在 HKLM（提权安装）也可能落在 HKCU，两处都清
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, r"Software\Microsoft\Windows\CurrentVersion\Run",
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
