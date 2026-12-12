"""本地测试入口：只打开设置窗口，不跑主流程。

用法（在客户端已登录状态或未启动都可以）：
    python run_setup.py

返回 saved    = 保存成功
返回 test     = 保存成功，并且要立刻拿这套账号密码试一次登录
返回 cancel   = 用户取消
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from app.config import Config            # noqa: E402
from app.ui_setup import SetupDialog     # noqa: E402


def main():
    cfg = Config(os.path.join(HERE, "config.json"))
    first = not (cfg.account and cfg.password)
    print(f"配置文件: {cfg.path}")
    print(f"首次运行: {first}   已有账号: {cfg.account[-4:] if cfg.account else '(空)'}")

    res = SetupDialog(cfg, first_run=first).run()
    print("result:", res)

    if res != SetupDialog.TEST:
        return 0

    # 用刚保存的账号密码试一次真实登录
    print("\n开始测试登录，请不要动鼠标键盘（按 ESC 可取消）")
    from app import esc as escmod
    from app.login import LoginRejected, NetworkUnavailable, login

    mon = escmod.start()
    try:
        ok = login(cfg, mon, status=lambda s: print("  ·", s))
        print("登录结果:", "成功" if ok else "未成功")
    except escmod.Cancelled:
        print("已按 ESC 取消")
    except LoginRejected as e:
        print("账号密码问题:", e)
    except NetworkUnavailable as e:
        print("网络问题:", e)
    except Exception as e:
        print("其他错误:", type(e).__name__, e)
    finally:
        from app.hid import release_all
        release_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())
