#!/usr/bin/env python3
"""学科术语层：把「某本书沉淀下来的术语」从单篇经验升级成可复用的领域底。

为什么需要（规则 111）：
  base_glossary.json 的门槛是「≥2 篇独立文献确认」，这是对的——单篇专名不该进全局底。
  但代价是，一本统计教材里的 anova / null hypothesis / Type I error / sampling distribution
  永远只有 1 票，永远进不了底；下本统计书还得从零再写一遍。

  所以分三层：
    tm/base_glossary.json        跨领域通用（≥2 篇确认）
    tm/domains/<domain>.json     学科层（一本书/一个领域沉淀，按 --domain 启用）
    work/glossary_meta.json      单篇专名（每篇 10–20 条，不入任何底）

分档而不是删除：
  DSUR 里 console / script / data frame 这类 R 操作词对统计论文没用，但对 R 教程有用。
  删掉会丢信息，所以标成 software 档；autometa 注入前按正文命中裁剪，
  统计论文里根本不出现 console，自然不会注入（规则 82 的做法）。

用法：
  python build_domain_glossary.py --runs <zotero-translate> --key K8AVLXMQ --domain statistics
  python build_domain_glossary.py --runs ... --key K8AVLXMQ --domain statistics --diff
"""
import argparse
import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent

# 纯软件操作词：对「读统计结论」没有价值，但对「跟着敲 R」有价值 → software 档
SOFTWARE = set("""console script object argument workspace working directory assignment
package packages library data frame dataframe vector list loop command prompt syntax
numeric character logical integer string boolean subset subscript indexing
workspace browser help file directory folder install load save export import
""".split("\n"))
SOFTWARE = {x.strip() for seg in SOFTWARE for x in seg.split() if x.strip()}
# 多词项单独列（上面的按空白拆分会拆坏）
SOFTWARE_MULTI = {"data frame", "working directory", "data type", "data structure",
                  "help file", "base package"}

# 泛词：出现频率高但没有术语价值，进了学科层只会挤占术语表名额
GENERIC = set("""data datum value values number numbers result results table figure item
items type types form forms way ways case cases example examples method methods
chapter section page line part point points thing things
""".split("\n"))
GENERIC = {x.strip() for seg in GENERIC for x in seg.split() if x.strip()}


def meta_files(runs: Path, key: str):
    for pat in ("%s/work/glossary_meta.json" % key,
                "%s/ch*/work/glossary_meta.json" % key,
                "%s/ch*/*/work/glossary_meta.json" % key):
        for f in sorted(runs.glob(pat)):
            yield f


def rows_of(f: Path):
    d = json.loads(f.read_text(encoding="utf-8-sig"))
    g = d.get("glossary") or {}
    if isinstance(g, dict):
        return [(str(k), str(v)) for k, v in g.items()]
    out = []
    for x in g:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            out.append((str(x[0]), str(x[1])))
        elif isinstance(x, dict):
            out.append((str(x.get("en") or x.get("term")), str(x.get("zh"))))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", required=True)
    ap.add_argument("--key", required=True, help="Zotero item key（一本书的所有分章都算这一篇）")
    ap.add_argument("--domain", required=True, help="学科名，写进 tm/domains/<domain>.json")
    ap.add_argument("--diff", action="store_true")
    a = ap.parse_args()

    runs = Path(a.runs)
    votes = collections.defaultdict(collections.Counter)
    chapters = collections.defaultdict(set)
    n_files = 0
    for f in meta_files(runs, a.key):
        n_files += 1
        ch = f.parent.parent.name
        for en, zh in rows_of(f):
            en, zh = en.strip(), zh.strip()
            if not en or not zh or len(en) > 60 or len(zh) > 24 or len(en) < 3:
                continue
            # 解释型译文（带括号注解 / 「可作…」）不是最小可匹配词，注不进去
            if any(c in zh for c in "（）()"):
                continue
            if en in GENERIC:
                continue
            votes[en.lower()][zh] += 1
            chapters[en.lower()].add(ch)

    base = {}
    bp = SKILL / "tm" / "base_glossary.json"
    if bp.is_file():
        bd = json.loads(bp.read_text(encoding="utf-8-sig"))
        base = {str(x[0]).lower(): str(x[1]) for x in bd.get("glossary") or []
                if isinstance(x, (list, tuple)) and len(x) >= 2}

    core, soft, conflict = [], [], []
    for en, c in sorted(votes.items()):
        if en in base:                       # 全局底已有的不必重复
            continue
        if len(c) > 1 and list(c.values())[0] == list(c.values())[1]:
            conflict.append(en)              # 本书内部就有两种译法 → 不猜
            continue
        zh = c.most_common(1)[0][0]
        (soft if (en in SOFTWARE or en in SOFTWARE_MULTI) else core).append([en, zh])

    doc = {
        "meta": {
            "note": "学科术语层，由 build_domain_glossary.py 从单篇/单书 glossary_meta 沉淀；"
                    "autometa.py --domain <name> 时加载。core=学科概念，software=工具操作词。",
            "domain": a.domain,
            "source": a.key,
            "source_files": n_files,
            "entries": len(core) + len(soft),
        },
        "core": core,
        "software": soft,
    }

    print("扫描 %d 个 glossary_meta，%d 个术语" % (n_files, len(votes)))
    print("core %d 条 / software %d 条 / 本书自相矛盾丢弃 %d 条" % (len(core), len(soft), len(conflict)))
    if conflict:
        print("  冲突示例: %s" % ", ".join(sorted(conflict)[:8]))

    op = SKILL / "tm" / "domains" / ("%s.json" % a.domain)
    old = {}
    if op.is_file():
        try:
            od = json.loads(op.read_text(encoding="utf-8-sig"))
            for sec in ("core", "software"):
                for x in od.get(sec) or []:
                    old[str(x[0]).lower()] = str(x[1])
        except Exception:
            pass
    new = {str(x[0]).lower(): str(x[1]) for x in core + soft}
    print("对比既有学科层：新增 %d / 消失 %d" % (
        len([k for k in new if k not in old]), len([k for k in old if k not in new])))

    if a.diff:
        return 0
    op.parent.mkdir(parents=True, exist_ok=True)
    op.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("已写入 %s" % op)
    return 0


if __name__ == "__main__":
    sys.exit(main())
