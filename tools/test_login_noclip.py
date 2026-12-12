"""端到端：模拟「剪贴板完全不可用」的客户机，跑完整登录段，看能不能登进去。

这是客户机第一台报错（RuntimeError: 账号粘贴失败（剪贴板不可用））的复现 + 修复验证。
做法：把 hid._open_clipboard 打成永远失败，其余流程一行不改。

    python tools/test_login_noclip.py

需要客户端处于未登录状态（脚本会拉起客户端）。
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, ".")

from app import config, hid, login, winapi
from app.logger import get_logger

EXE = r"C:\Program Files (x86)\ESEzvizClient\ESEzvizClient.exe"


def main():
    cfg = config.Config(os.path.join(os.path.dirname(__file__), "..", "config.json"))
    cfg.load()
    if not cfg.account or not cfg.password:
        print("config.json 里没有账号密码，先跑设置窗口录入")
        return 2

    if not winapi.is_process_running("ESEzvizClient.exe"):
        print("启动客户端 …")
        subprocess.Popen([EXE], cwd=os.path.dirname(EXE))
    time.sleep(3)

    # 关键：模拟客户机剪贴板被占用
    hid._open_clipboard = lambda *a, **k: False
    hid._clip_bad_until = 0.0
    print("已模拟：剪贴板不可用")

    log = get_logger()
    t0 = time.time()
    try:
        ok = login.login(cfg, status=lambda s: print("  ·", s))
    except Exception as e:
        print(f"FAIL 登录段抛异常：{type(e).__name__}: {e}")
        return 1
    dt = time.time() - t0

    if ok:
        print(f"PASS 登录成功，用时 {dt:.1f}s（全程没用到剪贴板）")
    else:
        print(f"FAIL 登录没成功，用时 {dt:.1f}s")

    # 把日志里的关键行打出来，确认走的是哪条路
    print("\n--- 日志里的填表记录 ---")
    path = os.path.join(os.path.dirname(__file__), "..", "logs", "assist.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-40:]
        for ln in lines:
            if any(k in ln for k in ("剪贴板", "已填入", "直输", "补填", "账号", "登录")):
                print("   " + ln.rstrip())
    except OSError as e:
        print("   读日志失败:", e)

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
