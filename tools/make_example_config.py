"""生成一份可以外发的干净配置（账号、密码、令牌全清空）。

关键：**以代码里的 DEFAULTS 为底**，再把本机 config.json 叠上去。
早先的版本直接拿本机 config.json 当底，结果开发机的配置缺哪个键，发出去的
配置就少哪个键 —— 1.0.2 那次 login_max_per_10min / update_url / update_accel
全丢了（靠 Config 加载时补默认值才没出错，但发出去的配置看着就是残的）。

用法：
    python tools/make_example_config.py config.json dist/ESEzvizAssist/config.json
"""
import json
import os
import sys

WIPE = ("account", "password_enc", "update_token")


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    src, dst = sys.argv[1], sys.argv[2]

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.config import DEFAULT

    data = dict(DEFAULT)
    if os.path.isfile(src):
        try:
            with open(src, "r", encoding="utf-8") as f:
                data.update(json.load(f))
            print(f"已叠加本机 {src}")
        except Exception as e:
            print(f"读 {src} 失败，只用默认值：{e}")
    else:
        print(f"{src} 不存在，只用默认值")

    for k in WIPE:
        data[k] = ""

    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"已生成干净配置：{dst}（共 {len(data)} 项，已清空 {', '.join(WIPE)}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
