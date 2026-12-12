"""萤石云商业居自动助手 —— 安装向导。

用法：
    双击 ESEzvizAssist-Setup.exe            图形向导
    ESEzvizAssist-Setup.exe --silent        静默安装（运维批量部署）
    ESEzvizAssist-Setup.exe --dir "D:\\app" 指定目录（配合 --silent）

安装位置默认 %LOCALAPPDATA%\\Programs\\ESEzvizAssist —— 用户级目录，不需要
管理员，在线自动更新时也不需要 UAC 提权（装 Program Files 就会被拒）。

安装完会自动跑一次主程序的 --selftest，把「这台机器到底能不能跑」当场验证：
没有 VC++ 运行库导致进程起不来、屏幕分辨率不足导致模板匹配不上，都会在这里
暴露出来，而不是等客户第二天开机才发现。
"""
import ctypes
import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.branding import VERSION, ico_path            # noqa: E402
from app.winui import (                              # noqa: E402
    MB_ICONERROR, MB_ICONINFO, MB_ICONWARNING, MB_OK, MB_YESNO, IDYES,
    Win32Window, msgbox,
)
from installer import core                           # noqa: E402

W, H = 620, 412
CREATE_NO_WINDOW = 0x08000000


class Installer:
    def __init__(self):
        self.old_dir = core.read_install_dir()
        self.old_version = core.read_version()
        # 老版本可能存了带 // 的脏路径（早期测试留下的），统一规范化
        self.install_dir = os.path.normpath(self.old_dir) if self.old_dir \
            else core.default_install_dir()
        self.probing = core.probe(self.install_dir)
        self._installing = False
        self._done = False
        self.exit_code = 0
        self._build()

    # ------------------------------------------------------------ 界面

    def _build(self):
        w = Win32Window(f"{core.APP_NAME} 安装向导", W, H)
        self.w = w

        ico = ico_path()
        if ico:
            w.set_icon(ico)
            w.add_icon(ico, 18, 16, size=46)

        w.add_title(core.APP_NAME, 76, 16, 460)
        tip = f"安装向导  v{VERSION}"
        if self.old_version:
            tip += f"      检测到已安装 v{self.old_version}，本次为升级（账号配置与日志会保留）"
        w.add_label(tip, 76, 44, 530, 18, small=True)
        w.add_line(18, 76, W - 36)

        # ---- 环境检测 ----
        w.add_label("运行环境检测", 18, 84, 200, 20)
        y = 108
        for name, ok, detail, _fatal in self.probing:
            mark = "[  OK  ]" if ok else "[  !   ]"
            w.add_label(mark, 26, y, 60, 18, small=True)
            w.add_label(name, 92, y, 88, 18, small=True)
            w.add_label(detail, 184, y, W - 210, 18, small=True)
            y += 20

        # ---- 安装位置 ----
        w.add_label("安装位置", 18, y + 10, 200, 20)
        self.e_dir = w.add_edit(18, y + 32, W - 152, 27, value=self.install_dir)
        self.b_browse = w.add_button("浏览…", W - 124, y + 31, 88, 29, cmd=self._browse)

        # ---- 选项 ----
        y2 = y + 72
        self.c_desk = w.add_check("创建桌面快捷方式", 18, y2, 180, 22, checked=True)
        self.c_auto = w.add_check("开机自动启动", 212, y2, 160, 22, checked=True,
                                  group_start=True)
        self.c_run = w.add_check("安装完成后立即运行", 386, y2, 200, 22, checked=True,
                                 group_start=True)

        # ---- 进度 ----
        w.add_line(18, y2 + 34, W - 36)
        self.l_status = w.add_label("点「开始安装」，会先校验环境再展开文件。",
                                    18, y2 + 44, W - 36, 18, small=True)
        self.p_bar = w.add_progress(18, y2 + 70, W - 36, 10)

        # ---- 按钮 ----
        by = y2 + 100
        self.b_install = w.add_button("开始安装", W - 232, by, 122, 32,
                                      cmd=self._start, default=True)
        self.b_cancel = w.add_button("取消", W - 96, by, 78, 32, cmd=self._cancel)
        w.on_close = self._on_close

    # ------------------------------------------------------------ 交互

    def _set_status(self, text):
        self.w.set_text(self.l_status, text)

    def _set_progress(self, pct, text=None):
        self.w.set_progress(self.p_bar, pct)
        if text:
            self._set_status(text)

    def _on_close(self):
        if self._installing:
            msgbox("正在安装，请等它完成。", "请稍候",
                   MB_OK | MB_ICONINFO, self.w.hwnd)
            return
        self.w.on_close = None
        self.w.close(0)

    def _cancel(self):
        self._on_close()

    def _browse(self):
        d = pick_folder(self.w.hwnd, "选择安装位置", self.w.get_text(self.e_dir))
        if d:
            self.w.set_text(self.e_dir, os.path.join(d, core.APP_ID))

    def _start(self):
        if self._installing:
            return
        target = os.path.normpath(self.w.get_text(self.e_dir).strip().strip('"'))
        if not target:
            msgbox("请填写安装位置。", "提示", MB_OK | MB_ICONWARNING, self.w.hwnd)
            return
        if os.path.splitdrive(target)[1] in ("\\", "/", ""):
            msgbox("不能直接装到磁盘根目录，请选一个子文件夹。",
                   "提示", MB_OK | MB_ICONWARNING, self.w.hwnd)
            return

        fatal = [p for p in self.probing if p[3] and not p[1]]
        if fatal:
            names = "、".join(p[0] for p in fatal)
            msgbox(f"环境不满足，无法安装：{names}\n\n"
                   f"本程序需要 Windows 10 及以上、至少 800 MB 可用空间。",
                   "环境不满足", MB_OK | MB_ICONERROR, self.w.hwnd)
            return

        if not core.client_path():
            if msgbox("没有检测到萤石云客户端。\n\n"
                      "本助手是用来接管萤石云客户端的，没装客户端它没法工作。\n"
                      "仍然要继续安装吗？",
                      "未检测到客户端", MB_YESNO | MB_ICONWARNING,
                      self.w.hwnd) != IDYES:
                return

        if os.path.isdir(target) and core.exe_running(os.path.join(target, f"{core.APP_ID}.exe")):
            if msgbox("检测到旧版本程序正在运行，安装前需要先关掉它。\n\n现在关闭并继续吗？",
                      "程序正在运行", MB_YESNO | MB_ICONWARNING,
                      self.w.hwnd) != IDYES:
                return
            core.kill_running(target)

        self._installing = True
        self.w.enable(self.b_install, False)
        self.w.enable(self.b_browse, False)
        self.w.enable(self.e_dir, False)
        threading.Thread(target=self._work, args=(target,), daemon=True).start()

    # ------------------------------------------------------------ 安装

    def _work(self, target):
        try:
            self._do_install(target)
        except Exception as e:
            import traceback
            detail = traceback.format_exc()
            try:
                bad = os.path.join(core.default_install_dir(), "install_error.txt")
                os.makedirs(os.path.dirname(bad), exist_ok=True)
                with open(bad, "w", encoding="utf-8") as f:
                    f.write(detail)
            except Exception:
                bad = ""
            self._installing = False
            self._set_progress(0, "安装失败")
            msgbox(f"安装失败：\n\n{e}\n\n" + (f"详细信息见 {bad}" if bad else ""),
                   "安装失败", MB_OK | MB_ICONERROR, self.w.hwnd)

    def _do_install(self, target):
        p = payload_path()
        self._set_progress(2, "正在展开文件…")
        core.extract(p, target, progress=lambda pct, msg: self._set_progress(2 + pct * 0.68, msg))

        self._set_progress(72, "正在创建快捷方式…")
        want_desk = self.w.is_checked(self.c_desk)
        core.make_all_shortcuts(target, want_desk, want_menu=True)

        self._set_progress(78, "正在登记卸载信息…")
        core.write_uninstall(target, VERSION)

        auto_note, auto_ok = "未勾选", True
        if self.w.is_checked(self.c_auto):
            self._set_progress(82, "正在设置开机自动启动…")
            auto_note, auto_ok = setup_autostart(target)

        self._set_progress(86, "正在验证运行环境…")
        ok, summary = run_selftest(target)

        self._set_progress(100, "完成" if (ok and auto_ok) else "安装完成，但有需要留意的项")
        self._done = True
        self._installing = False

        self._show_result(target, ok and auto_ok, summary, auto_note)

    def _show_result(self, target, ok, summary, auto_note):
        exe = os.path.join(target, f"{core.APP_ID}.exe")
        lines = [f"安装完成，位置：\n{target}", ""]
        lines.append(f"开机自启：{auto_note}")
        lines.append("")
        if ok:
            lines.append("环境自检：全部通过")
        else:
            lines.append("需要留意：")
            lines += summary[:8]
            lines.append("")
            lines.append("请把上面内容发给技术支持。")

        if msgbox("\n".join(lines) + "\n\n现在运行程序吗？",
                  "安装完成" if ok else "安装完成（有告警）",
                  MB_YESNO | (MB_ICONINFO if ok else MB_ICONWARNING),
                  self.w.hwnd) == IDYES:
            self.run_app = True
            self.app_exe = exe
        else:
            self.run_app = False

        if self.w.on_close:
            self.w.on_close = None
        import ctypes
        ctypes.windll.user32.PostMessageW(self.w.hwnd, 0x0010, 0, 0)   # WM_CLOSE

    def run(self):
        rc = self.w.run()
        if getattr(self, "run_app", False):
            try:
                subprocess.Popen([self.app_exe],
                                 cwd=os.path.dirname(self.app_exe),
                                 close_fds=True)
            except Exception as e:
                msgbox(f"启动失败：{e}", "提示", MB_OK | MB_ICONERROR)
        return rc


# ---------------------------------------------------------------- 辅助

def payload_path():
    try:
        return core.payload_path()
    except FileNotFoundError:
        here = os.path.dirname(os.path.abspath(__file__))
        cand = os.path.join(os.path.dirname(here), "dist")
        zips = sorted((f for f in os.listdir(cand) if f.endswith(".zip")), reverse=True)
        if zips:
            return os.path.join(cand, zips[0])
        raise


def setup_autostart(install_dir):
    """建开机自启并**当场校验**。返回 (展示文案, 是否可用)。

    为什么必须校验：1.0.3 里 `schtasks /Create` 返回 0、任务文件也生成了，
    但 <Command> 写成了 `"C:\\...\\x.exe" --auto`，登录触发时 0x80070002，
    客户看到的是「装完重启没反应」。只信返回码就会重演这个事故。
    """
    way, info = core.enable_autostart(install_dir)
    exe = os.path.join(install_dir, f"{core.APP_ID}.exe")
    ok, kind, detail = core.autostart_state(exe)
    print(f"  开机自启：{way} · {info} · 校验={'通过' if ok else ('无法校验' if ok is None else '未通过 ' + detail)}")
    if ok is None:
        return "已设置（本机无法当场校验，重启后生效）", True
    if not ok:
        return f"设置失败（{detail}），请联系技术支持", False
    label = "计划任务（登录后 8 秒启动）" if kind == "task" else "注册表启动项（开机即启动）"
    return f"{label} · 已校验", True


def run_selftest(install_dir):
    """装完立刻跑一次自检，把「这台机器能不能跑」当场确认。

    进程起不来（缺 VC++ 运行库时返回 0xC0000135）也能识别。
    """
    exe = os.path.join(install_dir, f"{core.APP_ID}.exe")
    if not os.path.isfile(exe):
        return False, ["主程序没生成，安装包可能不完整"]
    try:
        r = subprocess.run([exe, "--selftest"], cwd=install_dir, timeout=180,
                           creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, ["自检超时（180 秒），程序可能卡在启动阶段"]
    except OSError as e:
        return False, [f"程序无法启动：{e}",
                       "通常是缺少 VC++ 2015-2022 运行库（x64），装完重启即可"]

    txt = os.path.join(install_dir, "logs", "selftest.txt")
    detail = []
    try:
        with open(txt, encoding="utf-8") as f:
            detail = [ln.rstrip() for ln in f if ln.strip()]
    except OSError:
        pass

    if r.returncode == 0:
        return True, detail
    if r.returncode in (0xC0000135 & 0xFFFFFFFF, -1073741515):
        return False, ["程序启动失败：缺少运行库 DLL",
                       "请安装「Microsoft Visual C++ 2015-2022 Redistributable (x64)」后重试"]
    return False, detail or [f"自检返回码 {r.returncode}"]


class BROWSEINFOW(ctypes.Structure):
    _fields_ = [("hwndOwner", ctypes.c_void_p), ("pidlRoot", ctypes.c_void_p),
                ("pszDisplayName", ctypes.c_wchar_p), ("lpszTitle", ctypes.c_wchar_p),
                ("ulFlags", ctypes.c_uint), ("lpfn", ctypes.c_void_p),
                ("lParam", ctypes.c_void_p), ("iImage", ctypes.c_int)]


def pick_folder(parent, title, initial=""):
    """选目录（SHBrowseForFolder，系统自带，不需要额外组件）。"""
    import ctypes
    from ctypes import wintypes as wt
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitialize(None)

    buf = ctypes.create_unicode_buffer(260)
    bi = BROWSEINFOW()
    bi.hwndOwner = parent
    bi.pszDisplayName = ctypes.cast(buf, ctypes.c_wchar_p)
    bi.lpszTitle = title
    BIF_RETURNONLYFSDIRS, BIF_NEWDIALOGSTYLE = 0x0001, 0x0040
    bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE

    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
    pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
    if not pidl:
        return ""
    path = ctypes.create_unicode_buffer(260)
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wt.LPWSTR]
    shell32.SHGetPathFromIDListW(pidl, path)
    ole32.CoTaskMemFree(ctypes.c_void_p(pidl))
    return path.value


def silent_install(install_dir, do_autostart=True, do_shortcut=True):
    """无人值守安装：只做必要动作，不弹任何窗口。

    每步都写进 %TEMP%\\ezviz_setup.log —— 静默模式下没有界面，出问题只能靠它。
    """
    log_path = os.path.join(os.environ.get("TEMP", "."), "ezviz_setup.log")
    lines = []

    def say(msg):
        lines.append(msg)
        try:
            print(msg)
        except Exception:
            pass
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception:
            pass

    target = os.path.normpath(install_dir or core.default_install_dir())
    say(f"静默安装到 {target}")
    try:
        if os.path.isdir(target) and core.exe_running(os.path.join(target, f"{core.APP_ID}.exe")):
            say("检测到旧版本在运行，先关闭")
            core.kill_running(target)
        say(f"解压 {payload_path()}")
        core.extract(payload_path(), target)
        say("解压完成")

        if do_shortcut:
            made = core.make_all_shortcuts(target, want_desktop=True, want_menu=True)
            say(f"快捷方式 {len(made)} 个")
        core.write_uninstall(target, VERSION)
        say("卸载信息已登记")

        auto_ok = True
        if do_autostart:
            note, auto_ok = setup_autostart(target)
            say(f"开机自启：{note}")

        ok, detail = run_selftest(target)
        say("环境自检：" + ("通过" if ok else "未通过"))
        for ln in detail:
            say("  " + ln)
        return 0 if (ok and auto_ok) else 1
    except Exception as e:
        import traceback
        say("安装失败：" + str(e))
        for ln in traceback.format_exc().splitlines():
            say("  " + ln)
        return 1


def main():
    args = [a.lower() for a in sys.argv[1:]]
    if "--silent" in args or "/silent" in args:
        target = ""
        for i, a in enumerate(sys.argv[1:]):
            if a.lower() in ("--dir", "/dir") and i + 2 <= len(sys.argv) - 1:
                target = sys.argv[i + 2]
        return silent_install(target,
                              "--no-autostart" not in args,
                              "--no-shortcut" not in args)

    return Installer().run()


if __name__ == "__main__":
    sys.exit(main())
