"""检查更新 → 自动下载 → 覆盖安装 → 旧进程退出 → 新进程启动。

## 更新清单（manifest）认两种格式

1) 自制精简格式（放自己的服务器 / 对象存储 / GitHub raw 都行，推荐）

       {
         "version": "1.0.1",
         "url": "https://example.com/ESEzvizAssist-1.0.1.zip",
         "notes": "修复设备列表刷新",
         "sha256": "可选，给了就校验",
         "size": 12345678
       }

2) GitHub Releases API 原样返回

       https://api.github.com/repos/<owner>/<repo>/releases/latest
       → 取 tag_name 当版本号，assets 里第一个 .zip 当安装包，
         body 当更新说明

## 为什么更新包是 zip 而不是「下载个 exe 直接替换」

程序是 PyInstaller onedir（exe + _internal 一大堆文件），替换单个 exe 只会
exe 新版 / dll 旧版混着跑，必炸。zip 解压后整目录 robocopy 覆盖才完整。

## 覆盖时必须排除的东西

`config.json` —— 密码是 DPAPI 加密、绑本机当前用户的，被更新包里的空配置
覆盖掉就等于把客户账号密码清空了。
`logs/` —— 排查问题的现场记录不能丢。
"""
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

UA = "ESEzvizAssist-Updater/1.0 (+https://github.com/RunWang925)"

# 更新器的日志标签，方便和主流程日志区分
TAG = "[更新]"


# ---------------------------------------------------------------- 基础工具

def app_dir() -> str:
    """程序所在目录（打包后是 exe 目录，源码运行是项目根）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def current_exe() -> str:
    """当前 exe 全路径；源码运行时返回空串（源码模式不支持自动更新）。"""
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    return ""


def parse_version(s: str):
    """'v1.0.12' → (1, 0, 12)。非数字段落统统当 0，保证不会因为奇怪 tag 崩掉。"""
    s = str(s or "").strip().lstrip("vV")
    out = []
    for part in s.replace("-", ".").replace("_", ".").split("."):
        num = ""
        for ch in part:
            if ch.isdigit():
                num += ch
            else:
                break
        out.append(int(num) if num else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out[:4])


def is_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)


def human_size(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def _proxies() -> dict:
    """系统代理。

    urllib 默认只读 HTTP_PROXY/HTTPS_PROXY 环境变量，**不读 Windows 的
    「Internet 选项」代理**。客户机上常见的就是在系统设置里挂代理，环境变量
    是空的，于是更新会直连失败。这里补读注册表。
    """
    raw = urllib.request.getproxies()
    env = {}
    for key in ("http", "https"):
        val = str(raw.get(key) or "").strip()
        # urllib 只认 http/https 代理。客户机挂 Clash / v2ray 时系统代理常写成
        # socks5h://127.0.0.1:7891，直接塞给 ProxyHandler 会抛
        # "ServicePointManager 不支持 socks5h" 一类的错，整个更新就废了。
        # 这里过滤掉，退回直连（能连上就走直连，连不上至少报的是网络错误）。
        if val.lower().startswith(("http://", "https://")):
            env[key] = val
    if env:
        return env
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        )
        enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
        if not enabled:
            return {}
        server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except Exception:
        return {}

    server = str(server or "").strip()
    if not server:
        return {}
    # 可能是 "127.0.0.1:7890"，也可能是 "http=host:port;https=host:port"
    if "=" in server:
        out = {}
        for piece in server.split(";"):
            if "=" in piece:
                k, v = piece.split("=", 1)
                k = k.strip().lower()
                if k in ("http", "https"):
                    out[k] = "http://" + v.strip()
        return out
    return {"http": "http://" + server, "https": "http://" + server}


def _request(url, token="", timeout=20, method="GET", headers=None):
    req = urllib.request.Request(url, method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json, application/octet-stream, */*")
    # 断点续传必须禁用压缩：带 Content-Encoding: gzip 时 Content-Length 是压缩后
    # 的长度，和 Range 的字节偏移对不上，续传会拼出一个坏包。
    req.add_header("Accept-Encoding", "identity")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for key, val in (headers or {}).items():
        req.add_header(key, val)

    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    local = host in ("localhost", "::1") or host.startswith("127.")
    proxies = {} if local else _proxies()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    return opener.open(req, timeout=timeout)


def _read_head(url, token="", timeout=20) -> int:
    """尽量拿到文件大小，拿不到就返回 0（进度条退化成未知）。"""
    try:
        with _request(url, token, timeout, method="HEAD") as r:
            return int(r.headers.get("Content-Length") or 0)
    except Exception:
        return 0


# ---------------------------------------------------------------- 清单

def _normalize(raw: dict) -> dict:
    """把两种格式统一成 {version,url,notes,sha256,size}。"""
    if not isinstance(raw, dict):
        raise ValueError("更新清单不是 JSON 对象")

    if raw.get("version") and (raw.get("url") or raw.get("download")):
        return {
            "version": str(raw.get("version")),
            "url": str(raw.get("url") or raw.get("download")),
            "notes": str(raw.get("notes") or raw.get("note") or ""),
            "sha256": str(raw.get("sha256") or ""),
            "size": int(raw.get("size") or 0),
            "min_version": str(raw.get("min_version") or ""),
        }

    if raw.get("tag_name"):
        ver = str(raw["tag_name"])
        assets = raw.get("assets") or []
        pick = None
        for a in assets:
            if str(a.get("name", "")).lower().endswith(".zip"):
                pick = a
                break
        if pick is None and assets:
            pick = assets[0]
        if not pick:
            raise ValueError(f"Release {ver} 里没有可下载的安装包（assets 为空）")
        return {
            "version": ver,
            "url": str(pick.get("browser_download_url") or ""),
            "notes": str(raw.get("body") or ""),
            "sha256": "",
            "size": int(pick.get("size") or 0),
            "min_version": "",
        }

    raise ValueError("更新清单格式不认识（既没有 version+url，也没有 tag_name）")


def fetch_manifest(url: str, token="", timeout=20) -> dict:
    with _request(url, token, timeout) as r:
        body = r.read()
    # GitHub API 返回的 tag 可能是 "v1.0.1"
    return _normalize(json.loads(body.decode("utf-8", "replace")))


# ---------------------------------------------------------------- 下载

def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class SlowSource(RuntimeError):
    """这个源太慢，换下一个。"""


def build_mirrors(url: str, accel=()) -> list:
    """原始地址 + 加速前缀 → 候选下载地址，原始地址永远排最后兜底。

    免费 GitHub 加速站（ghfast.top / gh-proxy 之类）只反代文件、不提供
    清单接口，所以套前缀这一步只能发生在拿到 browser_download_url 之后。
    """
    out = []
    for tpl in accel or ():
        tpl = str(tpl or "").strip()
        if not tpl:
            continue
        got = tpl.replace("{url}", url) if "{url}" in tpl else tpl.rstrip("/") + "/" + url
        if got and got not in out:
            out.append(got)
    if url not in out:
        out.append(url)
    return out


def _cleanup_parts(dest: str):
    folder = os.path.dirname(dest) or "."
    base = os.path.basename(dest)
    try:
        for name in os.listdir(folder):
            if name.startswith(base + ".part"):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass
    except OSError:
        pass


def _download_one(src, part, token, progress, timeout, total, retries, log,
                  min_speed=0.0, probe=8.0):
    """单源下载（断点续传）。开跑 probe 秒仍低于 min_speed 就抛 SlowSource。"""
    last_err = None
    for attempt in range(retries + 1):
        done = os.path.getsize(part) if os.path.exists(part) else 0
        if total and done >= total:
            return total
        if done and not total:
            # 不知道总大小，续传无从判断是否完整，宁可重下
            try:
                os.remove(part)
            except OSError:
                pass
            done = 0

        start = done
        started = time.time()
        try:
            headers = {"Range": f"bytes={start}-"} if start else {}
            resp = _request(src, token, timeout, headers=headers)
            if start and getattr(resp, "status", 200) != 206:
                # 服务器不认 Range（或签名直链换了目标），只能从头来
                resp.close()
                try:
                    os.remove(part)
                except OSError:
                    pass
                start = 0
                started = time.time()
                resp = _request(src, token, timeout)

            if not total:
                clen = int(resp.headers.get("Content-Length") or 0)
                total = start + clen if clen else 0

            done = start
            last_report = 0.0
            with resp, open(part, "ab") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if progress and (now - last_report > 0.25):
                        last_report = now
                        progress(done, total)
                    if min_speed and start == 0:
                        span = now - started
                        if span > probe:
                            rate = done / span
                            if rate < min_speed:
                                raise SlowSource(
                                    f"速度只有 {rate / 1024:.0f} KB/s"
                                    f"（阈值 {min_speed / 1024:.0f} KB/s）"
                                )

            if progress:
                progress(done, total or done)

            got = os.path.getsize(part)
            if total and got < total:
                raise IOError(f"传输提前结束，只收到 {got}/{total} 字节")
            return got
        except SlowSource:
            raise
        except Exception as exc:  # 网络中断、超时、服务端 5xx
            last_err = exc
            if log:
                log(f"下载中断（第 {attempt + 1}/{retries + 1} 次），准备续传：{exc}")
            if attempt >= retries:
                raise
            time.sleep(min(2 + attempt * 2, 10))
    if last_err:
        raise last_err


def download(url: str, dest: str, token="", progress=None, timeout=60,
             sha256="", size_hint=0, retries=8, log=None, accel=(),
             min_speed=0.0) -> str:
    """多源 + 断点续传下载，边下边回报进度。progress(已下载, 总大小)。

    客户机走 GitHub Release 又慢又断：57MB 在 33KB/s 上要半小时，断一次还得
    从零开始。这里两件事一起做：
      1. 按 accel 的加速前缀生成候选源，某源开跑 8 秒还没到 min_speed 就换
         下一个 —— 挂掉的加速站只会耽误几秒，不会把更新拖死；
      2. 每个源各一份 .part，断了用 Range 从断点接着下，已下的字节不重下。
    兜底源（原始 URL）不做慢速判定：它再慢也得让客户下完，不能因为慢就报错。
    """
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    targets = build_mirrors(url, accel)
    total = size_hint or 0
    errors = []

    for idx, src in enumerate(targets):
        part = f"{dest}.part{idx}"
        last = idx == len(targets) - 1
        if not total:
            total = _read_head(src, token) or 0
        try:
            if log:
                log(f"下载源 {idx + 1}/{len(targets)}：{src}")
            _download_one(src, part, token, progress, timeout, total, retries,
                          log, min_speed=0.0 if last else min_speed)

            if sha256:
                got = _sha256_file(part)
                if got.lower() != sha256.strip().lower():
                    try:
                        os.remove(part)
                    except OSError:
                        pass
                    raise ValueError(
                        f"sha256 不符（期望 {sha256[:16]}… 实际 {got[:16]}…）"
                    )

            if os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
            os.replace(part, dest)
            _cleanup_parts(dest)
            if log:
                log(f"下载完成：{os.path.getsize(dest) / 1048576:.1f} MB（第 {idx + 1} 个源）")
            return dest
        except Exception as exc:
            errors.append(f"源{idx + 1} {src}\n    {type(exc).__name__}: {exc}")
            if log:
                log(f"源 {idx + 1} 不可用，换下一个：{type(exc).__name__}: {exc}")

    raise RuntimeError("所有下载源都失败了：\n" + "\n".join(errors))


def _human_rate(done, total) -> str:
    if total:
        return f"{done / 1048576:.1f}/{total / 1048576:.1f} MB（{done * 100.0 / total:.0f}%）"
    return f"已收 {done / 1048576:.1f} MB"


# ---------------------------------------------------------------- 解压

def unzip_package(zip_path: str, workdir: str) -> tuple:
    """解压到一个干净目录，返回 (程序根目录, exe 文件名)。

    zip 里通常包着一层 ESEzvizAssist/ 目录，也可能直接是平铺的，
    两种都自动识别：谁那层有 exe，哪里就是程序根目录。
    """
    stage = os.path.join(workdir, "stage")
    if os.path.isdir(stage):
        shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage, exist_ok=True)

    with zipfile.ZipFile(zip_path) as z:
        # 防路径穿越：条目必须落在 stage 之内
        root = os.path.abspath(stage)
        for name in z.namelist():
            target = os.path.abspath(os.path.join(stage, name))
            if not (target == root or target.startswith(root + os.sep)):
                raise ValueError(f"安装包里有非法路径：{name}")
        z.extractall(stage)

    want = os.path.basename(current_exe() or "ESEzvizAssist.exe").lower()

    # 先找与当前 exe 同名的，找不到再退而找任意 exe
    found = None
    for dirpath, dirnames, filenames in os.walk(stage):
        depth = dirpath[len(stage):].count(os.sep)
        if depth >= 3:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not d.startswith("__MACOSX")]
        for f in filenames:
            if f.lower() == want:
                return dirpath, f
            if found is None and f.lower().endswith(".exe"):
                found = (dirpath, f)

    if found is None:
        raise ValueError("安装包里没找到 exe，可能下载错了文件")
    return found


# ---------------------------------------------------------------- 安装

# 文件内容必须全是 ASCII（中文只出现在上面的注释里，不会写进 bat）。
# 用 ascii 编码写盘是有意的：cmd.exe 按 OEM 代码页解析 bat，混进 UTF-8 中文
# 在部分系统上会把后续命令一起吞掉。路径全靠参数传，不需要写中文。
#
# 为什么不用 tasklist 判断"旧进程退出了没有"：
# tasklist 的输出要靠 find 过滤，而 find 会被 PATH 里的其他同名程序抢走
# （本机就撞上了 Git 自带的 GNU find，报 "No such file or directory"，
# errorlevel 判断直接失效 —— 那会变成**不等旧进程退出就覆盖**，必崩）。
# 这里改成纯 robocopy 重试：旧进程还在跑时 exe/dll 被锁，robocopy 必然返回 ≥8，
# 等它退了自然就成功。既不需要 tasklist，也不受 PATH 影响。
# 所有外部程序都走 %SystemRoot%\System32 全路径，杜绝 PATH 污染。
_INSTALLER_BAT = r"""@echo off
setlocal enableextensions
rem args: 1=src(new files) 2=dst(app dir) 3=exe to launch
rem robocopy returns >=8 while the old process still holds exe/dll, so retry.
set "SRC=%~1"
set "DST=%~2"
set "RUN=%~3"
set /a n=0
:try
"%SystemRoot%\System32\robocopy.exe" "%SRC%" "%DST%" /E /IS /IT /R:0 /W:0 /XF config.json /XD logs /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto retry
start "" "%RUN%"
goto done
:retry
set /a n+=1
if %n% geq 90 goto failed
"%SystemRoot%\System32\PING.EXE" -n 2 127.0.0.1 >nul
goto try
:failed
> "%DST%\update_failed.txt" echo robocopy failed after %n% tries at %DATE% %TIME%
:done
(goto) 2>nul & del "%~f0"
"""

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


def build_installer(workdir: str, src: str, dst: str, run_exe: str) -> str:
    """生成并启动更新器，返回 bat 路径。

    bat 内容全是 ASCII（路径靠参数传），避免中文路径 + 编码把 cmd 搞乱。
    用 CREATE_NO_WINDOW 起，客户看不到黑窗一闪；不挂 DETACHED_PROCESS ——
    两个标志一起用会让 cmd 直接退出（实测过，bat 文件留在原地没执行）。
    """
    bat = os.path.join(workdir, "install_update.bat")
    with open(bat, "w", encoding="ascii", newline="\r\n") as f:
        f.write(_INSTALLER_BAT)

    cmd = ["cmd.exe", "/c", bat, src, dst, run_exe]

    # 装到 Program Files 时，普通权限的 robocopy 会被系统拒绝（拒绝访问）。
    # 这种情况用 runas 重新提权启动更新器：客户会看到一次 UAC，点「是」即可。
    # 从计划任务启动的实例本身已是管理员（HighestAvailable），不会走到这里。
    if not _dir_writable(dst):
        try:
            params = " ".join(f'"{x}"' for x in cmd)
            r = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", cmd[0], params, workdir, 0)
            if r > 32:
                return bat
        except Exception:
            pass

    subprocess.Popen(
        cmd,
        cwd=workdir,
        creationflags=CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    return bat


def _dir_writable(path: str) -> bool:
    """能不能往安装目录里写/删文件——决定更新器要不要提权。"""
    probe = os.path.join(path, ".write_probe")
    try:
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- 主流程

def run_update(cfg, log, status=None, confirm=None, parent=None) -> tuple:
    """完整更新流程。

    参数
      status(txt)   —— 回报进度文字（按钮文字、提示条都行）
      confirm(text, title) -> bool —— 询问是否更新；None 表示直接更
      parent        —— 消息框的父窗口

    返回 (handed_off, message)
      handed_off=True  已经交给更新器，调用方必须立刻退出本进程
      handed_off=False message 是要给客户看的结果（已是最新 / 出错原因）
    """
    from . import branding
    from .winui import MB_ICONERROR, MB_ICONINFO, MB_ICONQUESTION, MB_OK, MB_TOPMOST, MB_YESNO, IDYES, msgbox

    def st(txt):
        if status:
            try:
                status(txt)
            except Exception:
                pass

    url = str(cfg.get("update_url", "") or "").strip()
    token = str(cfg.get("update_token", "") or "").strip()
    if not url:
        return False, "还没有配置更新地址。\n请让管理员在设置里填写「更新清单地址」。"

    # 备用清单源：客户机连 GitHub 常常又慢又断，配置里可以再挂一两个镜像的
    # version.json，谁先答应用谁。update_url 排第一，失败才顺延。
    sources = [url]
    for extra in (cfg.get("update_mirrors") or []):
        extra = str(extra or "").strip()
        if extra and extra not in sources:
            sources.append(extra)

    # 1) 取清单
    st("检查更新…")
    info = None
    last_msg = ""
    for src in sources:
        log.info(f"{TAG} 读取清单 {src}")
        try:
            info = fetch_manifest(src, token)
            break
        except urllib.error.HTTPError as e:
            last_msg = (
                f"读取更新清单失败：HTTP {e.code}\n"
                f"{'（这个地址需要访问令牌，请在设置里填 update_token）' if e.code in (401, 403, 404) else src}"
            )
            log.warning(f"{TAG} {last_msg}")
        except Exception as e:
            last_msg = f"连不上更新服务器，请检查网络。\n\n{type(e).__name__}: {e}"
            log.warning(f"{TAG} 读取清单失败 {src}：{type(e).__name__}: {e}")
    if info is None:
        return False, last_msg

    remote = info["version"]
    local = branding.VERSION
    log.info(f"{TAG} 远端 {remote} / 本地 {local}")

    if not is_newer(remote, local):
        return False, f"已经是最新版本 v{local}。"

    # 2) 问客户
    notes = (info["notes"] or "").strip()
    if len(notes) > 400:
        notes = notes[:400] + "…"
    text = f"发现新版本 v{parse_version_str(remote)}（当前 v{local}）。"
    if notes:
        text += f"\n\n{notes}"
    text += "\n\n现在下载并更新吗？更新过程中助手会自己退出，装完自动重新打开。"

    st("等待确认更新…")
    if confirm is not None:
        ok = confirm(text)
    else:
        ok = msgbox(text, "发现新版本", MB_YESNO | MB_ICONQUESTION | MB_TOPMOST,
                    parent) == IDYES
    if not ok:
        log.info(f"{TAG} 客户放弃更新")
        return False, ""

    if not current_exe():
        return False, "当前是源码运行，自动更新只对打包后的 exe 生效。"

    # 3) 下载
    workdir = os.path.join(tempfile.gettempdir(), "ESEzvizAssist_upd", remote)
    os.makedirs(workdir, exist_ok=True)
    zip_path = os.path.join(workdir, "package.zip")

    def on_progress(done, total):
        if total:
            pct = min(100, int(done * 100 / total))
            st(f"下载中 {pct}%")
        else:
            st(f"下载中 {human_size(done)}")

    log.info(f"{TAG} 开始下载 {info['url']}（{human_size(info['size']) if info['size'] else '大小未知'}）")
    try:
        download(info["url"], zip_path, token, on_progress, sha256=info["sha256"],
                 size_hint=info["size"], log=lambda m: log.warning(f"{TAG} {m}"),
                 accel=cfg.get("update_accel") or [],
                 min_speed=float(cfg.get("update_min_speed_kb", 120) or 0) * 1024)
    except Exception as e:
        log.warning(f"{TAG} 下载失败 {type(e).__name__}: {e}")
        return False, f"下载安装包失败，请检查网络后重试。\n\n{type(e).__name__}: {e}"
    log.info(f"{TAG} 下载完成 {human_size(os.path.getsize(zip_path))}")

    # 4) 解压
    st("解压安装包…")
    try:
        src, exe_name = unzip_package(zip_path, workdir)
    except Exception as e:
        log.warning(f"{TAG} 解压失败 {type(e).__name__}: {e}")
        return False, f"安装包解压失败，可能文件损坏，请重新下载。\n\n{type(e).__name__}: {e}"
    log.info(f"{TAG} 解压到 {src}（exe={exe_name}）")

    # 5) 交棒：起更新器 → 本进程退出
    dst = app_dir()
    run_exe = os.path.join(dst, exe_name)
    st("正在安装…")
    try:
        build_installer(workdir, src, dst, run_exe)
    except Exception as e:
        log.warning(f"{TAG} 启动更新器失败 {type(e).__name__}: {e}")
        return False, f"启动安装程序失败。\n\n{type(e).__name__}: {e}"

    log.info(f"{TAG} 更新器已启动，本进程即将退出（pid={os.getpid()}，目标 {dst}）")
    return True, ""


def parse_version_str(s: str) -> str:
    """'v1.0.10' → '1.0.10'，只用于显示。"""
    return str(s or "").strip().lstrip("vV")


def cleanup_old_workdirs(keep_version: str = ""):
    """清掉历史更新的临时目录（新版本起来时顺手做一次）。"""
    root = os.path.join(tempfile.gettempdir(), "ESEzvizAssist_upd")
    if not os.path.isdir(root):
        return
    for name in os.listdir(root):
        if keep_version and name == keep_version:
            continue
        shutil.rmtree(os.path.join(root, name), ignore_errors=True)
