#!/usr/bin/env python3
"""本地译文体检：给"本地 MT 预翻译"这一路线补一道机器兜底。

为什么需要它：云端审校的 prompt 是按云端译文的行为调的，擅长抓"译错、漏译半句、术语漂移"，
而本地小模型的典型错是**整条漏译、整段截断、术语静默替换、大段英文残留**——这些在审校眼里
"读得通"，于是不报。实测里整段截断（p22-0 只剩"手术）。"）是被长度比抓出来的，不是审校抓出来的。

设计原则：**只在块性质允许时才判**。代码块、R 输出、固定栏目名、参考文献、公式块的比例天然
异常，一律先排除，否则每块都报一条，真问题就被淹了（首版 444 条 WARN 的教训）。

判据：
  M1  no_translate 块译文被改动                          -> WARN
  M2  空译文                                             -> BLOCK
  M3  译文等于原文（未翻译）                              -> BLOCK
  M4  散文块英文残留过多                                  -> BLOCK
  M5  散文块数字/上标丢失                                 -> WARN
  M6  术语表命中项在译文里没出现                          -> WARN
  M7  散文块译文过短（截断）                              -> BLOCK/WARN
  M8  散文块译文过长（啰嗦/重复）                          -> WARN
  M9  译文自我重复                                        -> WARN

用法：
  python mt_health.py work/bilingual.json --glossary work/glossary_meta.json \
      --out reports/mt_health.json
退出码：有 BLOCK 返回 1，便于当门禁用。
"""
import argparse, json, re, sys
from pathlib import Path

LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]{2,}")
DIGIT = re.compile(r"\d")
NUMTOK = re.compile(r"\d+(?:[.,]\d+)*[%‰]?|\^\{[^}]*\}")
CJK = re.compile(r"[\u4e00-\u9fff]")

# 代码 / R 输出 / 公式：这些块的比例与术语天然"异常"，不参与散文判据
CODEY = re.compile(
    r"(^|\n)\s*(>|\+)"
    r"|install\.packages|library\(|require\(|setwd\(|read\.delim|read\.csv"
    r"|<-|::|\bNULL\b|\bNA\b"
    r"|\b(?:lm|gls|lme|nlme|lmer|glmer|anova|summary|update|logLik|confint|ranef|fixef|poly|"
    r"corAR1|corARMA|ggplot|qplot|mosaicplot|CrossTable|describe|t\.test|aov)\("
)
ROUT = re.compile(
    r"^\s*(?:Call|Residuals|Coefficients|Fixed effects|Random effects|Correlation|Formula|"
    r"Linear mixed-effects|Nonlinear|Number of observations|Groups|Standardized Within-Group|"
    r"Variance function|Contrasts|Value|AIC|BIC|logLik|Parameter estimate|Phi|Data:)\b"
    r"|Std\.?\s?Error\s+DF|Pr\(>|z value|t-value\s+p-value"
)
FORMULA = re.compile(r"[=≈]\s*[∑Σ]|_\{[a-z0-9]+\}|\bSD\s*=|χ|ε\s*_")

# 译文里允许原样保留的英文（R 函数、包名、统计符号、量表名）
KEEP_EN = re.compile(
    r"\b(?:R|CRAN|SPSS|SAS|Stata|QoL|SD|CI|DF|ML|REML|AIC|BIC|ICC|Phi|"
    r"lme4|nlme|lmer|glmer|lmerTest|ggplot2|tidyverse|dplyr|MASS|car|effects|sjPlot|reshape|"
    r"[A-Z][a-z]*_[A-Z][A-Za-z_]*)"
)


def cjk_len(s):
    return len(CJK.findall(s or ""))


def is_allcaps_heading(en, kind):
    core = re.sub(r"[^A-Za-z’' ]", "", en or "").strip()
    return bool(core) and core.isupper() and len(core) < 60 and kind in ("heading", "title", "para")


def is_structural(en, kind, nl):
    """代码 / R 输出 / 公式 / 栏目名 / 参考文献：不做散文比例与残留判据。

    注意「提及代码的散文」与「代码本身」必须分开：p22-0 正文里只出现一次 lm()，
    却是长句子被截断成「手术）。」——首版就是把它当代码块跳过，漏掉了唯一的真事故。
    所以代码标记要有**数量**判据，不能一见就跳。
    """
    en = en or ""
    if kind in ("equation", "table", "figure"):
        return True
    words = LATIN_WORD.findall(en)
    marks = len(CODEY.findall(en[:600]))
    if marks >= 2 or (marks == 1 and len(words) < 12):
        return True
    if ROUT.search(en[:80]):
        return True
    if is_allcaps_heading(en, kind):
        return True
    # 公式块被误标成 heading/para：含 _{ }/{ } 上下标且几乎没有散文词
    if re.search(r"_\{[^}]*\}|\^\{[^}]*\}", en) and len(words) < 12:
        return True
    # 表格数据：同一 token 重复多次（Mem 1 Mem 1 …）
    toks = re.findall(r"[A-Za-z]{2,}\s?\d+", en)
    if toks and max(toks.count(t) for t in set(toks)) >= 4:
        return True
    # 参考文献：多方括号年份 + 冒号页码
    if en.count("(") >= 2 and re.search(r"\(\d{4}[a-z]?\)", en) and re.search(r"\d+\s*[,–-]\s*\d+", en):
        return True
    # 表格式：数字占比高
    if len(en) > 40 and DIGIT.findall(en) and len(DIGIT.findall(en)) / len(en) > 0.22:
        return True
    return False


def is_prose(en, kind):
    words = LATIN_WORD.findall(en or "")
    return len(words) >= 8 and kind in ("para", "footnote", "heading", "title", "figure")


def latin_residue(zh):
    if not zh:
        return 0.0
    words = [w for w in LATIN_WORD.findall(zh) if not KEEP_EN.fullmatch(w)]
    cjk = cjk_len(zh)
    if cjk == 0:
        return 1.0 if words else 0.0
    return (len(words) * 1.6) / (cjk + len(words) * 1.6)


def number_loss(en, zh):
    toks = set(NUMTOK.findall(en or ""))
    if not toks:
        return [], 1.0
    zhc = re.sub(r"\s+", "", zh or "")
    lost = [t for t in toks if re.sub(r"\s+", "", t) not in zhc]
    return lost[:12], 1 - len(lost) / len(toks)


def zh_forms(zh):
    """术语中文侧的可接受写法：去空格、数字与汉字互转（第 1 层 / 第一层）。"""
    base = re.sub(r"\s+", "", zh or "")
    forms = {base}
    cn = "零一二三四五六七八九"
    m = re.fullmatch(r"第(\d+)层", base)
    if m and len(m.group(1)) == 1:
        forms.add("第%s层" % cn[int(m.group(1))])
    m = re.fullmatch(r"第(.)层", base)
    if m and m.group(1) in cn:
        forms.add("第%d层" % cn.index(m.group(1)))
    return forms


def term_drift(en, zh, glossary, skip_self=True):
    low_en, out = (en or "").lower(), []
    zh_norm = re.sub(r"\s+", "", zh or "")
    for e, z in glossary:
        if not e or not z or len(e) < 3:
            continue
        if skip_self and e.lower() == z.strip().lower():
            continue
        # 纯大写缩写（ANCOVA / ANOVA / SPSS）豁免：中文出版体例允许保留缩写，
        # 「原文有缩写、译文也有缩写」不是漂移。真错是「缩写被误译成中文别名」
        # （协变量分析 / 正态回归），那类由 M10 用 tm/lexicon/aliases.json 精确抓。
        # DSUR ch11 实测：这一条豁免掉 42 条噪音（占全部 WARN 的 41%）。
        if re.fullmatch(r"[A-Z][A-Z0-9\-]{2,}", e):
            continue
        if not re.search(r"(?<![A-Za-z])" + re.escape(e.lower()) + r"(?![A-Za-z])", low_en):
            continue
        cands = [c for c in re.split(r"[/／、]", z) if c.strip()]
        ok = False
        for c in cands:
            forms = zh_forms(c)
            # 允许去掉尾字（估计值 / 估计、优势比 / 优势）：中文名词后缀常被省，不算漂移
            forms |= {f[:-1] for f in list(forms) if len(f) >= 3}
            if any(f in zh_norm for f in forms):
                ok = True
                break
        if ok:
            continue
        out.append([e, z])
    return out[:6]


def self_repeat(zh):
    s = re.sub(r"\s+", "", zh or "")
    if len(s) < 60:
        return None
    seen = {}
    for i in range(0, len(s) - 14):
        w = s[i:i + 14]
        if cjk_len(w) < 10:
            continue
        if w in seen and 14 <= i - seen[w] <= len(s) // 2:
            return w
        seen.setdefault(w, i)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bilingual")
    ap.add_argument("--glossary", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--ratio-block", type=float, default=0.10, help="低于此比例判截断")
    ap.add_argument("--ratio-warn", type=float, default=0.16)
    ap.add_argument("--ratio-max", type=float, default=0.55)
    ap.add_argument("--latin-max", type=float, default=0.35)
    ap.add_argument("--aliases", default="", help="术语别名表（默认 tm/lexicon/aliases.json）")
    ap.add_argument("--limit", type=int, default=40)
    a = ap.parse_args()

    d = json.loads(Path(a.bilingual).read_text(encoding="utf-8-sig"))
    blocks = d.get("blocks") or d.get("items") or []

    glossary = []
    if a.glossary and Path(a.glossary).is_file():
        g = json.loads(Path(a.glossary).read_text(encoding="utf-8-sig")).get("glossary") or {}
        glossary = list(g.items()) if isinstance(g, dict) else [tuple(x[:2]) for x in g]

    findings, flagged = [], {}
    stats = {"structural": 0, "prose": 0}

    # 术语别名表（M10 章内一致性）+ 句式陷阱表（M11），缺省读 skill 自带的 tm/lexicon/aliases.json
    alias_entries, pattern_traps = [], []
    _al = a.aliases or str(Path(__file__).resolve().parent.parent / "tm" / "lexicon" / "aliases.json")
    if _al and Path(_al).is_file():
        try:
            _doc = json.loads(Path(_al).read_text(encoding="utf-8-sig"))
            alias_entries = _doc.get("entries") or []
            pattern_traps = _doc.get("pattern_traps") or []
        except Exception:
            alias_entries, pattern_traps = [], []

    # 人工确认清单：有些"译文=原文"是**正确**行为（纯代码 / R 输出 / 包名列表 / URL），
    # 但 pass_code 与 is_structural 是两套判据，不一致时会互咬。与其把两套判据调到一样
    # （Ch11 实测：13/17 条 BLOCK 都是这类），不如让人一次性确认、脚本记住理由。
    accept = {}
    ap_path = Path(a.bilingual).with_name("mt_accept.json")
    if ap_path.is_file():
        try:
            accept = json.loads(ap_path.read_text(encoding="utf-8-sig")).get("accepted") or {}
        except Exception:
            accept = {}

    def add(level, code, bid, msg, **kw):
        if bid in accept and accept[bid].get("codes") and code in accept[bid]["codes"]:
            findings.append({"level": "ACCEPT", "code": code, "id": bid,
                             "msg": "人工确认保留：" + (accept[bid].get("why") or "")})
            return
        f = {"level": level, "code": code, "id": bid, "msg": msg}
        f.update({k: (v[:130] if isinstance(v, str) else v) for k, v in kw.items()})
        findings.append(f)
        flagged.setdefault(bid, []).append(code)

    # 参考文献块：按规定不译，术语/句式类判据一律不看（与 audit_document.py 同口径）。
    # 两套判据并用：audit_document 抓「序号. 作者姓」式条目；本处再补作者—年份制（APA），
    # 因为实测漏网案例是 DSUR ch11 p36-4 的 APA 文献标题
    # "Introducing ANOVA and ANCOVA: A GLM approach" 被译作「一种广义线性模型方法」。
    ref_ids = set()
    try:
        from audit_document import _looks_like_refs
    except Exception:
        _looks_like_refs = lambda t: False

    def _ref_like(en):
        if not en:
            return False
        if _looks_like_refs(en):
            return True
        apa = re.findall(r"[A-Z][a-zA-Z\-]+,\s+[A-Z]\.", en)
        return len(apa) >= 2 and len(re.findall(r"\b(?:19|20)\d{2}\b", en)) >= 3

    ref_ids = {b.get("id") for b in blocks if _ref_like(b.get("en") or "")}

    for b in blocks:
        bid = b.get("id") or ""
        en = (b.get("en") or "").replace("\u00a0", " ").strip()
        zh = (b.get("zh") or "").replace("\u00a0", " ").strip()
        kind = b.get("kind") or "para"
        nl = bool(b.get("no_translate"))

        if nl:
            if re.sub(r"\s+", "", zh) != re.sub(r"\s+", "", en):
                add("WARN", "M1", bid, "no_translate 块译文被改动")
            continue
        if not en:
            continue

        struct = is_structural(en, kind, nl)
        stats["structural" if struct else "prose"] += 1

        if not zh:
            add("BLOCK", "M2", bid, "译文为空（整条漏译）", en=en)
            continue
        if zh == en and len(en) > 25 and not struct:
            add("BLOCK", "M3", bid, "译文与原文完全相同（未翻译）", en=en)
            continue

        # 绝对截断兜底：英文是完整长句、中文却只剩几个字。这一条不受比例判据影响，
        # 因为它是本地小模型最危险的失败形态（整段丢内容），比比例更硬。
        # 但代码块/输出块/表格本来就没有多少汉字，必须先排除。
        # 词数门槛 ≥25：Ch11 实测 p10-6（EN 82 字符 ≈14 词、ZH 41 字）被误判为"只剩 17 字"，
        # 短句本来就不该用绝对截断判据——真截断（Ch19 p22-0「手术）。」）EN 都是 25 词以上的长段。
        if not struct and cjk_len(zh) < 12 and len(LATIN_WORD.findall(en)) >= 25:
            add("BLOCK", "M7b", bid, f"译文只剩 {cjk_len(zh)} 个汉字，整段内容丢失", en=en, zh=zh)
            continue

        if struct:
            # 结构性块也要查编号：实测本地模型把栏目名 "Labcoat Leni's Real Research 19.1"
            # 整条幻觉成「图 3.1」，长度与词数都看不出异常，只有编号对不上。
            lost, keep = number_loss(en, zh)
            if lost and kind in ("heading", "title", "figure", "table"):
                add("BLOCK", "M5b", bid, f"标题/图注编号丢失 {lost}（疑似串块）", en=en, zh=zh)
            continue
        if not is_prose(en, kind):
            lost, keep = number_loss(en, zh)
            if lost:
                add("WARN", "M5", bid, f"数字/上标丢失 {lost}（保留率 {keep:.0%}）", en=en, zh=zh)
            continue

        lr = latin_residue(zh)
        if lr > a.latin_max:
            add("BLOCK", "M4", bid, f"英文残留过多（{lr:.0%}）", en=en, zh=zh)

        lost, keep = number_loss(en, zh)
        if lost:
            add("WARN", "M5", bid, f"数字/上标丢失 {lost}（保留率 {keep:.0%}）", en=en, zh=zh)

        if glossary:
            dr = term_drift(en, zh, glossary)
            if dr:
                add("WARN", "M6", bid, "术语未按术语表：" + "; ".join(f"{e}→{z}" for e, z in dr),
                    en=en, zh=zh)

        if len(en) >= 80:
            r = cjk_len(zh) / len(en)
            if r < a.ratio_block:
                add("BLOCK", "M7", bid, f"译文严重过短（中文字/英文字符 = {r:.2f}，整段截断）",
                    en=en, zh=zh)
            elif r < a.ratio_warn:
                add("WARN", "M7w", bid, f"译文偏短（比值 {r:.2f}，可能合并漏句）", en=en, zh=zh)
            elif r > a.ratio_max:
                add("WARN", "M8", bid, f"译文过长（比值 {r:.2f}，可能啰嗦或重复）", en=en, zh=zh)

        rep = self_repeat(zh)
        if rep:
            add("WARN", "M9", bid, f"译文自我重复：「{rep}」", zh=zh)

    # ── M10 章内术语一致性 ──────────────────────────────────────────────
    # 沉淀自历史审校修订（tm/lexicon/aliases.json）。两种严格度：
    #  ① 默认（风格别名，如「均数/均值」）：只在**同一章内标准译法与别名并存**时报 WARN——
    #     这才是真缺陷（章内不统一）。整章只用别名不报，那可能是全书风格。
    #  ② strict=true（确证误译，如 pints→「盎司」）：别名本身即错，出现就报，不要求标准译法在场。
    #     这类条目必须带 note 说明为什么错，且必须是能一眼判死的词。
    # 一律只报 WARN、不自动改写：由审校裁决。
    for ent in alias_entries:
        key = ent.get("key") or ent.get("canonical") or ""
        can = ent.get("canonical") or ""
        if not key or not can:
            continue
        strict = bool(ent.get("strict"))
        got_can, got_al, hit_names = [], [], set()
        for b in blocks:
            zh = b.get("zh") or ""
            if not zh:
                continue
            bid = b.get("id") or ""
            if bid in ref_ids:
                continue
            if can in zh:
                got_can.append(bid)
            hit = False
            for al in (ent.get("aliases") or []):
                if al and al != can and al in zh:
                    hit = True
                    hit_names.add(al)
            if not hit:
                for rx in (ent.get("alias_re") or []):
                    if re.search(rx, zh):
                        hit = True
            if hit:
                got_al.append(bid)
        if not got_al or not (got_can or strict):
            continue
        if strict and not got_can:
            msg = (f"疑似误译「{key}」{len(got_al)} 块用了「{'／'.join(sorted(hit_names)) or '别名'}」，"
                   f"全章无标准译法「{can}」")
        else:
            msg = f"章内术语不一致「{key}」：标准「{can}」{len(got_can)} 块 / 别名 {len(got_al)} 块"
        note = (ent.get("note") or "").strip()
        if note and strict:
            msg += f"｜{note}"
        add("WARN", "M10", got_al[0], msg, alias_blocks=", ".join(got_al[:8]))

    # ── M11 句式陷阱 ────────────────────────────────────────────────────
    # 数据驱动（aliases.json 的 pattern_traps）。只收「译文表面就能判错」的窄模式：
    # en_re 与 zh_bad_re 同时命中才报，宁可漏不可假阳（假阳会把审校变成噪声过滤器）。
    for trap in pattern_traps:
        en_re, bad_re, tkey = trap.get("en_re"), trap.get("zh_bad_re"), trap.get("key") or ""
        if not en_re or not bad_re:
            continue
        hit_ids = []
        for b in blocks:
            en = b.get("en") or b.get("caption_en") or ""
            zh = b.get("zh") or b.get("caption_zh") or ""
            if not en or not zh:
                continue
            if (b.get("id") or "") in ref_ids:
                continue
            if re.search(en_re, en, re.I) and re.search(bad_re, zh):
                hit_ids.append(b.get("id") or "")
        if hit_ids:
            add("WARN", "M11", hit_ids[0],
                f"句式陷阱「{tkey}」命中 {len(hit_ids)} 块：{trap.get('msg', '')}",
                alias_blocks=", ".join(hit_ids[:8]))

    n_block = sum(1 for f in findings if f["level"] == "BLOCK")
    n_warn = sum(1 for f in findings if f["level"] == "WARN")
    n_accept = sum(1 for f in findings if f["level"] == "ACCEPT")
    out = {
        "counts": {"blocks": len(blocks), "structural": stats["structural"],
                   "prose": stats["prose"], "findings": len(findings),
                   "BLOCK": n_block, "WARN": n_warn, "ACCEPT": n_accept,
                   "flagged_blocks": len(flagged)},
        "flagged": sorted(flagged.items()),
        "findings": findings,
    }
    if a.out:
        Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"体检：{len(blocks)} 块（结构性 {stats['structural']} / 散文 {stats['prose']}）"
          f" / BLOCK {n_block} / WARN {n_warn} / 人工确认 {n_accept} / 涉事块 {len(flagged)}")
    for f in findings[:a.limit]:
        print(f"  [{f['level']}] {f['code']} {f['id']}: {f['msg']}")
    return 1 if n_block else 0


if __name__ == "__main__":
    sys.exit(main())
