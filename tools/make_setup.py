"""把 dist/ESEzvizAssist 打成单文件安装包 ESEzvizAssist-<版本>-Setup.exe。

一条命令出成品：
    python tools/make_setup.py

它做的事：
  1. 后处理 onedir 产物（剔 pythonwin、剔 ffmpeg、跑依赖体检）
  2. 打成 payload.zip（顶层带目录，安装器会自动剥掉）
  3. PyInstaller --onefile 把安装器打成单文件 exe，payload 以 add-data 内嵌
  4. 生成 version_info 资源（文件属性里的版本号/公司名，也能降低杀软误报）

为什么安装器用 onefile 而主程序坚持 onedir：
  onefile 每次启动都要把几十 MB 解压到 %TEMP%，主程序开机后要 8 秒内出提示条，
  扛不住这个开销；而安装器一辈子只跑一次，慢几秒无所谓，换来「客户只需拿一个
  exe」这件事，值。
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from app import branding                        # noqa: E402

SRC = os.path.join(ROOT, "dist", "ESEzvizAssist")
DIST = os.path.join(ROOT, "dist")
BUILD = os.path.join(ROOT, "build_setup")
SKIP_FILES = {"config.json"}
SKIP_DIRS = {"logs", "__pycache__"}

VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({a}, {b}, {c}, 0),
    prodvers=({a}, {b}, {c}, 0),
    mask=0x3f, flags=0x0, OS=0x4, fileType=0x1, subtype=0x0, date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('080404B0', [
        StringStruct('CompanyName', '{company}'),
        StringStruct('FileDescription', '{desc}'),
        StringStruct('FileVersion', '{ver}'),
        StringStruct('InternalName', 'ESEzvizAssist-Setup'),
        StringStruct('LegalCopyright', '{company}'),
        StringStruct('OriginalFilename', 'ESEzvizAssist-Setup.exe'),
        StringStruct('ProductName', '{name}'),
        StringStruct('ProductVersion', '{ver}')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""


def build_payload(zip_path):
    """打 payload.zip，顶层带 ESEzvizAssist/ 目录（安装器会自动剥掉）。"""
    n = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dirpath, dirnames, filenames in os.walk(SRC):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for f in filenames:
                if f in SKIP_FILES or f.endswith(".pyc"):
                    continue
                full = os.path.join(dirpath, f)
                z.write(full, os.path.join("ESEzvizAssist",
                                           os.path.relpath(full, SRC)))
                n += 1
    size = os.path.getsize(zip_path)
    print(f"payload   : {os.path.basename(zip_path)}  "
          f"({n} 个文件, {size / 1048576:.1f} MB)")
    return zip_path


def write_version_info(path):
    ver = branding.VERSION
    parts = [int(x) for x in ver.split(".") if x.isdigit()][:3]
    while len(parts) < 3:
        parts.append(0)
    text = VERSION_INFO.format(
        a=parts[0], b=parts[1], c=parts[2], ver=ver,
        company="RunWang925", name=branding.APP_NAME,
        desc=f"{branding.APP_NAME} 安装程序",
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-postbuild", action="store_true",
                    help="跳过依赖体检（不建议）")
    args = ap.parse_args()

    if not os.path.isdir(SRC):
        print(f"找不到 {SRC}，先跑 PyInstaller 打包 onedir")
        return 1

    ver = branding.VERSION

    # 1) 后处理 + 依赖体检。有缺失就直接停，别让有毛病的包出门。
    if not args.skip_postbuild:
        r = subprocess.run([sys.executable, os.path.join(HERE, "postbuild.py"), SRC],
                           text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print("\n后处理/体检失败，安装包不生成。")
            return 1

    # 2) payload
    os.makedirs(BUILD, exist_ok=True)
    payload = os.path.join(BUILD, "payload.zip")
    build_payload(payload)

    # 3) 版本信息
    vfile = write_version_info(os.path.join(BUILD, "version_info.txt"))

    # 4) 打安装器
    icon = os.path.join(ROOT, "assets", "app.ico")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        # --uac-admin：默认装到 C:\Program Files，安装器必须能提权。
        # 客户双击时 Windows 会弹一次「是否允许更改」，点「是」才继续。
        "--uac-admin",
        "--name", "ESEzvizAssist-Setup",
        "--distpath", DIST,
        "--workpath", os.path.join(BUILD, "work"),
        "--specpath", BUILD,
        "--paths", ROOT,
        "--version-file", vfile,
        "--exclude-module", "numpy",
        "--exclude-module", "cv2",
        "--exclude-module", "PIL",
        "--exclude-module", "psutil",
        "--add-data", f"{payload};.",
        "--add-data", f"{os.path.join(ROOT, 'assets')};assets",
    ]
    if os.path.isfile(icon):
        cmd += ["--icon", icon]
    cmd.append(os.path.join(ROOT, "installer", "setup.py"))

    print("\n打包安装器…（60 MB payload 塞进单文件，约需 40~90 秒）")
    r = subprocess.run(cmd, cwd=ROOT, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print("PyInstaller 失败")
        return 1

    out = os.path.join(DIST, "ESEzvizAssist-Setup.exe")
    final = os.path.join(DIST, f"ESEzvizAssist-{ver}-Setup.exe")
    if not os.path.isfile(out):
        print(f"没生成 {out}")
        return 1
    if os.path.isfile(final):
        os.remove(final)
    os.replace(out, final)

    size = os.path.getsize(final)
    print()
    print("=" * 56)
    print(f"安装包    : {final}")
    print(f"体积      : {size / 1048576:.1f} MB")
    print(f"版本      : {ver}")
    print()
    print("客户机上双击即可：环境检测 → 选目录 → 安装 → 自检 → 运行")
    print("批量部署： ESEzvizAssist-Setup.exe --silent")
    print("=" * 56)
    return 0


if __name__ == "__main__":
    sys.exit(main())
