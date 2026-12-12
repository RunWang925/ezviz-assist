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
from app.config import Config          # noqa: E402
from app.logger import get_logger      # noqa: E402
from app.ui_setup import SetupDialog, open_setup   # noqa: E402

CONFIG_PATH = os.path.join(branding.data_dir(), "config.json")
TPL_DIR = os.path.join(BASE, "tpl")

# 提示条第 1 行固定不变：客户一眼就知道是哪个程序在动
TITLE = branding.APP_NAME

# 计划任务会带这个参数启动。不带 = 客户手动双击了图标。
AUTO_FLAGS = ("--auto", "-auto", "/auto")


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

    # 2) 拉起客户端（先查再启，已在跑就接管）
    st("启动客户端")
    launcher.ensure_client(cfg, esc, log, st)
    kind, _hwnd, _rect = launcher.wait_client_ui(cfg, esc, log, st)

    # 3) 登录
    if kind == "login":
        st("登录")
        login.login(cfg, esc, st)
    else:
        log.info("启动后直接是主界面，跳过登录")

    # 3.5) 登录成功后会先落在「工作台」首页，界面还在渲染，给它一点时间；
    #      之后由 patrol.run 里的 navigate.enter_video_page 点「视频监控」卡片。
    st("等待界面渲染")
    esc.sleep(1.2)

    # 4) 进入视频监控页 → 轮巡
    st("轮巡")
    patrol.run(cfg, esc, st)
    tst.set(TITLE, "全屏四宫格已开始 · 轮巡中", "run")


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


def main() -> int:
    hide_console()
    winapi.ensure_dpi_aware()

    log = get_logger()
    auto = is_auto_start()
    another = not single_instance()

    log.info("=" * 56)
    log.info(f"助手启动 · 模式={'开机自动' if auto else '手动双击'} · 已有实例={another}")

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
    tst.set(TITLE, "准备开始…", "info")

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
                    tst.set(TITLE, "重新开始…", "info")
                    continue
                tst.set(TITLE, "已取消", "warn", hint=toastmod.HINT_CANCELED)
            rc = 0
            break

        except (login.LoginRejected, login.NetworkUnavailable, login.LoginThrottled,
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
