"""把右下角提示条按几种状态各显示一次并截图，用来人工核对文案和排版。

为什么需要它：提示条是 Win32 原生光栅绘制（DrawTextW 单行、不换行），
文案长了会被直接截断，肉眼看不出来 —— 只能真画出来看。

用法：
    python tools/preview_toast.py            # 默认截 3 张到 logs_shots/
    python tools/preview_toast.py --keep     # 显示 8 秒，方便自己盯着看

截图落到 <数据目录>/logs/shots/toast_*.png。
"""
import ctypes
import os
import sys
import time
from ctypes import wintypes as wt

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app import branding, toast as toastmod          # noqa: E402

SHOT_DIR = os.path.join(branding.data_dir(), "logs", "shots")
SPI_GETWORKAREA = 0x0030

# 锁定中 / 出错 / 完成 —— 三种真实会出现的组合
CASES = [
    ("lock", dict(
        line1=branding.APP_NAME,
        line2="鼠标已锁定 · 键盘可正常使用",
        level="info",
        hint=toastmod.HINT_MOUSE_LOCKED,
        long=False, closable=False,
    )),
    ("stage", dict(
        line1=branding.APP_NAME,
        line2="登录 · 正在填写账号密码",
        level="run",
        hint=toastmod.HINT_MOUSE_LOCKED,
        long=False, closable=False,
    )),
    ("done", dict(
        line1=branding.APP_NAME,
        line2="全屏四宫格已开始 · 轮巡中",
        level="run",
        hint=toastmod.HINT_DEFAULT,
        long=False, closable=False,
    )),
]


def toast_rect(scale):
    r = wt.RECT()
    ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0)
    w, h = int(toastmod.Toast.W * scale), int(toastmod.Toast.H * scale)
    x = r.right - w - int(16 * scale)
    y = r.bottom - h - int(12 * scale)
    return (x, y, x + w, y + h)


def main():
    from PIL import ImageGrab

    scale = max(1.0, ctypes.windll.user32.GetDpiForSystem() / 96.0)
    os.makedirs(SHOT_DIR, exist_ok=True)
    t = toastmod.get().start()
    time.sleep(0.6)
    out = []
    for name, kw in CASES:
        t.set(**kw)
        time.sleep(0.5)
        p = os.path.join(SHOT_DIR, f"toast_{name}.png")
        ImageGrab.grab(bbox=toast_rect(scale)).save(p)
        out.append(p)
        print(f"截图 {p}")
        if "--keep" in sys.argv:
            time.sleep(8)
    t.close()
    time.sleep(0.3)
    print("完成：%d 张" % len(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
