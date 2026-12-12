"""计划任务安装 / 卸载。

为什么用计划任务而不是启动文件夹：
1. 启动文件夹在杀软眼里更可疑，计划任务更稳。
2. 计划任务能设「登录后延迟 N 秒」，避开开机启动风暴。
3. 计划任务能设「失败后重启」，程序崩了会被自动拉起来。

三个关键设置（漏一个就出问题）：
- Delay PT8S          登录后等 8 秒，让托盘/网卡/缩放先就位
- LogonType InteractiveToken   必须！否则跑在 Session 0，看不到桌面、截不到图
- ExecutionTimeLimit PT0S      不限时长，这是个长期驻留程序

用法：
    python install_task.py --install     安装（需要管理员）
    python install_task.py --uninstall   卸载（需要管理员）
    python install_task.py --show        查看当前状态
"""
import ctypes
import getpass
import os
import subprocess
import sys
import tempfile

TASK_NAME = "ESEzvizAssist"
BASE = os.path.dirname(os.path.abspath(__file__))

TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>ESEzvizClient 萤石云商业居自动助手（登录后自动登录客户端并开始轮巡）</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <Delay>PT{delay}S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <!-- HighestAvailable：程序装在 Program Files 里，只有管理员身份才能在线
           更新时覆盖自己的 exe。InteractiveToken 保证跑在用户会话里。 -->
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def current_user() -> str:
    dom = os.environ.get("USERDOMAIN", "")
    usr = os.environ.get("USERNAME") or getpass.getuser()
    return f"{dom}\\{usr}" if dom else usr


def detect_command() -> str:
    """打包后直接用 exe；源码运行则拼 pythonw + main.py（不留黑窗口）。

    末尾固定带 --auto：告诉程序「这是开机自动启动，别弹窗口」。
    客户手动双击图标时不带这个参数，程序就会把主窗口显示出来（见 main.py）。
    """
    exe = os.path.join(BASE, "ESEzvizAssist.exe")
    if os.path.isfile(exe):
        return f'"{exe}" --auto'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    runner = pyw if os.path.isfile(pyw) else sys.executable
    return f'"{runner}" "{os.path.join(BASE, "main.py")}" --auto'


def build_xml(delay=8) -> str:
    return TASK_XML.format(delay=int(delay), user=current_user(),
                           command=detect_command(), workdir=BASE)


def install(delay=8) -> int:
    if not is_admin():
        print("需要管理员权限。请右键以管理员身份运行 PowerShell，再执行：")
        print(f'  python "{os.path.abspath(__file__)}" --install')
        return 1

    xml = build_xml(delay)
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    with open(path, "w", encoding="utf-16") as f:
        f.write(xml)

    print("任务命令:", detect_command())
    print("工作目录:", BASE)
    print("登录后延迟:", delay, "秒")
    r = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", path, "/F"],
                       capture_output=True, text=True)
    os.unlink(path)
    print(r.stdout.strip() or r.stderr.strip())
    return 0 if r.returncode == 0 else 1


def uninstall() -> int:
    if not is_admin():
        print("需要管理员权限。")
        return 1
    r = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                       capture_output=True, text=True)
    print(r.stdout.strip() or r.stderr.strip())
    return 0 if r.returncode == 0 else 1


def show() -> int:
    r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST"],
                       capture_output=True, text=True)
    out = r.stdout.strip() or r.stderr.strip()
    try:
        print(out.encode("mbcs", "ignore").decode("mbcs", "ignore"))
    except Exception:
        print(out)
    return 0 if r.returncode == 0 else 1


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--install" in args:
        sys.exit(install())
    if "--uninstall" in args:
        sys.exit(uninstall())
    if "--show" in args:
        sys.exit(show())
    print(__doc__)
    print("当前是否管理员:", is_admin())
    print("将使用的命令:", detect_command())
    print("\n生成的 XML 预览：\n")
    print(build_xml())
