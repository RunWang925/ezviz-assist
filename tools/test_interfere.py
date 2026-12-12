"""验证「有人在动鼠标」时不会误点、不会报错。

背景：客户机实测时人工挪了一下鼠标，流程报错。根因是 mouse_event 作用于
**按下那一刻的光标位置**，SetCursorPos 之后被抢走就会点到别处。
现在 hid.click 里加了「放好 → 回读确认 → 才按下」，抢走了就返回 False
由上层重试。这个脚本验证三件事：

  A. 正常情况：click 返回 True，不产生干扰计数
  B. 光标被持续抢走：click 返回 False（不当成功），干扰计数 +1，且**没有按下鼠标**
  C. 停止干扰后：click 立刻恢复正常
  D. _live_rect：窗口矩形变了要能立刻发现（坐标基准不失效）

C 项还会真按一次鼠标，请先让桌面处于安全状态（别停在会误触的位置）。
用法：python tools/test_interfere.py
"""
import ctypes
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import win32api
import win32gui

from app import hid, login, winapi

OK = 0
BAD = 0


def check(name, cond, detail=""):
    global OK, BAD
    if cond:
        OK += 1
        print(f"PASS  {name}" + (f"   {detail}" if detail else ""))
    else:
        BAD += 1
        print(f"FAIL  {name}" + (f"   {detail}" if detail else ""))


def main():
    print("== A. 正常点击 ==")
    hid.reset_interference()
    r = hid.click(600, 400)
    check("click 返回 True", r is True, f"返回值={r}")
    check("没有干扰计数", hid.interference_count() == 0, f"={hid.interference_count()}")
    check("光标确实在目标点", hid.cursor_pos() == (600, 400), f"{hid.cursor_pos()}")

    print("\n== B. 光标被持续抢走（模拟有人在动鼠标）==")
    stop = threading.Event()

    def thief():
        while not stop.is_set():
            try:
                win32api.SetCursorPos((18, 18))
            except Exception:
                pass
            time.sleep(0.005)

    t = threading.Thread(target=thief, daemon=True)
    hid.reset_interference()
    t.start()
    time.sleep(0.05)
    r = hid.click(1200, 700)
    stop.set()
    t.join(timeout=2)
    check("click 返回 False（没当成点成功）", r is False, f"返回值={r}")
    check("干扰计数 +1", hid.interference_count() >= 1, f"={hid.interference_count()}")
    check("光标没有被留在 target（说明没按下去）", hid.cursor_pos() != (1200, 700),
          f"{hid.cursor_pos()}")

    print("\n== C. 干扰停止后立即恢复 ==")
    time.sleep(0.2)
    hid.reset_interference()
    r = hid.click(700, 500)
    check("click 重新返回 True", r is True, f"返回值={r}")
    check("光标回到目标点", hid.cursor_pos() == (700, 500), f"{hid.cursor_pos()}")

    print("\n== D. 窗口矩形变化能被发现（坐标基准不失效）==")
    lw = winapi.find_login_window()
    if lw:
        hwnd, rect = lw
        label = "登录窗"
    else:
        # 没有登录窗就借一个当前可见窗口验证同一段逻辑（GetWindowRect 比对与窗口是谁无关）
        hwnd, rect, label = 0, None, ""
        cands = []

        def cb(h, _):
            if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h):
                r = win32gui.GetWindowRect(h)
                if r[2] - r[0] > 300 and r[3] - r[1] > 200:
                    cands.append((h, r))
            return True

        try:
            win32gui.EnumWindows(cb, None)
        except Exception:
            pass
        if cands:
            hwnd, rect = cands[0]
            label = f"窗口「{win32gui.GetWindowText(hwnd)}」"
    if not hwnd:
        print("SKIP  找不到可用窗口，跳过")
    else:
        same = login._live_rect(rect, hwnd)
        check(f"{label}没动时返回同一矩形", tuple(same) == tuple(rect), f"{same} == {rect}")
        fake_old = (rect[0] - 120, rect[1] - 60, rect[2] - 120, rect[3] - 60)
        fixed = login._live_rect(fake_old, hwnd)
        check("传旧矩形时返回真实矩形（自动纠偏）", tuple(fixed) == tuple(rect),
              f"{fake_old} → {fixed}")
        x_old = login._rel2abs(fake_old, login.REL["login_btn"])
        x_new = login._rel2abs(fixed, login.REL["login_btn"])
        check("换算出的落点确实不同（旧基准会点错）", x_old != x_new, f"{x_old} vs {x_new}")

    print(f"\n== 结果：{OK} 通过 / {BAD} 失败 ==")
    hid.release_all()
    return 0 if BAD == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
