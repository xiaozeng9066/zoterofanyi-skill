#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""batch.py —— 多篇批量编排：一条命令跑完一个阶段，按机器能力并行/分片。

为什么要有它（v2.31）：v2.30 跑 3 篇时，`prepare`/`check`/`deliver` 已经是各一条 `for` 循环，
但那仍然要求主会话「先扫、再挑、再逐篇拼命令」。篇数上到 10 篇，光是拼命令和读输出就能
把往返预算吃光。这个脚本把「批次」本身变成一等对象：

  plan    条目 key → 工作区（复制 PDF、取元数据、算 label、按页数均分到各机器分片）
  doctor  本机能力（核数/内存/MinerU/渲染/Zotero），给出建议 --jobs
  prep    并行 prepare（抽取→装配→版面自检→Gate 1→分块→译卡）
  check   并行 check（合并→QA→规则→审校包）
  deliver 并行 deliver（应用修订→Gate 2→渲染→自检→回归六项→用量→快照→挂 Zotero）
  packs   汇总所有作业单元，打印「一句话提示词」，可直接复制去派子代理
  status  矩阵视图：每篇每个阶段的状态与关键计数

多机分工（"充分发挥不同机器的潜力"）：
  plan 时用 --shard-count N 按页数贪心均分；每台机器 `prep --shard i/N` 只跑自己那一片。
  工作区目录用同步盘/共享路径时，产物天然汇合；不同步也没关系，`export` 会把该片的
  batch 子集和产物清单写成一个可搬运的 json。

用法：
  python scripts/batch.py plan --from-json cand.json --keys A,B,C --shard-count 2
  python scripts/batch.py prep    --batch <root>/batch.json --jobs 4 --shard 1/2
  python scripts/batch.py packs   --batch <root>/batch.json
  python scripts/batch.py check   --batch <root>/batch.json --jobs 4
  python scripts/batch.py deliver --batch <root>/batch.json --jobs 3
  python scripts/batch.py status  --batch <root>/batch.json
"""
import argparse
import concurrent.futures as cf
import getpass
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
PY = sys.executable
ROOT_DEFAULT = r"C:\Users\zengf\Desktop\zoterofanyi\zotero-translate"


def load(p, default=None):
    try:
        with open(p, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def dump(p, obj):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def label_of(f):
    au = [c.get("lastName") or c.get("name") or "" for c in f.get("creators") or []]
    y = (f.get("date") or "")[:4]
    if len(au) >= 3:
        return "%s et al., %s" % (au[0], y)
    if len(au) == 2:
        return "%s & %s, %s" % (au[0], au[1], y)
    if au:
        return "%s, %s" % (au[0], y)
    return "%s, %s" % ((f.get("title") or "")[:24], y)


def meta_of(key):
    sys.path.insert(0, str(HERE))
    import zotero_api as z
    try:
        d = z.get_item(key) or {}
        f = d.get("fields") or {}
        return {"title": f.get("title") or "", "year": (f.get("date") or "")[:4],
                "journal": f.get("publicationTitle") or "", "label": label_of(f)}
    except Exception:
        return {"title": "", "year": "", "journal": "", "label": key}


def pages_of(pdf):
    try:
        import pymupdf
        d = pymupdf.open(pdf)
        n = d.page_count
        d.close()
        return n
    except Exception:
        return 0


# ────────────────────────── doctor ──────────────────────────
def cmd_doctor(a):
    info = {
        "host": socket.gethostname(),
        "user": getpass.getuser(),
        "os": "%s %s" % (platform.system(), platform.release()),
        "cpu": os.cpu_count() or 1,
        "python": sys.version.split()[0],
        "venv": sys.executable,
    }
    # 内存（不引入 psutil）
    try:
        info["mem_gb"] = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9, 1)
    except Exception:
        info["mem_gb"] = "?"
    # MinerU / 渲染解释器不在 skill 目录里，而是本机运行时（local_config.mineru_python）。
    # 以前这里写死 skill/runtimes 于是永远报 false —— 能力位报错会让编排误判成"没有 GPU 级抽取"。
    cfg = load(SKILL / "local_config.json", {}) or {}
    mp = cfg.get("mineru_python") or ""
    info["mineru_python"] = mp if (mp and os.path.isfile(mp)) else None
    info["mineru"] = bool(info["mineru_python"])
    try:
        from pipeline import find_reportlab_python
        rp = find_reportlab_python()
        info["render_python"] = str(rp) if rp else None
        info["renderlab"] = bool(rp)
    except Exception as e:
        info["render_python"] = None
        info["renderlab"] = "err: %s" % str(e)[:50]
    try:
        __import__("pymupdf")
        info["pymupdf"] = True
    except Exception:
        info["pymupdf"] = False
    try:
        sys.path.insert(0, str(HERE))
        import zotero_api as z
        st = z.local_api_status() or {}
        info["zotero"] = "ok" if st.get("ok", True) and st.get("server_id") else str(st)[:60]
    except Exception as e:
        info["zotero"] = "err: %s" % str(e)[:60]
    try:
        from pipeline import edge_capable
        info["edge_headless"] = bool(edge_capable())
    except Exception:
        info["edge_headless"] = "?"
    cpu = info["cpu"]
    info["suggest_jobs"] = max(1, min(6, cpu // 2))
    print(json.dumps(info, ensure_ascii=False, indent=1))
    print("\n建议：`--jobs %d`（每进程 MinerU 约 0.6–1.2 GB，16 核/16 GB 上 4–6 并行最稳）"
          % info["suggest_jobs"])


# ────────────────────────── plan ──────────────────────────
def cmd_plan(a):
    root = Path(a.root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    batch = {"root": str(root), "host": socket.gethostname(), "cpu": os.cpu_count() or 1,
             "shard_count": a.shard_count, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "items": []}
    pre = {}
    if a.from_json:
        d = load(a.from_json, {}) or {}
        for r in d.get("candidates") or []:
            pre[r["key"]] = r
    keys = [k.strip() for k in (a.keys or "").split(",") if k.strip()]
    if a.all_from_json and a.from_json:
        keys = [r["key"] for r in (load(a.from_json, {}) or {}).get("candidates") or []]
    if not keys:
        sys.exit("--keys 或 --all-from-json 至少给一个")

    for k in keys:
        w = root / k
        w.mkdir(parents=True, exist_ok=True)
        pdf = a.pdf if (a.pdf and len(keys) == 1) else str(pre.get(k, {}).get("pdf") or "")
        dst = w / "source.pdf"
        if pdf and os.path.exists(pdf):
            if not dst.exists() or os.path.getsize(dst) != os.path.getsize(pdf):
                shutil.copy2(pdf, dst)
        if not dst.exists():
            # 退路：从 Zotero 子附件里找最大的 PDF
            try:
                sys.path.insert(0, str(HERE))
                import zotero_api as z
                cands = []
                for att in z.get_item(k).get("attachments") or []:
                    p = att.get("path") or ""
                    if p.lower().endswith(".pdf") and os.path.exists(p):
                        cands.append(p)
                if cands:
                    cands.sort(key=os.path.getsize, reverse=True)
                    shutil.copy2(cands[0], dst)
            except Exception:
                pass
        if not dst.exists():
            print("[SKIP] %s 没有 PDF" % k)
            continue
        m = meta_of(k)
        batch["items"].append({
            "key": k, "work": str(w), "pdf": str(dst), "pages": pages_of(dst),
            "mb": round(os.path.getsize(dst) / 1e6, 2),
            "title": m["title"], "year": m["year"], "journal": m["journal"], "label": m["label"],
            "host": socket.gethostname(), "stages": {},
        })

    # 分片：按页数做 LPT 贪心均衡（大篇先放最空的一片）
    n = max(1, a.shard_count)
    loads = [0] * n
    for it in sorted(batch["items"], key=lambda x: -(x["pages"] or 0)):
        i = loads.index(min(loads))
        it["shard"] = "%d/%d" % (i + 1, n)
        loads[i] += it["pages"] or 1

    bp = Path(a.batch) if a.batch else root / "batch.json"
    dump(bp, batch)
    print("批次：%d 篇 / %d 页 → %s" % (len(batch["items"]), sum(i["pages"] for i in batch["items"]), bp))
    for it in sorted(batch["items"], key=lambda x: x["shard"]):
        print("  %-4s %-10s %3d 页 %5.1f MB  %-34s %s" % (
            it["shard"], it["key"], it["pages"], it["mb"], it["journal"][:34], it["title"][:44]))
    for i in range(n):
        print("  分片 %d/%d：%d 篇 / %d 页" % (i + 1, n,
                                          sum(1 for x in batch["items"] if x["shard"] == "%d/%d" % (i + 1, n)),
                                          loads[i]))
    print("下一步：batch.py prep --batch \"%s\" --jobs %d" % (bp, max(1, min(6, (os.cpu_count() or 2) // 2))))


# ────────────────────────── run ──────────────────────────
def _cmd_for(stage, it, a):
    base = [PY, str(HERE / "pipeline.py"), stage, "--work", it["work"]]
    if stage == "prepare":
        base += ["--item-key", it["key"]]
        if getattr(a, "force", False):
            base += ["--force"]
    elif stage == "deliver":
        base += ["--item-key", it["key"], "--label", it.get("label") or ""]
        if a.snapshot:
            base += ["--snapshot", a.snapshot, "--snapshot-name", it["key"].lower()]
    return base


def _run_one(stage, it, a):
    t0 = time.time()
    cmd = _cmd_for(stage, it, a)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=a.timeout)
        out, rc = (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired:
        out, rc = "TIMEOUT after %ss" % a.timeout, 124
    sec = round(time.time() - t0, 1)
    lines = [l for l in out.splitlines() if l.strip()]
    tail = "\n".join(lines[-4:])
    return {"rc": rc, "sec": sec, "tail": tail, "host": socket.gethostname(),
            "at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def cmd_run(a, stage):
    batch = load(a.batch)
    if not batch:
        sys.exit("读不到 %s，先跑 plan" % a.batch)
    items = batch["items"]
    if a.shard:
        items = [x for x in items if x.get("shard") == a.shard]
    if a.only:
        want = {k.strip() for k in a.only.split(",") if k.strip()}
        items = [x for x in items if x["key"] in want]
    if a.only_failed:
        items = [x for x in items if (x.get("stages", {}).get(stage, {}) or {}).get("rc") not in (0, None)]
    if not items:
        print("没有匹配的条目（shard=%s only=%s）" % (a.shard, a.only))
        return 0

    jobs = max(1, a.jobs or min(4, (os.cpu_count() or 2) // 2))
    print("%s：%d 篇，%d 并行，host=%s" % (stage, len(items), jobs, socket.gethostname()))
    t0 = time.time()
    results = {}
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        futs = {ex.submit(_run_one, stage, it, a): it["key"] for it in items}
        for fu in cf.as_completed(futs):
            k = futs[fu]
            r = fu.result()
            results[k] = r
            mark = "OK " if r["rc"] == 0 else "ERR"
            print("  [%s] %-10s %6.1fs  %s" % (mark, k, r["sec"], (r["tail"].splitlines() or [""])[-1][:90]))

    for it in batch["items"]:
        if it["key"] in results:
            it.setdefault("stages", {})[stage] = results[it["key"]]
    dump(a.batch, batch)

    ok = sum(1 for r in results.values() if r["rc"] == 0)
    wall = time.time() - t0
    pages = sum(it["pages"] or 0 for it in items)
    print("\n%s 汇总：%d/%d 成功；墙钟 %.1f 分钟（%.2f 分钟/页，%d 页）" % (
        stage, ok, len(results), wall / 60, wall / 60 / max(1, pages), pages))
    bad = [k for k, r in results.items() if r["rc"] != 0]
    if bad:
        print("失败：%s（用 --only %s 重试）" % (",".join(bad), ",".join(bad)))
    return 0 if not bad else 1


# ────────────────────────── packs ──────────────────────────
def cmd_packs(a):
    batch = load(a.batch)
    items = [x for x in batch["items"] if not a.shard or x.get("shard") == a.shard]
    total = 0
    print("# 待派作业单元（每个单元 = 1 次子代理调用；提示词即下面一行）\n")
    for it in items:
        pk = load(Path(it["work"]) / "work" / "chunks" / "PACKS.json")
        if not pk:
            print("## %s  未生成译卡（先 prep）\n" % it["key"])
            continue
        print("## %s · %s · %d 页" % (it["key"], it.get("label") or "", it["pages"]))
        for p in pk["packs"]:
            total += 1
            print("读 `%s` 并照它做，只回 done。" % p["brief"])
        print()
    print("合计 %d 个作业单元 / %d 篇" % (total, len([x for x in items])))


# ────────────────────────── status ──────────────────────────
def cmd_status(a):
    batch = load(a.batch)
    items = batch["items"]
    print("%-10s %4s %-6s %-8s %-8s %-8s %-8s %s" % (
        "key", "页", "shard", "prepare", "check", "deliver", "成品", "qc"))
    for it in items:
        st = it.get("stages") or {}
        def cell(s):
            r = st.get(s)
            if not r:
                return "-"
            return "%s%s" % ("ok" if r.get("rc") == 0 else "ERR", "" if r.get("rc") == 0 else r.get("rc"))
        pdf = list(Path(it["work"]).glob("*双语*.pdf"))
        qc = ""
        rep = Path(it["work"]) / "reports"
        pf = load(rep / "preflight_pdf.json")
        if pf:
            c = pf.get("counts") or {}
            qc = "自检 %s/%s" % (c.get("BLOCK", 0), c.get("WARN", 0))
        qa = load(rep / "reg_qa.json")
        rr = load(rep / "reg_rules.json")
        if qa:
            qc += " qa F%s" % qa.get("fail", "?")
        if rr:
            qc += " rule F%s" % sum(1 for x in rr.get("findings") or []
                                    if str(x.get("level", "")).upper() in ("FAIL", "BLOCK"))
        print("%-10s %4s %-6s %-8s %-8s %-8s %-8s %s" % (
            it["key"], it["pages"], it.get("shard", ""), cell("prepare"), cell("check"),
            cell("deliver"), ("%.1fMB" % (pdf[0].stat().st_size / 1e6)) if pdf else "-", qc))


def cmd_export(a):
    batch = load(a.batch)
    items = [x for x in batch["items"] if not a.shard or x.get("shard") == a.shard]
    out = {"root": batch["root"], "shard": a.shard or "all",
           "exported": time.strftime("%Y-%m-%dT%H:%M:%S"), "items": []}
    for it in items:
        w = Path(it["work"])
        out["items"].append({
            "key": it["key"], "work": str(w), "pages": it["pages"], "label": it.get("label"),
            "has_pdf": (w / "source.pdf").exists(),
            "chunks": len(list((w / "work" / "chunks").glob("chunk_*.json"))),
            "trans": len(list((w / "work" / "chunks").glob("trans_*.json"))),
            "fixes": len(list((w / "work" / "fixes").glob("fix_*.json"))),
            "out_pdf": [str(p) for p in w.glob("*双语*.pdf")],
        })
    dest = Path(a.out) if a.out else Path(a.batch).with_name("shard_%s.json" % (a.shard or "all").replace("/", "-"))
    dump(dest, out)
    print("导出 %d 篇 → %s" % (len(out["items"]), dest))


def main():
    ap = argparse.ArgumentParser(description="多篇批量编排（plan/prep/check/deliver/packs/status）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("plan")
    p.add_argument("--root", default=ROOT_DEFAULT)
    p.add_argument("--keys", default="")
    p.add_argument("--all-from-json", action="store_true")
    p.add_argument("--from-json", default="")
    p.add_argument("--pdf", default="")
    p.add_argument("--batch", default="")
    p.add_argument("--shard-count", type=int, default=1)
    p.set_defaults(func=cmd_plan)

    for stage in ("prep", "check", "deliver"):
        p = sub.add_parser(stage)
        p.add_argument("--batch", required=True)
        p.add_argument("--jobs", type=int, default=0)
        p.add_argument("--shard", default="")
        p.add_argument("--only", default="")
        p.add_argument("--only-failed", action="store_true")
        p.add_argument("--snapshot", default="")
        p.add_argument("--timeout", type=int, default=3600)
        p.add_argument("--force", action="store_true")
        real = {"prep": "prepare"}.get(stage, stage)
        p.set_defaults(func=lambda a, s=real: cmd_run(a, s))

    p = sub.add_parser("packs")
    p.add_argument("--batch", required=True)
    p.add_argument("--shard", default="")
    p.set_defaults(func=cmd_packs)

    p = sub.add_parser("status")
    p.add_argument("--batch", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("export")
    p.add_argument("--batch", required=True)
    p.add_argument("--shard", default="")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_export)

    a = ap.parse_args()
    sys.exit(a.func(a) or 0)


if __name__ == "__main__":
    main()
