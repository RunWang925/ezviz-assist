"""验证：剪贴板不可用时，降级输入在萤石登录框里到底能不能打字。

本机真机跑（会启动客户端、停在登录窗，不点登录、不碰密码框）：
    python tools/test_typing.py           # 测完关客户端
    python tools/test_typing.py --keep    # 测完留着

判定：空框里是「请输入账号」占位提示（浅灰、像素多）；打进 11 位号码后占位消失、
只剩细笔画数字，像素数会明显下降。所以「显著变少」= 打进去了。
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, ".")

from app import esc as escmod
from app import hid, login, winapi

EXE = r"C:\Program Files (x86)\ESEzvizClient\ESEzvizClient.exe"
TEXT = "18184450800"


def wait_login(timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        lw = winapi.find_login_window()
        if lw:
            return lw
        time.sleep(0.5)
    return None


def main():
    keep = "--keep" in sys.argv
    esc = escmod.get()

    if not winapi.is_process_running("ESEzvizClient.exe"):
        print("启动客户端 …")
        subprocess.Popen([EXE], cwd=os.path.dirname(EXE))
    else:
        print("客户端已在运行")

    lw = wait_login()
    if not lw:
        print("FAIL 等不到登录窗（可能已登录，先手动退出登录再测）")
        return 1
    hwnd, rect = lw
    print(f"登录窗已就位 hwnd={hwnd} rect={rect}")

    winapi.focus_window(hwnd)
    esc.sleep(0.4)
    # 必须先切到「账号密码登录」页，否则点到的不是账号框（客户端会记住上次的 tab）
    hid.click(*login._rel2abs(rect, login.REL["tab_account"]))
    esc.sleep(0.7)
    r = login.refresh_login_window()
    if r:
        rect, hwnd = r
        print(f"切页后 rect={rect}")

    results = []
    for mode in ("keys", "wmchar"):
        hid.click(*login._rel2abs(rect, login.REL["account"]))
        esc.sleep(0.25)
        hid.select_all_and_clear()
        esc.sleep(0.4)
        base = login.text_pixels(rect, "account")

        if mode == "keys":
            n = hid.type_keys(TEXT)
            detail = f"真实按键 {n}/{len(TEXT)}"
        else:
            n = hid.type_wm_char(TEXT)
            detail = f"WM_CHAR 投递 {n}/{len(TEXT)}"
        esc.sleep(0.6)

        after = login.text_pixels(rect, "account")
        # 空框有两种样子：0（不显示占位）或 ~2500（显示「请输入账号」占位提示）。
        # 打进 11 位号码后约 550。所以「相对基线明显变化 + 框里确实有笔画」才算成功。
        ok = abs(after - base) > 200 and after > 150
        results.append((mode, ok))
        print(f"{'PASS' if ok else 'FAIL'}  {mode}: 像素 {base} → {after}   {detail}")

        hid.click(*login._rel2abs(rect, login.REL["account"]))
        esc.sleep(0.25)
        hid.select_all_and_clear()
        esc.sleep(0.35)
        left = login.text_pixels(rect, "account")
        if left != base and abs(left - base) > 200:
            print(f"       （清空后 {left}，与初始 {base} 不同，可能清空没生效）")

    hid.park_cursor()
    if not keep:
        subprocess.run(["taskkill", "/F", "/IM", "ESEzvizClient.exe"],
                       capture_output=True, creationflags=0x08000000)

    good = [m for m, ok in results if ok]
    print()
    print("可用降级方式：" + ("、".join(good) if good else "无 —— 剪贴板一旦被占就只能人工登录"))
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
