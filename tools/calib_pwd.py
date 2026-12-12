"""标定「账号密码登录」页的输入框像素框。

流程：启动客户端（若未运行）→ 等登录窗 → 点「账号密码登录」切页 → 截图逐行分析。
**不点登录按钮、不提交任何凭据**，不产生登录请求。
"""
import os
import subprocess
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import hid
from app import login as lg
from app import vision, winapi

EXE = r"C:\Program Files (x86)\ESEzvizClient\ESEzvizClient.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.join(ROOT, "logs", "shots")


def get_login(timeout=90):
    lw = winapi.find_login_window()
    if lw:
        return lw
    subprocess.Popen([EXE])
    t0 = time.time()
    while time.time() - t0 < timeout:
        lw = winapi.find_login_window()
        if lw:
            return lw
        time.sleep(0.5)
    return None


def main():
    os.makedirs(SHOTS, exist_ok=True)
    lw = get_login()
    if not lw:
        print("没等到登录窗")
        return 1
    hwnd, rect = lw
    print(f"登录窗 {rect} 尺寸 {rect[2]-rect[0]}x{rect[3]-rect[1]}")
    winapi.focus_window(hwnd)
    time.sleep(0.6)

    tx, ty = lg._rel2abs(rect, lg.REL["tab_account"])
    print(f"点「账号密码登录」({tx},{ty})")
    hid.click(tx, ty)
    time.sleep(1.2)
    lw = winapi.find_login_window()
    if lw:
        hwnd, rect = lw
    print(f"切页后 {rect} 尺寸 {rect[2]-rect[0]}x{rect[3]-rect[1]}")

    time.sleep(0.5)
    img = vision.grab_screen()
    l, t, r, b = rect
    win = img[t:b, l:r].copy()
    H, W = win.shape[:2]
    vision.save_debug(win, os.path.join(SHOTS, "calib_pwd_page.png"))

    mn = np.min(win, axis=2)
    dr = (mn < 100).sum(axis=1)
    gr = ((mn >= 100) & (mn < 215)).sum(axis=1)

    print("\n有内容的行（y / 暗 / 中灰 / 非白横向范围）：")
    for yy in range(40, H):
        if dr[yy] > 5 or gr[yy] > 25:
            row = mn[yy]
            idx = np.where(row < 235)[0]
            sp = f"x={idx.min()}..{idx.max()}" if len(idx) else "x=-"
            print(f"  y={yy:>4} dark={dr[yy]:>4} gray={gr[yy]:>4}  {sp}")

    st = lg.probe_fields(rect)
    print(f"\n当前 BOX 探测：账号暗={st['acc_dark']} 密码暗={st['pwd_dark']} 记住={st['remember']:.3f}")
    print("截图：", os.path.join(SHOTS, "calib_pwd_page.png"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
