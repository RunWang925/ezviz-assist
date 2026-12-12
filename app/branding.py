"""品牌信息：程序名、版本、图标路径。

图标路径要兼容两种运行方式：
1. 源码运行 —— 图标在 <项目根>/assets/app.ico
2. PyInstaller 打包 —— 资源被解到 sys._MEIPASS/assets/app.ico
"""
import os
import sys

APP_NAME = "萤石云商业居自动助手"
VERSION = "1.0.8"
SUBTITLE = f"v{VERSION} · 基准 1920×1080 · 客户端 2.9.2.64177"


def base_dir() -> str:
    """资源根目录（源码运行 = 项目根，打包后 = _MEIPASS）。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir() -> str:
    """可写数据的根目录：logs / config.json 都放这儿。

    打包后必须落在 **exe 所在目录**，不能跟着 _MEIPASS 走：
    _MEIPASS 是 _internal 子目录，客户根本找不到；而且升级时 _internal
    会被整目录覆盖，日志正好会被冲掉。放 exe 旁边，客户双击「查看日志」
    一眼就能看到，升级也只会保留、不会丢。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ico_path():
    p = os.path.join(base_dir(), "assets", "app.ico")
    return p if os.path.isfile(p) else None


def png_path():
    p = os.path.join(base_dir(), "assets", "app.png")
    return p if os.path.isfile(p) else None
