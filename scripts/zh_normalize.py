#!/usr/bin/env python3
"""中文译文确定性规整：中英/中数之间补空格 + 少量标点归一。

为什么需要它：全书体例要求「汉字与阿拉伯数字/拉丁词之间留一个空格」，云端子代理是
手工遵守的，本地小模型基本不遵守。这是**纯规则**能修的部分，不该交给模型或审校，
否则每个块都会多出一条无意义 WARN，把真正的错误淹掉。

只做加法与安全替换，不改语义、不动代码块：
  * CJK ↔ [A-Za-z0-9] 之间补一个半角空格（不动已有空格）
  * 去掉句首多余空格、合并连续空格（不碰行首缩进与代码）
  * 全角括号内的中英边界同样处理
跳过：no_translate 块、代码块（以 > 开头 / <- / library( 等）、URL 内部、$...$ 公式内部、
      ^{...} 上标内部。

用法：
  python zh_normalize.py --work . [--suffix ""] [--dry-run]
  python zh_normalize.py work/bilingual.json --out work/bilingual_norm.json
"""
import argparse, glob, json, os, re, sys
from pathlib import Path

CJK = r"\u4e00-\u9fff\u3000-\u303f\uff00-\uffef"
# CJK 与 拉丁/数字 的边界（不含全角标点，避免「（SPSS）」被拆开）
CJK_CHAR = r"[\u4e00-\u9fff]"
LATIN_DIGIT = r"[A-Za-z0-9]"

SP1 = re.compile(rf"({CJK_CHAR})({LATIN_DIGIT})")
SP2 = re.compile(rf"({LATIN_DIGIT})({CJK_CHAR})")

PROTECT = [
    re.compile(r"\$[^$]{0,200}\$"),          # $...$ 公式
    re.compile(r"\^\{[^}]{0,40}\}"),         # ^{...} 上标
    re.compile(r"https?://\S+"),             # URL
    re.compile(r"\\[a-zA-Z]+"),              # LaTeX 命令
]
CODEY = re.compile(r"(^|\n)\s*(>|\+|install\.|library\(|require\(|setwd\()|<-|::")


def _mask(s):
    """把不该动的内容换成占位，处理完再还原。

    占位用 Unicode 私用区字符（\ue000 索引 \ue001），不用 \x00/\x01：
    控制字符会与正文或历史残留撞车（旧版正是这个原因在 DSUR ch12 留下 1276 个 NUL，
    且孤立占位无法还原）。私用区字符在正文里不会自然出现。
    """
    store = []

    def sub(m):
        store.append(m.group(0))
        return f"\ue000{len(store)-1}\ue001"

    for pat in PROTECT:
        s = pat.sub(sub, s)
    return s, store


def _unmask(s, store):
    def sub(m):
        i = int(m.group(1))
        return store[i] if 0 <= i < len(store) else ""   # 孤立占位（无对应原文）直接丢弃
    return re.sub("\ue000(\\d+)\ue001", sub, s)


def fix_text(s):
    if not s:
        return s
    # 历史产物：先洗掉控制字符与上一版留下的孤立索引占位，再规整（幂等）
    if "\x00" in s or "\x01" in s:
        s = re.sub("\x00+", "", s)
        s = re.sub("\x01\\d+\x01", "", s)
    masked, store = _mask(s)
    # 保护区内已替换为 \x00，正则不会跨越；直接做边界补空格
    masked = SP1.sub(r"\1 \2", masked)
    masked = SP2.sub(r"\1 \2", masked)
    masked = re.sub(r"[ \t]{2,}", " ", masked)
    masked = re.sub(r"[ \t]+([，。；：、！？）】」』])", r"\1", masked)
    masked = masked.strip()
    return _unmask(masked, store)


def is_codey(en, kind):
    if kind in ("code", "routput"):
        return True
    return bool(CODEY.search((en or "")[:200]))


def process_blocks(blocks):
    changed = 0
    for b in blocks:
        if b.get("no_translate") or is_codey(b.get("en"), b.get("kind")):
            continue
        zh = b.get("zh")
        if not zh:
            continue
        new = fix_text(zh)
        if new != zh:
            b["zh"] = new
            changed += 1
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bilingual", nargs="?")
    ap.add_argument("--work", default="")
    ap.add_argument("--suffix", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if a.work:
        files = sorted(Path(f) for f in glob.glob(os.path.join(a.work, "chunks", "trans_*.json")))
        if a.suffix:
            files = [f for f in files if f.stem.endswith(a.suffix)]
        tot_n = tot_c = 0
        for f in files:
            d = json.loads(f.read_text(encoding="utf-8"))
            items = d.get("items") or []
            ch = 0
            for it in items:
                zh = it.get("zh") or ""
                new = fix_text(zh)
                if new != zh:
                    it["zh"] = new
                    ch += 1
            tot_n += len(items)
            tot_c += ch
            if ch and not a.dry_run:
                f.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"规整 {len(files)} 个 trans 文件 / {tot_n} 条 / 改动 {tot_c} 条"
              + ("（dry-run，未写盘）" if a.dry_run else ""))
        return 0

    if not a.bilingual:
        ap.error("需要 bilingual 路径或 --work")
    d = json.loads(Path(a.bilingual).read_text(encoding="utf-8-sig"))
    blocks = d.get("blocks") or d.get("items") or []
    ch = process_blocks(blocks)
    print(f"规整 {len(blocks)} 块 / 改动 {ch} 块" + ("（dry-run，未写盘）" if a.dry_run else ""))
    if not a.dry_run:
        out = a.out or a.bilingual
        Path(out).write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
