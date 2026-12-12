"""ESEzvizClient 萤石云商业居自动助手 —— 程序入口。

启动形态（用户 2026-12-12 定）：
  · 开机自动运行（计划任务带 --auto）：**不显示任何窗口**，只在右下角挂提示条。
  · 手动双击图标（不带参数）：**弹出主窗口**，填好点「保存并开始运行」才接管。
  · 运行中按 ESC：同样弹出主窗口，可以当场改账号密码，保存后继续跑。

整体流程：
  1. 单实例锁 + DPI 感知
  2. 提示条立刻出现（让客户在开机 8 秒内就看到东西在跑）
  3. 没有账号密码 → 弹主窗口（自动运行时也必须弹，否则没法登录）
  4. 等系统就绪 → 拉起客户端 → 登录 → 轮巡 → 全屏
  5. 任意时刻按 ESC 都能取消；取消后释放全部输入，并给出主窗口改账号密码

退出码约定（计划任务的 RestartOnFailure 只认非零）：
  0  正常完成 / 用户主动取消
  1  出错停止，需要人看一眼
"""
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes as wt

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import branding                 # noqa: E402
from app import esc as escmod          # noqa: E402
from app import hid, launcher, login, navigate, patrol, toast as toastmod, winapi  # noqa: E402
from app import inputlock                # noqa: E402
from app.config import Config          # noqa: E402
from app.logger import get_logger      # noqa: E402
from app.ui_setup import SetupDialog, open_setup   # noqa: E402

CONFIG_PATH = os.path.join(branding.data_dir(), "config.json")
TPL_DIR = os.path.join(BASE, "tpl")

# 提示条第 1 行固定不变：客户一眼就知道是哪个程序在动
TITLE = branding.APP_NAME

# 计划任务会带这个参数启动。不带 = 客户手动双击了图标。
AUTO_FLAGS = ("--auto", "-auto", "/auto")

# 安装器装完后用这个参数验机：只读检查，不碰客户端、不点鼠标。
SELFTEST_FLAG = "--selftest"

# 卸载入口：安装器把它写进「应用和功能」的卸载命令，也放到开始菜单里。
UNINSTALL_FLAG = "--uninstall"

# 自启修复入口：现场技术支持手动跑一次，把计划任务重建成正确形态。
REPAIR_FLAG = "--repair-autostart"


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


def single_instance() -> bool:
    _k32.CreateMutexW.restype = wt.HANDLE
    _k32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
    _k32.CreateMutexW(None, False, "Local\\ESEzvizAssist_single")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def run_flow(cfg, esc, tst, log, stage):
    launcher.ensure_version(cfg, log)

    def st(msg):
        stage["name"] = msg
        tst.status(msg)

    # 1) 等系统就绪（提示条已经在屏幕上数秒了）
    if not launcher.desktop_ready(cfg):
        tst.set(TITLE, "正在等待系统就绪 · 0s", "info")
        launcher.wait_desktop_ready(cfg, esc, log, st)

    # 1.5) 从这里开始接管鼠标：吞掉人工鼠标输入，键盘一概不碰。
    #      时机必须放在「等桌面就绪」之后 —— 那段是靠键鼠空闲判定要不要让人的，
    #      先锁住的话人一动就被吞掉，程序会一直以为有人在用。
    _engage_input_lock(cfg, tst, log)

    # 2) 拉起客户端（先查再启，已在跑就接管）
    st("启动客户端")
    inputlock.kick()
    launcher.ensure_client(cfg, esc, log, st)
    kind, _hwnd, _rect = launcher.wait_client_ui(cfg, esc, log, st)

    # 3) 登录
    if kind == "login":
        st("登录")
        inputlock.kick()
        login.login(cfg, esc, st)
    else:
        log.info("启动后直接是主界面，跳过登录")

    # 3.5) 登录成功后会先落在「工作台」首页，界面还在渲染，给它一点时间；
    #      之后由 patrol.run 里的 navigate.enter_video_page 点「视频监控」卡片。
    st("等待界面渲染")
    esc.sleep(1.2)

    # 4) 进入视频监控页 → 轮巡
    st("轮巡")
    inputlock.kick()
    patrol.run(cfg, esc, st)

    # 5) 轮巡已经跑起来，后面不再需要模拟输入 —— 立刻把鼠标还给客户。
    #    不还的话客户电脑整天不能动，那比锁不住严重得多。
    #    提示条第 3 行同时恢复成默认的 ESC 文案（锁定提示不能留在屏幕上）。
    inputlock.stop()
    tst.set(TITLE, "全屏四宫格已开始 · 轮巡中", "run",
            hint=toastmod.HINT_DEFAULT)


def _engage_input_lock(cfg, tst, log):
    """按配置锁住鼠标（默认锁，键盘不锁）。失败不影响流程，只是回到「靠点击校验抗干扰」。

    为什么只锁鼠标、不锁键盘（用户 2026-12-12 定的）：
      · 键盘一锁，任务管理器按不出来 —— 程序真卡住时客户连结束进程都做不到；
      · 键盘一锁，Alt+Tab / Win / 输入法全失效，客户会以为整机死机；
      · 我们的键盘只用来自动填账号密码，那是自己注入的（带标记），根本不需要锁。
    """
    if not cfg.get("lock_input", True):
        log.info("lock_input=false，不锁鼠标（靠点击落点校验吸收干扰）")
        return
    ok = inputlock.start(
        max_hold=float(cfg.get("lock_max_hold", 180)),
        hard_cap=float(cfg.get("lock_hard_cap", 180)),
        log=log,
        block_keyboard=bool(cfg.get("lock_keyboard", False)),
    )
    if not ok:
        log.warning("鼠标锁定没装上，本次靠点击落点校验吸收干扰")
        return
    # 锁定期间光标不动，先把它挪到角落，免得冻在画面中央挡住图标/按钮
    hid.park_cursor()
    tst.set(TITLE, "鼠标已锁定 · 键盘可正常使用", "info",
            hint=toastmod.HINT_MOUSE_LOCKED)
    log.info("鼠标已锁定；键盘不受影响，按 ESC 立即解锁并取消")


def hide_console():
    """被 python.exe（有控制台）启动时，把黑窗藏掉。

    正式产物用 PyInstaller --noconsole 不会有控制台；但客户机上有可能被
    .bat / 快捷方式用 python.exe 拉起，那就会多一个黑窗，客户会以为中病毒。
    这里统一隐藏，日志照常写文件，不影响运行。
    """
    try:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
    except Exception:
        pass


# ---------------- 出错告知：只走右下角提示条，不弹需要点击的窗口 ----------------
#
# 用户 2026-12-12 明确：出错不要弹桌面中间的对话框，客户还得去点「确定」，
# 右下角提示就够。而且原来的实现有个更致命的问题 —— rc=1 之后 main() 直接返回，
# 进程一退出提示条就跟着没了，客户根本来不及看。所以现在：
#   1. 提示条切「加高模式」常驻，第二行用 3 行文字把原因说完整；
#   2. 存一张全屏截图进 logs/shots/，人不在现场也能回溯；
#   3. 播两声下行提示音，把不在屏幕前的人也提醒到；
#   4. 常驻 error_toast_linger 秒（默认 120）再退出，期间再按 ESC 可以提前结束。

SHOT_DIR = os.path.join(branding.data_dir(), "logs", "shots")
ERROR_HINT = "点右上角 × 关闭本提示 · 详细日志 logs\\assist.log"


def save_error_shot() -> str:
    """出错瞬间存一张全屏图。"""
    try:
        from PIL import ImageGrab
        os.makedirs(SHOT_DIR, exist_ok=True)
        p = os.path.join(SHOT_DIR, time.strftime("error_%Y%m%d_%H%M%S.png"))
        ImageGrab.grab(all_screens=True).save(p)
        return p
    except Exception:
        return ""


def error_sound():
    """两声下行提示音。MessageBeep 走系统声音方案，Beep 兜底。"""
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONHAND)
        time.sleep(0.35)
        winsound.Beep(720, 200)
        time.sleep(0.12)
        winsound.Beep(520, 340)
    except Exception:
        pass


def hold_error_toast(cfg, tst, esc_mon, stage_name, headline, detail, log):
    """用右下角提示条把错误说清楚，**不自动消失**，等客户点右上角 × 关掉。

    用户 2026-12-12 要求：错误提示不能自己消失，否则客户回头看不到原因；
    也不弹桌面中间的对话框，客户不用去找「确定」在哪 —— 关掉就是点右下角那个 ×。
    提示条加了 ✕ 之后会临时取消点击穿透（错误态下流程已停，不会挡住任何操作）。
    """
    shot = save_error_shot()
    if shot:
        log.info(f"现场截图已存 {shot}")

    body = headline if not detail else f"{headline} {detail}"
    body = " ".join(body.split())      # 压掉多余空白，3 行文字能多放几个字
    close_evt = threading.Event()
    tst.on_close = close_evt.set
    tst.set(f"已停止 · 「{stage_name}」这一步没走通", body, "error",
            hint=ERROR_HINT, long=True, closable=True)
    error_sound()
    log.warning("错误提示条已常驻，等客户点右上角 × 关闭")

    # 0 = 一直显示，直到客户点 ×；配成正数则多一层超时兜底（防止无人值守时永远挂着）
    linger = float(cfg.get("error_toast_linger", 0))
    t0 = time.time()
    while True:
        if close_evt.is_set():
            log.info("客户点了提示条右上角 ×，收尾退出")
            break
        if esc_mon.cancelled:
            log.info("客户按了 ESC，收尾退出")
            break
        if linger > 0 and time.time() - t0 >= linger:
            log.warning(f"提示条已常驻 {linger:.0f}s，超时兜底退出")
            break
        time.sleep(0.1)
    tst.on_close = None


def is_auto_start() -> bool:
    """是不是计划任务拉起来的。带 --auto 就是「开机自动」，不显示窗口。"""
    return any(a.lower() in AUTO_FLAGS for a in sys.argv[1:])


def uninstall_flow() -> int:
    """卸载：关掉其他实例 → 删自启 → 删快捷方式 → 删注册表 → 延时删目录。

    为什么卸载逻辑放在主程序里而不是单独的 uninstall.exe：安装包 60 MB 里
    塞的是整个运行时，多复制一份 uninstall.exe 就是白占 60 MB 磁盘。主程序
    本来就在目标目录里，让它自己处理卸载，体积零成本。
    """
    from app.winui import MB_ICONWARNING, MB_YESNO, IDYES, msgbox
    from installer import core

    here = branding.data_dir()

    # 程序装在 Program Files 里，删文件要管理员权限。普通权限时用 runas 把
    # 自己重启一次（客户会看到一次 UAC），提权后的实例才真正执行删除。
    if not core.is_admin():
        try:
            r = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, "--uninstall", here, 1)
            if r > 32:
                return 0
        except Exception:
            pass
        msgbox("卸载需要管理员权限。\n\n请右键点击程序图标，选择「以管理员身份运行」，"
               "或从「设置 → 应用」里卸载。",
               "需要管理员权限", MB_ICONWARNING)
        return 1

    if msgbox(f"确定卸载「{branding.APP_NAME}」吗？\n\n"
              f"将删除：\n"
              f"  · 程序目录  {here}\n"
              f"  · 桌面与开始菜单快捷方式\n"
              f"  · 开机自动启动项\n"
              f"  · 已保存的账号密码与运行日志\n\n"
              f"卸载后如需继续使用，要重新安装并重新填一次账号密码。",
              "卸载确认", MB_YESNO | MB_ICONWARNING) != IDYES:
        return 0

    # 先停掉别的实例（计划任务可能刚拉起一个），它们会锁住 exe 导致删不掉
    try:
        import psutil
        me = os.getpid()
        for p in psutil.process_iter(["name", "pid"]):
            if (p.info.get("name") or "").lower() == "esezvizassist.exe" \
                    and p.info.get("pid") != me:
                try:
                    p.kill()
                except Exception:
                    pass
    except Exception:
        pass

    # 每一步独立容错：任何一步失败都不能拦住后面的清理。
    # 踩过 —— schtasks 被组策略禁用时抛异常，整个卸载中断，目录和快捷方式全留着。
    for name, step in (("关闭开机自启", core.disable_autostart),
                       ("删除快捷方式", core.remove_shortcuts),
                       ("删除卸载登记", core.remove_uninstall)):
        try:
            step()
        except Exception:
            pass

    try:
        core.schedule_self_delete(here)
    except Exception:
        pass
    return 0


def selftest() -> int:
    """环境自检：只读，不拉起客户端、不点鼠标、不改配置。

    安装器装完后会执行 `ESEzvizAssist.exe --selftest`，凭退出码判断这台机器
    到底能不能跑。客户机上最常见的两个隐形坑：

      1. 没装 VC++ 运行库 —— 进程根本起不来（NTSTATUS 0xC0000135），安装器
         只能看到「启动失败」，据此提示装运行库；
      2. 屏幕分辨率不到 1920×1080 —— 模板全部匹配不上，程序会一直报
         「没找到视频监控入口」，客户以为是权限问题，其实是屏幕小。

    结果同时写 logs/selftest.txt：窗口模式的 exe 没有 stdout，安装器和客户
    都靠这个文件看细节。
    """
    lines = []
    fails = []

    def rec(name, good, detail=""):
        lines.append(f"{'[OK]  ' if good else '[FAIL]'} {name}" + (f"   {detail}" if detail else ""))
        if not good:
            fails.append(name)
        return good

    # --- 1. 系统版本：Python 3.13 需要 Windows 8.1+，实际在 Win10 以下不可用 ---
    try:
        v = sys.getwindowsversion()
        rec("操作系统", v.major >= 10,
            f"Windows {v.major}.{v.minor} Build {v.build}")
        if v.major < 10:
            lines.append("       需要 Windows 10 及以上（Win7/Win8 不支持）")
    except Exception as e:
        rec("操作系统", False, f"{type(e).__name__}: {e}")

    # --- 2. 原生依赖逐个 import：缺 DLL 会在这里炸，而不是等到点登录才发现 ---
    for mod, tips in (("numpy", "数值计算"),
                      ("cv2", "模板匹配（缺 VC++ 运行库会失败）"),
                      ("psutil", "进程管理"),
                      ("win32gui", "窗口操作"),
                      ("win32api", "窗口操作"),
                      ("win32con", "窗口操作")):
        try:
            m = __import__(mod)
            ver = getattr(m, "__version__", "")
            rec(f"依赖 {mod}", True, f"{tips}{('  v' + ver) if ver else ''}")
        except Exception as e:
            rec(f"依赖 {mod}", False, f"{type(e).__name__}: {e}")

    # --- 3. 模板文件：少了任何一个，对应环节就永远匹配不到 ---
    need = ["video_card.png", "patrol_icon.png", "patrol_running.png",
            "refresh_btn.png", "no_device.png", "video_tab.png", "reload_btn.png"]
    missing = [n for n in need if not os.path.isfile(os.path.join(TPL_DIR, n))]
    rec("界面模板", not missing,
        f"{len(need)} 个齐备" if not missing else f"缺: {', '.join(missing)}")

    # --- 4. 截屏：整套自动化的眼睛，且分辨率直接决定模板能不能对上 ---
    try:
        from app import vision
        img = vision.grab_screen()
        h, w = img.shape[:2]
        rec("屏幕截取", True, f"{w}×{h}")
        rec("屏幕分辨率", w >= 1920 and h >= 1080,
            "1920×1080 基准" if w >= 1920 and h >= 1080
            else f"{w}×{h} 低于基准 1920×1080，模板可能匹配不上；"
                 f"请把显示缩放设为 100%")
    except Exception as e:
        rec("屏幕截取", False, f"{type(e).__name__}: {e}")

    # --- 5. 目录可写：日志、截图、配置都要落在这里 ---
    try:
        d = branding.data_dir()
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".selftest_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        rec("数据目录可写", True, d)
    except Exception as e:
        rec("数据目录可写", False, f"{type(e).__name__}: {e}")

    # --- 5b. 剪贴板：账号密码只能靠粘贴写入（Qt WebEngine 输入框不吃逐字符输入）---
    try:
        from app import hid
        okc, whyc = hid.clipboard_openable()
        rec("剪贴板可用", okc,
            "账号密码可以正常粘贴" if okc
            else f"{whyc}（远控软件的「剪贴板同步」、剪贴板历史、终端管控都会占用；"
                 f"程序已支持改用直输兜底，仍建议关掉剪贴板同步）")
    except Exception as e:
        rec("剪贴板可用", False, f"{type(e).__name__}: {e}")

    # --- 5c. 鼠标锁定：执行期间要吞掉人工鼠标，装不上钩子就没防护了 ---
    #        只锁鼠标、不锁键盘（键盘要留着开任务管理器）。装不上不算环境故障
    #        （有的安全软件会拦低级钩子），程序会自动降级到「点击落点校验 + 重试」，
    #        所以这里只记 INFO，不判 FAIL。
    try:
        from app import inputlock
        okl = inputlock.start(max_hold=30, hard_cap=30)
        inputlock.stop()
        if okl:
            rec("鼠标锁定可用", True, "执行时锁住鼠标、键盘不受影响，按 ESC 解锁")
        else:
            lines.append("[INFO] 鼠标锁定       钩子注册被拒（安全软件可能拦截），"
                         "改用「点击落点校验 + 重试」抗干扰，不影响运行")
    except Exception as e:
        lines.append(f"[INFO] 鼠标锁定       {type(e).__name__}: {e}")

    # --- 6. 萤石云客户端：没装就别指望能干活，但这不算环境故障 ---
    try:
        from app.config import DEFAULTS, Config as _Cfg
        hit = ""
        for cand in (r"C:\Program Files (x86)\ESEzvizClient\ESEzvizClient.exe",
                     r"C:\Program Files\ESEzvizClient\ESEzvizClient.exe",
                     DEFAULTS.get("client_exe", "")):
            if cand and os.path.isfile(cand):
                hit = cand
                break
        lines.append(f"[INFO] 萤石云客户端   {hit or '未检测到（首次运行时会提示安装路径）'}")
    except Exception:
        pass

    lines.append("")
    lines.append(f"结论：{'全部通过' if not fails else '有问题 —— ' + '、'.join(fails)}")
    text = "\n".join(lines)

    try:
        path = os.path.join(branding.data_dir(), "logs", "selftest.txt")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    except Exception:
        path = ""
    try:
        print(text)
    except Exception:
        pass
    return 0 if not fails else 1


def main() -> int:
    hide_console()
    winapi.ensure_dpi_aware()

    # 安装器的验机入口：跑完立刻退出，不进入任何自动化流程
    if any(a.lower() == SELFTEST_FLAG for a in sys.argv[1:]):
        return selftest()

    # 卸载入口：必须在单实例检查之前，否则旧实例占着互斥量就卸不干净
    if any(a.lower() == UNINSTALL_FLAG for a in sys.argv[1:]):
        return uninstall_flow()

    # 自启修复入口：只修自启，不进自动化流程（现场排障用）
    if any(a.lower() == REPAIR_FLAG for a in sys.argv[1:]):
        from app import autostart
        return autostart.cli_repair()

    log = get_logger()
    auto = is_auto_start()
    another = not single_instance()

    log.info("=" * 56)
    log.info(f"助手启动 · 模式={'开机自动' if auto else '手动双击'} · 已有实例={another}")

    # 自启自检：正常情况只是读一遍任务定义（毫秒级），发现指错了文件就当场修好。
    # 1.0.3 就是因为没人回头看一眼，客户机装完重启什么都不发生。
    try:
        from app import autostart
        autostart.ensure(log)
    except Exception:
        log.exception("开机自启自检异常（不影响主流程，继续）")

    cfg = Config(CONFIG_PATH)

    if another:
        # 开机自动：别抢，安静退出（上一次的错误提示条可能还挂着等客户点 ×）
        if auto:
            log.info("已有一个助手在运行，本次自动启动直接退出")
            return 0
        # 手动双击：让客户看窗口、改配置，但绝不再起第二个（两个一起抢鼠标会乱）
        log.info("已有一个助手在运行，只打开窗口供修改配置，不启动第二个")
        open_setup(cfg, first_run=False, running=True)
        log.info("窗口已关闭，退出")
        return 0

    esc_mon = escmod.start()
    tst = toastmod.get().start()
    tst.set(TITLE, "正在检查配置…", "info")

    try:
        patrol.init(TPL_DIR)
    except Exception as e:
        log.exception("模板加载失败")
        hold_error_toast(cfg, tst, esc_mon, "加载模板",
                         "tpl 目录里的模板文件缺失或损坏，助手无法识别界面。",
                         f"请重新解压完整程序包后运行。（{e}）", log)
        return 1

    # 首次运行必须先填账号密码 —— 自动运行时也得弹，不然后面登录不了
    if not (cfg.account and cfg.password):
        log.info("配置里没有账号密码，弹出首次设置窗口")
        tst.set(TITLE, "需要先填写账号密码（见弹出的窗口）", "warn")
        r = open_setup(cfg, first_run=True)
        if not (cfg.account and cfg.password):
            log.warning(f"首次设置没填完（结果={r}），退出")
            tst.close()
            return 0
        log.info("首次设置完成，继续")

    elif not auto:
        # 手动双击图标：窗口先给客户看，点了「保存并开始运行」才动手
        log.info("手动启动，弹出主窗口")
        tst.set(TITLE, "等待开始…", "info")
        r = open_setup(cfg, first_run=False)
        if r != SetupDialog.TEST:
            log.info(f"客户没点「保存并开始运行」（结果={r}），退出")
            tst.close()
            return 0
        log.info("客户点了「保存并开始运行」，开始接管")
    else:
        log.info("开机自动运行：不显示窗口，只用右下角提示条")

    # 从窗口里按 ESC 关掉的键会残留，这里清干净再开始
    esc_mon.reset()
    # 上一轮可能留下「已取消」文案或错误加高态，重跑前必须整个复原
    tst.set(TITLE, "准备开始…", "info", hint=toastmod.HINT_DEFAULT,
            long=False, closable=False)

    rc = 0
    stage = {"name": "启动"}
    while True:
        try:
            run_flow(cfg, esc_mon, tst, log, stage)
            log.info("流程完成")
            rc = 0
            break

        except escmod.Cancelled:
            # 先释放输入，再算延迟 —— 保证「停下」这个动作本身不被报表拖慢
            t_release = time.time()
            hid.release_all()
            hid.park_cursor()
            t_after = time.time()
            esc_ts = esc_mon.t_cancel or t_release
            log.warning(
                "用户按 ESC 取消：阶段=%s 按键→停止=%.0fms 释放键鼠=%.0fms 释放+移光标=%.0fms",
                stage["name"],
                (t_release - esc_ts) * 1000.0,
                (t_release - esc_ts) * 1000.0,
                (t_after - esc_ts) * 1000.0,
            )
            tst.set(TITLE, f"已取消 · 停止于「{stage['name']}」阶段", "warn",
                    hint=toastmod.HINT_CANCELED)
            r = open_setup(cfg, first_run=False)
            if r in (SetupDialog.SAVED, SetupDialog.TEST):
                # 不再弹「要不要重跑」的确认框：保存了就是要接着跑，
                # 给 5 秒缓冲，期间还能再按 ESC 反悔。
                log.info("设置已保存，5 秒后自动重新开始（期间按 ESC 可再次取消）")
                esc_mon.reset()
                tst.set(TITLE, "设置已保存 · 5 秒后重新开始", "info",
                        hint="按 ESC 可再次取消")
                if not esc_mon.wait(5.0):
                    stage["name"] = "重启流程"
                    # 复原提示条：清掉「已取消」文案，也把错误态留下的加高/✕ 收回去
                    tst.set(TITLE, "重新开始…", "info",
                            hint=toastmod.HINT_DEFAULT, long=False, closable=False)
                    continue
                tst.set(TITLE, "已取消", "warn", hint=toastmod.HINT_CANCELED)
            rc = 0
            break

        except (login.LoginRejected, login.NetworkUnavailable,
                patrol.PatrolError, navigate.PageError, launcher.LaunchError) as e:
            hid.release_all()
            hid.park_cursor()
            log.error(f"{type(e).__name__}: {e}")
            # 只走右下角提示条：不弹窗、不需要点「确定」
            hold_error_toast(cfg, tst, esc_mon, stage["name"],
                             str(e).splitlines()[0], "", log)
            rc = 1
            break

        except Exception as e:
            hid.release_all()
            hid.park_cursor()
            log.exception("未预期的异常")
            hold_error_toast(cfg, tst, esc_mon, stage["name"],
                             f"意外错误 {type(e).__name__}：{e}",
                             "", log)
            rc = 1
            break

        finally:
            # 死规矩：任何路径都必须先把鼠标键盘放开
            hid.release_all()

    hid.release_all()
    time.sleep(0.8)
    if rc == 0:
        tst.close()
    log.info(f"助手退出 rc={rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
