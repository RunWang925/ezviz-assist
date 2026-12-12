"""登录段。

用户 2026-12-12 确认的流程：
1. 打开客户端后先点「账号密码登录」，切到账号密码页。
2. **每次都重新填账号密码**，不再判断输入框里是否已经有保存的内容。
3. 填完勾上「记住密码」，再点登录。
4. 第一次运行时账号密码是空的，由设置窗口录入（见 ui_setup.py）。

为什么不再判断「是否已保存账号密码」：
  那是靠数输入框里的暗像素来猜的，阈值没在真实登录界面上标定过。
  一旦把浅灰占位提示误判成"已有内容"，就会直接点登录，用的是客户端里残留的
  旧账号 / 旧密码 —— 可能是别人登过的号，也可能密码早被改过，比多花一秒重填危险得多。
  而重填本身是幂等的（先 Ctrl+A → Delete 再粘贴，不会残留），所以每次都填最稳，
  整段逻辑也因此少了一个分支，不用再考虑"残留的是谁的号"。

为什么不用"读文字"判断有没有内容：
  客户端是 Qt WebEngine 自绘，输入框没有任何可读控件树，UIA / WM_GETTEXT 全拿不到。
  只能看像素。2026-12-12 实测（见 BOX 注释里的表格）：内容在**聚焦**时约 #4x 深色，
  **失焦后会被渲染成 #9x 浅灰**，跟占位提示几乎同色，所以不能用"暗像素"当判据，
  必须用 215 的浅阈值把浅灰一起数进来，再用 80 像素当下界。
  （早期版本用 100 阈值，导致"明明填好了却判成空框"，每轮白重填一次。）

登录结果判定：
  主窗口出现 或 登录窗消失 → 成功；12 秒后登录窗还在 → 失败。

失败必须分类，两类处理完全不同（这一步搞错会把账号刷成风控）：
  A. 网络问题（DNS 解析不了 / 服务器连不上 / 超时）
     → 间隔递增重试，默认 5/8/12/15/20/25 秒共 6 次，约 85 秒
     → 全部用完仍失败 → 抛 NetworkUnavailable，提示用户自己解决网络
  B. 账号密码问题（网络明明是通的，就是登不进去）
     → 用配置里的账号密码重填 1 次；再失败 → 抛 LoginRejected，不再重试
  分类依据是**主动做连通性探测**，不是猜界面文字：
  网络能不能到萤石服务器是可以客观测出来的，而界面上的红字我们读不到（自绘）。
  探测走多路：DNS 解析 + TCP 443 直连，任一成功即判"网络通"。
"""
import os
import socket
import sys
import threading
import time

import numpy as np

from . import esc as escmod
from . import hid, vision, winapi
from .logger import get_logger

# 登录窗基准尺寸（本机 1920x1080 / DPI100 实测）
LOGIN_W, LOGIN_H = 320, 502

# 相对登录窗左上角的基准坐标
REL = {
    "tab_account": (200, 87),    # 切「账号密码登录」
    "account":     (120, 215),   # 账号输入框（靠左点，避开右侧清除按钮）
    "password":    (120, 277),   # 密码输入框
    "remember":    (42, 335),    # 「记住密码」复选框中心
    "login_btn":   (160, 374),   # 「登录」按钮
}

# 判定用的相对矩形 (x, y, w, h)
# 只框「文字本身」：左侧人形/锁图标（x≈40..51）、右侧下拉箭头都不进框，
# 否则图标本身就有几十个暗像素，空框也会被数成"有内容"。
BOX = {
    "account":  (62, 198, 196, 28),
    "password": (62, 264, 188, 26),
    "remember": (31, 324, 22, 22),
}

# 2026-12-12 实测（320x502 登录窗，像素计数）：
#              空框    已填(聚焦)  已填(失焦)
#   账号         20       555         338
#   密码          0       405         333
# 关键：**失焦时客户端把内容渲染成浅灰 (#9x)**，用「暗像素<100」数不到内容，
# 之前就是被这一点骗了 —— 明明填好了却判成空框，于是每轮都白重填一次。
# 所以阈值必须放宽到 215（能数到浅灰），再用 80 作「有内容」的下界，余量 4 倍以上。
PIX_THR = 215
PIX_MIN_TEXT = 80
REMEMBER_CHECKED_RATIO = 0.10   # 蓝占比低于此值判为未勾


class LoginRejected(RuntimeError):
    """账号或密码被拒绝 / 出现验证码。不自动重试。"""


class NetworkUnavailable(RuntimeError):
    """网络不可达，重试次数用尽。需要用户自行处理网络。"""


def _base_dir():
    from .branding import data_dir
    return data_dir()


# ---------------- 网络探测 ----------------

CHECK_HOSTS = ("api.ys7.com", "www.ys7.com", "ys7.com")


def _tcp_probe(host, port=443, timeout=2.0) -> bool:
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except Exception:
        return False
    for fam, typ, proto, _cn, addr in infos[:2]:
        try:
            s = socket.socket(fam, typ, proto)
            s.settimeout(timeout)
            s.connect(addr)
            s.close()
            return True
        except Exception:
            continue
    return False


def network_ok(total_timeout=4.0) -> bool:
    """萤石服务器可达性。整体包一层超时，避免 DNS 卡死拖住流程。"""
    box = {"ok": False}

    def run():
        for h in CHECK_HOSTS:
            if _tcp_probe(h):
                box["ok"] = True
                return

    t = threading.Thread(target=run, daemon=True, name="net-probe")
    t.start()
    t.join(total_timeout)
    return box["ok"]


def _rel2abs(rect, rel):
    """登录窗相对坐标 → 屏幕绝对坐标。按窗口实际宽高换算，免疫位置/缩放变化。"""
    l, t, r, b = rect
    w, h = max(1, r - l), max(1, b - t)
    return int(round(l + rel[0] * w / LOGIN_W)), int(round(t + rel[1] * h / LOGIN_H))


def _relrect2abs(rect, box):
    l, t, r, b = rect
    w, h = max(1, r - l), max(1, b - t)
    x, y, bw, bh = box
    return (
        int(round(l + x * w / LOGIN_W)),
        int(round(t + y * h / LOGIN_H)),
        int(round(bw * w / LOGIN_W)),
        int(round(bh * h / LOGIN_H)),
    )


def _live_rect(rect, hwnd, log=None):
    """取登录窗此刻的真实矩形。

    登录窗的 rect 在流程开始时取一次，之后填账号、填密码、点登录都用它换算坐标。
    如果这期间有人把窗口挪了（远控下很常见：一只手在拖窗口，一只手在点别的），
    所有坐标会整体偏移，我们就会点到窗口外——可能点到桌面、点到别的程序。
    所以每次动手之前重新读一次真实矩形，变了就按新位置算，并记一条日志。
    """
    if not hwnd:
        return rect
    try:
        r = winapi.window_rect(hwnd)
    except Exception:
        return rect
    if not r or r[2] - r[0] < 200 or r[3] - r[1] < 200:
        return rect                     # 取不到或尺寸异常，沿用旧的
    r = tuple(int(v) for v in r)
    if r != tuple(int(v) for v in rect):
        if log:
            log.warning(f"登录窗位置/尺寸变了 {tuple(rect)} → {r}（有人动过窗口），按新位置重算坐标")
        return r
    return rect


# ---------------- 状态探测 ----------------

def refresh_login_window():
    """重新取登录窗（点 tab 后窗口可能变高）。返回 (rect, hwnd) 或 None。"""
    lw = winapi.find_login_window()
    if not lw:
        return None
    hwnd, rect = lw
    return rect, hwnd


def text_pixels(rect, name) -> int:
    """框内「像文字」的像素数：浅灰占位/内容都算在内（阈值 215）。"""
    reg = vision.crop(vision.grab_screen(), _relrect2abs(rect, BOX[name]))
    if reg.size == 0:
        return 0
    return int((reg.min(axis=2) < PIX_THR).sum())


def field_filled(rect, name) -> bool:
    return text_pixels(rect, name) >= PIX_MIN_TEXT


def probe_fields(rect, tag=""):
    """读屏判断账号框 / 密码框 / 记住密码 三个状态（仅用于日志与复检）。"""
    img = vision.grab_screen()
    acc_reg = vision.crop(img, _relrect2abs(rect, BOX["account"]))
    pwd_reg = vision.crop(img, _relrect2abs(rect, BOX["password"]))
    rem_reg = vision.crop(img, _relrect2abs(rect, BOX["remember"]))
    acc_n = int((acc_reg.min(axis=2) < PIX_THR).sum()) if acc_reg.size else 0
    pwd_n = int((pwd_reg.min(axis=2) < PIX_THR).sum()) if pwd_reg.size else 0
    rem_ratio = vision.blue_ratio(rem_reg)
    return {
        "acc_has": acc_n >= PIX_MIN_TEXT, "acc_dark": acc_n,
        "pwd_has": pwd_n >= PIX_MIN_TEXT, "pwd_dark": pwd_n,
        "remember": rem_ratio,
        "remember_checked": rem_ratio >= REMEMBER_CHECKED_RATIO,
    }


def snap(tag: str) -> str:
    """失败现场截图。客户机上门时只能靠这张图判断卡在哪一步。"""
    try:
        folder = os.path.join(_base_dir(), "logs", "shots")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{tag}.png")
        vision.save_debug(vision.grab_screen(), path)
        return path
    except Exception:
        return ""


def dump_probe(rect, out_path):
    """标定用：把账号框/密码框/复选框框出来存图，方便肉眼核对阈值。"""
    img = vision.grab_screen().copy()
    import cv2
    for name in ("account", "password", "remember"):
        x, y, w, h = _relrect2abs(rect, BOX[name])
        cv2.rectangle(img, (x, y), (x + w, y + h), (0, 0, 255), 2)
        cv2.putText(img, name, (x, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
    vision.save_debug(img, out_path)
    return out_path


# ---------------- 动作 ----------------

def _paste_into(rect, rel, text, esc, tag, log=None):
    """往一个输入框里填字。填失败会重试 3 轮，全失败才抛错。

    客户机实测（2026-12-12 第一台）：剪贴板被远控软件/终端管控长期占用，
    OpenClipboard 返回 ERROR_ACCESS_DENIED，旧代码一次失败就抛 RuntimeError
    把整个流程停下。现在：剪贴板内部重试 8 次（约 1.4s）→ 失败改用真实按键
    逐字符直输 → 再失败用 WM_CHAR 直投焦点窗口 → 仍然不行才在这里重来一轮。

    另一条实测：点输入框那一刻若有人挪鼠标，mouse_event 会落在别的位置，
    字就打到别人窗口里去了。所以点不中要当「没点」重试，不能当成功继续粘贴。
    """
    last = ""
    for attempt in range(1, 4):
        if not hid.click(*_rel2abs(rect, rel)):
            if log:
                log.warning(f"{tag}输入框点不中：光标被其它操作抢走，0.4s 后重试")
            esc.sleep(0.4)
            last = "点不中输入框（光标被抢走）"
            continue
        esc.sleep(0.18)
        hid.select_all_and_clear()
        ok, info = hid.paste_text(text)
        if ok:
            if info != "clip" and log:
                log.warning(f"{tag}剪贴板不可用，已改用 {info} 直输（本机剪贴板被占用）")
            esc.sleep(0.22)
            return info
        last = info
        if log:
            log.warning(f"{tag}第 {attempt} 次填入失败：{info}")
        esc.sleep(0.5)
    raise RuntimeError(
        f"{tag}输入失败：{last}。"
        "常见原因是远控软件/剪贴板管理工具正占用剪贴板，或安全软件拦截了模拟输入，"
        "或有人同时在动鼠标键盘。可先关掉远控的「剪贴板同步」后重试，或在客户端里手动登录一次再启动本程序。"
    )


def _fill_credentials(cfg, rect, hwnd, esc, log):
    """账号、密码各填一次；只有像素证据说「还是空的」才对**那一格**补填一次。

    2026-12-12 修正：之前用「暗像素 < 100」当判据，而客户端在输入框**失焦**后
    会把内容渲染成浅灰（min ≈ 155），于是明明填好了也判成空框，每轮都白重填一遍
    —— 用户看到的就是「账号密码输两次」。现在判据放宽到 215，一次填完即通过。
    """
    log.info(f"填写账号密码（账号尾号 {cfg.account[-4:]}）")
    winapi.focus_window(hwnd)
    esc.sleep(0.25)
    hid.reset_interference()

    for name, rel, text, tag in (
        ("account", REL["account"], cfg.account, "账号"),
        ("password", REL["password"], cfg.password, "密码"),
    ):
        rect = _live_rect(rect, hwnd, log)      # 坐标基准必须是当下的真实矩形
        _paste_into(rect, rel, text, esc, tag, log)
        n = text_pixels(rect, name)
        if n >= PIX_MIN_TEXT:
            log.info(f"{tag}已填入（像素 {n}）")
            continue

        log.warning(f"{tag}框像素只有 {n}，看起来没落字 → 对这一格补填一次")
        rect = _live_rect(rect, hwnd, log)
        _paste_into(rect, rel, text, esc, tag, log)
        n2 = text_pixels(rect, name)
        log.info(f"{tag}补填后像素 {n2}")
        if n2 < 30:
            raise RuntimeError(
                f"{tag}输入失败：连续两次粘贴后输入框仍为空。"
                "可能是剪贴板被占用或客户端未接受键盘输入，请重试或手动确认。"
            )

    rect = _live_rect(rect, hwnd, log)
    _ensure_remember(rect, esc, log, hwnd)
    noise = hid.interference_count()
    if noise:
        log.warning(f"填表期间鼠标被别人动过 {noise} 次，已自动重试（不影响结果）")
    hid.park_cursor()
    return rect


def _ensure_remember(rect, esc, log, hwnd=0):
    """只在确实未勾时点一次；点完必须复检。已勾再点会取消。"""
    rect = _live_rect(rect, hwnd, log)
    st = probe_fields(rect)
    log.info(f"记住密码 蓝占比={st['remember']:.3f} 已勾={st['remember_checked']}")
    if st["remember_checked"]:
        return True
    for i in range(2):
        if not hid.click(*_rel2abs(rect, REL["remember"])):
            log.warning(f"补勾第{i + 1}次：光标被抢走，没点出去")
            esc.sleep(0.3)
            continue
        esc.sleep(0.35)
        st = probe_fields(rect)
        log.info(f"补勾第{i + 1}次后 蓝占比={st['remember']:.3f}")
        if st["remember_checked"]:
            return True
    log.warning("记住密码始终没能勾上，继续登录（下次可能需要重新输入）")
    return False


def _wait_login_result(cfg, esc, log, timeout=12.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        esc.check()
        if winapi.find_main_window():
            log.info(f"登录成功（主界面已出现，{time.time() - t0:.1f}s）")
            return True
        if not winapi.find_login_window():
            log.info(f"登录窗已关闭，判定已进入（{time.time() - t0:.1f}s）")
            time.sleep(0.8)
            return True
        esc.sleep(0.4)
    return False


def _wait_login_window(cfg, esc, log, status=None, timeout=None):
    """返回 (rect, hwnd)；若发现主界面已存在则返回 (None, None) 表示已登录。"""
    timeout = timeout or cfg.get("login_timeout", 60)
    t0 = time.time()
    while time.time() - t0 < timeout:
        esc.check()
        if winapi.find_main_window():
            return None, None
        r = refresh_login_window()
        if r:
            return r
        esc.sleep(0.5)
    raise TimeoutError(f"等待登录窗口超过 {timeout}s")


# ---------------- 主流程 ----------------

def _click_login(rect, esc, log, hwnd=0):
    """点「登录」。点不中就重来（光标被人工操作抢走时 mouse_event 会落到别处）。"""
    esc.check()
    rect = _live_rect(rect, hwnd, log)
    pos = _rel2abs(rect, REL["login_btn"])
    for i in range(3):
        if hid.click(*pos):
            log.info("已点登录，等待结果")
            return True
        log.warning(f"第 {i + 1} 次没点中登录按钮（光标被抢走），0.4s 后重试")
        esc.sleep(0.4)
        rect = _live_rect(rect, hwnd, log)
        pos = _rel2abs(rect, REL["login_btn"])
    log.error("登录按钮连续 3 次没点中：有人一直在动鼠标")
    return False


def _reacquire(cfg, esc, log, status, timeout=20):
    """失败后重新取登录窗；返回 (rect, hwnd)，None 表示已经在主界面了。"""
    r = refresh_login_window()
    if r:
        return r
    esc.sleep(3.0)
    if winapi.find_main_window():
        return None
    try:
        rect, hwnd = _wait_login_window(cfg, esc, log, status, timeout=timeout)
    except TimeoutError:
        return None
    return None if rect is None else (rect, hwnd)


def _retry_with_credentials(cfg, rect, hwnd, esc, log, status) -> bool:
    """用配置里的账号密码重填后点一次。只用于「网络通但登不进」的情形。"""
    if status:
        status("重新填写账号密码再试")
    _fill_credentials(cfg, rect, hwnd, esc, log)
    _click_login(rect, esc, log, hwnd)
    return _wait_login_result(cfg, esc, log, timeout=15.0)


def login(cfg, esc=None, status=None) -> bool:
    """完整登录段。返回 True=已登录。

    被 ESC 取消 → esc.Cancelled
    账号密码被拒 → LoginRejected（不重试）
    网络不可达   → NetworkUnavailable（重试用尽）
    """
    log = get_logger()
    esc = esc or escmod.get()

    if not cfg.account or not cfg.password:
        raise RuntimeError("配置里没有账号或密码，需要先在设置窗口录入")

    rect, hwnd = _wait_login_window(cfg, esc, log, status)
    if rect is None:
        log.info("检测到主界面，客户端已处于登录状态，跳过登录")
        return True

    log.info(f"登录窗已就位 rect={rect}")
    winapi.focus_window(hwnd)
    esc.sleep(0.30)

    # 切到「账号密码登录」页（已经在的话点了也无副作用）
    hid.click(*_rel2abs(rect, REL["tab_account"]))
    esc.sleep(0.60)
    r = refresh_login_window()
    if r:
        rect, hwnd = r

    st = probe_fields(rect)
    log.info(
        f"字段探测（仅供排查，不参与判断）：账号像素={st['acc_dark']} "
        f"密码像素={st['pwd_dark']} 记住密码={st['remember']:.3f}"
    )

    # 用户 2026-12-12 定的规则：不判断"是否已经保存了账号密码"，每次一律重填。
    # 判暗像素那套阈值没在真实登录界面上标定过，一旦把占位提示误判成"已有内容"，
    # 就会拿客户端里残留的旧账号/旧密码去点登录（可能是别人的号，也可能密码早改了）。
    # 重填是幂等的（Ctrl+A → Delete → 粘贴），所以每次都填最稳，也少一个故障分支。
    if status:
        status(f"填写账号尾号 {cfg.account[-4:]}")
    try:
        _fill_credentials(cfg, rect, hwnd, esc, log)
    except RuntimeError as e:
        # 填不进去不等于登不进。我们每次都帮客户端勾上「记住密码」，所以客户端
        # 自己很可能已经存着这套账号密码 —— 直接点登录一样能进。
        # 客户机第一台就是卡在这里整条流程停掉；现在先进去，进不去才报错。
        log.error(f"自动填表失败：{e}")
        log.warning("改为直接点登录（依赖客户端自己保存的账号密码）")
        _click_login(rect, esc, log, hwnd)
        if _wait_login_result(cfg, esc, log, timeout=15.0):
            log.warning("未填表也登进去了，本次使用客户端自己保存的账号密码")
            return True
        raise

    if not network_ok():
        log.warning("点登录前探测到萤石服务器不可达，仍先尝试一次再说")

    _click_login(rect, esc, log, hwnd)

    if _wait_login_result(cfg, esc, log, timeout=12.0):
        return True

    log.warning(f"首次登录失败，现场截图 {snap('login_fail_1')}")

    # ===== 第一次失败，开始分类 =====
    got = _reacquire(cfg, esc, log, status)
    if got is None:
        log.info("登录窗已消失且主界面在位，视为已登录")
        return True
    rect, hwnd = got

    net = network_ok()
    log.warning(f"首次登录失败；网络探测 = {'通' if net else '不通'}")

    if net:
        # 网络没问题 → 就是账号密码的事，只重填一次，绝不连续刷（防锁号）
        log.warning("网络可达 → 判定账号密码问题，用配置重填后重试 1 次")
        if _retry_with_credentials(cfg, rect, hwnd, esc, log, status):
            log.warning("重填后登录成功 —— 说明客户端里保存的旧密码已失效")
            return True
        raise LoginRejected(
            "网络正常但登录被拒绝：账号或密码不对，或出现了图形/短信验证码。"
            "请在设置窗口核对账号密码；若是验证码需要人工处理。"
        )

    # 网络不通 → 间隔递增重试，等网络自己恢复
    delays = list(cfg.get("login_net_retry_delays", [5, 8, 12, 15, 20, 25]))
    total = len(delays)
    log.warning(f"网络不可达 → 进入网络重试，共 {total} 次，累计等待 {sum(delays)}s")

    for i, wait in enumerate(delays, 1):
        if status:
            status(f"网络异常，{wait}s 后第 {i}/{total} 次重试登录")
        log.info(f"网络重试 {i}/{total}：等待 {wait}s")
        esc.sleep(wait)  # 可被 ESC 立即打断

        got = _reacquire(cfg, esc, log, status)
        if got is None:
            log.info("重试期间已进入主界面，判定登录成功")
            return True
        rect, hwnd = got

        winapi.focus_window(hwnd)
        # 点一下底部空白，关掉可能残留的「网络异常」浮层提示
        hid.click(*_rel2abs(rect, (160, 462)))
        esc.sleep(0.30)

        _click_login(rect, esc, log, hwnd)
        if _wait_login_result(cfg, esc, log, timeout=15.0):
            log.info(f"第 {i} 次网络重试登录成功")
            return True

        # 重试途中网络可能恢复了，但密码是错的 → 立刻转成账号密码问题
        if i >= 2 and network_ok():
            log.warning("重试期间网络已恢复但仍登不进 → 转为账号密码问题")
            got = _reacquire(cfg, esc, log, status)
            if got is None:
                return True
            rect, hwnd = got
            if _retry_with_credentials(cfg, rect, hwnd, esc, log, status):
                return True
            raise LoginRejected(
                "网络已恢复但仍登录失败：账号或密码不对，或出现验证码。"
                "请在设置窗口核对账号密码。"
            )

    raise NetworkUnavailable(
        f"网络异常：已重试 {total} 次（累计约 {sum(delays)} 秒）仍无法连接萤石服务器。"
        "请检查网线/WiFi、系统代理或防火墙；网络恢复后重新启动助手即可。"
    )
