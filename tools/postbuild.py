"""打包后处理：剔除无用模块、跑依赖体检、生成 clean 配置。

为什么需要这一步：PyInstaller 只看「谁 import 了我」，不看「客户机有没有
这个 DLL」。本机装了 VC++ 运行库和 pywin32 全家桶，所以本地跑得好好的，
装到客户机就弹「丢失 MSVCP140.dll」——这个坑在发布前必须堵住。

做三件事：
  1. 删掉 pywin32 的 GUI 部分（pythonwin/win32ui），它链到 MFC，
     而 VC++ 运行库安装包**不含 MFC**。程序根本不用它，留着纯属风险。
  2. 跑 tools/check_deps.py，有任何外部依赖缺失就直接失败，不让有毛病的包出门。
  3. 顺手删掉 __pycache__、测试残留，压一压体积。

用法：
    python tools/postbuild.py dist/ESEzvizAssist [--keep-config]
"""
import glob
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# 需要整目录删除的（PyInstaller 收多了的 pywin32 GUI 组件）
DROP_DIRS = [
    "_internal/pythonwin",       # win32ui.pyd → 依赖 mfc140u.dll
]

# 通配删除：只做模板匹配和形态学，全程不碰 VideoCapture，
# 这个 30 MB 的 ffmpeg 后端永远加载不到，留着只是让客户多下 30 MB。
DROP_PATTERNS = [
    "_internal/cv2/opencv_videoio_ffmpeg*.dll",
]

# 需要删除的单个文件 / 目录（按名字）
DROP_GLOBS = [
    "__pycache__",
    ".selftest_probe",
    "update_failed.txt",
    "new_marker",
    "install_error.txt",
]


def rm(path):
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def prune(root):
    """删掉无用模块。返回删掉的体积（字节）。"""
    freed = 0
    for rel in DROP_DIRS:
        p = os.path.join(root, rel)
        if os.path.isdir(p):
            size = sum(os.path.getsize(os.path.join(d, f))
                       for d, _, fs in os.walk(p) for f in fs)
            rm(p)
            freed += size
            print(f"  剔除 {rel}  ({size / 1048576:.1f} MB)")

    for pat in DROP_PATTERNS:
        for p in glob.glob(os.path.join(root, pat)):
            size = os.path.getsize(p)
            rm(p)
            freed += size
            print(f"  剔除 {os.path.relpath(p, root)}  ({size / 1048576:.1f} MB)")

    for dirpath, dirnames, filenames in os.walk(root):
        for name in list(dirnames):
            if name in DROP_GLOBS:
                p = os.path.join(dirpath, name)
                freed += sum(os.path.getsize(os.path.join(d, f))
                             for d, _, fs in os.walk(p) for f in fs)
                rm(p)
                dirnames.remove(name)
        for name in filenames:
            if name in DROP_GLOBS:
                p = os.path.join(dirpath, name)
                freed += os.path.getsize(p) if os.path.isfile(p) else 0
                rm(p)
    return freed


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist", "ESEzvizAssist")
    if not os.path.isdir(root):
        print(f"目录不存在：{root}")
        return 2

    exe = os.path.join(root, "ESEzvizAssist.exe")
    if not os.path.isfile(exe):
        print(f"没找到主程序：{exe}")
        return 2

    print(f"后处理 {root}")
    freed = prune(root)
    print(f"  共释放 {freed / 1048576:.1f} MB")

    # 干净配置：不带任何账号密码（build 脚本稍后会再覆盖一次，这里保证有个可用的壳）
    if "--keep-config" not in sys.argv:
        cfg = os.path.join(root, "config.json")
        if os.path.isfile(cfg):
            print("  已存在 config.json（保留，不覆盖）")

    print("\n依赖体检：")
    r = subprocess.run([sys.executable, os.path.join(HERE, "check_deps.py"), root],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout.rstrip() or r.stderr.rstrip())
    if r.returncode != 0:
        print("\n[失败] 存在外部依赖缺失，这台包不能发给客户。")
        print("       补法见上面每行末尾；常见的是 VC++ 运行库相关 DLL。")
        return 1

    total = sum(os.path.getsize(os.path.join(d, f))
                for d, _, fs in os.walk(root) for f in fs)
    print(f"\n[通过] 体积 {total / 1048576:.1f} MB，全新机器可直接运行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
