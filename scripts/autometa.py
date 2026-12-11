#!/usr/bin/env python3
"""自动生成 glossary_meta.json 草稿（替代「打开 PDF 读元信息 + 手写整份术语表」）。

为什么：每篇论文开工前，Agent 都要先看一遍首页、抄标题作者期刊、再从零写 40–180 条术语，
这十几步全是可以确定性完成的（0 token），却要花 10+ 次模型往返。

数据来源（按可靠度降级）：
  1. Zotero Local API（--item-key）：标题/期刊/年份/DOI/作者都是结构化字段，最准；
  2. PDF 首页启发式：最大字号行当标题、含逗号的下一行当作者、页眉当期刊；
  3. MinerU 骨架：kind == "title" 的块。

术语表：从 tm/base_glossary.json 里**只挑本篇正文真正出现的条目**，避免把无关术语塞进指南；
另附「本篇高频但底里没有的候选术语」，供人工补 10–20 条专有译名（这是唯一必须人做的一部分）。

用法：
  python autometa.py --work <W> [--item-key KEY] [--force]
输出：<W>/work/glossary_meta.json（已存在且非 --force 时不覆盖）
"""
import argparse
import json
import re
import sys
import urllib.request
from collections import Counter, OrderedDict
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
API = "http://localhost:23119/api/users/0"


# ─────────────────────────── Zotero ───────────────────────────
def zotero_item(key):
    try:
        req = urllib.request.Request(API + "/items/" + key, headers={"Zotero-API-Version": "3"})
        d = json.loads(urllib.request.urlopen(req, timeout=8).read().decode())["data"]
    except Exception:
        return None
    creators = []
    for c in d.get("creators") or []:
        if c.get("lastName"):
            creators.append(c["lastName"])
        elif c.get("name"):
            creators.append(c["name"])
    return {
        "title": (d.get("title") or "").strip(),
        "journal": (d.get("publicationTitle") or d.get("bookTitle") or "").strip(),
        "date": (d.get("date") or "").strip(),
        "doi": (d.get("DOI") or "").strip(),
        "creators": creators,
        "abstract": (d.get("abstractNote") or "").strip(),
        "language": (d.get("language") or "").strip(),
    }


# ─────────────────────────── PDF 启发式 ───────────────────────────
def pdf_text(pdf, pages=2):
    """pages=0 表示整篇（术语命中统计用），否则只读前 N 页（标题/作者识别用）。"""
    try:
        import pymupdf as fitz
    except Exception:
        try:
            import fitz
        except Exception:
            return ""
    try:
        doc = fitz.open(str(pdf))
        n = doc.page_count if not pages else min(pages, doc.page_count)
        return "\n".join(doc[i].get_text() for i in range(n))
    except Exception:
        return ""


def guess_title_authors(txt):
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    title, authors, journal = "", "", ""
    # 期刊名：首页前 3 行里出现期刊/学会特征的行
    for l in lines[:6]:
        if re.search(r"(Journal|Pediatrics|Public Health|Lancet|Medicine|Review|Epidemiol)", l, re.I) \
                and len(l) < 80:
            journal = l
            break
    # 标题：前 25 行里最长的「首字母大写、不像作者/单位/DOI」的行
    cands = []
    for i, l in enumerate(lines[:25]):
        if len(l) < 25 or len(l) > 220:
            continue
        if re.search(r"@|doi|http|Received|Accepted|©|Copyright|Volume|www\.", l, re.I):
            continue
        if re.match(r"^[A-Z][a-z]+,? [A-Z]\.", l):  # 作者行形态
            continue
        cands.append((len(l), i, l))
    if cands:
        _, ti, title = max(cands)
        # 作者：标题后 1–4 行里含逗号、且不是单位/邮箱的行
        for l in lines[ti + 1: ti + 5]:
            if "," in l and not re.search(r"@|Univ|Department|Institute|Hospital|College", l):
                authors = re.sub(r"\s*[\d*†‡§]+", "", l)
                break
    return title, authors, journal


def skeleton_title(work):
    for name in ("skeleton_fn.json", "skeleton.json"):
        p = work / name
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for b in doc.get("blocks") or []:
            if b.get("kind") == "title" and (b.get("en") or "").strip():
                return b["en"].strip()
    return ""


# ─────────────────────────── 术语 ───────────────────────────
def all_text(work):
    best = ""
    for name in ("skeleton_fn.json", "skeleton.json", "blocks.json"):
        p = work / name
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        chunks = []
        for b in doc.get("blocks") or []:
            for k in ("en", "caption_en", "note_en", "table_note_en"):
                v = b.get(k)
                if isinstance(v, str):
                    chunks.append(v)
            for key in ("rows", "raw_lines"):
                v = b.get(key)
                if isinstance(v, list):
                    for row in v:
                        if isinstance(row, list):
                            chunks.extend(str(c) for c in row if isinstance(c, str))
                        elif isinstance(row, str):
                            chunks.append(row)
            if b.get("kind") == "table":
                chunks.append(str(b.get("body_en") or ""))
        t = "\n".join(chunks)
        if len(t) > len(best):
            best = t
    return best


def present(term, text_low, text_raw):
    t = term.strip()
    if not t:
        return False
    # 单复数/词形：允许词尾 s / es / 's
    pat = re.escape(t.lower()) + r"(?:s|es)?(?![a-z])"
    if re.search(r"(?<![a-z])" + pat, text_low):
        return True
    return t in text_raw


def load_base(domain=None):
    """返回 (base_rows, domain_rows, domain_low)。

    domain 层（tm/domains/<name>.json）存在的意义：统计书里 regression / distribution /
    standard deviation 这些词被 AMBIGUOUS 一律跳过（因为跨领域译法会错配），
    但对统计学科本身它们译法稳定。有了 --domain，这些词能被放行注入。
    """
    p = SKILL / "tm" / "base_glossary.json"
    rows = []
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            d = {}
        for x in d.get("glossary") or []:
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                rows.append((str(x[0]), str(x[1])))

    drows = []
    if domain:
        dp = SKILL / "tm" / "domains" / ("%s.json" % domain)
        if dp.is_file():
            try:
                dd = json.loads(dp.read_text(encoding="utf-8-sig"))
                for sec in ("core", "software"):
                    for x in dd.get(sec) or []:
                        if isinstance(x, (list, tuple)) and len(x) >= 2:
                            drows.append((str(x[0]), str(x[1])))
            except Exception:
                pass
    return rows, drows, {e.lower() for e, _ in drows}


STOP = set("""the of and for with from that this these those have has been were was are is
study studies table figure results result methods method data analysis analyses model models
among between children child school schools students student health year years age aged
higher lower increased decreased significant significantly association associations
objective conclusion conclusions background introduction discussion references
""".split())


BAD_PHRASE = set("""https doi www rather than such as due to based on compared with
table figure fig supplementary appendix et al p value
""".split())

# 这些词在英文里是通用词、在中文里译法随语境而变（threshold = 阈值/听阈/门限；
# residual = 残差/残余；sample = 样本/抽样…）。历史 17 篇横跨「儿童肥胖」与「听力学」两个领域，
# 贸然注入会把听力篇的译法强加给肥胖篇——实测 BMC 篇注入了 threshold→听阈、residual→残差，
# 审校者直接判「术语错配」。宁可少注入，由人工按本篇补。
AMBIGUOUS = set("""threshold stage record reference sample coefficient cluster estimate evidence
exposure outcome participant participants intervention grade institutional residual robust
continuous binary distribution association correlation regression regression analysis
standard error standard deviation confidence interval point estimate percentile
parametric nonparametric quadratic heterogeneity multiplicity secular trend fixed effect
fixed effects cross-validation false discovery rate informed consent two-sided
institutional review board body mass mass index review data model effect level
""".split("\n"))
AMBIGUOUS = {x.strip() for seg in AMBIGUOUS for x in seg.split() if x.strip()}
# 单字词都要逐条判：以上集合按「整词」匹配，多词术语不受影响
AMBIGUOUS_MULTI = {"standard error", "standard deviation", "confidence interval",
                   "point estimate", "false discovery rate", "fixed effect", "fixed effects",
                   "secular trend", "body mass", "body mass index", "mass index",
                   "regression analysis", "institutional review board"}


def candidate_terms(text):
    """本篇高频、但基础术语底里没有的候选专有术语（供人工补译名）。"""
    terms = Counter()
    # 1) 缩写定义：Full Name (ABBR)
    for m in re.finditer(r"([A-Z][A-Za-z\-]+(?:\s+[A-Za-z\-]+){1,4})\s*\(([A-Z][A-Z0-9\-]{1,7})\)", text):
        terms[m.group(2)] += 3
    # 2) 高频二元/三元名词短语（首词小写也算，学术名词常见）
    toks = re.findall(r"[A-Za-z][A-Za-z\-]+", text)
    low = [t.lower() for t in toks]
    for n in (2, 3):
        for i in range(len(low) - n):
            gram = low[i:i + n]
            if gram[0] in STOP or gram[-1] in STOP:
                continue
            if any(len(g) < 3 for g in gram):
                continue
            if len(set(gram)) < n:          # 「grade grade」这类重复词不算术语
                continue
            if any(g in BAD_PHRASE for g in gram):
                continue
            terms[" ".join(gram)] += 1
    return terms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--item-key", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--max-terms", type=int, default=200)
    ap.add_argument("--domain", default="",
                    help="学科层名（tm/domains/<name>.json），如 statistics；"
                         "启用后该学科内译法稳定的词不再被 AMBIGUOUS 跳过")
    a = ap.parse_args()

    W = Path(a.work).resolve()
    work = W / "work"
    work.mkdir(parents=True, exist_ok=True)
    out = work / "glossary_meta.json"
    if out.is_file() and not a.force:
        print("[skip] 已存在 %s（要重生成加 --force）" % out)
        return 0

    z = zotero_item(a.item_key) if a.item_key else None
    txt2 = pdf_text(W / "source.pdf")
    title = (z or {}).get("title") or skeleton_title(work)
    authors = ""
    journal = (z or {}).get("journal") or ""
    date = (z or {}).get("date") or ""
    doi = (z or {}).get("doi") or ""
    if not title or not authors:
        t2, a2, j2 = guess_title_authors(txt2)
        title = title or t2
        authors = authors or a2
        journal = journal or j2
    creators = (z or {}).get("creators") or []
    # Zotero 的结构化作者优先于 PDF 启发式（启发式常抓到版权声明行）
    if creators:
        if len(creators) == 1:
            authors = creators[0]
        elif len(creators) == 2:
            authors = "%s & %s" % (creators[0], creators[1])
        else:
            authors = "%s et al." % creators[0]
    yr = ""
    m = re.search(r"(19|20)\d{2}", date or txt2[:3000])
    if m:
        yr = m.group(0)
    ylabel = ""
    if creators:
        ylabel = "%s%s, %s" % (creators[0], " et al." if len(creators) > 2 else "", yr)
    elif authors:
        ylabel = "%s, %s" % (authors.split(",")[0], yr)

    body = all_text(work) or pdf_text(W / "source.pdf", pages=0) or txt2
    low = body.lower()
    base, domain_rows, domain_low = load_base(a.domain)
    # 顺序：学科层先进（更贴本篇主题，先占住 max_terms 名额）；
    # 同一 en 两处都有时，译法以跨篇底为准（更权威、保证跨篇一致）。
    seq, idx = [], {}
    for en, zh in domain_rows:
        k = en.lower()
        if k not in idx:
            idx[k] = len(seq)
            seq.append((en, zh))
    for en, zh in base:
        k = en.lower()
        if k in idx:
            seq[idx[k]] = (en, zh)
        else:
            idx[k] = len(seq)
            seq.append((en, zh))

    chosen, missing, skipped = [], [], []
    for en, zh in seq:
        # 学科层内的词，译法在本学科稳定，不受「跨领域歧义」这条限制
        if (en.lower() in AMBIGUOUS or en.lower() in AMBIGUOUS_MULTI) and en.lower() not in domain_low:
            skipped.append(en)
            continue
        if present(en, low, body):
            chosen.append([en, zh])
        else:
            missing.append(en)
    chosen = chosen[: a.max_terms]

    cand = candidate_terms(body)
    known = {e.lower() for e, _ in chosen}
    extra = [(t, n) for t, n in cand.most_common(400)
             if t.lower() not in known and n >= 3 and t.lower() not in STOP]
    extra = extra[:15]

    doc = {
        "title_en": title,
        "meta": {
            "source_pdf": "source.pdf",
            "glossary_version": "v1.0",
            "layout": "段落交错 + 图表原图保真 + 参考文献保留原文 + 每页「原文 p.X」锚点",
            "item_key": a.item_key,
            "title_en": title,
            "author_year": ylabel,
            "journal": journal,
            "year": yr,
            "doi": doi,
            "title_zh": "",
            "translator": "WorkBuddy 子代理并行分块翻译 + 全量二遍审校 + 机械校验",
            "doc_kind_label": "中英对照全文",
            "print_glossary": False,
            "generated_by": "autometa.py",
        },
        "glossary": chosen,
    }
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("=" * 62)
    print("AUTOMETA 完成 → %s" % out)
    print("  标题   : %s" % (title[:88] or "（未识别，必须手填）"))
    print("  作者   : %s" % (authors[:60] or "（未识别）"))
    print("  期刊   : %s | 年份 %s | DOI %s" % (journal[:40] or "-", yr or "-", doi or "-"))
    print("  术语   : 从基础底 %d 条中命中 %d 条（未命中 %d / 语境歧义跳过 %d）"
          % (len(base), len(chosen), len(missing), len(skipped)))
    if extra:
        print("  待补专有术语（底里没有，按需补 10–20 条 zh）：")
        for t, n in extra:
            print("    - %-42s ×%d" % (t, n))
    if not title:
        print("  [!] 标题未识别：手工补 title_en 后再跑 prepare")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
