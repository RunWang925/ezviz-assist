"""连续登录压力测试：模拟客户机反复开机的真实场景。

每轮做一遍完整链路：
    杀掉客户端 → 冷启动 → 等界面 → 填账号密码 → 点登录
    → 等主界面 → 进视频监控 → 点刷新直到设备列表出来

每轮的阶段耗时、失败类型、失败原因全部记进 logs/stress/summary.json，
截图存 logs/stress/roundNN_fail.png，用于定位偶发问题。

用法：
    python tools/stress_login.py --rounds 10
    python tools/stress_login.py --rounds 20 --no-video     # 只压登录段
    python tools/stress_login.py --rounds 3 --no-restart    # 复用已开的客户端

注意：跑的时候不要动鼠标键盘 —— 脚本用的是真实点击和剪贴板粘贴。
      按 ESC 随时中止当前轮。
"""
import argparse
import json
import os
import sys
import time
import traceback

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app import esc as escmod  # noqa: E402
from app import launcher, login, navigate, vision  # noqa: E402
from app.config import Config  # noqa: E402
from app.logger import get_logger  # noqa: E402

TPL_DIR = os.path.join(BASE, "tpl")
OUT_DIR = os.path.join(BASE, "logs", "stress")


def kill_client(log):
    import psutil

    killed = []
    for p in psutil.process_iter(["name", "pid"]):
        try:
            if (p.info["name"] or "").lower() == "esezvizclient.exe":
                p.kill()
                killed.append(p.info["pid"])
        except Exception:
            pass
    if killed:
        log.info(f"杀掉客户端 pid={killed}")
    time.sleep(2.0)
    return killed


def shot(tag, log):
    try:
        img = vision.grab_screen()
        path = os.path.join(OUT_DIR, f"{tag}.png")
        vision.save_debug(img, path)
        log.info(f"截图 {path}")
        return path
    except Exception as exc:
        log.warning(f"截图失败 {tag}: {exc}")
        return ""


def _status(log, tag):
    """login / navigate 的第三个参数是进度回调，不是 logger。"""
    return lambda msg: log.info(f"[{tag}] {msg}")


def run_round(cfg, esc, log, idx, do_video, restart):
    rec = {
        "round": idx,
        "start": time.strftime("%H:%M:%S"),
        "stages": {},
        "result": "ok",
        "error": "",
        "shots": [],
    }
    t_all = time.time()

    def mark(name, t0):
        rec["stages"][name] = round(time.time() - t0, 1)

    try:
        if restart:
            t = time.time()
            kill_client(log)
            mark("kill", t)

        t = time.time()
        _pid, launched = launcher.ensure_client(cfg, esc, log)
        rec["launched_by_us"] = bool(launched)
        mark("launch", t)

        t = time.time()
        kind, _hwnd, _rect = launcher.wait_client_ui(cfg, esc, log)
        rec["ui_kind"] = kind
        mark("wait_ui", t)

        if kind == "main":
            rec["already_logged_in"] = True
            log.info("启动后直接是主界面（客户端自己记住了登录态）")
        else:
            t = time.time()
            ok = login.login(cfg, esc, _status(log, "login"))
            mark("login", t)
            if not ok:
                raise RuntimeError("login() 返回 False（未进主界面）")
            rec["login_shot"] = shot(f"round{idx:02d}_logged_in", log)

        esc.sleep(1.2)

        if do_video:
            t = time.time()
            navigate.enter_video_page(cfg, esc, _status(log, "video"))
            mark("enter_video", t)

            t = time.time()
            ok = navigate.ensure_devices_loaded(cfg, esc, _status(log, "dev"))
            mark("devices", t)
            if not ok:
                raise RuntimeError("设备列表始终没刷出来")
            rec["fill"] = round(navigate.device_panel_fill(), 3)

    except escmod.Cancelled:
        rec["result"] = "cancelled"
        rec["error"] = "按了 ESC"
    except Exception as exc:
        rec["result"] = "fail"
        rec["error"] = f"{type(exc).__name__}: {exc}"
        rec["trace"] = traceback.format_exc()[-1500:]
        log.warning(f"第 {idx} 轮失败：{rec['error']}")
        rec["shots"].append(shot(f"round{idx:02d}_fail", log))
    finally:
        rec["seconds"] = round(time.time() - t_all, 1)
        rec["end"] = time.strftime("%H:%M:%S")
    return rec


def dump(results):
    path = os.path.join(OUT_DIR, "summary.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--no-video", action="store_true", help="只测登录，不进视频监控")
    ap.add_argument("--no-restart", action="store_true", help="不重启客户端，复用当前进程")
    ap.add_argument("--gap", type=float, default=2.0, help="两轮之间歇几秒")
    args = ap.parse_args()

    os.makedirs(OUT_DIR, exist_ok=True)
    log = get_logger("ezviz", os.path.join(BASE, "logs"))
    cfg = Config(os.path.join(BASE, "config.json"))
    navigate.init(TPL_DIR)
    esc = escmod.start()

    log.info("=" * 60)
    log.info(f"压力测试开始：{args.rounds} 轮 | 视频段={'否' if args.no_video else '是'} | "
             f"重启={'否' if args.no_restart else '是'} | 客户端={cfg.get('client_exe')}")
    print(f"开始 {args.rounds} 轮压力测试\n  日志 logs/assist.log\n  结果 logs/stress/summary.json")
    print("  跑的时候请不要动鼠标键盘，按 ESC 可中止\n", flush=True)

    results = []
    for i in range(1, args.rounds + 1):
        print(f"=== 第 {i}/{args.rounds} 轮 ===", flush=True)
        rec = run_round(cfg, esc, log, i, not args.no_video, not args.no_restart)
        results.append(rec)
        print(f"  → {rec['result']}  {rec['seconds']}s  阶段={rec['stages']}", flush=True)
        if rec["error"]:
            print(f"     失败：{rec['error']}", flush=True)
        dump(results)
        if rec["result"] == "cancelled":
            print("ESC 中止")
            break
        esc.sleep(args.gap)

    try:
        esc.stop()
    except Exception:
        pass

    ok = [r for r in results if r["result"] == "ok"]
    bad = [r for r in results if r["result"] == "fail"]
    print("\n" + "=" * 50)
    print(f"共 {len(results)} 轮 | 成功 {len(ok)} | 失败 {len(bad)}")
    if ok:
        secs = [r["seconds"] for r in ok]
        print(f"单轮耗时 最短 {min(secs)}s 最长 {max(secs)}s 平均 {sum(secs) / len(secs):.1f}s")
    for r in bad:
        print(f"  第{r['round']}轮（{r['start']}）：{r['error']}")
    print(f"明细：{dump(results)}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
