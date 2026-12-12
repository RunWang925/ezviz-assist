"""验证「执行期间锁住键鼠、只放行 ESC 和我们自己的事件」。

用户需求：脚本跑的时候把鼠标键盘锁住，除非报错或按 ESC 才解除。

这个脚本验证五件事（全程 <5 秒，鼠标会被真锁住，跑完自动解除）：

  A. 锁定生效：不带标记的鼠标移动被吞掉（光标不动）
  B. 自己人放行：带 EXTRA_INFO 标记的移动正常生效
  C. ESC 放行：不带标记的 ESC 能进到系统（GetAsyncKeyState 读得到）
  D. 解锁恢复：stop() 之后不带标记的移动又能动
  E. 兜底链路：hid.release_all() 会顺带解锁（异常路径不会把用户锁死）

用法：python tools/test_inputlock.py
"""
import ctypes
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import win32api
import win32con

from app import hid, inputlock

OK = 0
BAD = 0
user32 = ctypes.windll.user32
MOUSEEVENTF_MOVE = 0x0001
VK_ESCAPE = 0x1B


def check(name, cond, detail=""):
    global OK, BAD
    if cond:
        OK += 1
        print(f"PASS  {name}" + (f"   {detail}" if detail else ""))
    else:
        BAD += 1
        print(f"FAIL  {name}" + (f"   {detail}" if detail else ""))


def human_move(dx=120, dy=90):
    """模拟人手移动：不带 EXTRA_INFO 标记。"""
    win32api.mouse_event(MOUSEEVENTF_MOVE, dx, dy, 0, 0)


def our_move(dx=120, dy=90):
    """模拟程序自己移动：带标记。"""
    win32api.mouse_event(MOUSEEVENTF_MOVE, dx, dy, 0, hid.EXTRA_INFO)


def main():
    print(f"EXTRA_INFO = {hex(hid.EXTRA_INFO)}")
    print(f"光标起点 {hid.cursor_pos()}")

    # 先把光标放到中间，留出移动空间
    win32api.SetCursorPos((900, 500))
    time.sleep(0.15)

    print("\n== A/B. 锁定后：人的移动被吞、我们的移动放行 ==")
    ok = inputlock.start(max_hold=60)
    check("钩子装上", ok is True, f"active={inputlock.active()}")
    try:
        p0 = hid.cursor_pos()
        human_move()
        time.sleep(0.15)
        p1 = hid.cursor_pos()
        check("人的移动被吞掉（光标没动）", p1 == p0, f"{p0} → {p1}")

        our_move()
        time.sleep(0.15)
        p2 = hid.cursor_pos()
        check("我们自己的移动生效", p2 != p1, f"{p1} → {p2}")

        print("\n== C. ESC 放行 ==")
        # 清掉可能残留的按下记录
        user32.GetAsyncKeyState(VK_ESCAPE)
        time.sleep(0.05)
        win32api.keybd_event(VK_ESCAPE, 0, 0, 0)          # 不带标记 = 人按的
        time.sleep(0.06)
        st = user32.GetAsyncKeyState(VK_ESCAPE)
        win32api.keybd_event(VK_ESCAPE, 0, win32con.KEYEVENTF_KEYUP, 0)
        check("ESC 能穿到系统（下位/按下过）", bool(st & 0x8001), f"GetAsyncKeyState=0x{st & 0xFFFF:04x}")

        print("\n== 锁定期间正常点击（带标记）应该有效 ==")
        r = hid.click(700, 400)
        check("hid.click 在锁定下仍返回 True", r is True, f"返回值={r}")
        check("光标落在目标点", hid.cursor_pos() == (700, 400), f"{hid.cursor_pos()}")
    finally:
        inputlock.stop()
    check("stop 后 active=False", inputlock.active() is False)

    print("\n== D. 解锁后人的移动恢复 ==")
    p0 = hid.cursor_pos()
    human_move()
    time.sleep(0.15)
    p1 = hid.cursor_pos()
    check("人的移动又生效了", p1 != p0, f"{p0} → {p1}")

    print("\n== E. release_all() 会顺带解锁 ==")
    inputlock.start(max_hold=60)
    check("再次锁定", inputlock.active() is True)
    hid.release_all()
    time.sleep(0.3)
    check("release_all 之后已解锁", inputlock.active() is False)

    print(f"\n== 结果：{OK} 通过 / {BAD} 失败 ==")
    inputlock.stop()
    hid.release_all()
    return 0 if BAD == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
