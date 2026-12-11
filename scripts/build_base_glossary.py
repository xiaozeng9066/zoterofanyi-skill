#!/usr/bin/env python3
"""从历史各篇 glossary_meta.json 汇总出「跨篇基础术语底」（tm/base_glossary.json）。

为什么需要：每篇论文都从零手写术语表，是迭代里最重复、最耗 Agent 往返的一步。
历史 17 篇已积累 700+ 条术语对照，其中大部分（prevalence / cross-sectional / multilevel…）
在任何一篇流行病学论文里都会出现。把它们做成基础底，新篇自动继承，Agent 只需补专有名词。

纪律（规则 43）：
  * value 必须是**最小可匹配词**：带括号解释、带「可作…」、长度 > 24 的条目一律丢弃；
  * 同一 en 出现多个 zh 时按票数取多数，平票丢弃（不做猜测）；
  * zh == en 的条目（OR / QDA 这类保留英文）保留，但 qa.py 不参与校验（规则 82）。

用法：
  python build_base_glossary.py --runs <zotero-translate 目录> [--out tm/base_glossary.json]
  python build_base_glossary.py --runs ... --diff     # 只看与现有底相比的新增/冲突
"""
import argparse
import collections
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent

BAD_ZH = re.compile(r"[（(].*[）)]|可作|可选|见注|待核|TODO|即 |也就是")
MIN_LEN = 2
MAX_ZH = 24
MAX_EN = 60
# 高频英文虚词：历史某篇把 or→OR、be→BE 之类写进术语表，一旦进底就会被自动注入，
# 让译者把正常连词当成缩写（规则 82 的 zh==en 条目本来也不参与校验）。
FUNC_WORDS = set("""or and the of in to is at by as be it on for from with that this
are was were not no all any per via vs et al e g i e""".split())


def _src_key(f: Path, runs: Path) -> str:
    """来源标识 = 工作目录下的第一段目录名（Zotero item key）。

    一本书被拆成 ch01..ch19 分章翻译时，每个章节目录各有 glossary_meta.json，
    但它们同属一个来源——按 `f.parent.parent.name` 取会得到 ch04/ch05…，
    一本 19 章的书就被当成 19 篇独立论文，票数虚高、还会在多数票里压制别的文献。
    """
    try:
        return f.relative_to(runs).parts[0]
    except Exception:
        return f.parent.parent.name


def _meta_files(runs: Path):
    """三种布局都要扫：单篇 `KEY/work/`、分章 `KEY/chNN/work/`、再套一层 `KEY/chNN/<name>/work/`。"""
    seen = set()
    for pat in ("*/work/glossary_meta.json",
                "*/ch*/work/glossary_meta.json",
                "*/ch*/*/work/glossary_meta.json"):
        for f in sorted(runs.glob(pat)):
            if f in seen:
                continue
            seen.add(f)
            yield f


def iter_meta(runs: Path):
    for f in _meta_files(runs):
        try:
            # 历史 glossary_meta.json 有带 BOM 的（Windows 记事本/某些编辑器写出），
            # 用 utf-8 严格解码会整份抛错并被静默跳过——曾导致「扫描 0 条」。
            d = json.loads(f.read_text(encoding="utf-8-sig"))
        except Exception as e:
            print("[skip] %s: %s" % (f, e))
            continue
        g = d.get("glossary") or {}
        # 历史格式是 [[en, zh], ...]（apply_meta / write_guide 都按数组对读），
        # 不是 {"en": "zh"} 字典——按字典读会一条都取不到（曾导致「扫描 0 条」）。
        rows = []
        if isinstance(g, dict):
            rows = [(k, v) for k, v in g.items()]
        elif isinstance(g, list):
            for x in g:
                if isinstance(x, (list, tuple)) and len(x) >= 2:
                    rows.append((x[0], x[1]))
                elif isinstance(x, dict):
                    rows.append((x.get("en") or x.get("term"), x.get("zh")))
        for k, v in rows:
            if isinstance(k, str) and isinstance(v, str):
                yield _src_key(f, runs), k.strip(), v.strip()


def acceptable(en: str, zh: str) -> bool:
    if not en or not zh:
        return False
    if len(en) > MAX_EN or len(zh) < MIN_LEN or len(zh) > MAX_ZH:
        return False
    if BAD_ZH.search(zh):
        return False
    # 单字符英文（除已知符号）没有术语价值
    if len(en) <= 1:
        return False
    if en.lower() in FUNC_WORDS or len(en) <= 2:
        return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default=None, help="zotero-translate 根目录")
    ap.add_argument("--out", default=str(SKILL / "tm" / "base_glossary.json"))
    ap.add_argument("--diff", action="store_true", help="只对比，不写入")
    ap.add_argument("--min-votes", type=int, default=1, help="至少被 N 篇采用才收录")
    a = ap.parse_args()

    runs = Path(a.runs) if a.runs else Path(
        (json.loads((SKILL / "local_config.json").read_text(encoding="utf-8")) or {}).get("runs_dir")
        or "")
    if not runs or not runs.is_dir():
        raise SystemExit("找不到历史工作区：%s（用 --runs 指定）" % runs)

    # 每个来源只投一票：同一本书的 19 章内容相同，按文件累加会让它拿 19 票，
    # 在多数票裁决里压过真正独立的其它文献。先按 (en, key) 收敛，再按 key 投票。
    per_key = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
    n_meta = 0
    for key, en, zh in iter_meta(runs):
        n_meta += 1
        if not acceptable(en, zh):
            continue
        per_key[en.lower()][key][zh] += 1

    votes = collections.defaultdict(collections.Counter)
    papers = collections.defaultdict(set)
    for en, keymap in per_key.items():
        for key, c in keymap.items():
            votes[en][c.most_common(1)[0][0]] += 1
            papers[en].add(key)

    out = {}
    conflicts = 0
    for en, c in votes.items():
        need = max(a.min_votes, 0)
        zh, n = c.most_common(1)[0]
        if n < need:
            continue
        if len(c) > 1 and list(c.values())[0] == list(c.values())[1]:
            conflicts += 1
            continue
        out[en] = zh

    doc = {
        "meta": {
            "note": "跨篇基础术语底，由 build_base_glossary.py 从历史 glossary_meta.json 汇总；"
                    "autometa.py 会按本篇正文命中情况裁剪后注入。冲突/解释型条目已剔除。",
            "source_papers": len({k for s in papers.values() for k in s}),
            "entries": len(out),
        },
        # 与 glossary_meta.json 一致：数组对，不是字典
        "glossary": sorted([[k, v] for k, v in out.items()]),
    }

    old = {}
    op = Path(a.out)
    if op.is_file():
        try:
            od = (json.loads(op.read_text(encoding="utf-8")) or {}).get("glossary") or []
            # 存的是数组对（与 glossary_meta.json 同形），读回来要转成字典再比对
            if isinstance(od, dict):
                old = dict(od)
            else:
                old = {str(x[0]): str(x[1]) for x in od
                       if isinstance(x, (list, tuple)) and len(x) >= 2}
        except Exception:
            old = {}
    added = [k for k in out if k not in old]
    changed = [k for k in out if k in old and old[k] != out[k]]
    removed = [k for k in old if k not in out]

    print("扫描 %d 条历史术语（去重后 %d 个 en）" % (n_meta, len(votes)))
    print("收录 %d 条（多数票）；平票丢弃 %d 条" % (len(out), conflicts))
    print("对比现有底：新增 %d / 变更 %d / 消失 %d" % (len(added), len(changed), len(removed)))
    for k in added[:8]:
        print("  + %-28s -> %s" % (k, out[k]))
    for k in changed[:8]:
        print("  ~ %-28s %s -> %s" % (k, old[k], out[k]))

    if a.diff:
        return 0
    op.parent.mkdir(parents=True, exist_ok=True)
    op.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("已写入 %s" % op)
    return 0


if __name__ == "__main__":
    sys.exit(main())
