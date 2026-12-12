"""从本机 config.json 生成一份可以外发的干净配置（账号、密码、令牌全清空）。

为什么要这一步：build.bat 原来是把开发机的 config.json 直接拷进 dist 的。
密码虽然是 DPAPI 加密的（换机器解不开，客户机上会走首次设置），但把开发机的
密文和账号一起发出去没有任何好处。这里生成完再把账号也清掉最干净。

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
    data = {}
    if os.path.isfile(src):
        try:
            with open(src, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            print(f"读 {src} 失败：{e}")
    for k in WIPE:
        data[k] = ""
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"已生成干净配置：{dst}（已清空 {', '.join(WIPE)}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
