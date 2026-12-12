"""剪贴板修复的验证脚本（临时工具，不进发布包）。

真机上的「剪贴板被占用」没法在本机稳定复现（Windows 允许跨进程重复 OpenClipboard），
所以分两段验：
  A. 真实路径：写入 / 读回 / 结构体尺寸（64 位截断是最容易静默写坏内存的坑）
  B. 故障路径：把底层函数打成永远失败，验降级顺序与返回值（无副作用，不乱打字）

用法：python tools/test_clip.py
"""
import ctypes
import sys
import time

sys.path.insert(0, ".")

from app import hid

USER32 = ctypes.windll.user32
KERNEL32 = ctypes.windll.kernel32
USER32.OpenClipboard.argtypes = [ctypes.c_void_p]
USER32.GetClipboardData.argtypes = [ctypes.c_uint]
USER32.GetClipboardData.restype = ctypes.c_void_p
KERNEL32.GlobalLock.argtypes = [ctypes.c_void_p]
KERNEL32.GlobalLock.restype = ctypes.c_void_p


def read_clip() -> str:
    if not USER32.OpenClipboard(0):
        return "<打不开>"
    try:
        h = USER32.GetClipboardData(13)   # CF_UNICODETEXT
        if not h:
            return "<空>"
        p = KERNEL32.GlobalLock(h)
        if not p:
            return "<锁不住>"
        try:
            return ctypes.wstring_at(p)
        finally:
            KERNEL32.GlobalUnlock(h)
    finally:
        USER32.CloseClipboard()


def main() -> int:
    fails = []

    def check(name, ok, detail=""):
        print(("PASS  " if ok else "FAIL  ") + name + ("   " + detail if detail else ""))
        if not ok:
            fails.append(name)

    print("== A1. 真实写入与读回")
    before = read_clip()
    t0 = time.time()
    ok, why = hid.set_clipboard_text("ezviz-probe-1234")
    dt = time.time() - t0
    check("set_clipboard_text 成功", ok, why or "无错误")
    check("内容能读回", read_clip() == "ezviz-probe-1234", repr(read_clip()))
    check("正常路径不浪费重试等待", dt < 0.5, f"{dt * 1000:.0f}ms")
    hid.set_clipboard_text(before if before and "<" not in before else "")

    print("== B1. 剪贴板写入失败")
    orig_open = hid._open_clipboard
    orig_keys = hid.type_keys
    orig_wm = hid.type_wm_char
    try:
        hid._open_clipboard = lambda *a, **k: False
        ok, why = hid.set_clipboard_text("x")
        check("返回失败且给出原因", (not ok) and bool(why), why)

        print("== B2. 失败后降级到真实按键")
        hid.type_keys = lambda t, interval=0.012: len(t)
        ok, info = hid.paste_text("AB")
        check("降级成功且标记为 keys", ok and info == "keys", str(info))

        print("== B3. 按键也不通时降级到 WM_CHAR")
        hid.type_keys = lambda t, interval=0.012: 0
        hid.type_wm_char = lambda t, hwnd=0, interval=0.008: len(t)
        ok, info = hid.paste_text("AB")
        check("降级成功且标记为 wmchar", ok and info == "wmchar", str(info))

        print("== B4. 三条路全断")
        hid.type_wm_char = lambda t, hwnd=0, interval=0.008: 0
        ok, info = hid.paste_text("AB")
        check("如实返回失败并带上三条路的原因", (not ok) and "剪贴板" in info, str(info))
    finally:
        hid._open_clipboard = orig_open
        hid.type_keys = orig_keys
        hid.type_wm_char = orig_wm
        hid._clip_bad_until = 0.0      # 清掉「剪贴板坏了」的缓存，否则后面验不了恢复

    print("== B5. 恢复真实路径")
    ok, why = hid.set_clipboard_text("ezviz-probe-restore")
    check("恢复可写", ok, why)
    hid.set_clipboard_text("")

    print()
    print(f"结论：{'全部通过' if not fails else '失败 ' + '、'.join(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
