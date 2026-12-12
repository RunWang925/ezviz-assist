"""品牌信息：程序名、版本、图标路径。

图标路径要兼容两种运行方式：
1. 源码运行 —— 图标在 <项目根>/assets/app.ico
2. PyInstaller 打包 —— 资源被解到 sys._MEIPASS/assets/app.ico
"""
import os
import sys

APP_NAME = "萤石云商业居自动助手"
VERSION = "1.0.1"
SUBTITLE = f"v{VERSION} · 基准 1920×1080 · 客户端 2.9.2.64177"


def base_dir() -> str:
    """资源根目录（源码运行 = 项目根，打包后 = _MEIPASS）。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ico_path():
    p = os.path.join(base_dir(), "assets", "app.ico")
    return p if os.path.isfile(p) else None


def png_path():
    p = os.path.join(base_dir(), "assets", "app.png")
    return p if os.path.isfile(p) else None
