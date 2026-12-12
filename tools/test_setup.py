"""安装包端到端测试：装 → 验 → 卸 → 验干净。

用法：
    python tools/test_setup.py dist/ESEzvizAssist-1.0.3-Setup.exe

跑完打印一张检查表，任一项不过就返回非零。这一步模拟的是客户机的真实
操作路径：双击安装（这里用 --silent 代替点击）、确认程序能起来、从
「应用和功能」卸载、确认没留垃圾。

需要管理员权限（默认装到 Program Files）。
"""
import ctypes
import os
import subprocess
import sys
import time
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from installer import core                     # noqa: E402

user32 = ctypes.windll.user32
CREATE_NO_WINDOW = 0x08000000

PASS, FAIL = "  [PASS] ", "  [FAIL] "
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{PASS if ok else FAIL}{name}" + (f"   {detail}" if detail else ""))


def auto_yes(title, timeout=25):
    """卸载确认框出现后自动点「是」（MessageBox 的按钮走 WM_COMMAND）。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        hwnd = user32.FindWindowW("#32770", title)
        if hwnd:
            user32.PostMessageW(hwnd, 0x0111, 6, 0)     # WM_COMMAND, IDYES
            return True
        time.sleep(0.3)
    return False


def wait_gone(path, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not os.path.exists(path):
            return True
        time.sleep(0.5)
    return False


def main():
    setup = sys.argv[1] if len(sys.argv) > 1 else ""
    if not os.path.isfile(setup):
        cands = [f for f in os.listdir(os.path.join(ROOT, "dist"))
                 if f.endswith("-Setup.exe")]
        if not cands:
            print("找不到安装包")
            return 2
        setup = os.path.join(ROOT, "dist", sorted(cands)[-1])
    print(f"安装包: {setup}\n")

    target = core.default_install_dir()
    exe = os.path.join(target, "ESEzvizAssist.exe")

    # ---------- 前置：确保是干净状态 ----------
    print("【1】清理环境（模拟全新机器）")
    if os.path.isdir(target):
        import shutil
        shutil.rmtree(target, ignore_errors=True)
    core.remove_shortcuts()
    core.remove_uninstall()
    core.disable_autostart()
    check("起点干净", not os.path.isdir(target))

    # ---------- 安装 ----------
    print("\n【2】静默安装")
    t0 = time.time()
    r = subprocess.run([setup, "--silent"], timeout=600, creationflags=CREATE_NO_WINDOW)
    cost = time.time() - t0
    log = ""
    lp = os.path.join(os.environ.get("TEMP", "."), "ezviz_setup.log")
    if os.path.isfile(lp):
        with open(lp, encoding="utf-8") as f:
            log = f.read()
    check("安装退出码 0", r.returncode == 0, f"{cost:.1f}s")
    check("主程序就位", os.path.isfile(exe), target)
    check("运行库已内置", os.path.isfile(os.path.join(target, "_internal", "ucrtbase.dll")))

    n = sum(len(fs) for _, _, fs in os.walk(target)) if os.path.isdir(target) else 0
    check("文件数 > 120", n > 120, f"{n} 个")

    # ---------- 注册表 ----------
    print("\n【3】系统登记")
    check("卸载项已登记", core.read_version() != "", f"v{core.read_version()}")
    check("安装位置正确", os.path.normpath(core.read_install_dir()) == os.path.normpath(target),
          core.read_install_dir())

    desk = os.path.join(core.desktop_dir(), f"{core.APP_NAME}.lnk")
    check("桌面快捷方式", os.path.isfile(desk), desk)
    menu = os.path.join(core.start_menu_dir(), core.APP_NAME, f"{core.APP_NAME}.lnk")
    check("开始菜单快捷方式", os.path.isfile(menu))

    auto_ok = False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            winreg.QueryValueEx(k, "ESEzvizAssist")
            auto_ok = True
    except OSError:
        # 计划任务也算自启（正常客户机走的是这条）
        try:
            q = subprocess.run(["schtasks", "/Query", "/TN", "ESEzvizAssist"],
                               capture_output=True, timeout=15,
                               creationflags=CREATE_NO_WINDOW)
            auto_ok = q.returncode == 0
        except Exception:
            auto_ok = False
    check("开机自启已设置", auto_ok)

    # ---------- 自检 ----------
    print("\n【4】运行环境自检（安装器已自动跑过一次，这里复核）")
    st = os.path.join(target, "logs", "selftest.txt")
    check("自检报告存在", os.path.isfile(st), st)
    if os.path.isfile(st):
        with open(st, encoding="utf-8") as f:
            txt = f.read()
        check("自检全部通过", "全部通过" in txt,
              txt.strip().splitlines()[-1] if txt.strip() else "")
    check("安装日志无失败", "安装失败" not in log)

    # ---------- 卸载 ----------
    print("\n【5】卸载（自动点「是」）")
    subprocess.Popen([exe, "--uninstall"], close_fds=True)
    clicked = auto_yes("卸载确认")
    check("弹出卸载确认", clicked)
    gone = wait_gone(target, timeout=45)
    check("目录已删除", gone, target)
    check("卸载项已清除", core.read_version() == "")
    check("桌面快捷方式已删", not os.path.isfile(desk))
    check("开始菜单已删", not os.path.isdir(os.path.dirname(menu)))

    auto_left = False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            winreg.QueryValueEx(k, "ESEzvizAssist")
            auto_left = True
    except OSError:
        pass
    check("开机自启已清除", not auto_left)

    # ---------- 汇总 ----------
    bad = [n for n, ok in results if not ok]
    print("\n" + "=" * 52)
    print(f"共 {len(results)} 项，通过 {len(results) - len(bad)}，失败 {len(bad)}")
    if bad:
        for n in bad:
            print("  ✗", n)
        return 1
    print("全部通过，安装包可以发给客户")
    return 0


if __name__ == "__main__":
    sys.exit(main())
