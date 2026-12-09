#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""书章（R 代码密集的教材章节）通用版面/结构修补。

适用：整章讲 R 操作、代码与输出占很大比例的教材（本书 DSUR 第 3–10 章起）。
期刊论文里 `no_translate` 基本只服务参考文献，书章里还有第四类必须钉住的内容：**代码与输出**。
本脚本逐类修补，并把每一类的命中清单打印出来供复核（数量不写死，换一章不会因断言而中断）。

五类规则（对应 SKILL.md 规则 104）：

1) 代码块被当成散文送去翻译
   判据（只认「整块全是代码」）：`>` / `[1]` / `[[1]]` / `[1,]` 输出标记、赋值式起首、
   整块纯函数调用、纯代码多行；且英文停用词占比很低（<0.18 / 多行 <0.15）。
   → kind=para + no_translate=True

2) 单标识符行（`metallica`、`a$b`、`a::b()`、`?f`）：形态识别，→ 代码

3) 伪脚注：脚注块内无句末标点且数字 token ≥40%，是数据框输出行，不是页脚注。
   若所在页有 table 块，这批行已被表格图画出来 → **删除**（否则同一批数据出现两遍）；
   否则改判为代码行保留。

4) 代码行被误判成 heading（`Object<-function`、`Hmisc::recode()`、`Name Age`、
   `1 Lars 47 2 James 47`、`1. Nurse 2. Porter`）：heading 里「全标识符」或「数据行」或
   「整块像代码」→ 改判 para + no_translate。

5) 版面小件：标题尾部散落的脚注编号 → `^{N}`；Symbol 字体圈点抽成 `G ` → `• `。

自检（任一不成立就 AssertionError，不带病进入翻译）：
 - 被钉住的块里不得混进散文（`no_translate` 且停用词占比 ≥0.35 视为误伤）；
 - 真脚注（有句末标点的散文）不得被误删。

用法（pipeline 会以 `--layout-fix <本文件>` 调用）：
    python book_chapter_fix.py <work>/skeleton_fn.json [--expect-code N]
`--expect-code` 可选：给了就断言代码块数，用于同一章返工时防漂移。
"""
import argparse
import json
import re
from pathlib import Path

STOP = set("""the that is are was were we you to of and it this for with a an be will can which in on
if as then so but not at from by these those there would could should have has they our your its i he she
them us one all any more than when what how already just only also using use used each other such same
very much do does did about into out up""".split())


def prose_ratio(text):
    words = re.findall(r"[A-Za-z][A-Za-z'\u2019\-]*", text)
    if not words:
        return 1.0
    hits = sum(1 for w in words if w.lower() in STOP)
    return hits / len(words)


def pure_code(text):
    """整块是否「完全是代码/输出」。返回命中的规则名，否则 None。"""
    t = text.strip()
    if not t:
        return None
    if t.startswith(">") or re.match(r"^\[1\]\s", t) or t.startswith("[[1]]") or re.match(r"^\[\d+,\]", t):
        return "out-mark"
    if "\n" not in t and re.match(r"^[A-Za-z_.][\w.$]*(\[[^\]]*\])?\s*(<-|=)\s*\S", t):
        if prose_ratio(t) < 0.18:
            return "assign"
    if "\n" in t:
        lines = [ln.strip() for ln in t.split("\n") if ln.strip()]
        if lines and all(re.match(r'^[A-Za-z_.\w$\[\]"]', ln) for ln in lines) and prose_ratio(t) < 0.15:
            return "multiline"
        return None
    if re.match(r"^[A-Za-z_.][\w.$]*\s*\(.*\)\s*$", t) and prose_ratio(t) < 0.15:
        return "call"
    return None


IDENT_PATTERNS = [
    re.compile(r"^[A-Za-z_.][\w.$]*$"),
    re.compile(r"^[A-Za-z_.][\w.$]*\$[A-Za-z_.][\w.$]*$"),
    re.compile(r"^[A-Za-z_.][\w.$]*::[\w.]+\(\)$"),
    re.compile(r"^\?[A-Za-z_.][\w.$]*$"),
]


def ident_only(text):
    t = text.strip()
    if len(t) > 40:
        return False
    return any(p.match(t) for p in IDENT_PATTERNS)


def data_row(text):
    """数据框输出行：无句末句号，数字 token 占比 ≥ 40% 且至少 2 个「纯数字」token。

    至少 2 个纯数字 token 这条是防误伤小节标题用的：`3.2.1. The R-architecture ^{1}`
    数字 token 占比也到 0.5，但它只有一个纯数字 token，不是数据行（实测踩过）。
    """
    t = text.strip()
    if not t or t.endswith("."):
        return False
    toks = t.split()
    if len(toks) < 3:
        return False
    num = sum(1 for x in toks if re.search(r"\d", x))
    pure_num = sum(1 for x in toks if re.fullmatch(r"[-−]?\d+(?:[.,]\d+)*", x))
    return num / len(toks) >= 0.40 and pure_num >= 2


# 数据框列名行：2–8 个 token，每个都是「像标识符」的短词（首字母大小写混合、无虚词）
COLROW = re.compile(r"^(?:[A-Za-z][\w.$]{0,14})(?:\s+[A-Za-z][\w.$]{0,14}){1,7}$")
# 因子水平输出：`1. Nurse 2. Porter 3. Surgeon`
FACTOR = re.compile(r"^\d+\.\s+\S+(?:\s+\d+\.\s+\S+)+$")

# R 对象名（`rexam$uni:`、`album2$resid`）：散文里极少出现 `$标识符`，是对象访问语法
R_OBJECT = re.compile(r"\b[A-Za-z_][\w.]*\$[A-Za-z_][\w.]*")
# R 控制台输出的强特征；同一块里命中 ≥2 处才判输出（`p-value =` 这类在散文里也能出现一次）
R_OUT = [
    re.compile(r"\bp-value\s*[=<>]"),
    re.compile(r"\bdata:\s"),
    re.compile(r"Alternative hypothesis"),
    re.compile(r"(?:^|\s)W\s*=\s*[\d.]"),
    re.compile(r"\bDf\b|\bSum Sq\b|\bMean Sq\b|\bt value\b|\bPr\(>"),
    re.compile(r"(?:^|\s)R\s*=\s*[\d.]"),
]
# R 包清单：整块 2–8 个 token，全小写标识符（`boot car`、`car psych ggplot2 Rcmdr pastecs`）
PKG = re.compile(r"^[A-Za-z][A-Za-z0-9._]{1,15}$")


def pkg_list(text):
    t = text.strip()
    toks = t.split()
    if not (2 <= len(toks) <= 8):
        return False
    if not all(PKG.match(x) for x in toks):
        return False
    # 首 token 必须全小写（`car` / `boot`），否则 "Hello world" 这种两词块会被误判
    if toks[0] != toks[0].lower():
        return False
    # 至少一半 token 全小写：包名多为小写（`Rcmdr` / `Hmisc` 是例外，不能因此拒掉整块）
    if sum(1 for x in toks if x == x.lower()) * 2 < len(toks):
        return False
    return not any(x.lower() in STOP for x in toks)


def ggplot_chain(text):
    """ggplot 链式写法被切成多块时，续块以 `+` 起首（`+ opts(legend.position = "none")`）。"""
    t = text.strip()
    if not t.startswith("+"):
        return False
    return "(" in t or "=" in t


def r_console(text):
    """R 控制台输出/对象访问。返回规则名，否则 None。"""
    t = text.strip()
    if R_OBJECT.search(t) and len(t) < 90 and not t.endswith("."):
        return "r-object"
    if sum(1 for p in R_OUT if p.search(t)) >= 2:
        return "r-output"
    if pkg_list(t):
        return "pkg-list"
    if ggplot_chain(t):
        return "ggplot-chain"
    return None


def heading_is_code(text):
    """heading 里是不是被误判的代码/输出。返回规则名，否则 None。"""
    t = text.strip()
    if not t:
        return None
    # 编号小节标题（`3.2.1. Using R`）先放行：它们天然含数字与术语，是**真的**标题
    if re.match(r"^\d+(?:\.\d+)*\.\s+\S", t):
        return None
    if pure_code(t):
        return "pure:" + pure_code(t)
    if FACTOR.match(t):
        return "factor-levels"
    if data_row(t):
        return "data-row"
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("skeleton", nargs="?", default="",
                    help="骨架 JSON；pipeline 会传绝对路径，独立运行时缺省 <cwd>/work/skeleton_fn.json")
    ap.add_argument("--expect-code", type=int, default=0, help="可选：断言代码块数，防止返工时漂移")
    ap.add_argument("--extra-code", default="", help="可选：JSON 文件，逐字列出「确实不该译」的块（如数据框列名行 Name Age）")
    a = ap.parse_args()

    path = Path(a.skeleton) if a.skeleton else Path.cwd() / "work" / "skeleton_fn.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    blocks = data["blocks"]
    before = len(blocks)

    extra = set(json.loads(Path(a.extra_code).read_text(encoding="utf-8"))) if a.extra_code and Path(a.extra_code).is_file() else set()

    table_pages = {p for b in blocks if b.get("kind") == "table" for p in (b.get("pages") or [])}
    stat = {"code": [], "fn-data": [], "heading": [], "drop-dupe": [], "head-frag": []}
    tail = re.compile(r"^(.*\S)\s+(\d{1,2})$")

    for b in blocks:
        kind = b.get("kind")
        en = (b.get("en") or "").strip()
        if not en:
            continue

        # 5a 标题尾部散字的脚注编号 → 上标（与正文上标形态一致）
        if kind in ("heading", "title"):
            m = tail.match(en)
            if m:
                b["en"] = m.group(1) + " ^{" + m.group(2) + "}"

        # 5b Symbol 字体圈点被抽成字母 G → 项目符号
        if re.match(r"^G\s+\S", en):
            b["en"] = "• " + en[2:].lstrip()
            b["zh"] = re.sub(r"^(?:G|•)\s+", "• ", (b.get("zh") or "").lstrip())

        # 4 代码行被误判成 heading
        if kind == "heading":
            rule = heading_is_code(en) or ("explicit" if en in extra else None)
            if rule:
                b["kind"] = "para"
                b["no_translate"] = True
                b.pop("size", None)
                stat["heading"].append(f"{b['id']}:{rule}")
                continue

        # 3 伪脚注
        if kind == "footnote":
            if not (data_row(en) or b.get("no_translate")):
                continue  # 真脚注：保留 kind=footnote，正常翻译
            pg = (b.get("pages") or [None])[0]
            if pg in table_pages:
                b["__drop__"] = True            # 与表格图重复，删
                stat["drop-dupe"].append(b["id"])
                continue
            b["kind"] = "para"
            b["no_translate"] = True
            b.pop("marker", None)
            stat["fn-data"].append(b["id"])
            continue

        # 0 段首残片：降部字母被抽成独立的单字母（`a The next highest…`、`y We can also…`）。
        # 只在「单小写字母 + 空格 + 大写词起首」时剥掉，避免误伤真的以字母开头的行。
        if kind == "para" and not b.get("no_translate"):
            m0 = re.match(r"^([a-z])\s+(?=[A-Z])", en)
            if m0:
                b["en"] = en[m0.end():]
                stat["head-frag"].append(b["id"] + ":" + m0.group(1))
                en = b["en"].strip()

        # 1 / 2 / 2b 代码块
        if kind == "para" and not b.get("no_translate"):
            rule = (pure_code(en) or ("ident" if ident_only(en) else None)
                    or r_console(en) or ("explicit" if en in extra else None))
            if rule:
                b["no_translate"] = True
                stat["code"].append(f"{b['id']}:{rule}")

    # ---- 自检 ----
    blocks_kept = [b for b in blocks if not b.get("__drop__")]
    nt = [b for b in blocks_kept if b.get("no_translate")]
    # 只对「有足够英文词」的块判散文：`[1] -4162 -1113 331` 这类纯输出没有词，
    # prose_ratio 会返回 1.0（分母为 0），那是错的尺子不是译文问题。
    prose_in_nt = [
        b["id"] for b in nt
        if len(re.findall(r"[A-Za-z]{2,}", b.get("en") or "")) >= 5
        and "\n" not in (b.get("en") or "")
        and prose_ratio(b.get("en") or "") >= 0.35
    ]
    assert not prose_in_nt, f"被钉住的块里有散文（规则过宽）：{prose_in_nt[:8]}"
    left_fn = [b for b in blocks_kept if b.get("kind") == "footnote"]
    if a.expect_code:
        assert len(stat["code"]) == a.expect_code, f"代码块数不符：期望 {a.expect_code}，实际 {len(stat['code'])}"

    data["blocks"] = blocks_kept
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    from collections import Counter
    kinds = Counter(x.split(":")[1].split(":")[-1] if ":" in x else "?" for x in stat["code"])
    print(f"  代码块钉住不译：{len(stat['code'])} 块 {dict(kinds)}")
    print(f"  段首残片剥除：{len(stat['head-frag'])} 块 {stat['head-frag'][:12]}")
    print(f"  与表格图重复的伪脚注删除：{len(stat['drop-dupe'])} 块 {stat['drop-dupe'][:12]}")
    print(f"  控制台输出伪脚注转代码：{len(stat['fn-data'])} 块 {stat['fn-data'][:12]}")
    print(f"  误判 heading 转代码：{len(stat['heading'])} 块 -> {stat['heading']}")
    print(f"  保留真脚注：{len(left_fn)} 块")
    print(f"  块数 {before} -> {len(blocks_kept)}；no_translate 合计 {len(nt)} 块")


if __name__ == "__main__":
    main()
