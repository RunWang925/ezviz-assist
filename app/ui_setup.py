"""主窗口（Win32 原生）：账号密码、客户端路径、轮巡方案、开机延迟、检查更新都在这里改。

什么时候会看到这个窗口（用户 2026-12-12 定的规则）：
1. **手动双击图标** —— 一定弹出来。填完点「保存并开始运行」就直接接管。
2. **开机自动运行** —— 不弹任何窗口，只有右下角提示条。这是客户每天看到的形态。
3. **运行中按 ESC** —— 弹出来，方便当场改账号密码。
4. **首次运行没账号** —— 自动运行时也必须弹（否则没法登录），填完才继续。

窗口上没有「退出」按钮 —— 用户 2026-12-12 要求：关掉就走右上角 ✕（标题栏自带的那个）。
窗口右下角三个按钮：查看日志 / 检查更新 / 仅保存 / 保存并开始运行。

密码用 DPAPI 加密（见 config.py），只有这台机器的这个 Windows 用户能解开，
所以**换客户机必须重填一次**，不能把 config.json 拷过去直接用。
"""
import os
import threading
import time
from pathlib import Path

from . import branding
from .config import Config
from .winui import (
    MB_ICONERROR, MB_ICONINFO, MB_ICONQUESTION, MB_ICONWARNING, MB_OK, MB_TOPMOST,
    MB_YESNO, IDYES, Win32Window, msgbox,
)

# 客户区尺寸（96 DPI 基准，窗口内部会按系统缩放再乘）
W, H = 540, 438


class SetupDialog:
    SAVED = "saved"
    TEST = "test"
    CANCEL = "cancel"

    def __init__(self, cfg: Config, first_run=False, allow_start=True, running=False):
        """allow_start=False 表示已经有一个助手在跑，这里只能改配置不能启动。"""
        self.cfg = cfg
        self.first_run = first_run
        self.allow_start = allow_start and not running
        self.running = running
        self.result = self.CANCEL
        self._updating = False

        title = branding.APP_NAME if running else f"{branding.APP_NAME} · 设置"
        w = Win32Window(title, W, H, topmost=first_run)
        self.w = w
        ico = branding.ico_path()
        if ico:
            w.set_icon(ico)
            w.add_icon(ico, 18, 14, size=46)

        cfgd = cfg.data

        # ---- 头部 ----
        w.add_title(branding.APP_NAME, 76, 14, 440)
        w.add_label(branding.SUBTITLE, 76, 42, 440, 18, small=True)

        if first_run:
            status = "首次使用：请填写萤石云账号和密码，保存后立刻开始接管客户端。"
        elif running:
            status = "助手正在运行 —— 这里的修改保存后，下次启动生效。"
        else:
            status = "填好后点「保存并开始运行」。运行中随时按 ESC 可取消。"
        self.l_status = w.add_label(status, 18, 74, 504, 20, small=True)

        w.add_line(18, 100, 504)

        # ---- 账号 / 密码 ----
        w.add_label("账号", 18, 118, 64, 22, right=True)
        self.e_acc = w.add_edit(92, 114, 430, 27, value=cfg.account)

        w.add_label("密码", 18, 152, 64, 22, right=True)
        self.e_pwd = w.add_edit(92, 148, 340, 27, value=cfg.password, password=True)
        self.c_show = w.add_check("显示", 440, 150, 60, 22, cmd=self._toggle_pwd)

        # ---- 客户端路径 ----
        w.add_label("客户端", 18, 186, 64, 22, right=True)
        self.e_exe = w.add_edit(92, 182, 340, 27, value=cfg.get("client_exe", ""))
        self.b_browse = w.add_button("浏览…", 440, 181, 82, 29, cmd=self._browse)

        # ---- 轮巡方案 ----
        w.add_label("轮巡方案", 18, 220, 64, 22, right=True)
        idx = int(cfg.get("plan_index", 0))
        self.radios = []
        for i in range(4):
            r = w.add_radio(f"第 {i + 1} 个", 92 + i * 104, 217, 96, 22,
                            checked=(i == idx), group_start=(i == 0))
            self.radios.append(r)
        w.add_label("（从轮巡对话框里方案列表最上面往下数）", 92, 240, 400, 18, small=True)

        # ---- 选项 ----
        self.c_fs = w.add_check("开始轮巡后自动全屏（四宫格）", 92, 268, 340, 22,
                                checked=bool(cfg.get("auto_fullscreen", True)),
                                group_start=True)
        self.c_blk = w.add_check("确认「轮巡自动屏蔽无效设备」", 92, 294, 340, 22,
                                 checked=bool(cfg.get("block_invalid_devices", True)))

        # ---- 开机延迟 ----
        w.add_label("开机延迟", 18, 330, 64, 22, right=True)
        self.e_delay = w.add_edit(92, 326, 56, 27, value=str(cfg.get("startup_delay", 8)))
        w.add_label("秒（登录 Windows 后等这么久再开始接管）", 158, 330, 320, 20, small=True)

        w.add_line(18, 368, 504)

        # ---- 按钮（没有「退出」：关窗口就点右上角 ✕）----
        w.add_button("查看日志", 18, 382, 84, 32, cmd=self._open_logs)
        self.b_update = w.add_button("检查更新", 110, 382, 92, 32, cmd=self._check_update)
        self.b_save = w.add_button("仅保存", 212, 382, 86, 32, cmd=self._save)
        if self.allow_start:
            self.b_start = w.add_button(
                "保存并开始运行" if not first_run else "保存并开始",
                306, 382, 216, 32, cmd=self._start, default=True,
            )
        else:
            self.b_start = w.add_button("关闭", 306, 382, 216, 32,
                                        cmd=self._cancel, default=True)

        # 右上角 ✕ / Alt+F4 也要走一遍确认（首次运行没填账号密码时不能默默关掉）
        w.on_close = self._cancel

    # ---------------- 事件 ----------------

    def _toggle_pwd(self):
        # EM_SETPASSWORDCHAR = 0x00CC, EM_GETPASSWORDCHAR = 0x00D2
        from .winui import user32
        cur = user32.SendMessageW(self.e_pwd, 0x00D2, 0, 0)
        user32.SendMessageW(self.e_pwd, 0x00CC, 0 if cur else 0x25CF, 0)

    def _browse(self):
        import ctypes
        from ctypes import wintypes as wt

        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [
                ("lStructSize", wt.DWORD), ("hwndOwner", wt.HWND), ("hInstance", wt.HINSTANCE),
                ("lpstrFilter", wt.LPCWSTR), ("lpstrCustomFilter", wt.LPWSTR),
                ("nMaxCustFilter", wt.DWORD), ("nFilterIndex", wt.DWORD),
                ("lpstrFile", wt.LPWSTR), ("nMaxFile", wt.DWORD),
                ("lpstrFileTitle", wt.LPWSTR), ("nMaxFileTitle", wt.DWORD),
                ("lpstrInitialDir", wt.LPCWSTR), ("lpstrTitle", wt.LPCWSTR),
                ("Flags", wt.DWORD), ("nFileOffset", wt.WORD), ("nFileExtension", wt.WORD),
                ("lpstrDefExt", wt.LPCWSTR), ("lCustData", wt.LPARAM),
                ("lpfnHook", wt.LPVOID), ("lpTemplateName", wt.LPCWSTR),
                ("pvReserved", wt.LPVOID), ("dwReserved", wt.DWORD), ("FlagsEx", wt.DWORD),
            ]

        buf = ctypes.create_unicode_buffer(self.w.get_text(self.e_exe) or "ESEzvizClient.exe", 1024)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.w.hwnd
        ofn.lpstrFilter = "萤石云客户端\0ESEzvizClient.exe\0可执行文件\0*.exe\0\0"
        ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
        ofn.nMaxFile = 1024
        ofn.lpstrTitle = "选择 ESEzvizClient.exe"
        ofn.Flags = 0x00001000 | 0x00000800  # FILEMUSTEXIST | PATHMUSTEXIST
        ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        if ok:
            self.w.set_text(self.e_exe, buf.value.replace("/", "\\"))

    def _open_logs(self):
        d = Path(__file__).resolve().parent.parent / "logs"
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))

    # ---------------- 检查更新 ----------------

    def _check_update(self):
        """点一下：查清单 → 问要不要更新 → 下载 → 解压 → 交棒给更新器 → 自己退出。

        下载在工作线程里做，窗口不会卡死；按钮文字就地显示「检查更新 / 下载中 42% / 正在安装」。
        """
        if self._updating:
            return
        self._updating = True
        self.w.enable(self.b_update, False)
        self.w.enable(self.b_start, False)
        self.w.set_text(self.b_update, "检查更新…")
        threading.Thread(target=self._update_worker, daemon=True).start()

    def _update_worker(self):
        from . import update
        from .logger import get_logger

        log = get_logger()

        def st(txt):
            try:
                self.w.set_text(self.b_update, txt)
            except Exception:
                pass

        try:
            handed, msg = update.run_update(self.cfg, log, status=st, parent=self.w.hwnd)
        except Exception as e:
            log.exception("检查更新异常")
            handed, msg = False, f"检查更新出错：{type(e).__name__}\n{e}"

        if handed:
            # 更新器已经在等本进程退出。这里必须立刻让位 —— 它要覆盖的就是
            # 我们正在占着的那些文件（exe / _internal/*.dll），晚一秒都覆盖不上。
            log.info("更新已交接，本进程立即退出")
            try:
                from . import hid
                hid.release_all()
                hid.park_cursor()
            except Exception:
                pass
            time.sleep(0.3)
            os._exit(0)

        try:
            self.w.enable(self.b_update, True)
            self.w.enable(self.b_start, True)
            self.w.set_text(self.b_update, "检查更新")
        except Exception:
            pass
        self._updating = False
        if msg:
            msgbox(msg, "检查更新", MB_OK | MB_ICONINFO | MB_TOPMOST, self.w.hwnd)

    # ---------------- 保存 ----------------

    def _collect(self):
        acc = self.w.get_text(self.e_acc).strip()
        pwd = self.w.get_text(self.e_pwd)
        exe = self.w.get_text(self.e_exe).strip().strip('"')
        if not acc:
            msgbox("账号不能为空。", "还差一项", MB_OK | MB_ICONWARNING | MB_TOPMOST, self.w.hwnd)
            return None
        if not pwd:
            msgbox("密码不能为空。", "还差一项", MB_OK | MB_ICONWARNING | MB_TOPMOST, self.w.hwnd)
            return None
        if not os.path.isfile(exe):
            msgbox(f"找不到客户端程序：\n{exe}", "路径不对",
                   MB_OK | MB_ICONWARNING | MB_TOPMOST, self.w.hwnd)
            return None
        return acc, pwd, exe

    def _persist(self) -> bool:
        got = self._collect()
        if not got:
            return False
        acc, pwd, exe = got
        try:
            self.cfg.account = acc
            self.cfg.password = pwd       # setter 内部做 DPAPI 加密
        except Exception as e:
            msgbox(f"密码加密失败：{e}", "保存失败",
                   MB_OK | MB_ICONERROR | MB_TOPMOST, self.w.hwnd)
            return False

        plan = next((i for i, r in enumerate(self.radios) if self.w.is_checked(r)), 0)
        self.cfg.set("client_exe", exe)
        self.cfg.set("plan_index", plan)
        self.cfg.set("auto_fullscreen", self.w.is_checked(self.c_fs))
        self.cfg.set("block_invalid_devices", self.w.is_checked(self.c_blk))
        try:
            self.cfg.set("startup_delay", max(1, int(self.w.get_text(self.e_delay).strip())))
        except Exception:
            self.cfg.set("startup_delay", 8)
        self.cfg.save()
        return True

    def _save(self):
        if self._updating:
            return
        if not self._persist():
            return
        self.result = self.SAVED
        self.w.close(0)

    def _start(self):
        if self._updating:
            return
        if not self._persist():
            return
        self.result = self.TEST
        self.w.close(0)

    def _cancel(self):
        if self._updating:
            return
        if self.first_run:
            r = msgbox("没有账号和密码，助手没法自动登录。\n确定要退出设置吗？",
                       "还没填账号密码",
                       MB_YESNO | MB_ICONQUESTION | MB_TOPMOST, self.w.hwnd)
            if r != IDYES:
                return
        self.result = self.CANCEL
        self.w.close(0)

    def run(self) -> str:
        self.w.run()
        return self.result


def open_setup(cfg: Config, first_run=False, allow_start=True, running=False) -> str:
    return SetupDialog(cfg, first_run=first_run,
                       allow_start=allow_start, running=running).run()


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    cfg = Config(str(Path(__file__).resolve().parent.parent / "config.json"))
    print("result:", open_setup(cfg, first_run=not (cfg.account and cfg.password)))
