"""视觉判定：截屏、模板匹配（多目标）、颜色统计。

所有阈值都是本机 1920x1080 / DPI100 实测标定的，改动前先看 PROBE 数据。
"""
import os

import cv2
import numpy as np
from PIL import Image, ImageGrab

_TPL_CACHE = {}


def grab_screen(bbox=None) -> np.ndarray:
    """返回 BGR 全屏图。bbox=(l,t,r,b) 可只截局部。"""
    im = ImageGrab.grab(bbox=bbox, all_screens=True)
    return np.ascontiguousarray(np.array(im.convert("RGB"))[:, :, ::-1])


def load_tpl(path: str) -> np.ndarray:
    p = os.path.abspath(path)
    if p not in _TPL_CACHE:
        im = Image.open(p).convert("RGB")
        _TPL_CACHE[p] = np.ascontiguousarray(np.array(im)[:, :, ::-1])
    return _TPL_CACHE[p]


def match_all(img: np.ndarray, tpl: np.ndarray, threshold=0.80, limit=8, nms_pad=14):
    """多目标模板匹配，返回 [(x, y, score)]，按 y 再 x 排序。"""
    if img.shape[0] < tpl.shape[0] or img.shape[1] < tpl.shape[1]:
        return []
    res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    th, tw = tpl.shape[:2]
    pts, work = [], res.copy()
    for _ in range(limit):
        _, v, _, loc = cv2.minMaxLoc(work)
        if v < threshold:
            break
        pts.append((int(loc[0]), int(loc[1]), float(v)))
        y0, y1 = max(0, loc[1] - nms_pad), min(work.shape[0], loc[1] + th + nms_pad)
        x0, x1 = max(0, loc[0] - nms_pad), min(work.shape[1], loc[0] + tw + nms_pad)
        work[y0:y1, x0:x1] = 0
    pts.sort(key=lambda t: (t[1], t[0]))
    return pts


def match_one(img: np.ndarray, tpl: np.ndarray, threshold=0.80):
    """返回最佳匹配 (x, y, score) 或 None。"""
    if img.shape[0] < tpl.shape[0] or img.shape[1] < tpl.shape[1]:
        return None
    res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    _, v, _, loc = cv2.minMaxLoc(res)
    if v < threshold:
        return None
    return (int(loc[0]), int(loc[1]), float(v))


def crop(img: np.ndarray, rect) -> np.ndarray:
    x, y, w, h = rect
    return img[max(0, y):y + h, max(0, x):x + w]


def blue_ratio(region: np.ndarray, min_b=180, min_br=60, min_bg=40) -> float:
    """蓝色像素占比。复选框：>0.30 已勾，<0.10 未勾。"""
    if region.size == 0:
        return 0.0
    b = region[:, :, 0].astype(int)
    g = region[:, :, 1].astype(int)
    r = region[:, :, 2].astype(int)
    m = (b - r > min_br) & (b > min_b) & (b - g > min_bg)
    return float(m.mean())


def white_pixel_count(region: np.ndarray, thr=235) -> int:
    """亮白像素数。开始轮巡按钮：禁用 0，启用约 161。"""
    if region.size == 0:
        return 0
    return int((np.min(region, axis=2) >= thr).sum())


def count_blue_pills(img: np.ndarray, wmin=100, wmax=130, hmin=24, hmax=34, area_min=1500) -> list:
    """数方案标签那种浅蓝小胶囊，返回 bbox 列表。"""
    b = img[:, :, 0].astype(int)
    g = img[:, :, 1].astype(int)
    r = img[:, :, 2].astype(int)
    mask = ((b - r > 55) & (b > 190) & (b - g > 30)).astype(np.uint8) * 255
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    out = []
    for s in stats[1:]:
        x, y, w, h, a = s
        if a > area_min and wmin <= w <= wmax and hmin <= h <= hmax:
            out.append((int(x), int(y), int(w), int(h)))
    out.sort(key=lambda t: t[1])
    return out


def save_debug(img: np.ndarray, path: str):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    Image.fromarray(np.ascontiguousarray(img[:, :, ::-1])).save(path)


# ---------------- 输入框内容判定 ----------------
# Qt WebEngine 的输入框读不到文字（无 UIA 控件树、无窗口文本），只能看像素。
# 关键区分：真实输入是深色字符（#333 级，min RGB < 100）；
#          占位提示「请输入账号/密码」是浅灰（#A0 级，min RGB 约 150~190）。
# 用暗像素计数就能把「有内容」和「只有占位符」分开，比 OCR 稳且快 20 倍。

def dark_pixel_count(region: np.ndarray, thr=100) -> int:
    """暗像素个数：真实字符 ≈ 几百，占位灰字 ≈ 0，空框 = 0。"""
    if region.size == 0:
        return 0
    return int((np.min(region, axis=2) < thr).sum())


def input_has_text(region: np.ndarray, thr=100, min_dark=25):
    """返回 (是否有真实内容, 暗像素数)。阈值保守：宁可判「没有」也不要误判。"""
    n = dark_pixel_count(region, thr)
    return n >= min_dark, n


def dark_ratio(region: np.ndarray, thr=100) -> float:
    if region.size == 0:
        return 0.0
    return float((np.min(region, axis=2) < thr).mean())


def rect_overlap_ratio(inner, outer) -> float:
    """inner 被 outer 覆盖的面积比例。用来排除「别的软件的白窗口」。"""
    x, y, w, h = inner
    l, t, r, b = outer
    if w <= 0 or h <= 0:
        return 0.0
    ix = max(0, min(x + w, r) - max(x, l))
    iy = max(0, min(y + h, b) - max(y, t))
    return (ix * iy) / float(w * h)


def find_white_panel(img: np.ndarray, wmin=380, wmax=640, hmin=500, hmax=780, main_rect=None):
    """找「选择轮巡方案」对话框那块大白面板，返回 (x, y, w, h) 或 None。

    客户端主界面是深色的，对话框是纯白大块，用最严格的白阈值 + 形态学闭运算
    就能稳定抠出来。面板尺寸会随主窗口变，所以内部元素都用面板 bbox 做比例换算。

    main_rect 必须传：只要别的软件（编辑器、浏览器、聊天窗）盖在客户端上，
    它的大白面板就会被误认成轮巡对话框。要求候选面板 ≥85% 落在主窗口内。
    """
    if img.size == 0:
        return None
    mn = np.min(img, axis=2).astype(np.int32)
    m = (mn >= 253).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    best = None
    for s in stats[1:]:
        x, y, w, h, a = int(s[0]), int(s[1]), int(s[2]), int(s[3]), int(s[4])
        if not (wmin <= w <= wmax and hmin <= h <= hmax):
            continue
        if main_rect is not None and rect_overlap_ratio((x, y, w, h), main_rect) < 0.85:
            continue
        if best is None or a > best[4]:
            best = (x, y, w, h, a)
    return None if best is None else best[:4]

