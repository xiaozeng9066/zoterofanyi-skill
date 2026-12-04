#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""brief.py —— 把「译前指南 + 术语表 + 审校记忆」压成**每个作业单元一张译卡**。

为什么要有它（v2.31）：v2.30 每个翻译子代理都要读 `TRANSLATION_GUIDE.md`（实测 13.6 KB），
里面大半是**本篇用不到的**术语与历史纠正；10 篇 40 个块就是 40 次重复读取。
译卡只保留「本单元英文里真的出现的」术语与纠正，并把路径、输出格式、硬规则写在同一张卡上，
于是子代理提示词可以压到一句话（"读这张卡，照做"），不需要再解释任何东西。

产出：
  <work>/chunks/packbrief_NNN.md   每个作业单元一张（含输入/输出路径）
  <work>/chunks/PACKS.json         作业单元清单（块号、字符数、路径），供 batch.py 汇总

用法：
  python scripts/brief.py --work <工作区>                 # 默认每 2 块一单元、≤24000 字符
  python scripts/brief.py --work <工作区> --per-pack 1     # 一块一单元（保守）
  python scripts/brief.py --work <工作区> --per-pack 3
"""
import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
MAX_TERMS = 36
MAX_FIXES = 6
MAX_INSTR_CHARS = 24000


def load(p, default=None):
    try:
        with open(p, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def glossary_rows(gm):
    rows = []
    for r in (gm or {}).get("glossary") or []:
        if isinstance(r, (list, tuple)) and len(r) >= 2:
            rows.append((norm(r[0]), norm(r[1])))
        elif isinstance(r, dict):
            rows.append((norm(r.get("en") or r.get("term")), norm(r.get("zh"))))
    return [(a, b) for a, b in rows if a and b]


def injectable_fixes():
    d = load(SKILL / "tm" / "term_fixes.json", []) or []
    out = []
    for x in d if isinstance(d, list) else []:
        if not x.get("inject", True):
            continue
        w, r = norm(x.get("wrong")), norm(x.get("right"))
        # 单字片段（如「会→可能」）没有独立判据，带进译卡只会误导
        if len(w) < 3 or not r:
            continue
        out.append((w, r, norm(x.get("why") or x.get("reason") or "")))
    return out


GENERIC_HINTS = ("长句", "语序", "拆", "悬垂", "方面", "主语", "连接词", "标点", "数字", "术语")
SPECIFIC_HINTS = ("本图", "本篇", "这篇", "另一篇", "原译文", "图题", "重译", "该段")


def error_patterns():
    """只取跨篇通用的通病，且优先与本篇无关的表述。

    v2.31 实测：把 tm 里「原译文是另一篇文献的图题…」这类**具体案例**当通病注入，
    会让译者去改毫不相干的段落。判据 = 含通用词且不含具体指代。
    """
    d = load(SKILL / "tm" / "error_patterns.json", []) or []
    rows = []
    for x in d if isinstance(d, list) else []:
        why = norm(x.get("reason") or "")
        if not why or len(why) > 120:
            continue
        if any(b in why for b in SPECIFIC_HINTS):
            continue
        if any(g in why for g in GENERIC_HINTS):
            rows.append(why)
    return rows


HARD_RULES = [
    "学术级中文，不是机翻；长句按中文习惯重组，但不增删信息、不改判断强度。",
    "数字、百分比、单位、p 值、置信区间、DOI 与原文完全一致；上标 ^{n} 原样（25^{th} 不改成「第25」）。",
    "标题、摘要、正文段落、图注、表题、表注都要译；**表格单元格内文字、参考文献条目不译**（保留英文）。",
    "机构名、量表名、基因/蛋白名、软件名、期刊缩写按术语表；术语表没有的一律保留英文。",
    "与数字相邻的汉字之间留一个空格（「增加 10.8 个百分点」）；不使用全角括号包英文。",
    "不改 en 字段；不加译者注、不加解释；每条 item 的 id 原样回填。",
]


def build_card(work, pack_id, blocks, gm_rows, fixes, patterns, style):
    """一张译卡：规则 + 本单元术语 + 本单元易错 + 路径 + 输出格式。"""
    cd = Path(work) / "work" / "chunks"   # 同 main：<根>/<key>/work/chunks
    texts = []
    for b in blocks:
        d = load(cd / ("chunk_%03d.json" % b), {}) or {}
        texts.append(" ".join(norm(i.get("en")) for i in d.get("items") or []))
    text = " ".join(texts)
    low = text.lower()

    # 术语：只留本单元真的出现的；按出现次数排序（高频优先占名额）
    scored = []
    for en, zh in gm_rows:
        k = en.lower()
        if len(k) < 2:
            continue
        c = low.count(k)
        if c:
            scored.append((c, en, zh))
    scored.sort(key=lambda x: (-x[0], -len(x[1])))
    terms = scored[:MAX_TERMS]

    # 历史纠正：只留 wrong 在本单元出现的，最多 6 条
    hit_fixes = []
    for w, r, why in fixes:
        if w.lower() in low:
            hit_fixes.append((w, r, why))
        if len(hit_fixes) >= MAX_FIXES:
            break

    ins = " ".join("chunk_%03d.json" % b for b in blocks)
    outs = " ".join("trans_%03d.json" % b for b in blocks)
    L = [
        "# 译卡 pack_%03d · 本单元 %d 块（%d 字符）" % (pack_id, len(blocks), len(text)),
        "",
        "## 一、怎么干（照这几行做，不用再读别的文件）",
        "1. 依次读同目录的 %s。" % ins,
        "2. 每条 item 只填 `zh`（中文），`id` 原样，`en` 不动。",
        "3. 每块写完立刻存成同目录的 %s，格式：{\"items\":[{\"id\":\"p1-0\",\"zh\":\"……\"}]}。" % outs,
        "4. 全部写完后只回一行 `done <条数>`，不要贴译文、不要解释。",
        "",
        "## 二、硬规则",
    ]
    L += ["- %s" % r for r in HARD_RULES]
    if style:
        L += ["- 文体：%s" % style]
    L += ["", "## 三、本单元术语（%d 条，只列真的出现的；以此为准）" % len(terms)]
    L += ["- %s -> %s" % (en, zh) for _c, en, zh in terms] or ["- （本单元无专有术语，按通用学术中文处理）"]
    if hit_fixes:
        L += ["", "## 四、同类论文踩过的坑（只在语境相同时参考，与本单元术语冲突以术语表为准）"]
        for w, r, why in hit_fixes:
            L.append("- 「%s」→「%s」%s" % (w, r, "：" + why if why else ""))
    if patterns:
        L += ["", "## 五、整句通病（写完自查）"]
        L += ["- %s" % p for p in patterns[:2]]
    L += ["", "## 六、路径（相对本文件所在目录）", "- 输入：%s" % ins, "- 输出：%s" % outs, ""]
    return "\n".join(L), len(text), len(terms)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    # 默认 1：v2.31 实测「一个子代理串 4–6 个单元」比「一单元一子代理」贵 2.5 倍
    # （0.327M vs 0.128M token/页）——串行代理每次工具调用都要重发累积上下文，
    # 省下的固定开销远小于涨上去的重发量。多块合一仅在「子代理并发数被卡死」时才用。
    ap.add_argument("--per-pack", type=int, default=1)
    ap.add_argument("--max-chars", type=int, default=MAX_INSTR_CHARS)
    ap.add_argument("--json", default="")
    a = ap.parse_args()

    work = Path(a.work).resolve()
    # 工作区是 <根>/<key>/，产物在 <根>/<key>/work/chunks —— 少这一层是 v2.31 首跑的真 bug
    cd = work / "work" / "chunks"
    chunks = sorted(glob.glob(str(cd / "chunk_*.json")))
    if not chunks:
        sys.exit("没有 chunk_*.json，先跑 pipeline.py prepare")

    gm_rows = glossary_rows(load(work / "work" / "glossary_meta.json", {}))
    style = ""
    # chunk 里带了 style 字段（emit 写入），取一份即可
    first = load(chunks[0], {}) or {}
    style = norm(first.get("style"))

    fixes = injectable_fixes()
    patterns = error_patterns()

    # 按字符数切单元：既不超过 per-pack 块数，也不超过 max-chars
    units, cur, cur_chars = [], [], 0
    for p in chunks:
        n = int(re.search(r"chunk_(\d+)", os.path.basename(p)).group(1))
        d = load(p, {}) or {}
        c = sum(len(norm(i.get("en"))) for i in d.get("items") or [])
        if cur and (len(cur) >= a.per_pack or cur_chars + c > a.max_chars):
            units.append(cur)
            cur, cur_chars = [], 0
        cur.append(n)
        cur_chars += c
    if cur:
        units.append(cur)

    packs = []
    for i, blocks in enumerate(units, 1):
        text, nchars, nterms = build_card(work, i, blocks, gm_rows, fixes, patterns, style)
        p = cd / ("packbrief_%03d.md" % i)
        p.write_text(text, encoding="utf-8")
        packs.append({
            "pack": i,
            "blocks": blocks,
            "chars": nchars,
            "terms": nterms,
            "brief": str(p),
            "inputs": [str(cd / ("chunk_%03d.json" % b)) for b in blocks],
            "outputs": [str(cd / ("trans_%03d.json" % b)) for b in blocks],
            "bytes": len(text.encode("utf-8")),
        })

    total_bytes = sum(p["bytes"] for p in packs)
    (cd / "PACKS.json").write_text(json.dumps({"work": str(work), "packs": packs}, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    print("译卡生成：%d 块 → %d 个作业单元，合计 %.1f KB（旧指南 %.1f KB）" % (
        len(chunks), len(packs), total_bytes / 1024,
        (cd / "TRANSLATION_GUIDE.md").stat().st_size / 1024 if (cd / "TRANSLATION_GUIDE.md").is_file() else 0))
    for p in packs:
        print("  pack_%03d  块 %-9s %6d 字符  术语 %2d  %.1f KB  %s" % (
            p["pack"], ",".join(str(b) for b in p["blocks"]), p["chars"], p["terms"],
            p["bytes"] / 1024, os.path.basename(p["brief"])))
    if a.json:
        Path(a.json).write_text(json.dumps({"work": str(work), "packs": packs}, ensure_ascii=False, indent=1),
                                encoding="utf-8")


if __name__ == "__main__":
    main()
