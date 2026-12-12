"""验证「执行期间只锁鼠标、键盘照常」的完整行为。

用户需求（2026-12-12 二次修订）：
    只锁鼠标。键盘必须能正常动（任务管理器要能打开）。
    从运行到结束不超过 3 分钟，单次锁定不超过 5 分钟。按 ESC 解锁。

这个脚本验证八件事（全程约 6 秒，鼠标会被真锁住，跑完自动解除）：

  A. 锁定生效：不带标记的鼠标移动被吞掉（光标不动）
  B. 自己人放行：带 EXTRA_INFO 标记的移动正常生效
  C. 键盘不受影响：人手按的键能穿到系统（GetAsyncKeyState 读得到）
  D. ESC 放行：不带标记的 ESC 能进到系统（取消链路的前提）
  E. 锁定期间正常点击（带标记）有效
  F. 解锁后人的移动恢复
  G. hid.release_all() 会顺带解锁（异常路径不会把用户锁死）
  H. 硬上限：疯狂 kick() 续期也突破不了 hard_cap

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
VK_F24 = 0x87          # 没有副作用的键，用来验证「键盘真的能穿过去」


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


def key_reaches_system(vk):
    """按一下再抬起，返回系统是否读到了这次按键。"""
    user32.GetAsyncKeyState(vk)          # 先读一次，清掉 0x0001 残留位
    time.sleep(0.03)
    win32api.keybd_event(vk, 0, 0, 0)
    time.sleep(0.06)
    st = user32.GetAsyncKeyState(vk)
    win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.05)
    return bool(st & 0x8001), st & 0xFFFF


def main():
    print(f"EXTRA_INFO = {hex(hid.EXTRA_INFO)}")
    print(f"光标起点 {hid.cursor_pos()}")

    # 先把光标放到中间，留出移动空间
    win32api.SetCursorPos((900, 500))
    time.sleep(0.15)

    print("\n== A/B. 锁定后：人的移动被吞、我们的移动放行 ==")
    ok = inputlock.start(max_hold=60, hard_cap=60)
    check("钩子装上", ok is True, f"active={inputlock.active()}")
    check("键盘没有被锁", inputlock.keyboard_locked() is False)
    try:
        p0 = hid.cursor_pos()
        human_move()
        time.sleep(0.15)
        p1 = hid.cursor_pos()
        check("人的鼠标移动被吞掉（光标没动）", p1 == p0, f"{p0} → {p1}")

        our_move()
        time.sleep(0.15)
        p2 = hid.cursor_pos()
        check("我们自己的移动生效", p2 != p1, f"{p1} → {p2}")

        print("\n== C. 键盘不受影响（锁定期间也能正常按键）==")
        got, raw = key_reaches_system(VK_F24)
        check("锁定期间按键能穿到系统", got, f"F24 GetAsyncKeyState=0x{raw:04x}")

        print("\n== D. ESC 放行 ==")
        got, raw = key_reaches_system(VK_ESCAPE)
        check("ESC 能穿到系统（取消链路前提）", got, f"GetAsyncKeyState=0x{raw:04x}")

        print("\n== E. 锁定期间正常点击（带标记）应该有效 ==")
        r = hid.click(700, 400)
        check("hid.click 在锁定下仍返回 True", r is True, f"返回值={r}")
        check("光标落在目标点", hid.cursor_pos() == (700, 400), f"{hid.cursor_pos()}")
    finally:
        inputlock.stop()
    check("stop 后 active=False", inputlock.active() is False)

    print("\n== F. 解锁后人的移动恢复 ==")
    p0 = hid.cursor_pos()
    human_move()
    time.sleep(0.15)
    p1 = hid.cursor_pos()
    check("人的移动又生效了", p1 != p0, f"{p0} → {p1}")

    print("\n== G. release_all() 会顺带解锁 ==")
    inputlock.start(max_hold=60, hard_cap=60)
    check("再次锁定", inputlock.active() is True)
    hid.release_all()
    time.sleep(0.3)
    check("release_all 之后已解锁", inputlock.active() is False)

    print("\n== H. 硬上限：kick() 也突破不了 hard_cap ==")
    t0 = time.time()
    inputlock.start(max_hold=100, hard_cap=1.5)
    check("长窗口锁定已生效", inputlock.active() is True)
    while time.time() - t0 < 3.2:
        if not inputlock.active():
            break
        inputlock.kick()                 # 模拟每 0.2s 一个阶段，疯狂续期
        time.sleep(0.2)
    held = time.time() - t0
    check("到硬上限自动放行（不会被 kick 无限延长）",
          inputlock.active() is False, f"实际持锁 {held:.1f}s（上限 1.5s）")

    print(f"\n== 结果：{OK} 通过 / {BAD} 失败 ==")
    inputlock.stop()
    hid.release_all()
    return 0 if BAD == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
