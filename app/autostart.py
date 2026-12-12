"""开机自启的自检与自愈。

为什么要有这个模块（1.0.3 的真实事故）：
安装器建计划任务时，把 `"C:\\...\\ESEzvizAssist.exe" --auto` 整串写进了
`<Command>`。任务计划程序把整个字符串当成一个路径去找文件，永远找不到，
登录触发时直接失败 0x80070002 —— 而 `schtasks /Create` 的返回码是 0，
安装器当场判定「设置成功」。客户那边看到的现象就是：装完了，重启，什么都没有。

结论：自启这种事不能只信「建的时候没报错」，必须在跑起来的时候自己回头看一眼。
本模块就是那只眼睛：
  · check()  —— 只读磁盘上的任务定义 / 注册表 Run 项，验证它指的文件真存在、
                真的是我们自己的 exe、真的带 --auto；
  · ensure() —— 检查坏了就顺手修（管理员修成计划任务，普通用户至少修成
                HKCU Run 项，都能开机起来，全程不弹 UAC）；
  · 只对「正式安装的副本」动手 —— 开发目录、测试目录里的 exe 绝不改客户自启。
"""
import os
import sys
import winreg

from app import branding
from app.logger import get_logger

APP_ID = "ESEzvizAssist"
UNINSTALL_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def install_dir() -> str:
    """官方安装目录（和安装器默认值一致）。"""
    drive = os.environ.get("SystemDrive") or "C:"
    return os.path.join(drive + os.sep, "Program Files", APP_ID)


def exe_path() -> str:
    return os.path.join(branding.data_dir(), f"{APP_ID}.exe")


def is_installed_copy() -> bool:
    """这份程序是不是「安装」出来的（而不是源码目录里跑的）。

    判据用卸载登记里的 InstallLocation 是否等于当前目录 —— 比比对 exe 路径
    更宽松（客户装到 D 盘也能认），又足够严格（源码目录不会有这条登记）。
    """
    here = os.path.normcase(os.path.abspath(branding.data_dir()))
    exe = exe_path()
    if not os.path.isfile(exe):
        return False
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, UNINSTALL_KEY) as k:
                loc = winreg.QueryValueEx(k, "InstallLocation")[0]
        except OSError:
            continue
        try:
            if os.path.normcase(os.path.abspath(loc)) == here:
                return True
        except Exception:
            continue
    return False


def check():
    """(ok, kind, detail)。ok 可能是 None —— 拿不到任务定义，无法判断。"""
    from installer import core
    return core.autostart_state(exe_path())


def ensure(log=None) -> bool:
    """启动时调用：自启有效就只留一行日志，坏了就悄悄修好。返回最终是否有效。"""
    log = log or get_logger()
    if not is_installed_copy():
        return True                      # 源码目录 / 测试副本，不碰客户的自启设置

    ok, kind, detail = check()
    if ok is True:
        log.info(f"开机自启正常：{detail}")
        return True
    if ok is None:
        # 读不到 ≠ 坏。这种情况下重建会在每次启动都往注册表塞一条 Run 项，
        # 开机变成两个实例抢鼠标。宁可不动。
        log.info(f"开机自启：{detail}，本次跳过自检")
        return True

    log.warning(f"开机自启不可用（{detail}），开始修复")
    try:
        from installer import core
        way, info = core.repair_autostart(branding.data_dir())
    except Exception as e:
        log.error(f"开机自启修复失败：{type(e).__name__}: {e}")
        return False

    ok, kind, detail = check()
    if ok is True:
        log.info(f"开机自启已修复：{detail}")
        return True
    if ok is None:
        log.info(f"开机自启已重建（本机读不到任务定义，无法确认）：{info}")
        return True
    log.error(f"开机自启修复后仍不可用：{info} / {detail}")
    return False


def cli_repair() -> int:
    """`ESEzvizAssist.exe --repair-autostart`：给现场技术支持用的一次性修复。"""
    log = get_logger()
    ok = ensure(log)
    log.info(f"自启修复结束，结果={'有效' if ok else '无效'}")
    return 0 if ok else 1


if __name__ == "__main__":       # 允许 python -m app.autostart 调试
    sys.exit(cli_repair())
