"""日志：控制台 + 滚动文件。"""
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

_LOGGER = None


def get_logger(name="ezviz", log_dir=None):
    global _LOGGER
    if _LOGGER is not None:
        return _LOGGER

    if log_dir is None:
        # 打包后落在 exe 旁边（不是 _internal 里），客户点「查看日志」才找得到，
        # 升级覆盖 _internal 时也不会把日志冲掉。
        from .branding import data_dir
        log_dir = os.path.join(data_dir(), "logs")
    os.makedirs(log_dir, exist_ok=True)

    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    # 毫秒精度：ESC 取消要能量出「从按键到停下」的真实延迟
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d [%(levelname).1s] %(message)s", "%H:%M:%S")

    fh = RotatingFileHandler(
        os.path.join(log_dir, "assist.log"), maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    _LOGGER = logger
    return logger
