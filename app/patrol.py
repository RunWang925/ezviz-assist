"""轮巡段：打开对话框 → 等方案加载（含失败重试）→ 选方案 → 确认屏蔽 → 开始轮巡 → 全屏。

### 为什么所有坐标都要按比例换算
轮巡对话框不是独立窗口，是画在客户端主界面里的一层浮层（枚举过整个进程窗口树，
只有 Qt5QWindowIcon 主窗 + 一个透明浮层，没有 Form 对话框）。所以：
  - 它的位置永远跟着主窗口走，写死绝对坐标，主窗口一动就全废；
  - 它的尺寸也会变（390×616 和 490×620 都见过）。
基准做法：先用「大白面板」把对话框 bbox 抠出来，内部元素一律用**相对面板的百分比**定位。

### 「方案加载失败, 点击重试」的处理（现场实测数据）
- 失败态模板 tpl/retry_fail.png，故障时匹配 1.0000，正常时 0.4898，阈值取 0.80。
- 正常情况点 1 次就恢复（1.8 秒左右）；网络烂的时候现场点过 **100 多次** 才恢复。
- 所以次数上限给到 200，时间上限 600 秒，**先到先算失败**，失败就报错停住。
- 用右上角 X 关掉对话框后 **2.5 秒内立刻重开，必然造出失败态**，所以重开前必须等 ≥3 秒。
"""
import time

import numpy as np

from . import esc as escmod
from . import hid, navigate, vision, winapi
from .logger import get_logger

TPL_DIR = None  # 由 init() 注入，避免依赖当前工作目录

_TPL_ICON = None
_TPL_FAIL = None

# 相对主窗口的比例（主窗 1366×768 @ (277,132) 实测标定）
MAIN_REL = {
    "icon":      (242 / 1366, 742 / 768),   # 轮巡图标中心
    "fullscreen": (886 / 1366, 740 / 768),  # 全屏显示按钮
}

# 相对对话框面板 bbox 的比例（面板 490×620 @ (715,245) 实测标定）
PANEL_REL = {
    "plan_card":  (0.3367, 0.1532),  # 方案1 卡片右侧空白（点这里选中，比点文字稳）
    "plan_dy":    0.1935,            # 方案行距 120 / 620
    "start_btn":  (0.4980, 0.9565),  # 开始轮巡按钮中心
    "block_cb":   (0.0898, 0.8919),  # 「轮巡自动屏蔽无效设备」复选框中心
    "close_x":    (0.9531, 0.0484),  # 右上角关闭 X
}

RETRY_TEXT_OFFSET = (105, 10)   # 从模板左上角偏移到蓝色「点击重试」文字上
FAIL_THRESHOLD = 0.80


class PatrolError(RuntimeError):
    """轮巡段无法继续，需要人工介入。"""


def init(tpl_dir):
    global TPL_DIR, _TPL_ICON, _TPL_FAIL
    TPL_DIR = str(tpl_dir)
    _TPL_ICON = vision.load_tpl(f"{TPL_DIR}/patrol_icon.png")
    _TPL_FAIL = vision.load_tpl(f"{TPL_DIR}/retry_fail.png")
    navigate.init(TPL_DIR)


def _prel(panel, rx, ry):
    x, y, w, h = panel
    return int(round(x + w * rx)), int(round(y + h * ry))


def _prel_main(rect, rx, ry):
    l, t, r, b = rect
    return int(round(l + (r - l) * rx)), int(round(t + (b - t) * ry))


# ---------------- 状态识别 ----------------

def detect_state(img=None):
    """返回 (状态, 面板bbox, 重试文字位置列表, 胶囊数)。

    状态："closed" 对话框不在 / "fail" 方案加载失败 / "loading" 加载中 / "ready" 可操作

    白面板必须落在客户端主窗口内——别的软件（编辑器、浏览器、聊天窗）盖在客户端上时，
    它们的大白块会被误认成轮巡对话框，这条约束是必须的。
    """
    img = vision.grab_screen() if img is None else img
    mw = winapi.find_main_window()
    # find_main_window() 返回 (hwnd, rect) —— 取的是 rect，不是 hwnd
    main_rect = mw[1] if mw else None
    panel = vision.find_white_panel(img, main_rect=main_rect)
    if not panel:
        return "closed", None, [], 0

    pts = vision.match_all(img, _TPL_FAIL, threshold=FAIL_THRESHOLD, limit=8)
    x, y, w, h = panel
    pts = [p for p in pts if x <= p[0] <= x + w and y <= p[1] <= y + h]
    if pts:
        return "fail", panel, pts, 0

    pills = [p for p in vision.count_blue_pills(img) if x <= p[0] <= x + w and y <= p[1] <= y + h]
    return ("ready" if pills else "loading"), panel, [], len(pills)


# ---------------- 基础动作 ----------------

def _main_win():
    got = winapi.find_main_window()
    if not got:
        raise PatrolError("找不到客户端主窗口（可能被关掉了）")
    return got[1], got[0]


def _click_patrol_icon(cfg, esc, log):
    rect, hwnd = _main_win()
    winapi.focus_window(hwnd)
    esc.sleep(0.35)

    l, t, r, b = rect
    hit = None
    for attempt in range(3):
        img = vision.grab_screen()
        sub = img[max(0, t):b, max(0, l):r]
        hit = vision.match_one(sub, _TPL_ICON, 0.80)
        if hit:
            break
        log.warning(f"第 {attempt + 1} 次没找到轮巡图标，稍等重试")
        esc.sleep(0.8)

    if not hit:
        # 找不到图标，多半是还在「工作台」首页 —— 先导航到视频监控页再找一次
        log.warning("主界面里没有轮巡图标，尝试导航到「视频监控」页")
        navigate.enter_video_page(cfg, esc)
        rect, hwnd = _main_win()
        l, t, r, b = rect
        img = vision.grab_screen()
        sub = img[max(0, t):b, max(0, l):r]
        hit = vision.match_one(sub, _TPL_ICON, 0.80)

    if not hit:
        raise PatrolError("找不到「轮巡」图标 —— 界面可能不在视频监控页")

    x, y, sc = hit
    cx = l + x + _TPL_ICON.shape[1] // 2
    cy = t + y + _TPL_ICON.shape[0] // 2
    log.info(f"点轮巡图标 ({cx},{cy}) score={sc:.3f}")
    hid.click(cx, cy, after=0.6)


def _wait_panel(cfg, esc, log, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        esc.check()
        st, panel, _, _ = detect_state()
        if panel:
            log.info(f"轮巡对话框已出现 {panel}")
            return panel
        esc.sleep(0.5)
    raise PatrolError(f"点了轮巡图标但 {timeout}s 内没弹出对话框")


def _close_dialog(panel, esc, log):
    pos = _prel(panel, *PANEL_REL["close_x"])
    log.info(f"关闭轮巡对话框 ({pos[0]},{pos[1]})")
    hid.click(*pos, after=0.6)
    hid.park_cursor()
    for _ in range(4):
        st, _, _, _ = detect_state()
        if st == "closed":
            return True
        esc.sleep(0.4)
    return False


# ---------------- 方案加载 + 失败重试 ----------------

def ensure_plans_ready(cfg, esc, log, status=None):
    """等到方案列表可以操作。失败态就在这里点重试，直到上限。

    上限规则（用户 2026-12-12 明确）：出现「点击重试」就一直点，
    现场见过点 100 多次才恢复；点够次数或耗够时间还不恢复，就报错停住。
    """
    max_clicks = int(cfg.get("retry_max_clicks", 200))
    budget = float(cfg.get("retry_total_budget", 600))
    i0 = float(cfg.get("retry_interval_start", 1.5))
    step = float(cfg.get("retry_interval_step", 0.2))
    imax = float(cfg.get("retry_interval_max", 3.0))
    reopen_after = int(cfg.get("retry_reopen_after", 15))
    reopen_wait = float(cfg.get("retry_reopen_wait", 3.0))
    load_timeout = float(cfg.get("plan_load_timeout", 95))

    t0 = time.time()
    clicks = 0
    streak = 0
    loading_since = None

    while True:
        esc.check()
        el = time.time() - t0
        st, panel, pts, npill = detect_state()

        if st == "ready":
            log.info(f"方案列表就绪（胶囊 {npill} 个，累计点重试 {clicks} 次，{el:.0f}s）")
            return panel

        if st == "closed":
            log.warning("轮巡对话框意外关闭，重新打开")
            snapshot = winapi.find_main_window()
            if not snapshot:
                raise PatrolError("客户端主窗口消失了")
            esc.sleep(1.0)
            _click_patrol_icon(cfg, esc, log)
            panel = _wait_panel(cfg, esc, log)
            streak = 0
            loading_since = None
            continue

        if st == "loading":
            if loading_since is None:
                loading_since = time.time()
                log.info("方案列表加载中，不点击，耐心等")
                if status:
                    status("方案列表加载中…")
            if time.time() - loading_since > load_timeout:
                raise PatrolError(f"方案列表一直转圈，超过 {load_timeout:.0f}s 没出来")
            esc.sleep(1.2)
            continue
        loading_since = None

        # ===== fail =====
        if clicks >= max_clicks or el >= budget:
            raise PatrolError(
                f"方案一直加载失败：已点重试 {clicks} 次、累计 {el:.0f} 秒仍未恢复"
                f"（上限 {max_clicks} 次 / {budget:.0f} 秒）。"
                "这通常是网络或客户端连不上服务器，请检查网络后重新开始。"
            )

        x, y, sc = pts[0]
        cx, cy = x + RETRY_TEXT_OFFSET[0], y + RETRY_TEXT_OFFSET[1]
        clicks += 1
        streak += 1
        log.info(f"第 {clicks} 次点「点击重试」({cx},{cy}) 剩 {len(pts)} 处 score={sc:.2f} "
                 f"用时 {el:.0f}s")
        if status:
            status(f"方案加载失败，第 {clicks} 次重试…")
        hid.click(cx, cy, after=0.15)

        interval = min(imax, i0 + (clicks // 10) * step)
        esc.sleep(interval)

        # 连续失败太多次 → 关掉等 3s 再重开（2.5s 内重开会自己造出失败，必须 ≥3s）
        if streak >= reopen_after and clicks < max_clicks:
            log.warning(f"连续 {streak} 次失败，关掉对话框等 {reopen_wait}s 再重开")
            _close_dialog(panel, esc, log)
            esc.sleep(reopen_wait)
            _click_patrol_icon(cfg, esc, log)
            _wait_panel(cfg, esc, log)
            streak = 0


# ---------------- 选方案 / 复选框 / 开始 ----------------

def select_plan(cfg, esc, log, panel, status=None):
    """选方案。重复点不会取消选中（实测连点 3 次按钮白字恒为 161），所以可以放心补点。"""
    idx = int(cfg.get("plan_index", 0))
    x0, y0 = _prel(panel, *PANEL_REL["plan_card"])
    cy = int(round(y0 + panel[3] * PANEL_REL["plan_dy"] * idx))
    pos = (x0, cy)

    if status:
        status(f"选择第 {idx + 1} 个方案")
    log.info(f"点第 {idx + 1} 个方案卡片 {pos}")
    hid.click(*pos, after=0.5)
    return pos


def ensure_block_invalid(cfg, esc, log, panel, status=None):
    """确认「轮巡自动屏蔽无效设备」是勾上的。已勾再点会取消，所以必须先判后点。"""
    if not cfg.get("block_invalid_devices", True):
        return True

    cx, cy = _prel(panel, *PANEL_REL["block_cb"])
    box = (cx - 11, cy - 11, 22, 22)

    for i in range(4):
        esc.check()
        ratio = vision.blue_ratio(vision.crop(vision.grab_screen(), box))
        log.info(f"屏蔽无效设备 蓝占比={ratio:.3f}")
        if ratio > 0.30:
            if status:
                status("已确认屏蔽无效设备")
            return True
        if ratio < 0.10:
            log.info(f"未勾选 → 点一次 ({cx},{cy})")
            hid.click(cx, cy, after=0.45)
        else:
            log.info("复选框处于中间态，等 0.3s 再看")
            esc.sleep(0.3)

    log.warning("屏蔽无效设备复选框没能确认勾上，继续（可能影响离线设备参与轮巡）")
    return False


def start_patrol(cfg, esc, log, panel, status=None):
    pos = _prel(panel, *PANEL_REL["start_btn"])
    for attempt in range(3):
        esc.check()
        log.info(f"点「开始轮巡」({pos[0]},{pos[1]}) 第 {attempt + 1} 次")
        if status:
            status("开始轮巡…")
        hid.click(*pos, after=0.8)
        # 对话框应该消失
        for _ in range(10):
            st, panel2, _, _ = detect_state()
            if st == "closed":
                log.info("轮巡已开始（对话框已关闭）")
                return True
            if panel2:
                panel = panel2
            esc.sleep(0.4)
        log.warning("点开始轮巡后对话框还在，重新确认方案后再点")
        select_plan(cfg, esc, log, panel, status)
        ensure_block_invalid(cfg, esc, log, panel, status)
    raise PatrolError("连点 3 次「开始轮巡」都没关掉对话框，方案可能没选中")


def go_fullscreen(cfg, esc, log, status=None):
    rect, hwnd = _main_win()
    l, t, r, b = rect
    w0, h0 = r - l, b - t

    if status:
        status("切换全屏显示")
    # 全屏按钮要等画面出来才有，先给 3 秒
    esc.sleep(3.0)
    for attempt in range(3):
        esc.check()
        rect, hwnd = _main_win()
        pos = _prel_main(rect, *MAIN_REL["fullscreen"])
        log.info(f"点「全屏显示」({pos[0]},{pos[1]}) 第 {attempt + 1} 次")
        hid.click(*pos, after=1.2)

        rect2, _ = _main_win()
        l2, t2, r2, b2 = rect2
        if (r2 - l2) > w0 * 1.15 or (b2 - t2) > h0 * 1.15:
            log.info(f"已全屏，窗口变为 {r2 - l2}x{b2 - t2}")
            return True
        esc.sleep(1.0)

    log.warning("没检测到窗口变大，可能全屏按钮位置不对；轮巡本身已在跑，继续")
    return False


# ---------------- 总流程 ----------------

def run(cfg, esc=None, status=None) -> bool:
    log = get_logger()
    esc = esc or escmod.get()
    if _TPL_ICON is None:
        raise PatrolError("patrol.init(tpl_dir) 还没调用")

    # 先看当前处在什么状态。
    # 关键：轮巡一启动，左下角「轮巡」图标就消失了，换成「暂停/结束」。
    # 所以这里必须能认出「已经在跑」，否则重跑助手会把整条轮巡再启一遍，
    # 甚至因为找不到图标而直接报错停住（现场实跑踩到过）。
    st = navigate.page_state()
    log.info(f"轮巡前页面状态 = {st}")

    if st == "fullscreen":
        log.info("已经是全屏轮巡状态，无需任何操作")
        if status:
            status("已在全屏轮巡")
        return True

    if st == "running":
        log.info("轮巡已在进行（左下角有暂停/结束），跳过方案选择，直接切全屏")
        if status:
            status("轮巡已在运行，切换全屏")
        esc.sleep(1.0)
        if cfg.get("auto_fullscreen", True):
            go_fullscreen(cfg, esc, log, status)
        log.info("轮巡段完成（复用已在运行的轮巡）")
        return True

    # 登录后落在「工作台」首页，必须先点「视频监控」卡片才进得了视频监控页。
    # 这一步是幂等的：已经在视频监控页就直接返回。
    if status:
        status("进入视频监控页")
    navigate.enter_video_page(cfg, esc)

    # 进到视频监控页之后，左侧组织结构经常是「组织下无设备」——此时方案列表是空的，
    # 直接开轮巡只会拿到空方案。必须先把设备刷新出来，而且要反复点刷新（现场经验）。
    if status:
        status("检查设备列表")
    navigate.ensure_devices_loaded(cfg, esc, status)

    if status:
        status("打开轮巡")
    _click_patrol_icon(cfg, esc, log)
    panel = _wait_panel(cfg, esc, log)
    panel = ensure_plans_ready(cfg, esc, log, status)

    select_plan(cfg, esc, log, panel, status)
    esc.sleep(0.3)
    ensure_block_invalid(cfg, esc, log, panel, status)
    esc.sleep(0.3)
    start_patrol(cfg, esc, log, panel, status)

    if cfg.get("auto_fullscreen", True):
        go_fullscreen(cfg, esc, log, status)

    log.info("轮巡段完成")
    return True
