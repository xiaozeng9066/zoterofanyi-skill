#!/usr/bin/env python3
"""把"按约定不翻译"的区块标上 no_translate（目前是参考文献）。

学术惯例：参考文献条目保留原文，只要求引用编号与原文一致。
标上之后 translate.py 不再为它们分块，省下整段翻译预算（实测本文占 28% 字符）。
"""
import argparse, json, re
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("doc"); ap.add_argument("--out", default="")
a = ap.parse_args()
d = json.loads(Path(a.doc).read_text(encoding="utf-8"))

# 参考文献条目的形态：首字母大写的姓 + 逗号/名 + (年份)
REF_ENTRY = re.compile(r"^[A-Z][^.]{0,60}\(\d{4}\)")
# 带序号的条目（Vancouver/AMA 体）："1. Benedetti A, Abrahamowicz M. Using … Stat Med. 2020;39:…"
# 这类条目**没有**括注年份，旧判据认不出来，于是在第一条就判「参考文献区结束」，
# 整段参考文献被送进翻译（实测 BMC 篇 0 个块被标记、白译 5 千字符、还带出 3 条规则误报）。
# 判据不能只看「姓 + 名首字母」：Frontiers 的条目是「2. GBD 2015 Obesity Collaborators. …」，
# 首词是机构缩写、紧跟年份，按姓名形态匹配会中断，所以改成「编号 + 大写起首 + 前 120 字内有年份」。
REF_NUM = re.compile(r"^\d{1,3}\.\s+[A-Z]")
YEAR_ANY = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
# 参考条目的其他形态：含"作者 + (年份)"、且带引号标题，或一段里出现多个 (年份)
REF_LOOSE = re.compile(r"\(\d{4}[a-z]?\)")


def looks_like_ref(txt):
    if REF_ENTRY.match(txt):
        return True
    if REF_NUM.match(txt) and YEAR_ANY.search(txt):
        return True
    years = REF_LOOSE.findall(txt)
    if len(years) >= 2:
        return True
    if years and ("\u201c" in txt[:220] or ", " in txt[:80]):
        return True
    return False
in_refs = False
n = 0
for b in d.get("blocks", []):
    b.pop("no_translate", None)          # 重跑时先清除旧标记，避免累积误标
for b in d.get("blocks", []):
    txt = (b.get("en") or "").strip()
    if b.get("kind") == "heading" and re.match(r"^(\d+\.?\s*)?references$", txt, re.I):
        in_refs = True
        # 参考文献「标题」本身要译为中文（"参考文献"），不能 no_translate；
        # 仅其下的条目保留原文。否则交付门禁 A-覆盖会 BLOCK（标题缺中文）。
        n += 1
        continue
    if not in_refs or b.get("kind") not in ("para", "heading"):
        continue
    # **关键修复**：参考文献区在遇到"不再是参考条目"的块时结束
    # （本文附录表 A1–A11 排在参考文献之后，原逻辑会把附录表注一并误标为不翻译）
    # 参考文献条目在分栏/分页处会被切成两块：后半截以大写续句、没有编号，旧逻辑立刻判
    # 「文献区结束」，导致后面几十条文献重新进入翻译。小写起首=明显是断句的后半截，一并标记。
    if looks_like_ref(txt) or (in_refs and txt[:1].islower()) or (b.get("kind") == "heading" and not txt):
        b["no_translate"] = True
        n += 1
    else:
        in_refs = False

out = Path(a.out or a.doc)
out.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"marked no_translate: {n} blocks -> {out}")
