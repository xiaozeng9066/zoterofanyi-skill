#!/usr/bin/env python3
"""zotero_ctl.py — 启停 Zotero（为了让挂回/去重/覆盖这些写操作有路子可走）。

为什么要这个脚本：Local API 只在 Zotero 运行时存在。交付季经常遇到「核对说没挂上」
其实是 Zotero 被关掉了（端口 10061 拒绝连接），人却以为是权限或数据问题。与其让人
去桌面点图标、再回来问「开好了吗」，不如让流水线自己确认状态、必要时拉起、用完再关。

用法：
  python scripts/zotero_ctl.py status            # 进程 + API + server_id（默认输出 JSON）
  python scripts/zotero_ctl.py start [--wait 120]
  python scripts/zotero_ctl.py stop [--force] [--wait 30]
  python scripts/zotero_ctl.py restart
  python scripts/zotero_ctl.py ensure            # 没开就开（流水线用），已在跑则不动

约定（与 zotero_api.py 一致）：
  * 写操作前必须 status.local_api.ok == true；false 时先 ensure，再判断，别急着报「没权限」。
  * stop 默认**优雅**（taskkill 不带 /F，等同于点窗口关闭），Zotero 会自己合并 -wal；
    只有 --force 才强杀，强杀后必须重跑 status，并提醒可能丢最后一次未落盘的写入。
  * 只认官方 Zotero 可执行文件；找不到就打印候选路径让人确认，不猜、不下载。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

API = "http://localhost:23119/api"
CANDIDATES = [
    r"C:\Program Files\Zotero\zotero.exe",
    r"C:\Program Files (x86)\Zotero\zotero.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Zotero\zotero.exe"),
]


def _run(cmd, timeout=20):
    """跑一条系统命令，返回 (rc, 输出)。Windows 下隐藏黑窗。"""
    si = None
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, startupinfo=si)
        return p.returncode, p.stdout.decode("utf-8", "ignore")
    except Exception as e:
        return 1, str(e)


def proc_ids():
    """当前 zotero.exe 的 PID 列表。用 tasklist 而非 psutil，零依赖。"""
    if os.name != "nt":
        rc, out = _run(["pgrep", "-f", "zotero"], timeout=10)
        return [int(x) for x in out.split() if x.strip().isdigit()] if rc == 0 else []
    rc, out = _run(["tasklist", "/FI", "IMAGENAME eq zotero.exe", "/FO", "CSV", "/NH"])
    ids = []
    for line in (out or "").splitlines():
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) >= 2 and parts[0].lower().startswith("zotero"):
            try:
                ids.append(int(parts[1]))
            except ValueError:
                pass
    return ids


def api_status(timeout=3):
    """读 Local API 是否活着 + server_id（写请求要用）。"""
    try:
        req = urllib.request.Request(API + "/", headers={"Zotero-API-Version": "3"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            sid = r.headers.get("Zotero-Server-ID")
        return {"ok": bool(sid), "server_id": sid}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def find_exe(explicit=""):
    for p in [explicit, os.environ.get("ZOTERO_EXE", "")] + CANDIDATES:
        if p and os.path.isfile(p):
            return p
    w = shutil.which("zotero")
    return w or ""


def status():
    pids = proc_ids()
    api = api_status()
    exe = find_exe()
    return {"running": bool(pids), "pids": pids, "local_api": api,
            "exe": exe or None, "ready": bool(pids) and api.get("ok", False)}


def start(wait=120, exe=""):
    st = status()
    if st["ready"]:
        return {"ok": True, "action": "already-running", **st}
    path = find_exe(exe)
    if not path:
        return {"ok": False, "action": "start", "error": "找不到 zotero.exe，请用 --exe 指定",
                "candidates": CANDIDATES}
    if not st["running"]:
        # 不等待进程退出（Zotero 是 GUI 常驻），但把它和本进程解耦，避免 WorkBuddy 结束就带走它
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([path], cwd=os.path.dirname(path), close_fds=True, creationflags=flags)
    t0 = time.time()
    while time.time() - t0 < wait:
        api = api_status()
        if api.get("ok"):
            return {"ok": True, "action": "started", "seconds": round(time.time() - t0, 1),
                    "exe": path, **status()}
        time.sleep(1.5)
    return {"ok": False, "action": "start", "error": "等了 %ss 仍无 Local API；检查 设置→高级→"
            "「允许其他应用与本机 Zotero 通信」是否勾选" % wait, **status()}


def stop(wait=30, force=False):
    st = status()
    if not st["running"]:
        return {"ok": True, "action": "already-stopped", **st}
    if force:
        rc, out = _run(["taskkill", "/F", "/IM", "zotero.exe"], timeout=30)
    else:
        # 不带 /F：发窗口关闭消息，Zotero 会走正常退出（合并 -wal、刷 sqlite）
        rc, out = _run(["taskkill", "/IM", "zotero.exe"], timeout=30)
    t0 = time.time()
    while time.time() - t0 < wait:
        if not proc_ids():
            return {"ok": True, "action": "stopped", "forced": bool(force),
                    "seconds": round(time.time() - t0, 1), "output": out.strip()[:200]}
        time.sleep(1)
    return {"ok": False, "action": "stop", "error": "进程仍在（可能弹了确认框或在同步）",
            "hint": "先手动看窗口；要强杀加 --force，之后务必回读 sqlite", "pids": proc_ids()}


def ensure(wait=120):
    st = status()
    if st["ready"]:
        return {"ok": True, "action": "noop", **st}
    return start(wait=wait)


def main(argv=None):
    ap = argparse.ArgumentParser(description="启停 Zotero（Local API 前置条件）")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("status")
    p.add_argument("--exe", default="")
    p = sub.add_parser("start")
    p.add_argument("--wait", type=int, default=120)
    p.add_argument("--exe", default="")
    p = sub.add_parser("stop")
    p.add_argument("--wait", type=int, default=30)
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("restart")
    p.add_argument("--wait", type=int, default=120)
    p = sub.add_parser("ensure")
    p.add_argument("--wait", type=int, default=120)
    a = ap.parse_args(argv)

    if a.cmd in (None, "status"):
        r = status()
    elif a.cmd == "start":
        r = start(a.wait, getattr(a, "exe", ""))
    elif a.cmd == "stop":
        r = stop(a.wait, a.force)
    elif a.cmd == "restart":
        s = stop(30, False)
        r = start(a.wait)
        r["stopped_first"] = s.get("ok")
    else:
        r = ensure(a.wait)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    # status 只回答「现在什么状态」，不判成败；其余动作以 ok 为准
    return 0 if r.get("ok", r.get("ready")) else 1


if __name__ == "__main__":
    sys.exit(main())
