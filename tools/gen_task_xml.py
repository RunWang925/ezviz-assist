"""生成开机自启任务 XML（与安装器用的同一份模板），供人工核对 / 手动注册。

  python tools/gen_task_xml.py [输出路径] [--args --selftest]

安装器本身用不到这个脚本 —— 它存在的意义是：客户机自启出问题时，可以让
现场用 `schtasks /Create /TN ESEzvizAssist /XML <文件> /F` 手动补一条正确
的任务，而不必重装整个 65 MB 的安装包。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from installer import core


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = args[0] if args else os.path.join(os.environ.get("TEMP", "."), "ESEzvizAssist_task.xml")
    run_args = "--auto"
    if "--selftest" in sys.argv:
        run_args = "--selftest"

    install_dir = core.default_install_dir()
    exe = os.path.join(install_dir, f"{core.APP_ID}.exe")
    xml = core.TASK_XML.format(desc=f"{core.APP_NAME}（登录后自动接管萤石云客户端）",
                               task=core.TASK_NAME, delay=8, user=core._current_user(),
                               exe=exe, args=run_args, workdir=install_dir)
    with open(out, "w", encoding="utf-16") as f:
        f.write(xml)
    print(f"已写出：{out}")
    print(f"  exe = {exe}  ({'存在' if os.path.isfile(exe) else '不存在'})")
    print(f"  args = {run_args}")
    ok, _kind, detail = core.autostart_state(exe)
    print(f"当前自启状态：ok={ok}  {detail}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
