#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""会话级成本拆解：把「钱到底花在哪」算到每一次调用。

为什么需要它：`usage_report.py` 只数译文（约 ¥0.13/篇），`usage_from_sessions.py` 只给篇级总额，
两者都回答不了「这一章里，是缓存重发贵、还是输出贵、还是思考贵」。没有这个拆解，
优化就只能靠猜——本脚本就是 `OPTIMIZATION.md` 的记账工具。

关键口径（写死在代码里，避免口头混用）：
  * **金额** = Σ(未命中输入×输入价 + 缓存读×缓存价 + 输出×输出价)，按**每条消息的时间**判峰谷；
  * **token** = 三路分别累加，不折算成百分比混说；
  * **思考占比**按 `content[type=reasoning].text` 的字符数算，是**字符口径**，只用于估上界
    （reasoning 文本在某些模型/模式下不落盘，会得到 0，此时标注 n/a 而不是 0%）。

用法：
  python usage_breakdown.py --recent 10
  python usage_breakdown.py --session f0f71e9e --detail
  python usage_breakdown.py --recent 5 --workdir ~/Desktop/zoterofanyi --md reports/usage.md
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from usage_from_sessions import read_lines, is_peak, PRICES
except Exception:  # pragma: no cover
    print("无法导入 usage_from_sessions.py（同目录）", file=sys.stderr)
    raise
try:
    import zstandard  # noqa: F401
except ImportError:
    zstandard = None

CST = timezone(timedelta(hours=8))
ROOT = Path.home() / ".dsh" / "sessions"


def session_files(root: Path, workdir_hint: str | None = None, recent: int = 10):
    # Windows 上 glob 会把反斜杠当转义符，必须转成 posix 写法
    root_s = str(root).replace("\\", "/").rstrip("/")
    # 结构：sessions/<bucket>/<session-id>/session.v4.jsonl.zstd（bucket 名以 -- 包裹，属隐藏态，别用 Path.glob)
    fs = glob.glob(root_s + "/*/*/session.v4.jsonl.zstd")
    if workdir_hint:
        w = str(workdir_hint).replace("\\", "/")
        if len(w) > 1 and w[1] == ":":
            w = w[0] + w[2:]
        tag = "--" + w.strip("/").replace("/", "-") + "--"
        fs = [f for f in fs
              if tag.lower() in str(Path(f).parent.parent).replace("\\", "/").lower()]
    fs.sort(key=os.path.getmtime, reverse=True)
    return fs[:recent] if recent else fs


def scan(path: Path):
    """返回一个会话的聚合结果。只读 assistant/message，按 message.id 去重。"""
    seen = set()
    agg = {
        "id": path.parent.name, "path": str(path), "model": "", "msgs": 0,
        "in_hit": 0, "in_miss": 0, "out": 0, "cost": 0.0, "cost_peak": 0.0,
        "cost_in": 0.0, "cost_cache": 0.0, "cost_out": 0.0,
        "ch_reason": 0, "ch_text": 0, "ch_tool": 0,
        "t_first": None, "t_last": None, "cwd": "", "parent": "",
    }
    for line in read_lines(path):
        if '"type":"session"' in line[:40]:
            try:
                h = json.loads(line)
                agg["cwd"] = (h.get("data") or {}).get("cwd") or h.get("cwd") or ""
            except Exception:
                pass
            continue
        if '"type":"assistant/message"' not in line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        d = r.get("data") or {}
        msg = d.get("message") or {}
        mid = msg.get("id")
        if mid:
            if mid in seen:
                continue
            seen.add(mid)
        u = d.get("usage") or {}
        mi, mc, mo = u.get("inputTokens", 0), u.get("cacheReadTokens", 0), u.get("outputTokens", 0)
        agg["in_miss"] += mi
        agg["in_hit"] += mc
        agg["out"] += mo
        agg["msgs"] += 1
        t = r.get("time")
        if t:
            agg["t_first"] = min(agg["t_first"] or t, t)
            agg["t_last"] = max(agg["t_last"] or t, t)
        m = (msg.get("source") or {}).get("model")
        if m:
            agg["model"] = m
        price = (PRICES.get(agg["model"]) or PRICES["deepseek-flash"])["peak"]
        price = ((PRICES.get(agg["model"]) or PRICES["deepseek-flash"]).get("offpeak")
                 if not is_peak(t) else price)
        c_in, c_cache, c_out = mi * price[0] / 1e6, mc * price[1] / 1e6, mo * price[2] / 1e6
        c = c_in + c_cache + c_out
        agg["cost_in"] += c_in
        agg["cost_cache"] += c_cache
        agg["cost_out"] += c_out
        agg["cost"] += c
        if is_peak(t):
            agg["cost_peak"] += c
        for blk in (msg.get("content") or []):
            tp = blk.get("type")
            if tp == "reasoning":
                agg["ch_reason"] += len(blk.get("text") or "")
            elif tp == "text":
                agg["ch_text"] += len(blk.get("text") or "")
            elif tp == "tool-call":
                agg["ch_tool"] += len(blk.get("arguments") or "")
    return agg


def fmt_ts(ms):
    return datetime.fromtimestamp(ms / 1000, CST).strftime("%m-%d %H:%M") if ms else "-"


def pct(a, b):
    return f"{a / b * 100:.0f}%" if b else "-"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--recent", type=int, default=10)
    ap.add_argument("--session", default="", help="会话 id 前缀")
    ap.add_argument("--workdir", default="", help="按工作区目录名过滤（如 ~/Desktop/zoterofanyi）")
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--md", default="", help="把 markdown 表写到文件")
    a = ap.parse_args()

    root = Path(os.path.expanduser(a.root))
    fs = session_files(root, a.workdir and os.path.expanduser(a.workdir), a.recent)
    if a.session:
        fs = [f for f in fs if Path(f).parent.name.startswith(a.session)]
        if not fs:
            sys.exit("找不到该会话前缀：" + a.session)

    rows = [scan(Path(f)) for f in fs]
    out = []
    out.append("| 会话 | 起 | 止 | msgs | 模型 | 未命中入 | 缓存入 | 出 | 思考字符 | ¥ | 构成（缓存/入/出）|")
    out.append("|---|---|---|---:|---|---:|---:|---:|---:|---:|---|")
    tot = {"in_hit": 0, "in_miss": 0, "out": 0, "cost": 0.0}
    for r in rows:
        rsn = f"{pct(r['ch_reason'], r['ch_reason'] + r['ch_text'] + r['ch_tool'])}" if r["ch_reason"] else "n/a"
        comp = (f"{pct(r['cost_cache'], r['cost'])} / {pct(r['cost_in'], r['cost'])} / "
                f"{pct(r['cost_out'], r['cost'])}")
        out.append(f"| `{r['id'][:8]}` | {fmt_ts(r['t_first'])} | {fmt_ts(r['t_last'])} | {r['msgs']} | "
                   f"{r['model']} | {r['in_miss']:,} | {r['in_hit']:,} | {r['out']:,} | {rsn} | "
                   f"{r['cost']:.2f} | {comp} |")
        for k in tot:
            tot[k] += r[k]
    out.append("")
    out.append(f"**合计**：¥{tot['cost']:.2f} · 未命中入 {tot['in_miss']:,} · 缓存入 {tot['in_hit']:,} · 出 {tot['out']:,} tok")
    out.append("")
    out.append("> 构成 = 缓存读 / 未命中输入 / 输出 三者占该会话**金额**的比例（逐条按峰谷实际计价，三项相加 = ¥）。")

    text = "\n".join(out)
    if a.md:
        Path(a.md).parent.mkdir(parents=True, exist_ok=True)
        Path(a.md).write_text(text + "\n", encoding="utf-8")
        print(f"已写 {a.md}（{len(rows)} 个会话）")
    print(text if a.detail or not a.md else "\n".join(out[:4]) + " ...")


if __name__ == "__main__":
    main()
