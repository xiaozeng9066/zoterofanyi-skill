#!/usr/bin/env python3
"""表格透明文本层：让「原图裁切」的表格重新变得**可搜索、可复制**。

问题（v2.33 横评实测）
----------------------
交付约定里表格是「原图裁切 + 中文表注」，视觉保真但表内文字成了像素：
同一批三篇论文，对手工具（pdf2zh-next/BabelDOC）的表格数字召回 1.00，
本方 0.795 / 0.344 / 0.230 —— 用户在 Zotero 里搜「24.5」搜不到表里的 24.5，
高亮也选不中。这是**唯一**被对手完胜的指标，且与译文质量无关，纯粹是渲染工程。

做法（sandwich PDF，与扫描件 OCR 层同一套思路，但不引入 OCR）
------------------------------------------------------------
1. 从 **源 PDF 的原生文本层**取表格区域（`regions.json` 的 `rect`）里的每个 span，
   拿到它的基线原点与字号 —— 不是 OCR 猜的，是原生真值；
2. 把坐标按「表格图片的实际绘制尺寸 / 原 rect 尺寸」等比映射成归一化 (u, v)，
   u/v ∈[0,1]，v 自图片顶部向下；
3. 渲染时在**同一位置**以 PDF 文本渲染模式 3（不可见）写回这些字符串。
   像素一个字节都不动，文本层多出一份真值 → 可搜索、可复制、可高亮。

坐标只算一次（本模块），两条渲染路线共用：
  * `build_pdf_reportlab.py`：Image 子类 draw() 里 `setTextRenderMode(3)`；
  * `render.py`：容器内绝对定位、`color: transparent` 的 span。

横放表（原 PDF 旋转 90° 排版的宽表）已被 `extract_mineru.py` 转正，
文本层要跟着转：顺时针转正 (u,v)→(1−v, u)，逆时针 (u,v)→(v, 1−u)。
字号占比按「旋转后的图片高」算（转正后高 = 原 rect 宽）。

用法
----
    from textlayer import build_layer
    layer = build_layer("<work>/bilingual_idx.json")   # {图片stem: [(u,v,size_rel,text)]}
    spans = layer.get("p4_table_1", [])

CLI 自检（不渲染，只打印每个表的 span 数与抽样）：
    python textlayer.py <bilingual.json> [--source-pdf x.pdf]
"""
import argparse
import json
import os
from pathlib import Path

# PyMuPDF 只在「真正解析 PDF」时才需要：渲染环境（MinerU venv，带 reportlab）没有它，
# 但只要能读预计算的 textlayer.json 就行，所以 import 必须延迟到函数内（否则模块一进来就炸）。

# 图片相对原 rect 的宽高比偏差超过这个比例，才认为「图被旋转过」——
# 转正会让宽高对调，比例必然剧烈变化；渲染缩放不会。
_ROT_ASPECT_TOL = 0.15


def _log(msg):
    print(f"    [textlayer] {msg}", flush=True)


def find_source_pdf(workdir):
    """按 pipeline 的目录约定找原文 PDF：<key>/source.pdf，其次 <key>/work/../source.pdf。"""
    env = os.environ.get("ZB_SOURCE_PDF")
    if env and Path(env).is_file():
        return Path(env)
    wd = Path(workdir).resolve()
    for p in (wd / "source.pdf", wd.parent / "source.pdf", wd.parent.parent / "source.pdf"):
        if p.is_file():
            return p
    return None


def load_regions(workdir):
    """regions.json → {png stem: {"page": int, "rect": [x0,y0,x1,y1]}}，按文件名匹配块。

    渲染层拿到的是 bilingual.json 里的 `assets/p4_table_1.png`，而 regions.json 里是
    `p4_table_1.png`，用 stem 对齐；目录名不同也能匹配上。
    """
    wd = Path(workdir).resolve()
    for p in (wd / "regions.json", wd.parent / "regions.json", wd.parent / "work" / "regions.json"):
        if not p.is_file():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            _log(f"regions.json 读取失败：{e}")
            return {}
        out = {}
        for pg in d.get("pages", []):
            pno = pg.get("page")
            for r in pg.get("regions", []):
                f, rect = r.get("file"), r.get("rect")
                if not (f and rect):
                    continue
                out[Path(f).stem] = {"page": int(pno or r.get("page") or 0),
                                     "rect": [float(v) for v in rect],
                                     "kind": r.get("kind")}
        return out
    return {}


def _rotated_deg(page, rect):
    """表格图是否被 extract_mineru 旋转过：复用它的判定（文字方向），失败返回 0。

    不重复实现同一套判据——两份逻辑迟早会漂移，而漂移的后果是文字层整体错位。
    """
    import pymupdf
    try:
        from extract_mineru import detect_rotated_table  # 同目录，pipeline 调用时 cwd 未必是 scripts
        return detect_rotated_table(page, pymupdf.Rect(rect))
    except Exception:
        pass
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from extract_mineru import detect_rotated_table
        return detect_rotated_table(page, pymupdf.Rect(rect))
    except Exception:
        return 0


_MAP = {
    "\u2212": "-", "\u2013": "-", "\u2014": "-", "\u2010": "-", "\u2011": "-",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u00a0": " ", "\u2009": " ", "\u202f": " ", "\u200b": "",
    "\ufb01": "fi", "\ufb02": "fl", "\ufb00": "ff", "\ufb03": "ffi", "\ufb04": "ffl",
}


def _ascii_ish(t):
    """把排版符号折成 ASCII，保证「搜得到」。

    U+2212（数学减号）不在 cp1252 也不在 STSong-Light 的 GB 子集里，直接写进去会丢字形、
    抽出来只剩 `0.061`，于是 `-0.061` 永远搜不到（v2.34 首版实测缺的正是这 8 个负值）。
    这些字符在不可见图层里不影响任何像素，折成 ASCII 只有好处。
    """
    for k, v in _MAP.items():
        if k in t:
            t = t.replace(k, v)
    return t


def _line_runs(ln):
    """把一行里的 span 合成 run，返回 [(origin_x, origin_y, size, text)]。

    这一段的判据全部来自实测，两边各踩过一次：
    * **必须把「负号 + 数字」合成一个串**。原文负号是独立 span（`'−'` + `'0.836 ('`），
      逐 span 写回时 PyMuPDF 会因字形右缘到下一个字形的间隙补一个空格，得到 `- 0.836`，
      于是 `-0.836` 永远搜不到（v2.34 首版缺的 8 个负值全是这类）。
    * **但「数字 + 数字」必须分开并显式留空格**。同一行相邻单元格（SD 列 →
      下一组均值）间隙很小，合成一串会抽成 `523.352137.58`，两个数一起报废
      （v2.34 次版实测 WSDET48Q 缺的 3 个数就是这么来的）。
    所以判据是**字符类别**而不是像素间隙：两侧都是字母数字就必须断开并补空格，
    只要有一侧是标点（负号、括号、±、<）就视为同一个 token 连续体，直接拼。
    """
    spans = [s for s in ln.get("spans", []) if (s.get("text") or "").strip()]
    if not spans:
        return []
    runs, cur = [], None
    for sp in spans:
        t = sp.get("text") or ""
        ox, oy = sp.get("origin", (0.0, 0.0))
        size = float(sp.get("size") or 8.0)
        bbox = sp.get("bbox") or (ox, 0, ox, 0)
        x0, x1 = bbox[0], bbox[2]
        if cur is None:
            cur = {"x": ox, "y": oy, "size": size, "text": t}
            continue
        same_line = abs(oy - cur["y"]) <= 0.5 * size
        both_alnum = cur["text"][-1:].isalnum() and t[:1].isalnum()
        if same_line and not both_alnum:
            cur["text"] += t
        elif same_line:
            cur["text"] += " "          # 相邻单元格：补空格，别让两个数粘成一个
            runs.append(cur)
            cur = {"x": ox, "y": oy, "size": size, "text": t}
        else:
            runs.append(cur)
            cur = {"x": ox, "y": oy, "size": size, "text": t}
    if cur:
        runs.append(cur)
    # 注意：这里**不能 rstrip**。行末那个空格是用来隔开相邻单元格数字的
    # （`523.35` 与 `2137.58` 只靠它不粘连），strip 掉就等于白加——v2.34 第三版踩过。
    return [(c["x"], c["y"], c["size"], c["text"]) for c in runs if c["text"].strip()]


def _norm_spans(page, rect, rot):
    """取 rect 内所有文本 → [(u, v, size_rel, text)]，坐标为图片归一化坐标。"""
    import pymupdf
    r = pymupdf.Rect(rect)
    rw, rh = max(r.width, 1e-6), max(r.height, 1e-6)
    try:
        d = page.get_text("dict", clip=r)
    except Exception:
        return []
    out, dropped = [], 0
    for blk in d.get("blocks", []):
        for ln in blk.get("lines", []):
            for ox, oy, size, t in _line_runs(ln):
                u, v = (ox - r.x0) / rw, (oy - r.y0) / rh
                if rot == -90:          # 图片顺时针转正：(0,0) 左上 → (1,0) 右上
                    u, v = 1.0 - v, u
                    size_rel = size / rw
                elif rot == 90:         # 逆时针转正：(0,0) 左上 → (0,1) 左下
                    u, v = v, 1.0 - u
                    size_rel = size / rw
                else:
                    size_rel = size / rh
                # 容差 2%：PyMuPDF 的 clip 边界会把贴边字符的 bbox 探出去，原点一般还在框内
                if not (-0.02 <= u <= 1.02 and -0.02 <= v <= 1.02):
                    dropped += 1
                    continue
                out.append((round(min(max(u, 0.0), 1.0), 5),
                            round(min(max(v, 0.0), 1.0), 5),
                            round(size_rel, 5), _ascii_ish(t)))
    if dropped:
        _log(f"rect={rect} 有 {dropped} 个 span 落在框外，已丢弃")
    return out


def build_layer(json_path, source_pdf=None, only_kinds=("table",)):
    """主入口：bilingual JSON → {图片stem: [(u, v, size_rel, text)]}。

    只处理 `only_kinds` 里的块（默认表格）。图片块已有的图注/注释是**可见真文本**，
    公式块是纯图形符号，给它们加文本层只会制造重复搜索结果，不加。
    """
    jp = Path(json_path).resolve()
    workdir = jp.parent
    d = json.loads(jp.read_text(encoding="utf-8"))
    blocks = [b for b in d.get("blocks", []) if b.get("kind") in only_kinds and b.get("image")]
    if not blocks:
        return {}

    regions = load_regions(workdir)
    if not regions:
        _log("没有 regions.json，表格文本层跳过（表内文字仍不可检索）")
        return {}

    src = Path(source_pdf) if source_pdf else find_source_pdf(workdir)
    if not src or not Path(src).is_file():
        _log("找不到原文 PDF，表格文本层跳过（可用 --source-pdf 指定）")
        return {}

    import pymupdf
    layer, doc = {}, pymupdf.open(str(src))
    try:
        for b in blocks:
            stem = Path(b["image"]).stem
            reg = regions.get(stem)
            if not reg or not reg.get("page"):
                _log(f"{stem} 在 regions.json 里没有 rect，跳过")
                continue
            pno = reg["page"]
            if not (1 <= pno <= doc.page_count):
                _log(f"{stem} 页码 {pno} 超出原文范围，跳过")
                continue
            page = doc[pno - 1]
            rot = _rotated_deg(page, reg["rect"])
            spans = _norm_spans(page, reg["rect"], rot)
            if spans:
                layer[stem] = spans
                _log(f"{stem} p{pno} rot={rot} spans={len(spans)}")
    finally:
        doc.close()
    return layer


def load_cached(json_path):
    """读预先算好的 textlayer.json（<work>/textlayer.json），缓存失效则返回 {}。

    为什么要缓存：渲染走的是「带 reportlab 的解释器」（MinerU venv），它没有 PyMuPDF；
    而算这个层需要 PyMuPDF。与其往渲染环境里再装一个重依赖，不如让**有 PyMuPDF 的
    `pipeline.py` 在渲染前用 `$PY` 算好落盘**，渲染器只读 JSON（规则 66：确定性步骤本地跑）。
    失效判据：regions.json 或原文 PDF 比缓存新 → 丢弃缓存，避免表格图换了而文本层还是旧的。
    """
    wd = Path(json_path).resolve().parent
    for p in (wd / "textlayer.json", wd.parent / "textlayer.json"):
        if not p.is_file():
            continue
        try:
            deps = [wd / "regions.json", wd.parent / "regions.json",
                    wd / "source.pdf", wd.parent / "source.pdf"]
            newest_dep = max((d.stat().st_mtime for d in deps if d.is_file()), default=0)
            if newest_dep > p.stat().st_mtime + 1:
                _log(f"{p.name} 比 regions.json/原文旧，视为失效")
                return {}
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            _log(f"{p.name} 读取失败：{e}")
            return {}
        return {k: [tuple(x) for x in v] for k, v in (d.get("layer") or {}).items()}
    return {}


def save_layer(layer, out_path):
    Path(out_path).write_text(json.dumps({"layer": layer}, ensure_ascii=False),
                              encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="表格透明文本层：预计算 / 自检")
    ap.add_argument("json_path")
    ap.add_argument("--source-pdf", default="")
    ap.add_argument("--out", default="", help="写 <work>/textlayer.json 供渲染器读取")
    a = ap.parse_args()
    layer = build_layer(a.json_path, a.source_pdf or None)
    if a.out:
        save_layer(layer, a.out)
        print(f"wrote {a.out}  tables={len(layer)} spans={sum(len(v) for v in layer.values())}")
    if not layer:
        print("没有生成任何文本层")
        return
    tot = 0
    for stem, spans in sorted(layer.items()):
        nums = sum(1 for _, _, _, t in spans if any(c.isdigit() for c in t))
        tot += len(spans)
        print(f"{stem}: spans={len(spans)} 含数字={nums}")
        for u, v, s, t in spans[:4]:
            print(f"    u={u:.3f} v={v:.3f} size={s:.4f}  {t[:60]!r}")
    print(f"合计 {tot} 个 span，覆盖 {len(layer)} 张表")


if __name__ == "__main__":
    main()
