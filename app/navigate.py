"""页面导航：登录后先落到「工作台」，必须点「视频监控」卡片才进得了视频监控页。

这一步是最容易漏的：工作台首页看起来"已经登录成功"，但轮巡图标只存在于
视频监控页里。之前直接去找轮巡图标，必然 3 次匹配失败然后停住。

判定方式（全部走视觉，不依赖控件树，Qt WebEngine 拿不到控件）：

1. 先看轮巡图标在不在 —— 在，说明已经在视频监控页，直接返回（幂等，可重复调用）。
2. 不在 → 在工作台里找「视频监控」卡片图标模板 tpl/video_card.png，
   匹配到就点它的中心。
3. 点完等页面切换：每 0.6s 找一次轮巡图标，最多等 page_timeout 秒。
4. 还没进 → 整体重来最多 3 轮（可能是卡片没点中、或界面还在渲染）。
5. 3 轮都进不去 → 抛 PatrolError，报「没找到视频监控入口」。
6. 进到视频监控页之后，左侧组织结构经常是「组织下无设备」（服务器慢/刚登录没拉回列表），
   此时方案列表是空的，直接开轮巡只会拿到空方案。ensure_devices_loaded() 负责反复点
   「铺满」右边那个刷新按钮，直到设备卡片出来（现场经验：经常要连点很多次）。

卡片的相对位置（主窗口 1366×768 上实测）：
  图标 60×60 在窗口内 (58,164)-(118,224)，中心 (88,194)
  但这只是参考，实际一律用模板匹配定位，主窗口大小/位置变了也不影响。
"""
import time

import numpy as np
import win32api
import win32gui

from . import esc as escmod
from . import hid, vision, winapi
from .logger import get_logger

TPL_DIR = None

_TPL_CARD = None      # 工作台上的「视频监控」卡片图标
_TPL_PATROL = None    # 视频监控页里的轮巡图标（复用 patrol 的那张）
_TPL_RUNNING = None   # 轮巡进行中的「|| 暂停  ■ 结束」那一行
_TPL_REFRESH = None   # 左栏「铺满」右边那个刷新小按钮
_TPL_NODEV = None     # 设备列表为空时的「组织下无设备」占位图标
_TPL_VTAB = None      # 顶部的「视频监控 ✕」标签页
_TPL_RELOAD = None    # 「服务器开小差了~」错误页上的「重新加载」按钮

CARD_THRESHOLD = 0.80
PATROL_THRESHOLD = 0.80
RUNNING_THRESHOLD = 0.75
REFRESH_THRESHOLD = 0.80
NODEV_THRESHOLD = 0.80
VTAB_THRESHOLD = 0.85
RELOAD_THRESHOLD = 0.85   # 错误页实测 1.0000，正常页 0 命中，留 0.85 余量

# 「视频监控」标签只在窗口顶部这条里
VTAB_SEARCH_PX = (150, 20, 600, 110)

# 「暂停/结束」只在主窗口左下角这块出现，限定搜索区能把误判压到接近 0
RUNNING_SEARCH_REL = (0.00, 0.88, 0.35, 1.00)

# 左栏工具条（「全部设备」下拉 / 「铺满」/ 刷新按钮那一行）。
# 注意：Qt 左栏是**固定像素布局**，窗口放大/全屏时控件不会跟着放大，
# 所以主搜索框用「相对主窗口左上角的固定像素」，比例框只作兜底。
# 1366×768 实测：刷新按钮 bbox (243,158)-(282,197)，中心 (262,177)。
DEV_TOOLBAR_PX = (108, 136, 330, 216)
DEV_TOOLBAR_REL = (0.070, 0.160, 0.250, 0.300)   # 兜底
REFRESH_BTN_OFFSET = (262, 177)

# 设备列表本体：工具条以下到底部。最后一个数负数表示「距窗口底边多少像素」。
DEV_AREA_PX = (0, 212, 212, -40)
DEV_AREA_REL = (0.00, 0.270, 0.160, 0.950)       # 兜底

# 设备区「内容占比」阈值：判「设备卡片出来了没有」。
# 1366×768 实测：设备已加载 0.909 / 「组织下无设备」空态 0.357，阈值 0.65 分得很开。
# 之所以不能只用「空态占位图标在不在」：点完刷新后占位图标会先消失、设备还没出来，
# 这个中间态既不是空、也不是就绪，只看占位图标就会误判成已加载 → 拿着空方案去开轮巡。
DEV_FILL_MIN = 0.65


class PageError(RuntimeError):
    """页面没能切换到位，需要人工介入。"""


def init(tpl_dir):
    global TPL_DIR, _TPL_CARD, _TPL_PATROL, _TPL_RUNNING, _TPL_REFRESH, _TPL_NODEV, _TPL_VTAB, _TPL_RELOAD
    TPL_DIR = str(tpl_dir)
    _TPL_CARD = vision.load_tpl(f"{TPL_DIR}/video_card.png")
    _TPL_PATROL = vision.load_tpl(f"{TPL_DIR}/patrol_icon.png")
    _TPL_RUNNING = vision.load_tpl(f"{TPL_DIR}/patrol_running.png")
    _TPL_REFRESH = vision.load_tpl(f"{TPL_DIR}/refresh_btn.png")
    _TPL_NODEV = vision.load_tpl(f"{TPL_DIR}/no_device.png")
    _TPL_VTAB = vision.load_tpl(f"{TPL_DIR}/video_tab.png")
    _TPL_RELOAD = vision.load_tpl(f"{TPL_DIR}/reload_btn.png")


def _main_win():
    got = winapi.find_main_window()
    if not got:
        raise PageError("找不到客户端主窗口（可能被关掉了）")
    return got[1], got[0]


def _find_patrol_icon(rect):
    """在主窗口里找轮巡图标，返回屏幕绝对中心坐标或 None。"""
    if _TPL_PATROL is None:      # init() 还没跑（例如单元调试时）直接当没找到
        return None
    l, t, r, b = rect
    img = vision.grab_screen()
    sub = img[max(0, t):b, max(0, l):r]
    hit = vision.match_one(sub, _TPL_PATROL, PATROL_THRESHOLD)
    if not hit:
        return None
    x, y, sc = hit
    return (
        l + x + _TPL_PATROL.shape[1] // 2,
        t + y + _TPL_PATROL.shape[0] // 2,
        sc,
    )


def _find_video_tab(rect=None):
    """顶部「视频监控 ✕」标签页在不在 —— 这是「已经进了视频页」的**第二个判据**。

    为什么必须有它：设备列表为空的时候，左下角那个轮巡图标会**整个消失**，
    只看图标就会把「已经进了视频页」误判成「还在工作台」，然后反复点卡片、
    最后抛「没找到视频监控入口」。现场 14:40 就是这么错的。
    """
    if _TPL_VTAB is None:
        return False
    if rect is None:
        rect, _ = _main_win()
    img = vision.grab_screen()
    return _match_in(img, _px_box(rect, VTAB_SEARCH_PX), _TPL_VTAB, VTAB_THRESHOLD) is not None


def in_video_page() -> bool:
    """当前是否已经在视频监控页。

    两条判据取并集：轮巡图标可见 或 顶部「视频监控」标签可见
    （设备为空时图标会消失，只能靠标签认）。
    """
    rect, _hwnd = _main_win()
    return _find_patrol_icon(rect) is not None or _find_video_tab(rect)


def patrol_running(rect=None) -> bool:
    """轮巡是否已经在跑。

    轮巡一启动，左下角的「轮巡」图标会消失，换成一整条「⇢下一组 / ||暂停 / ■结束」。
    所以不能再用轮巡图标判断「在不在视频页」——这是现场实跑踩到的坑：
    轮巡正在播的时候重跑助手，会误判成"不在视频页"，然后连点 3 轮卡片全部失败，
    最后抛 PageError 停住。
    """
    if rect is None:
        rect, _ = _main_win()
    if _TPL_RUNNING is None:
        return False
    l, t, r, b = rect
    w, h = r - l, b - t
    if w <= 0 or h <= 0:
        return False
    rx0, ry0, rx1, ry1 = RUNNING_SEARCH_REL
    x0, y0 = max(0, l + int(w * rx0)), max(0, t + int(h * ry0))
    x1, y1 = min(r, l + int(w * rx1)), min(b, t + int(h * ry1))
    img = vision.grab_screen()
    sub = img[y0:y1, x0:x1]
    th, tw = _TPL_RUNNING.shape[:2]
    if sub.size == 0 or sub.shape[0] < th or sub.shape[1] < tw:
        return False
    return vision.match_one(sub, _TPL_RUNNING, RUNNING_THRESHOLD) is not None


def _find_reload(rect=None):
    """找「服务器开小差了~ + 重新加载」错误页，返回按钮中心或 None。"""
    if _TPL_RELOAD is None:
        return None
    if rect is None:
        rect, _ = _main_win()
        if not rect:
            return None
    l, t, r, b = rect
    img = vision.grab_screen()
    sub = img[max(0, t):max(0, b), max(0, l):max(0, r)]
    if sub.size == 0:
        return None
    hit = vision.match_one(sub, _TPL_RELOAD, RELOAD_THRESHOLD)
    if not hit:
        return None
    x, y, sc = hit
    return (l + x + _TPL_RELOAD.shape[1] // 2, t + y + _TPL_RELOAD.shape[0] // 2, sc)


def recover_error_page(esc=None, log=None, status=None) -> bool:
    """页面拉取失败时（「服务器开小差了~」+「重新加载」）点一下重新加载。

    必须单独处理这张页：它会把整个工作台顶掉，卡片区根本不存在。
    原逻辑会当成「没找到视频监控入口」，连试 3 轮后报「请确认有视频监控权限」，
    方向完全错 —— 2026-12-12 压测第 10 轮就是这么失败的（服务端偶发 500）。
    """
    esc = esc or escmod.get()
    log = log or get_logger()
    got = _find_reload()
    if not got:
        return False
    cx, cy, sc = got
    log.warning(f"页面加载失败（服务器开小差了）→ 点「重新加载」({cx},{cy}) score={sc:.3f}")
    if status:
        status("页面加载失败，正在重新加载")
    hid.click(cx, cy, after=0.6)
    hid.park_cursor()
    esc.sleep(2.2)      # 重新加载要再走一次网络请求
    return True


def page_state() -> str:
    """当前页面处于哪一种状态，供总流程决定要不要重走一遍。

    "fullscreen" 已在全屏轮巡（主窗口铺满屏幕）
    "running"    轮巡在跑但没全屏（左下角有暂停/结束）
    "video"      在视频监控页，但还没开始轮巡（轮巡图标可见）
    "other"      工作台首页或其它页面，需要点「视频监控」卡片
    """
    rect, _ = _main_win()
    l, t, r, b = rect
    sw = win32api.GetSystemMetrics(0)
    sh = win32api.GetSystemMetrics(1)
    if (r - l) >= sw * 0.96 and (b - t) >= sh * 0.88:
        return "fullscreen"
    if patrol_running(rect):
        return "running"
    if _find_patrol_icon(rect):
        return "video"
    # 设备列表为空时左下角轮巡图标会整个消失，但「视频监控」标签还在 —— 这也算已经在视频页，
    # 后续 ensure_devices_loaded() 会把设备刷回来、图标自然就出来了。
    if _find_video_tab(rect):
        return "video"
    return "other"


def _find_card(rect):
    """在工作台里找「视频监控」卡片图标，返回屏幕绝对中心坐标或 None。"""
    if _TPL_CARD is None:
        return None
    l, t, r, b = rect
    img = vision.grab_screen()
    sub = img[max(0, t):b, max(0, l):r]
    hit = vision.match_one(sub, _TPL_CARD, CARD_THRESHOLD)
    if not hit:
        return None
    x, y, sc = hit
    return (
        l + x + _TPL_CARD.shape[1] // 2,
        t + y + _TPL_CARD.shape[0] // 2,
        sc,
    )


def enter_video_page(cfg, esc=None, status=None, timeout=None) -> bool:
    """确保进入视频监控页。已在里面则立即返回（幂等）。

    被 ESC 取消抛 esc.Cancelled；进不去抛 PageError。
    """
    log = get_logger()
    esc = esc or escmod.get()
    timeout = float(timeout if timeout is not None else cfg.get("page_timeout", 15))

    rect, hwnd = _main_win()
    st = page_state()
    if st in ("video", "running", "fullscreen"):
        log.info(f"已经在视频监控区域（状态={st}），跳过导航")
        return True

    # 工作台整页加载失败时先点「重新加载」，不然下面的卡片匹配必然全空
    reload_used = 0
    for _ in range(2):
        if not recover_error_page(esc, log, status):
            break
        reload_used += 1
        esc.check()
        if page_state() in ("video", "running", "fullscreen"):
            return True

    for round_no in range(1, 4):
        esc.check()
        rect, hwnd = _main_win()
        winapi.focus_window(hwnd)
        esc.sleep(0.4)

        # 工作台首帧常常还没渲染完。原来固定 sleep 1.2s 再找，压测 10 轮里 9 轮
        # 第一次都匹配不到，等于每轮白等 1.2 秒。改成 0.35s 一轮、最多 3s，
        # 一出来立刻点。
        card = None
        t_card = time.time()
        while time.time() - t_card < 3.0:
            esc.check()
            card = _find_card(rect)
            if card:
                break
            # 有可能其实已经进了视频页，只是上一帧没渲染完
            if page_state() in ("video", "running", "fullscreen"):
                log.info("等卡片期间发现已进入视频监控区域")
                return True
            esc.sleep(0.35)

        if not card:
            log.warning(f"第 {round_no} 轮：3s 内没找到「视频监控」卡片")
            # 先排除「页面整个加载失败」这一种：错误页上压根没有卡片区，
            # 直接 continue 会白跑完 3 轮，最后报一个完全不对的权限错误
            if reload_used < 3 and recover_error_page(esc, log, status):
                reload_used += 1
            continue

        cx, cy, sc = card
        log.info(f"第 {round_no} 轮：点「视频监控」卡片 ({cx},{cy}) score={sc:.3f}")
        if status:
            status("进入视频监控页")
        hid.click(cx, cy, after=0.8)
        hid.park_cursor()

        # 等页面切换：视频监控页一出来，轮巡图标就在左下角
        t0 = time.time()
        devices_kicked = False
        while time.time() - t0 < timeout:
            esc.check()
            r_now, _ = _main_win()
            got = _find_patrol_icon(r_now)
            if got:
                log.info(f"已进入视频监控页（轮巡图标 score={got[2]:.3f}，"
                         f"用了 {time.time() - t0:.1f}s）")
                return True
            # 标签已经出来 → 页面确实进去了，只是设备没加载导致轮巡图标不显示。
            # 这时候干等没用，必须先把设备刷新回来（现场 14:40 就是卡在这儿）。
            if not devices_kicked and _find_video_tab(r_now):
                devices_kicked = True
                log.info("「视频监控」标签已出现，但轮巡图标还没出来 → 检查设备列表")
                try:
                    ensure_devices_loaded(cfg, esc, status)
                except PageError as e:
                    log.warning(f"设备列表没能刷出来：{e}")
                continue
            esc.sleep(0.6)
        log.warning(f"第 {round_no} 轮点完卡片 {timeout:.0f}s 内没进视频监控页")

    raise PageError(
        "没能进入「视频监控」页：工作台里的视频监控卡片没匹配到，或点了没反应。"
        "请确认账号有视频监控权限，并且客户端界面没有弹窗遮挡。"
    )


# ---------------- 设备列表就绪（「组织下无设备」→ 点刷新） ----------------
#
# 现场情况（用户 2026-12-12 补充）：登录后进到视频监控页，左侧组织结构经常是空的，
# 只显示一个「组织下无设备」的占位图标。此时轮巡对话框里的方案全是空/失败，
# 必须先点「铺满」右边那个小刷新按钮把设备拉回来。
# 而且**经常要点很多次才刷新得出来**，所以这里和「点击重试」一样做成循环。

def _rel_box(rect, rel):
    l, t, r, b = rect
    w, h = r - l, b - t
    rx0, ry0, rx1, ry1 = rel
    return (
        max(0, l + int(w * rx0)), max(0, t + int(h * ry0)),
        min(r, l + int(w * rx1)), min(b, t + int(h * ry1)),
    )


def _px_box(rect, box):
    """相对主窗口左上角的固定像素框。最后一个数若为负，表示距窗口底边多少像素。"""
    l, t, r, b = rect
    x0, y0, x1, y1 = box
    y1_abs = b + y1 if y1 < 0 else t + y1
    return (
        max(0, l + x0), max(0, t + y0),
        min(r, l + x1), min(b, y1_abs),
    )


def _match_in(img, box, tpl, threshold):
    """在 img 的 box 里找模板，返回屏幕绝对中心 (x, y, score) 或 None。"""
    x0, y0, x1, y1 = box
    sub = img[max(0, y0):y1, max(0, x0):x1]
    th, tw = tpl.shape[:2]
    if sub.size == 0 or sub.shape[0] < th or sub.shape[1] < tw:
        return None
    hit = vision.match_one(sub, tpl, threshold)
    if not hit:
        return None
    x, y, sc = hit
    return (max(0, x0) + x + tw // 2, max(0, y0) + y + th // 2, float(sc))


def _find_refresh_btn(rect=None):
    """返回刷新按钮的屏幕中心 (x, y, score)；模板没命中返回 None。

    先试固定像素框（左栏是固定布局，全屏/最大化也不变），
    再试比例框兜底（防止某些缩放下左栏被拉伸）。
    """
    if _TPL_REFRESH is None:
        return None
    if rect is None:
        rect, _ = _main_win()
    img = vision.grab_screen()
    for box in (_px_box(rect, DEV_TOOLBAR_PX), _rel_box(rect, DEV_TOOLBAR_REL)):
        got = _match_in(img, box, _TPL_REFRESH, REFRESH_THRESHOLD)
        if got:
            return got
    return None


def device_list_empty(rect=None) -> bool:
    """左侧设备列表是不是「组织下无设备」。

    判据是那个「文档 + 感叹号」占位图标（tpl/no_device.png 实测自身 1.0000、
    整屏第二高只有 0.2797，阈值 0.80 分离得很干净）。
    宁可判成空多刷几次，也不要漏判——漏判会让轮巡环节拿到空方案白等十分钟。
    """
    if _TPL_NODEV is None:
        return False
    if rect is None:
        rect, _ = _main_win()
    img = vision.grab_screen()
    for box in (_px_box(rect, DEV_AREA_PX), _rel_box(rect, DEV_AREA_REL)):
        if _match_in(img, box, _TPL_NODEV, NODEV_THRESHOLD):
            return True
    return False


def device_panel_fill(rect=None) -> float:
    """左栏设备区的「内容占比」——0 是纯白空板，1 是被缩略图铺满。

    做法：取设备区，用中位色当背景，统计偏离背景 >18 的像素比例。
    设备卡片里有视频缩略图，占比会飙到 0.9 左右；「组织下无设备」只有 0.35。
    这个指标跟设备名、设备数量、账号都无关，也不依赖任何模板，所以跨客户通用。
    """
    if rect is None:
        rect, _ = _main_win()
    box = _px_box(rect, DEV_AREA_PX)
    img = vision.grab_screen(box)
    if img.size == 0:
        return 0.0
    flat = img.reshape(-1, 3).astype("int16")
    bg = np.median(flat, axis=0)
    dev = np.abs(flat - bg).max(axis=1)
    return float((dev > 18).mean())


def devices_ready(rect=None) -> bool:
    """设备列表是不是真的加载出来了（正向判定，不是「没看到空态就算好」）。"""
    if device_list_empty(rect):
        return False
    return device_panel_fill(rect) >= DEV_FILL_MIN


def _wait_devices(esc, timeout, poll=0.35) -> bool:
    """在 timeout 秒内轮询「设备出来了没有」，一出来立刻返回 True。

    点完刷新必须给客户端加载时间：列表是异步拉的，点完立刻判一定还是空/白板。
    轮询而不是死等固定秒数，加载快的时候能省下 1~2 秒。
    """
    t0 = time.time()
    while True:
        esc.check()
        if devices_ready():
            return True
        if time.time() - t0 >= timeout:
            return False
        esc.sleep(poll)


def _ensure_foreground(hwnd, esc, log, tries=4) -> bool:
    """把客户端窗口切到最前面并确认真的在最前面。失败返回 False。

    为什么非要确认：我们的点击是「按坐标打过去」，屏幕抓图也是抓整屏。
    一旦有别的窗口压在上面，抓图看到的是别人的界面（会被当成设备列表为空），
    点击也会落到别人窗口里。这种误伤比「多等一会」代价大得多。
    """
    for i in range(tries):
        esc.check()
        if winapi.focus_window(hwnd):
            return True
        log.warning(f"第 {i + 1} 次切前台没成功，重试…")
        try:
            win32gui.ShowWindow(hwnd, 9)   # SW_RESTORE：顺手处理被最小化的情况
        except Exception:
            pass
        esc.sleep(0.6)
    return False


def ensure_devices_loaded(cfg, esc=None, status=None) -> bool:
    """确保左侧设备列表加载出来了。空列表就反复点刷新，直到出来或到上限。

    完整流程（用户 2026-12-12 现场确认）：
      进视频监控页 → 左栏可能是「组织下无设备」→ 点「铺满」右边的刷新按钮
      → **每次点完都要等它加载**（异步拉列表，有时要好几秒）→ 还是空就再点
      → 很多次才出来，所以上限给得宽。

    上限规则（用户现场经验：点很多次才出来）：
      device_refresh_max_clicks 默认 150 次
      device_refresh_budget     默认 900 秒
    先到先算失败，抛 PageError，让上层走 L2/L3 重启。
    """
    log = get_logger()
    esc = esc or escmod.get()
    if not cfg.get("ensure_device_loaded", True):
        return True

    global DEV_FILL_MIN
    DEV_FILL_MIN = float(cfg.get("device_fill_min", DEV_FILL_MIN))

    max_clicks = int(cfg.get("device_refresh_max_clicks", 150))
    budget = float(cfg.get("device_refresh_budget", 900))
    base_wait = float(cfg.get("device_refresh_wait", 2.2))
    poll = float(cfg.get("device_refresh_poll", 0.35))

    rect, hwnd = _main_win()
    # 先把客户端切到最前面。客户环境一般不会有窗口盖上来，这里只是防止
    # 抓图抓到别人界面（那会被当成「设备列表为空」而空点）。切不上来不阻断流程，
    # 只记一条日志——没必要为了这种小概率情况让整个助手停下来。
    if not _ensure_foreground(hwnd, esc, log):
        log.warning("客户端没切到最前面，仍按原坐标继续（可能抓图受遮挡）")
    esc.sleep(0.5)

    # 刚进页面时列表本身可能还在拉，先给它一点时间，别一上来就点
    if _wait_devices(esc, timeout=1.5, poll=poll):
        log.info(f"设备列表已加载（内容占比 {device_panel_fill():.2f}），跳过刷新")
        return True

    empty = device_list_empty(rect)
    fill = device_panel_fill(rect)
    log.warning(
        f"设备列表没出来（内容占比 {fill:.2f}，"
        f"{'显示「组织下无设备」' if empty else '白板/加载中'}）→ 开始反复点刷新按钮"
    )
    if status:
        status("设备列表为空，正在刷新…")

    clicks = 0
    t0 = time.time()
    pos = _find_refresh_btn(rect)

    while True:
        esc.check()
        el = time.time() - t0
        if clicks >= max_clicks or el >= budget:
            raise PageError(
                f"设备列表一直是「组织下无设备」：已点刷新 {clicks} 次、"
                f"累计 {el:.0f} 秒仍未加载（上限 {max_clicks} 次 / {budget:.0f} 秒）。"
                "通常是客户端连不上萤石服务器，请检查网络或重新登录。"
            )

        # 每 10 次重新定位一次，防止窗口挪动/尺寸变化导致坐标失效
        if pos is None or clicks % 10 == 0:
            rect, _ = _main_win()
            pos = _find_refresh_btn(rect)
        if pos is None:
            rect, _ = _main_win()
            pos = (rect[0] + REFRESH_BTN_OFFSET[0], rect[1] + REFRESH_BTN_OFFSET[1], 0.0)
            log.warning(f"刷新按钮模板没命中，用基准偏移兜底 {pos[:2]}")

        clicks += 1
        # 点完之后等它加载：间隔既是最长等待时间，也是下一次点击前的冷却
        interval = min(5.0, base_wait + (clicks // 10) * 0.4)
        log.info(f"第 {clicks} 次点刷新 ({pos[0]},{pos[1]}) score={pos[2]:.2f} "
                 f"已用 {el:.0f}s 本次最多等 {interval:.1f}s")
        if status:
            status(f"设备列表为空，第 {clicks} 次刷新…")
        hid.click(pos[0], pos[1], after=0.2)
        hid.park_cursor()

        if _wait_devices(esc, timeout=interval, poll=poll):
            log.info(f"设备列表已刷新出来（点了 {clicks} 次，用时 {time.time() - t0:.0f}s，"
                     f"内容占比 {device_panel_fill():.2f}）")
            if status:
                status("设备列表已加载")
            esc.sleep(0.8)   # 等设备卡片缩略图渲染，别急着开轮巡
            return True

        log.info(f"第 {clicks} 次刷新后仍未加载（内容占比 {device_panel_fill():.2f}）")
