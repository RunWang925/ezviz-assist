"""把 dist/ESEzvizAssist 打成发布包，并生成更新清单 version.json。

用法（打完包后跑）：
    python tools/pack_release.py
    python tools/pack_release.py --base-url https://example.com/dl   # 换成自己的下载前缀

产出：
    dist/ESEzvizAssist-<版本>.zip     程序包（顶层带 ESEzvizAssist/ 目录）
    dist/version.json                 更新清单，上传到 update_url 指向的位置

zip 里必须排除 config.json —— 客户机上的账号密码是 DPAPI 绑本机加密的，
被这个空配置覆盖掉就全没了（更新器 robocopy 时也排除了，这里是双保险）。
"""
import argparse
import glob
import hashlib
import json
import os
import sys
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app import branding  # noqa: E402

SRC = os.path.join(BASE, "dist", "ESEzvizAssist")
DIST = os.path.join(BASE, "dist")

SKIP_FILES = {"config.json"}
SKIP_DIRS = {"logs", "__pycache__"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="",
                    help="安装包下载前缀；给出后 version.json 里的 url 就用它拼")
    ap.add_argument("--url", default="", help="直接指定安装包的完整下载地址")
    ap.add_argument("--notes", default="", help="更新说明")
    args = ap.parse_args()

    if not os.path.isdir(SRC):
        print(f"找不到 {SRC}，先运行 build.bat 打包")
        return 1

    ver = branding.VERSION

    # 剔除用不到的 opencv 视频编解码器：本程序只做 matchTemplate / 形态学 /
    # connectedComponents，全程不碰 VideoCapture，这个 30MB 的 ffmpeg 后端
    # 删掉不影响任何功能，却能让更新包小一大截（客户机下载时间直接减半）。
    for pat in ("_internal/cv2/opencv_videoio_ffmpeg*.dll",):
        for path in glob.glob(os.path.join(SRC, pat)):
            saved = os.path.getsize(path) / 1048576
            os.remove(path)
            print(f"剔除      : {os.path.relpath(path, SRC)}（省 {saved:.1f} MB）")
    zip_name = f"ESEzvizAssist-{ver}.zip"
    zip_path = os.path.join(DIST, zip_name)

    n_files = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dirpath, dirnames, filenames in os.walk(SRC):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for f in filenames:
                if f in SKIP_FILES:
                    continue
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, SRC)
                z.write(full, os.path.join("ESEzvizAssist", rel))
                n_files += 1

    size = os.path.getsize(zip_path)
    h = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    sha = h.hexdigest()

    if args.url:
        url = args.url
    elif args.base_url:
        url = args.base_url.rstrip("/") + "/" + zip_name
    else:
        url = f"<把 {zip_name} 传上去，这里换成真实下载地址>"

    manifest = {
        "version": ver,
        "url": url,
        "size": size,
        "sha256": sha,
        "notes": args.notes or f"v{ver}",
    }
    mp = os.path.join(DIST, "version.json")
    with open(mp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(f"版本      : {ver}")
    print(f"打包      : {zip_path}  ({n_files} 个文件, {size / 1048576:.1f} MB)")
    print(f"sha256    : {sha}")
    print(f"更新清单  : {mp}")
    print()
    print("上传到 GitHub Release：")
    print(f'  gh release create v{ver} "{zip_path}" --title "v{ver}" --notes "{manifest["notes"]}"')
    print()
    print("提醒：version.json 里的 url 必须是客户机能直接下载的地址。")
    print("     私有仓库的 Release 需要令牌，客户端得配 update_token；")
    print("     更省事的做法是把 zip 放自己的服务器/对象存储，直接给直链。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
