"""把 dist/ 里的安装包发布成 GitHub Release，供客户端在线更新拉取。

用法：
    python tools/publish_release.py                       # 发当前 branding.VERSION
    python tools/publish_release.py --notes "修了设备刷新"
    python tools/publish_release.py --tag v1.0.1 --file dist/ESEzvizAssist-1.0.1.zip
    python tools/publish_release.py --dry-run             # 只打印将要做什么

凭据来源（按顺序）：
    1) 环境变量 GITHUB_TOKEN / GH_TOKEN
    2) git credential fill —— 复用 GCM 浏览器登录后存在 Windows 凭据管理器里的
       OAuth token，不用手工建 PAT，也不会把 token 写进任何文件

为什么不用 gh 命令：本机没装 gh，而且多一个依赖。
为什么 release 资产必须匿名可下载：客户机上的 update_token 是空的，
   私有仓库的资产下载要带令牌，公开仓库不需要，所以仓库保持 public。
"""
import argparse
import json
import mimetypes
import os
import subprocess
import sys
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app import branding  # noqa: E402

OWNER_REPO = "RunWang925/ezviz-assist"


def get_token() -> str:
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            print(f"凭据      : 环境变量 {key}")
            return val
    try:
        proc = subprocess.run(
            ["git", "credential", "fill"],
            cwd=BASE,
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            timeout=30,
        )
        for line in proc.stdout.splitlines():
            if line.startswith("password="):
                print("凭据      : git credential（GCM 已登录）")
                return line.split("=", 1)[1].strip()
    except Exception as exc:
        print(f"git credential 失败: {exc}")
    return ""


def api(path: str, token: str, method="GET", payload=None, raw_file=None,
        content_type=None):
    """调用 GitHub REST API，返回 (status, parsed_json_or_bytes)。"""
    if path.startswith("http"):
        url = path
    else:
        url = "https://api.github.com" + path
    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ezviz-assist-release-tool",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif raw_file:
        with open(raw_file, "rb") as fh:
            data = fh.read()
        headers["Content-Type"] = content_type or "application/octet-stream"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            body = resp.read()
            try:
                return resp.status, json.loads(body)
            except Exception:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = body.decode("utf-8", "replace")
        return exc.code, parsed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="", help="默认 v<branding.VERSION>")
    ap.add_argument("--file", default="", help="安装包 zip，默认自动找 dist/ESEzvizAssist-<版本>.zip")
    ap.add_argument("--notes", default="", help="更新说明（写进 release body，客户端会弹出来给客户看）")
    ap.add_argument("--target", default="main", help="从哪个分支打 tag")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ver = branding.VERSION
    tag = args.tag or f"v{ver}"
    zip_path = args.file or os.path.join(BASE, "dist", f"ESEzvizAssist-{ver}.zip")
    if not os.path.isfile(zip_path):
        print(f"找不到安装包 {zip_path}\n先跑 build.bat 打包")
        return 1
    size = os.path.getsize(zip_path)
    name = os.path.basename(zip_path)
    notes = args.notes or f"v{ver}"

    # 一起传上去的资产：zip 是给「在线更新」用的（客户端下载后 robocopy 覆盖），
    # Setup.exe 是给「首次安装」用的（客户双击装到 Program Files）。
    files = [zip_path]
    setup_exe = os.path.join(BASE, "dist", f"ESEzvizAssist-{ver}-Setup.exe")
    if os.path.isfile(setup_exe):
        files.append(setup_exe)

    print(f"仓库      : {OWNER_REPO}")
    print(f"标签      : {tag}")
    for f in files:
        print(f"资产      : {os.path.basename(f)} ({os.path.getsize(f) / 1048576:.2f} MB)")
    print(f"说明      : {notes}")

    if args.dry_run:
        print("\n--dry-run，未发起任何请求")
        return 0

    token = get_token()
    if not token:
        print("\n拿不到 GitHub 凭据。先跑一次 git push 完成浏览器登录，"
              "或者设置环境变量 GITHUB_TOKEN。")
        return 2

    # 1) 建 tag + release
    status, body = api(
        f"/repos/{OWNER_REPO}/releases",
        token,
        method="POST",
        payload={
            "tag_name": tag,
            "target_commitish": args.target,
            "name": tag,
            "body": notes,
            "draft": False,
            "prerelease": False,
        },
    )
    if status == 201:
        rel = body
        print(f"\n[1/2] Release 已创建：{rel.get('html_url')}")
    elif status == 422:
        # 已存在同名 tag/release，取回来复用，只补资产
        status2, rel = api(f"/repos/{OWNER_REPO}/releases/tags/{tag}", token)
        if status2 != 200:
            print(f"Release {tag} 创建失败 422，且读取也失败 {status2}: {rel}")
            return 3
        print(f"\n[1/2] Release {tag} 已存在，复用：{rel.get('html_url')}")
    else:
        print(f"\nRelease 创建失败 HTTP {status}: {body}")
        if status == 403:
            print("403 = token 没有 contents:write。GCM 的 OAuth token 通常够；"
                  "若不够，改用细粒度 PAT：Contents 勾 Read and write。")
        return 3

    rel_id = rel["id"]
    existing = {a.get("name"): a.get("id") for a in rel.get("assets", [])}

    dl = ""
    for idx, path in enumerate(files, 1):
        fname = os.path.basename(path)
        tag_step = f"[2/2] ({idx}/{len(files)})"
        if fname in existing:
            print(f"{tag_step} 资产 {fname} 已存在，先删旧的")
            api(f"/repos/{OWNER_REPO}/releases/assets/{existing[fname]}",
                token, method="DELETE")

        ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        upload_url = (f"https://uploads.github.com/repos/{OWNER_REPO}"
                      f"/releases/{rel_id}/assets?name={urllib.request.quote(fname)}")
        status, body = api(upload_url, token, method="POST", raw_file=path,
                           content_type=ctype)
        if status not in (200, 201):
            print(f"{tag_step} 资产上传失败 HTTP {status}: {body}")
            return 4
        got = body.get("browser_download_url", "")
        print(f"{tag_step} 已上传：{got}")
        if path == zip_path:
            dl = got

    # 3) 用匿名身份验证一遍客户端的下载链路
    print("\n验证匿名可下载（客户机就是这条路）：")
    try:
        req = urllib.request.Request(dl, method="HEAD",
                                     headers={"User-Agent": "ezviz-assist-check"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            print(f"  HEAD {resp.status}  Content-Length={resp.headers.get('Content-Length')}")
    except Exception as exc:
        print(f"  HEAD 失败：{exc}")

    print(f"\n客户端 update_url 已指向 releases/latest，"
          f"打开程序点「检查更新」即可拉到 {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
