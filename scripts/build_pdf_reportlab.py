#!/usr/bin/env python3
"""环境回退：当 Edge/Chromium 无法在沙箱内生成 PDF 时，用 reportlab 直接排版双语 JSON -> PDF。

仅依赖 reportlab（MinerU venv 已自带），使用内置 STSong-Light（Adobe-GB1）CID 字体覆盖
中文 + 拉丁 + 希腊（β/λ/ε/χ/µ）+ 重音字母，无需外部字体文件。

排版：每区块「英文段 -> 中文段」上下交错；表格/插图/公式用原图保真；参考文献保留原文；
每区块前标注「原文 p.X」。纯 ASCII 英文用 Helvetica，含中文/希腊/重音的段落用 STSong-Light。

用法: python build_pdf_reportlab.py <bilingual.json> <out.pdf> [页脚标签]
"""
import argparse, json, os, re, sys
from pathlib import Path

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_JUSTIFY
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.colors import HexColor
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Image,
                                PageBreak, KeepTogether, NextPageTemplate,
                                PageTemplate, Frame, HRFlowable)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont

CJK = "STSong-Light"
pdfmetrics.registerFont(UnicodeCIDFont(CJK))

WIDTH, HEIGHT = A4
LM = RM = 20 * mm
TM = 18 * mm
BM = 16 * mm
AVAIL = WIDTH - LM - RM

# 上标/下标：数据里的 ^{1} / _{2} 在 reportlab 里用 <sup>/<sub> 迷你标签
SUP_RE = re.compile(r"\^\{([^}]*)\}")
SUB_RE = re.compile(r"_\{([^}]*)\}")
# 孤立上标（作者/单位编号常见 "Flamme^1" 或 "Flamme ^{1}" 已由上覆盖），
# 这里兜底处理 ^ 后跟单个非空白字符的写法（如 ^1 ^a ^†）
# 裸上标（`R^2`、原文引用 R 语法 `"^2"`）必须**成对**生成 <super>…</super>。
# v2.37 之前只替换开标签、不闭合，reportlab 解析到段落结束即报
# 「saw </para> instead of expected </super>」，整条渲染链崩掉（DSUR ch06 p19-0 实测）。
LONE_SUP_RE = re.compile(r"\^(\w+)")


def _html_escape(t: str) -> str:
    return (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def rich(t: str) -> str:
    """转成 reportlab Paragraph 可用的富文本：先 HTML 转义，再把 ^{x}/_{x}/^x 转成上下标标签。

    顺序：先转义（避免把真实 < > & 当标签），再替换学术上下标写法。
    """
    if not t:
        return ""
    t = _html_escape(t)
    # reportlab 的 Paragraph 原生上标/下标标签是 <super>/<sub>，不是 <sup>/<sub>；
    # 用 <sup> 会被当未知标签忽略、上标数字退化成普通基线数字（v2.16 前 Lim&Meer 姓名即如此）。
    t = SUP_RE.sub(lambda m: "<super>%s</super>" % m.group(1), t)
    t = SUB_RE.sub(lambda m: "<sub>%s</sub>" % m.group(1), t)
    t = LONE_SUP_RE.sub(lambda m: "<super>%s</super>" % m.group(1), t)
    return t


def norm(t: str) -> str:
    if not t:
        return ""
    t = (t.replace("ﬁ", "fi").replace("ﬂ", "fl").replace("ﬀ", "ff")
         .replace("ﬃ", "ffi").replace("ﬄ", "ffl")
         .replace("’", "'").replace("‘", "'")
         .replace("“", '"').replace("”", '"')
         .replace(" ", " "))  # NBSP -> space
    t = t.replace("｜", " | ").replace("—", "-")  # 全角竖线/破折号在 Helvetica 缺字形
    return t


def has_cjk(t: str) -> bool:
    return any('\u4e00' <= c <= '\u9fff' or '\u3400' <= c <= '\u4dbf' for c in t)


def font_for(t: str) -> str:
    if has_cjk(t):
        return CJK
    try:
        t.encode("cp1252")
    except Exception:
        return CJK
    return "Helvetica"


def make_styles():
    return {
        "title_zh": ParagraphStyle("title_zh", fontName=CJK, fontSize=17, leading=22,
                                   alignment=TA_CENTER, spaceAfter=4),
        "title_en": ParagraphStyle("title_en", fontName="Helvetica", fontSize=11,
                                   leading=15, alignment=TA_CENTER, spaceAfter=2,
                                   textColor=HexColor("#444")),
        "meta": ParagraphStyle("meta", fontName=CJK, fontSize=8.5, leading=12,
                               alignment=TA_CENTER, textColor=HexColor("#666")),
        "hr": Spacer(1, 6),
        "src": ParagraphStyle("src", fontName=CJK, fontSize=7.5, leading=9,
                              textColor=HexColor("#999"), spaceAfter=1),
        "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=12, leading=15,
                            spaceBefore=10, spaceAfter=4, textColor=HexColor("#111")),
        "h_cjk": ParagraphStyle("h_cjk", fontName=CJK, fontSize=12, leading=16,
                                spaceBefore=10, spaceAfter=4, textColor=HexColor("#111")),
        "en": ParagraphStyle("en", fontName="Helvetica", fontSize=10, leading=14.5,
                             alignment=TA_JUSTIFY, spaceAfter=2,
                             allowWidows=0, allowOrphans=0),
        "en_cjk": ParagraphStyle("en_cjk", fontName=CJK, fontSize=10, leading=15,
                                 alignment=TA_JUSTIFY, spaceAfter=2,
                                 allowWidows=0, allowOrphans=0),
        "zh": ParagraphStyle("zh", fontName=CJK, fontSize=10.5, leading=16,
                             alignment=TA_JUSTIFY, spaceAfter=6,
                             textColor=HexColor("#1a1a1a"),
                             allowWidows=0, allowOrphans=0),
        "zh_indent": ParagraphStyle("zh_indent", parent=None, fontName=CJK, fontSize=10.5,
                                    leading=16, alignment=TA_JUSTIFY, spaceAfter=6,
                                    leftIndent=6, textColor=HexColor("#1a1a1a"),
                                    allowWidows=0, allowOrphans=0),
        "ref": ParagraphStyle("ref", fontName=CJK, fontSize=8.5, leading=12,
                              alignment=TA_LEFT, spaceAfter=1),
        "fn": ParagraphStyle("fn", fontName=CJK, fontSize=8.5, leading=12,
                             alignment=TA_LEFT, spaceBefore=4, spaceAfter=4,
                             textColor=HexColor("#333")),
        "cap_zh": ParagraphStyle("cap_zh", fontName=CJK, fontSize=9.5, leading=13,
                                 alignment=TA_CENTER, spaceBefore=3, spaceAfter=1,
                                 textColor=HexColor("#111")),
        "cap_en": ParagraphStyle("cap_en", fontName="Helvetica", fontSize=8.5, leading=11,
                                 alignment=TA_CENTER, spaceAfter=6,
                                 textColor=HexColor("#555")),
        "note": ParagraphStyle("note", fontName=CJK, fontSize=8, leading=11,
                               alignment=TA_LEFT, spaceBefore=2, spaceAfter=2,
                               textColor=HexColor("#555")),
    }


class TextLayerImage(Image):
    """表格图片 + 同位置不可见文本层（PDF 渲染模式 3）。

    为什么这样做：交付约定里表格用「原图裁切」保真，代价是表内文字成了像素——
    用户在 Zotero 里搜不到、也选不中表里的数字（v2.33 横评里对手是 1.00、本方 0.23）。
    叠加不可见文本后像素一个字节不变，但文本层有真值，可搜索/可复制/可高亮。
    span 的 (u, v) 是归一化坐标（v 自图片顶部向下），由 textlayer.py 统一算好。
    """

    def __init__(self, path, width, height, spans=None):
        Image.__init__(self, path, width=width, height=height)
        self._spans = spans or []

    def draw(self):
        Image.draw(self)
        if not self._spans:
            return
        c = self.canv
        c.saveState()
        try:
            c.setTextRenderMode(3)          # 3 = invisible：写文本对象、不上色
        except Exception:
            c._code.append("3 Tr")          # 老版本 reportlab 没这个方法
        ok = 0
        for u, v, size_rel, txt in self._spans:
            fs = max(0.6, size_rel * self.drawHeight)
            # 只画原位：图片左下角为原点，v 自顶部向下 → y 要翻转
            x, y = u * self.drawWidth, self.drawHeight * (1.0 - v)
            try:
                c.setFont(font_for(txt), fs)
                c.drawString(x, y, txt)
                ok += 1
            except Exception:
                continue                    # 单条字体缺失不该毁掉整页
        c.restoreState()
        self._span_drawn = ok


def src_label(pages):
    if not pages:
        return ""
    if len(pages) == 1:
        return f"原文 p.{pages[0]}"
    return f"原文 p.{pages[0]}–{pages[-1]}"


def build(json_in, out_pdf, label=""):
    d = json.loads(Path(json_in).read_text(encoding="utf-8"))
    meta = d.get("meta", {})
    blocks = d.get("blocks", [])
    workdir = Path(json_in).resolve().parent
    st = make_styles()
    story = []

    # ---- 表格透明文本层（v2.34）----
    # 只对 table 生成：图注/表注本来就是可见真文本，公式是纯图形符号，
    # 给它们加层只会制造重复搜索结果。
    # 两级来源：① <work>/textlayer.json（pipeline 用带 PyMuPDF 的 $PY 预计算）
    #           ② 现场算（本解释器有 PyMuPDF 时）；都没有就 WARN，绝不静默降级。
    layer = {}
    if os.environ.get("ZB_NO_TABLE_TEXTLayer") == "1":
        print("  表格文本层：已按 ZB_NO_TABLE_TEXTLayer=1 关闭")
    elif any(b.get("kind") == "table" for b in blocks):
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from textlayer import load_cached, build_layer
            layer = load_cached(json_in)
            if layer:
                print("  表格文本层（预计算）：%d 张表 / %d 个 span（不可见）"
                      % (len(layer), sum(len(v) for v in layer.values())))
            else:
                layer = build_layer(json_in)
                if layer:
                    print("  表格文本层（现场计算）：%d 张表 / %d 个 span（不可见）"
                          % (len(layer), sum(len(v) for v in layer.values())))
                else:
                    print("  [WARN] 表格文本层为空：表内文字仍不可检索")
        except Exception as e:
            print(f"  [WARN] 表格文本层不可用（{e}）：表内文字仍不可检索。"
                  f"补救：用带 PyMuPDF 的 python 跑 textlayer.py <json> --out <work>/textlayer.json")

    # ---- 标题页信息 ----
    story.append(Paragraph(rich(norm(meta.get("title_zh", ""))), st["title_zh"]))
    story.append(Paragraph(rich(norm(meta.get("title_en", ""))), st["title_en"]))
    story.append(Spacer(1, 3))
    auth = meta.get("author_year", "")
    jour = meta.get("journal", "")
    doi = meta.get("doi", "")
    meta_line = " · ".join(x for x in [auth, jour, (f"doi:{doi}" if doi else "")] if x)
    story.append(Paragraph(rich(norm(meta_line)), st["meta"]))
    item = meta.get("item_key", "")
    story.append(Paragraph(f"Zotero 条目 {item} | 中英对照全文", st["meta"]))
    story.append(Spacer(1, 8))

    # ---- 正文 ----
    # 图/表按宽高比决定横竖：宽 >> 高（宽图/宽表）才横向。竖长表（行多列少）
    # 转横向反而因横向页高度更小而缩得更小，故保持竖版放大到整页宽更清晰。
    # 「横放表」（原 PDF 旋转 90° 的宽表）已由 extract_mineru.py 旋转回正，正图宽高比 >1 自然触发横向。
    wide_ratio = 1.25
    landscape_active = False
    prev_was_figure_like = False

    for b in blocks:
        kind = b.get("kind")
        # 书页页眉的阿拉伯页码会被抽取器当成 heading（如整页只有一个「3」）。
        # 这种块既不是标题也不是正文，印出来就是封面/正文间多出一个孤立数字 → 连「原文 p.X」一起跳过。
        if kind == "heading" and re.fullmatch(r"\d{1,4}", norm(b.get("en", ""))):
            continue
        pages = b.get("pages") or []
        sl = src_label(pages)

        # 检测是否宽图/宽表，决定是否切横向
        if kind in ("table", "figure"):
            img = b.get("image", "")
            want_landscape = False
            if img:
                ip = (workdir / img) if not Path(img).is_absolute() else Path(img)
                if ip.exists():
                    try:
                        from reportlab.lib.utils import ImageReader
                        iw, ih = ImageReader(str(ip)).getSize()
                        want_landscape = (iw / ih) > wide_ratio
                    except Exception:
                        want_landscape = False
            # 图表一律独占一页：无条件 NextPageTemplate 声明方向 + PageBreak 强制换页。
            # NextPageTemplate 是一次性的，且图表夹在正文之间时，若与正文共享页面，
            # 溢出换页会落到默认竖版（v2.17/v2.18 反复踩坑：图3、表2 因此被塞进竖版）。
            # 独占一页对「中英对照精读」也是更好的排版——图表不被挤、方向绝对可控。
            story.append(NextPageTemplate("landscape" if want_landscape else "portrait"))
            story.append(PageBreak())
            landscape_active = want_landscape
            prev_was_figure_like = True
        else:
            prev_was_figure_like = False
            # 标题的「原文 p.X + 中文 + 英文」三行必须同页：分开会变成
            # 「页尾一个中文小标题、下一页开头是它的英文」，读者对不上（v2.36 修）。
            if sl and kind not in ("heading", "title"):
                story.append(Paragraph(sl, st["src"]))

        if kind == "title":
            # 标题已在页首由 meta 打印；正文里重复出现同一标题会变成「标题打两遍」
            en = rich(norm(b.get("en", ""))); zh = rich(norm(b.get("zh", "")))
            mz = norm(meta.get("title_zh", "")); me = norm(meta.get("title_en", ""))
            dup_zh = bool(mz) or (norm(b.get("zh", ""))[:24] and norm(b.get("zh", ""))[:24] in mz)
            dup_en = bool(me) or (norm(b.get("en", ""))[:36] and norm(b.get("en", ""))[:36] in me)
            grp = []
            if sl:
                grp.append(Paragraph(sl, st["src"]))
            if zh and not dup_zh:
                grp.append(Paragraph(zh, st["h_cjk"]))
            if en and not dup_en:
                grp.append(Paragraph(en, st["h"]))
            # 中英都被 meta 顶掉时，别把「原文 p.X」单独留在页尾（v2.36）
            if len(grp) > (1 if sl else 0):
                story.append(KeepTogether(grp))
        elif kind == "heading":
            en = rich(norm(b.get("en", ""))); zh = rich(norm(b.get("zh", "")))
            # 章标题在第一页已由 meta 打印过；正文首块的 heading 若与之同名就跳过，
            # 否则首页会出现一模一样的「R 环境 / The R environment」两遍（v2.36）。
            mz = norm(meta.get("title_zh", "")); me = norm(meta.get("title_en", ""))
            e0, z0 = norm(b.get("en", "")), norm(b.get("zh", ""))
            dup_zh = bool(mz) and z0[:24] and z0[:24] in mz
            dup_en = bool(me) and e0[:36] and e0[:36] in me
            grp = []
            if sl:
                grp.append(Paragraph(sl, st["src"]))
            if zh and not dup_zh:
                grp.append(Paragraph(zh, st["h_cjk"]))
            if en and not dup_en:
                grp.append(Paragraph(en, st["h"]))
            if len(grp) > (1 if sl else 0):
                story.append(KeepTogether(grp))
        elif kind == "para" and b.get("no_translate"):
            en = rich(norm(b.get("en", "")))
            if en:
                for line in en.split("\n"):
                    line = line.strip()
                    if line:
                        story.append(Paragraph(line, st["ref"]))
                story.append(Spacer(1, 4))
        elif kind == "para":
            en = rich(norm(b.get("en", ""))); zh = rich(norm(b.get("zh", "")))
            if en:
                story.append(Paragraph(en, st["en_cjk"] if font_for(en) == CJK else st["en"]))
            # 人名/机构名这类不翻译的段落，zh 与 en 逐字相同时只印一遍，避免整行重复
            if zh and norm(b.get("zh", "")) != norm(b.get("en", "")):
                story.append(Paragraph(zh, st["zh"]))
        elif kind == "footnote":
            en = rich(norm(b.get("en", ""))); zh = rich(norm(b.get("zh", "")))
            mk = b.get("marker", "")
            txt = f"注 {mk}：{zh}" if zh else f"注 {mk}：{en}"
            story.append(Paragraph(txt, st["fn"]))
        elif kind in ("equation", "figure", "table"):
            if sl:
                story.append(Paragraph(sl, st["src"]))
            img = b.get("image", "")
            if img:
                ip = (workdir / img) if not Path(img).is_absolute() else Path(img)
                if ip.exists():
                    try:
                        from reportlab.lib.utils import ImageReader
                        iw, ih = ImageReader(str(ip)).getSize()
                        # 横版页可用宽度更大（A4 横过来），宽表放得下
                        page_w = WIDTH if not landscape_active else HEIGHT
                        page_h = HEIGHT if not landscape_active else WIDTH
                        maxw = page_w - LM - RM
                        # 表格横向时给底部 caption/note 留出空间；图按原逻辑扣 40mm
                        reserve = 40 * mm
                        maxh = page_h - TM - BM - reserve
                        scale = min(maxw / iw, maxh / ih, 1.0)
                        w = iw * scale; h = ih * scale
                        # 表格：图片 + 同位置不可见文本（可搜索/可复制）；图/式保持纯图片
                        spans = layer.get(Path(img).stem, []) if kind == "table" else []
                        if spans:
                            story.append(TextLayerImage(str(ip), width=w, height=h, spans=spans))
                        else:
                            story.append(Image(str(ip), width=w, height=h))
                    except Exception as e:
                        story.append(Paragraph(f"[图片缺失: {img} ({e})]", st["cap_en"]))
            cz = rich(norm(b.get("caption_zh", ""))); ce = rich(norm(b.get("caption_en", "")))
            ne = rich(norm(b.get("note_en", ""))); nz = rich(norm(b.get("note_zh", "")))
            if kind != "equation":
                if cz:
                    story.append(Paragraph(cz, st["cap_zh"]))
                if ce:
                    story.append(Paragraph(ce, st["cap_en"]))
            # 表注/图注（note）沉到页面底部：用分隔线 + 小字，与正文/表格区分开
            if nz or ne:
                story.append(Spacer(1, 4))
                story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#999999")))
                if nz:
                    story.append(Paragraph(nz, st["note"]))
                if ne:
                    story.append(Paragraph(ne, st["note"]))
            story.append(Spacer(1, 6))
        # fn_index / 其他：跳过

    # 文档：竖版 + 横版两个模板，宽表自动落到横版
    doc = SimpleDocTemplate(str(out_pdf), pagesize=A4,
                            leftMargin=LM, rightMargin=RM, topMargin=TM, bottomMargin=BM,
                            title=norm(meta.get("title_zh", "")),
                            author=meta.get("author_year", ""))

    frame_p = Frame(LM, BM, WIDTH - LM - RM, HEIGHT - TM - BM, id="fp")
    frame_l = Frame(LM, BM, HEIGHT - LM - RM, WIDTH - TM - BM, id="fl")
    doc.addPageTemplates([
        PageTemplate(id="portrait", frames=[frame_p], pagesize=A4),
        PageTemplate(id="landscape", frames=[frame_l], pagesize=landscape(A4)),
    ])

    if label:
        def footer(canvas, doc_):
            canvas.saveState()
            canvas.setFont(CJK, 7.5)
            canvas.setFillColor(HexColor("#999"))
            pw = doc_.pagesize[0]
            canvas.drawCentredString(pw / 2, 8 * mm,
                                     f"{norm(meta.get('title_zh',''))} | {label} | 第 {doc_.page} 页")
            canvas.restoreState()
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
    else:
        doc.build(story)
    print(f"OK -> {out_pdf}  blocks={len(blocks)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("json_path"); ap.add_argument("out_pdf"); ap.add_argument("label", nargs="?", default="")
    a = ap.parse_args()
    build(a.json_path, a.out_pdf, a.label)
