"""标定登录窗输入框的像素框坐标。

只做「启动客户端 → 等登录窗 → 截图分析」，**不点登录按钮、不提交任何凭据**，
所以不会产生登录请求，不影响账号频控。

输出：
  logs/shots/calib_login.png      登录窗截图（带网格刻度，肉眼可核对）
  logs/shots/calib_boxes.png      当前 BOX 画框结果
  控制台：逐行统计（暗像素 / 中灰像素），据此读出两个输入框的真实 y 范围
"""
import os
import subprocess
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import login as lg
from app import vision, winapi  # noqa: E402

EXE = r"C:\Program Files (x86)\ESEzvizClient\ESEzvizClient.exe"
SHOTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "shots")


def wait_window(timeout=90):
    t0 = time.time()
    proc = None
    if not winapi.find_main_window() and not winapi.find_login_window():
        proc = subprocess.Popen([EXE])
    while time.time() - t0 < timeout:
        lw = winapi.find_login_window()
        if lw:
            return lw, proc
        time.sleep(0.5)
    return None, proc


def main():
    os.makedirs(SHOTS, exist_ok=True)
    lw, proc = wait_window()
    if not lw:
        print("没等到登录窗，放弃")
        return 1
    hwnd, rect = lw
    print(f"登录窗 hwnd={hwnd} rect={rect} 尺寸={rect[2]-rect[0]}x{rect[3]-rect[1]}")

    time.sleep(1.2)          # 等页面渲染完
    img = vision.grab_screen()
    l, t, r, b = rect
    win = img[t:b, l:r].copy()
    W, H = r - l, b - t
    print(f"截到的登录窗图像 {W}x{H}，基准 LOGIN_W/H = {lg.LOGIN_W}/{lg.LOGIN_H}")

    # 逐行统计：暗像素(<100) 说明是真字符；中灰(100~210) 说明是占位提示或边框线
    darkest = np.min(win, axis=2)
    dark_rows = (darkest < 100).sum(axis=1)
    gray_rows = ((darkest >= 100) & (darkest < 210)).sum(axis=1)

    print("\n行号(相对登录窗顶部)  暗  中灰   ——只打印有内容的行")
    for y in range(H):
        if dark_rows[y] > 3 or gray_rows[y] > 30:
            mark = ""
            if dark_rows[y] > 12:
                mark = "  <== 真字符行"
            print(f"  y={y:>4}  dark={dark_rows[y]:>4}  gray={gray_rows[y]:>4}{mark}")

    # 带刻度的图，方便肉眼核对
    grid = win.copy()
    for y in range(0, H, 20):
        cv2.line(grid, (0, y), (W, y), (210, 210, 210), 1)
        cv2.putText(grid, str(y), (2, max(9, y - 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.32, (0, 0, 255), 1)
    for x in range(0, W, 40):
        cv2.line(grid, (x, 0), (x, H), (225, 225, 225), 1)
        cv2.putText(grid, str(x), (x + 1, H - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.3, (0, 128, 0), 1)
    vision.save_debug(grid, os.path.join(SHOTS, "calib_login.png"))

    # 当前 BOX 画框
    boxes = img.copy()
    for name in ("account", "password", "remember"):
        x, y, w, h = lg._relrect2abs(rect, lg.BOX[name])
        cv2.rectangle(boxes, (x, y), (x + w, y + h), (0, 0, 255), 2)
        cv2.putText(boxes, name, (x, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
    vision.save_debug(boxes, os.path.join(SHOTS, "calib_boxes.png"))

    st = lg.probe_fields(rect)
    print(f"\n当前 BOX 探测：账号暗={st['acc_dark']} 密码暗={st['pwd_dark']} 记住={st['remember']:.3f}")
    print(f"图片：{os.path.join(SHOTS, 'calib_login.png')}")
    print(f"      {os.path.join(SHOTS, 'calib_boxes.png')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
