#!/usr/bin/env python3
"""骨架版面自检 + 通用安全修补（替代「打开 blocks.json 逐块看 + 手写 fix_layout.py」）。

背景：每篇论文开工时，Agent 都要先读一遍骨架、截图看版面、再为这一篇手写一份 fix_layout.py。
其中**大部分异常是跨篇同形的**（重复段、段内重复尾巴、标题重复、图注混正文、跨页断句没合、
降部残片、私用区字符）。这些用脚本判定成本为零，不该花模型往返。

处理分两档：
  auto  —— 判据确定、改错代价低，直接原地修（重复块、段内重复尾、标题重复、空块、字符卫生）；
  report—— 需要语义判断（图注是否该挂回、断句该不该合、降部碎片），只报 id + 片段，交人裁决。

用法：
  python layout_probe.py <skeleton.json> [--apply] [--report reports/layout_issues.json] [--quiet]
退出码：0 正常（有 report 项也返回 0，门禁交给 preflight）。
"""
import argparse
import json
import re
import sys
from pathlib import Path

ZW = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
PUA = re.compile(r"[\ue000-\uf8ff]")
TERM = ".!?:;。！？：；"
TERM_MIN = re.compile(r"[.!?,;:。！？，；：]\s*$")
TEXT_KINDS = {"para", "heading", "footnote", "title", "abstract", "list"}
CAP_RE = re.compile(r"^(Fig\.?|Figure|Table|Tab\.)\s*\d", re.I)
# 「Table 1 shows a summary of…」是正文句，不是被并进来的题注——题注不会以动词开头
CAP_SENT_RE = re.compile(r"^(Fig\.?|Figure|Table|Tab\.)\s*\d+[A-Za-z]?\s*[:.]?\s*"
                         r"(shows?|presents?|summari[sz]|lists?|display|compares?|gives?"
                         r"|reports?|provides?|illustrates?)", re.I)
JUNK_RE = re.compile(r"^[a-z]{1,2}(\s+[a-z]{1,2}){0,3}$")
# 出版社家具：正文里出现即判定为侧栏/推广条，整块丢弃（不翻译、不进 PDF）。
FURNITURE = (
    "Ready to submit your research",
    "Choose BMC and benefit from",
    "This article is protected by copyright",
    "Downloaded from http",
    "For personal use only",
    "Terms and conditions apply",
)


def norm(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def blocks_en(b):
    out = []
    for k in ("en", "caption_en", "note_en", "body_en"):
        v = b.get(k)
        if isinstance(v, str) and v.strip():
            out.append(v)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("doc")
    ap.add_argument("--apply", action="store_true", help="原地应用 auto 档修补")
    ap.add_argument("--report", default="")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    p = Path(a.doc)
    doc = json.loads(p.read_text(encoding="utf-8"))
    blocks = doc.get("blocks") or []
    report = {"auto": [], "manual": [], "counts": {}}
    n0 = len(blocks)

    # ── auto 1：字符卫生
    for b in blocks:
        for k in list(b.keys()):
            v = b.get(k)
            if isinstance(v, str) and (ZW.search(v) or PUA.search(v)):
                nv = PUA.sub("*", ZW.sub("", v))
                if nv != v:
                    b[k] = nv
                    report["auto"].append({"fix": "char-hygiene", "id": b.get("id"), "field": k})

    # ── auto 1b：出版社家具（侧栏「Ready to submit your research」被印两遍那种）
    # 判据是**固定短语**而非「重复两次」：不同出版社的家具句是有限的，而「重复」在正常
    # 正文里也会出现（同一句结论出现在摘要与结论），用启发式去重会误删真内容。
    keep = []
    for b in blocks:
        e = b.get("en") or ""
        if any(h.lower() in e.lower() for h in FURNITURE):
            report["auto"].append({"fix": "publisher-furniture", "id": b.get("id"),
                                   "hint": next(h for h in FURNITURE if h.lower() in e.lower())})
            continue
        keep.append(b)
    blocks = keep

    # ── auto 1b：作者/机构行（"Zachary S. Collins, PhD; Johannes B. Reitsma, MD, PhD; …"）
    # 这类行常被文本层从名字中间切断（实测 "ary S. Collins"），既不该译，也不该按
    # 「段首残片」拦交付。学位标记 ≥2 且分号/逗号成串才认，避免把正文里的 MD 误判。
    DEGREE = re.compile(r"\b(?:MD|PhD|MSc|MPH|DSc|MBBS|RN|BSc|MPhil|PhDc)\b")
    # 注意：此处 kept 尚未构建（auto 2 才建），必须遍历 blocks
    for b in blocks:
        if b.get("kind") != "para":
            continue
        e = norm(b.get("en"))
        if not e or len(e) > 500:
            continue
        if len(DEGREE.findall(e)) >= 2 and (e.count(";") >= 2 or e.count(",") >= 4):
            b["kind"] = "meta"
            b["no_translate"] = True
            report["auto"].append({"fix": "author-meta", "id": b.get("id"), "text": e[:60]})

    # ── auto 1c：表格数据行（"117 954 12.26 (10.26-14.42) <.001 NA East Timor"）
    # 这类块是表格被切成的行，按规定**不译**（保留英文）。以前它们被当 footnote 要求有译文，
    # 译者只能照抄英文，结果既污染翻译记忆（en→en 进 cache），又让 qa 报"数字丢失"。
    # 判据：数字 ≥4 个、数字字符占比 ≥12%、虚词 ≤1（几乎不是句子）。正文结果段虚词多，不会误伤。
    FUNC = re.compile(r"\b(?:the|of|and|in|with|was|were|is|are|to|for|from|that|this|we|a|an)\b", re.I)
    for b in blocks:
        if b.get("kind") not in ("footnote", "para") or b.get("no_translate"):
            continue
        e = norm(b.get("en"))
        if not e or len(e) > 260:
            continue
        nums = re.findall(r"-?\d+(?:[.,]\d+)?", e)
        if len(nums) < 4:
            continue
        if sum(len(x) for x in nums) / max(1, len(e)) < 0.12:
            continue
        if len(FUNC.findall(e)) > 1:
            continue
        b["no_translate"] = True
        report["auto"].append({"fix": "data-row(no_translate)", "id": b.get("id"), "text": e[:50]})

    # ── auto 2：标题重复（正文段与 title 块同文）
    titles = {norm(b.get("en")) for b in blocks if b.get("kind") == "title" and b.get("en")}
    drop = set()
    for b in blocks:
        if b.get("kind") == "title":
            continue
        e = norm(b.get("en"))
        if e and len(e) > 10 and e in titles:
            drop.add(b.get("id"))
            report["auto"].append({"fix": "dup-title", "id": b.get("id")})

    # ── auto 3：整块重复（同页/同 kind 的**正文段**，某段全文被更长的段包含）
    # 只对 para↔para 生效：标题被 CITATION 脚注包含、小标题被说明段包含都是正常版面，
    # 判成重复会删掉真内容（实测误删「title」和「Supplementary material」各一处）。
    for bi in blocks:
        if bi.get("kind") != "para":
            continue
        ei = norm(bi.get("en"))
        if len(ei) < 40 or ei[-1] not in TERM:
            continue
        for bj in blocks:
            if bj is bi or bj.get("id") in drop or bj.get("kind") != "para":
                continue
            ej = norm(bj.get("en"))
            if len(ej) <= len(ei) * 1.6 or ei not in ej:
                continue
            drop.add(bi.get("id"))
            report["auto"].append({"fix": "dup-block", "id": bi.get("id"), "inside": bj.get("id")})
            break

    # ── auto 4：段内重复尾巴（末 k 字符与紧邻其前 k 字符相同，k>=40）
    for b in blocks:
        e = b.get("en") or ""
        if len(e) < 120:
            continue
        k = 40
        tail, prev = e[-k:], e[-2 * k:-k]
        if tail.strip() and tail == prev:
            b["en"] = e[:-k].rstrip()
            report["auto"].append({"fix": "dup-tail", "id": b.get("id")})

    # ── auto 5：完全空块 / 纯碎片
    for b in blocks:
        if b.get("id") in drop:
            continue
        e = norm(b.get("en"))
        has_other = any(blocks_en(b)[1:]) or b.get("image") or b.get("kind") in ("figure", "table")
        if not e and not has_other:
            drop.add(b.get("id"))
            report["auto"].append({"fix": "empty", "id": b.get("id")})
        elif e and len(e) <= 3 and not re.search(r"\d", e) and JUNK_RE.match(e) and b.get("kind") == "para":
            drop.add(b.get("id"))
            report["auto"].append({"fix": "junk-frag", "id": b.get("id"), "text": e})

    kept = [b for b in blocks if b.get("id") not in drop]

    # ── auto 6：小节标题被识别成正文段（BMC/Springer 的双栏小节标题与正文同字号）
    # 判据从严，宁可漏：短（≤90 字符）、无终止标点、无上标/逗号作者形态、不以 Fig/Table 开头、
    # 后一块是长正文段。误判的代价是把正文当真标题（排版变粗体、R3.1 不再提示），所以只认这几条。
    for i, b in enumerate(kept):
        if b.get("kind") != "para" or b.get("no_translate"):
            # no_translate 是「已判定不该译」的块（参考文献条目、代码行）。
            # 代码行天生短、无句末标点、首字母大写（`Name Age`、`Object<-function`），
            # 完全符合下面这几条判据 —— 必须先排除，否则刚钉住的代码会被提成小节标题。
            continue
        e = norm(b.get("en"))
        if not e or len(e) > 90 or TERM_MIN.search(e) or not e[0].isupper():
            continue
        if CAP_RE.match(e) or "^{" in e or e.count(",") >= 2 or re.search(r"\d{3,}", e):
            continue
        if len(e.split()) > 12:
            continue
        nxt = kept[i + 1] if i + 1 < len(kept) else {}
        if (nxt.get("kind") == "para" and len(norm(nxt.get("en"))) > 180) or \
                (nxt.get("kind") in ("figure", "table")) or \
                (b.get("pages") and nxt.get("pages") and nxt["pages"][0] - b["pages"][0] > 1):
            b["kind"] = "heading"
            report["auto"].append({"fix": "para->heading", "id": b.get("id"), "text": e[:60]})

    # ── auto 7：相邻的跨页续句（前段无终止标点 + 后段小写起首）直接合并
    # 这里做的是 assemble 漏掉的残余（中间隔着图表块、或分页判定失败）。两块在列表里相邻，
    # 合并后保持在原位置；zh 若已存在按 CJK 规则拼接（骨架阶段通常为空）。
    # 续句与被插图/表格打断是常态：**向后跨过非 para 块**再判，最多跨 4 块。
    # 只跨图表/图注，不跨 heading（小节标题之后的小写起首是另一个错误形态）。
    merged = []
    i = 0
    while i < len(kept) - 1:
        b = kept[i]
        # 代码块不会「下句续到下一页」：把散文吸进 no_translate 块会让整段正文漏译
        if b.get("kind") == "para" and b.get("en") and not b.get("no_translate") \
                and not TERM_MIN.search(b["en"].rstrip()):
            j, gap, blocked = i + 1, 0, False
            while j < len(kept) and gap <= 8:
                nb = kept[j]
                if nb.get("kind") == "para":
                    break
                if nb.get("kind") in ("heading", "title"):
                    blocked = True
                    break
                j += 1
                gap += 1
            if not blocked and j < len(kept):
                nb = kept[j]
                ne = nb["en"].lstrip() if nb.get("en") else ""
                pg = (b.get("pages") or [0])[0]
                npg = (nb.get("pages") or [0])[0]
                if ne[:1].islower() and abs(npg - pg) <= 1 and b.get("id"):
                    e = b["en"].rstrip()
                    joiner = "" if e.endswith("-") else " "
                    b["en"] = e + joiner + ne
                    if b.get("zh") and nb.get("zh"):
                        zj = "" if b["zh"].rstrip().endswith("，") else ""
                        b["zh"] = b["zh"].rstrip() + zj + nb["zh"].lstrip()
                    b["pages"] = sorted(set((b.get("pages") or []) + (nb.get("pages") or [])))
                    drop.add(nb.get("id"))
                    report["auto"].append({"fix": "merge-continue", "id": b.get("id"),
                                           "absorbed": nb.get("id"), "skipped": gap})
                    merged.append(b.get("id"))
                    i = j + 1
                    continue
        i += 1
    if merged:
        kept = [b for b in kept if b.get("id") not in drop]

    # ── report：需要判断的
    for idx, b in enumerate(kept):
        e = norm(b.get("en"))
        if b.get("kind") != "para" or not e:
            continue
        bid = b.get("id")
        if CAP_RE.match(e) and len(e) > 120 and not CAP_SENT_RE.match(e):
            report["manual"].append({"issue": "caption-leak", "id": bid, "page": (b.get("pages") or [0])[0],
                                     "hint": "长正文段以 Fig./Table 开头：图注被并进正文，应挂回图块",
                                     "text": e[:90]})
        if re.match(r"^[a-z]{1,3}\s+[A-Z]", e) and len(e) > 60:
            report["manual"].append({"issue": "dropcap-frag", "id": bid, "page": (b.get("pages") or [0])[0],
                                     "hint": "段首有孤立小写残片（降部/列碎片），多为 1–3 字符应删",
                                     "text": e[:60]})
        if idx + 1 < len(kept):
            nb = kept[idx + 1]
            ne = norm(nb.get("en"))
            if (ne and b.get("kind") == "para" and nb.get("kind") == "para"
                    and e and e[-1] not in TERM and re.match(r"^[a-z0-9]", ne)
                    and ne[0].islower()):
                pg, npg = (b.get("pages") or [0])[0], (nb.get("pages") or [0])[0]
                if abs(npg - pg) <= 1:
                    report["manual"].append({"issue": "unmerged-continue", "id": bid, "next": nb.get("id"),
                                             "page": pg, "hint": "前段无终止标点、后段小写起首：疑似跨页续句未合并",
                                             "text": (e[-60:] + " || " + ne[:60])})

    # ── 统计
    report["counts"] = {
        "blocks_before": n0, "blocks_after": len(kept),
        "auto_fixed": len(report["auto"]), "manual": len(report["manual"]),
    }
    kinds = {}
    for b in kept:
        kinds[b.get("kind")] = kinds.get(b.get("kind"), 0) + 1
    report["counts"]["kinds"] = kinds

    if a.apply:
        doc["blocks"] = kept
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

    if a.report:
        rp = Path(a.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    if not a.quiet:
        c = report["counts"]
        print("=" * 62)
        print("LAYOUT PROBE  %s" % ("（已应用 auto 修补）" if a.apply else "（只诊断，未改文件）"))
        print("  块数 %d -> %d ｜ auto 修补 %d 项 ｜ 待人工判断 %d 项"
              % (c["blocks_before"], c["blocks_after"], c["auto_fixed"], c["manual"]))
        if report["auto"]:
            agg = {}
            for x in report["auto"]:
                agg[x["fix"]] = agg.get(x["fix"], 0) + 1
            print("  auto 明细：" + "，".join("%s×%d" % (k, v) for k, v in sorted(agg.items())))
        if report["manual"]:
            print("  待判断（最多列 12 条，全量见报告 JSON）：")
            for x in report["manual"][:12]:
                print("    [%-17s] %-9s p%-3s %s" % (x["issue"], x["id"], x["page"], x["hint"][:34]))
                print("                      %s" % x.get("text", "")[:96])
            if len(report["manual"]) > 12:
                print("    … 其余 %d 条见报告" % (len(report["manual"]) - 12))
        print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
