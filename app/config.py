"""配置读写。密码用 Windows DPAPI 加密（绑定当前用户，拷走配置文件也解不开）。"""
import base64
import ctypes
import json
import os
from ctypes import wintypes

CONFIG_NAME = "config.json"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> DATA_BLOB:
    buf = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _blob_bytes(blob: DATA_BLOB) -> bytes:
    return ctypes.string_at(blob.pbData, blob.cbData)


def dpapi_encrypt(plain: str) -> str:
    if not plain:
        return ""
    blob_in = _blob(plain.encode("utf-8"))
    blob_out = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), "ezviz-assist", None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError("CryptProtectData 失败")
    try:
        return base64.b64encode(_blob_bytes(blob_out)).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def dpapi_decrypt(cipher: str) -> str:
    if not cipher:
        return ""
    raw = base64.b64decode(cipher)
    blob_in = _blob(raw)
    blob_out = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError("CryptUnprotectData 失败（配置来自其他用户/机器？）")
    try:
        return _blob_bytes(blob_out).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


DEFAULT = {
    "client_exe": r"C:\Program Files (x86)\ESEzvizClient\ESEzvizClient.exe",
    "client_version": "2.9.2.64177",
    "account": "",
    "password_enc": "",
    "remember_password": True,
    "plan_index": 0,                 # 0=第一项；后续可改按名称匹配
    "plan_name_keyword": "",         # 非空时优先按方案名关键词匹配，找不到回落 plan_index
    "block_invalid_devices": True,   # 每次必须确认「轮巡自动屏蔽无效设备」勾上
    "auto_fullscreen": True,

    # --- 启动段（时间参数都可现场调，不需要重新打包）---
    "startup_delay": 8,              # 计划任务登录后延迟秒数
    "ready_poll_ms": 500,            # 桌面就绪检测粒度
    "ready_timeout": 45,             # 最长等系统就绪，超时则强启客户端
    "input_idle_ms": 1500,           # 判定「有人在动键鼠」的空闲门槛
    # 执行期间只锁鼠标、不锁键盘：键盘留着给客户开任务管理器 / 切窗口，
    # 鼠标锁住是为了防止误触把光标挪走、把点击打到别处。ESC 立即解锁并取消。
    "lock_input": True,              # 执行期间锁住鼠标（轮巡一起来就自动解锁）
    "lock_keyboard": False,          # 默认不锁键盘。设 true 才是键鼠全锁（不推荐：任务管理器按不出来）
    "lock_max_hold": 180,            # 单个阶段最多锁多少秒，超时自动放行
    "lock_hard_cap": 180,            # 整场会话的绝对上限（3 分钟），阶段续期也突破不了
    "launch_timeout": 90,            # 等客户端窗口出现的最长秒数

    # --- 登录段 ---
    "login_timeout": 60,
    "login_net_retry_delays": [5, 8, 12, 15, 20, 25],   # 网络异常时的重试间隔（秒）

    # --- 主界面导航段 ---
    # 登录后落在「工作台」首页，必须点「视频监控」卡片才进视频监控页。
    "page_timeout": 15,              # 点完卡片后等页面切换的最长秒数
    # 进视频监控页后左侧组织结构常显示「组织下无设备」，要点「铺满」右边那个
    # 小刷新按钮把设备拉回来，而且经常要连点很多次才出来。
    "ensure_device_loaded": True,    # 关掉则跳过设备列表检查
    "device_refresh_max_clicks": 150,  # 最多点几次刷新
    "device_refresh_budget": 900,      # 最多花多少秒（15 分钟），先到先算失败
    "device_refresh_wait": 2.2,        # 每次点完最多等多久加载（加载完会提前返回）
    "device_refresh_poll": 0.35,       # 等加载时的轮询步长（秒）
    "device_fill_min": 0.65,           # 设备区内容占比达到多少算「设备出来了」

    # --- 轮巡段 ---
    "plan_load_timeout": 95,         # 打开轮巡对话框后等方案出现的最长秒数
    # 「方案加载失败, 点击重试」的处理上限。现场实测：正常 1 次就恢复，
    # 网络烂的时候点了 100 多次才恢复，所以次数上限必须给到 200。
    "retry_max_clicks": 200,         # 累计最多点几次重试
    "retry_total_budget": 600,       # 累计最多花多少秒（10 分钟），先到先算失败
    "retry_interval_start": 1.5,     # 首次点击间隔
    "retry_interval_step": 0.2,      # 每 10 次加 0.2 秒
    "retry_interval_max": 3.0,       # 间隔上限
    "retry_reopen_after": 15,        # 连续失败这么多次 → 关对话框等 3s 重开
    "retry_reopen_wait": 3.0,        # 重开前必须等 ≥3s（2.5s 内重开会自己造出失败）
    "action_delay": 0.35,            # 每次点击后的基础停顿
    "user_guard": True,              # 检测到用户接管鼠标时暂停

    # --- 出错告知 ---
    # 出错不弹桌面中间的对话框（客户还得去点确定），只用右下角提示条说清楚，
    # 提示条右上角给一个 ✕，客户点了才关掉，绝不自动消失（否则回头看不到原因）。
    # 配成正数则多一层超时兜底：无人值守时防止提示条永远挂在屏幕上。
    "error_toast_linger": 0,

    # --- 在线更新 ---
    # 两种格式都认（详见 app/update.py 顶部）：
    #   1. GitHub Releases API: https://api.github.com/repos/<owner>/<repo>/releases/latest
    #   2. 自制精简 JSON: {"version":"1.0.1","url":"https://.../pkg.zip","notes":"...","sha256":"..."}
    # 换成自己的服务器/对象存储也可以，客户机上不需要装任何东西。
    "update_url": "https://api.github.com/repos/RunWang925/ezviz-assist/releases/latest",
    # 仓库是私有、或地址需要鉴权时，填一个**只读**令牌（fine-grained PAT，仅 Contents: Read）。
    # 公开地址留空。令牌存在 config.json 里是明文，别用有写权限的令牌。
    "update_token": "",
    # 备用清单源：客户机连 GitHub 常常又慢又断（实测 33KB/s，57MB 要下半小时），
    # 可以在这里挂一两个国内镜像的 version.json 完整地址，程序按 update_url →
    # 这里的顺序依次尝试，第一个能读出清单的就用它来下载。
    # 例：["https://your-oss.oss-cn-hangzhou.aliyuncs.com/ezviz/version.json"]
    "update_mirrors": [],
    # 免费 GitHub 加速前缀（只反代文件、不提供清单，所以只能套在下载地址上）。
    # 程序按顺序试：某源开跑 8 秒还没到 update_min_speed_kb 就换下一个，
    # 原始地址永远排最后兜底 —— 加速站全挂也只是慢，不会更新失败。
    # {url} 会被替换成完整的 release 资产地址。
    "update_accel": [
        "https://ghfast.top/{url}",
        "https://gh-proxy.com/{url}",
    ],
    # 低于这个速度（KB/s）判定该源太慢，换下一个。0 = 不判定。
    "update_min_speed_kb": 120,
}


class Config:
    def __init__(self, path: str):
        self.path = path
        self.data = dict(DEFAULT)
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    self.data.update(json.load(f))
            except Exception:
                pass
        return self.data

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    # --- 账号密码 ---
    @property
    def account(self) -> str:
        return self.data.get("account", "")

    @account.setter
    def account(self, v: str):
        self.data["account"] = v

    @property
    def password(self) -> str:
        try:
            return dpapi_decrypt(self.data.get("password_enc", ""))
        except Exception:
            return ""

    @password.setter
    def password(self, v: str):
        self.data["password_enc"] = dpapi_encrypt(v)

    def get(self, key, default=None):
        return self.data.get(key, DEFAULT.get(key, default))

    def set(self, key, value):
        self.data[key] = value

    def __getitem__(self, key):
        return self.data[key]
