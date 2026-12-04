#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""scan_library.py —— 全库盘点「可开工」的文献（只读）。

为什么需要它：scan_todo.py 只能看一个分类，而实际要凑一批（10 篇）时，
候选散落在多个分类里，且「有没有 PDF」「多少页」「翻过没有」三件事要一次问清。
逐条目问 Local API 会超时（本机每请求约 3 秒），所以直接读 zotero.sqlite（只读、immutable）。

判定「已双语化」（任一命中即跳过）：
  1. 工作区 <root>/<key>/ 下有 *双语*.pdf 或 *中英对照*.pdf
  2. Zotero 子附件标题/文件名含 双语 / 中英对照 / bilingual
  3. 条目下有笔记，正文含 中英对照 / 双语 PDF

用法：
  python scripts/scan_library.py                        # 全部候选，按页数升序
  python scripts/scan_library.py --limit 12             # 只取前 12 篇
  python scripts/scan_library.py --max-pages 25         # 排除超长文献（默认 40）
  python scripts/scan_library.py --json out.json        # 机器可读
  python scripts/scan_library.py --plan 10              # 直接生成 10 篇的批次计划
"""
import argparse
import glob
import json
import os
import re
import sqlite3
import sys

DEFAULT_DB = r"C:\Users\zengf\Zotero\zotero.sqlite"
DEFAULT_STORAGE = r"C:\Users\zengf\Zotero\storage"
DEFAULT_ROOT = r"C:\Users\zengf\Desktop\zoterofanyi\zotero-translate"
BILINGUAL_HINTS = ("双语", "中英对照", "中英對照", "bilingual")
NOTE_HINTS = ("中英对照", "中英對照", "双语 PDF", "雙語 PDF")
HAN = re.compile(r"[\u4e00-\u9fff]")
SKIP_TYPES = ("attachment", "note", "annotation")


def connect(db):
    return sqlite3.connect("file:%s?mode=ro&immutable=1" % db.replace("\\", "/"), uri=True)


def field_map(cur):
    """itemID -> {fieldName: value}，一次拉全，避免 N+1 查询。"""
    rows = cur.execute(
        "select id.itemID, f.fieldName, idv.value from itemData id "
        "join fields f on f.fieldID=id.fieldID "
        "join itemDataValues idv on idv.valueID=id.valueID"
    ).fetchall()
    out = {}
    for iid, name, val in rows:
        out.setdefault(iid, {})[name] = val
    return out


def attachment_paths(cur, storage):
    """itemID -> [(attKey, absPath, title)]，只保留磁盘上真实存在的文件。"""
    rows = cur.execute(
        "select ia.parentItemID, i.key, ia.path, ia.contentType from itemAttachments ia "
        "join items i on i.itemID=ia.itemID where ia.parentItemID is not null and ia.path is not null"
    ).fetchall()
    out = {}
    for pid, akey, path, ctype in rows:
        p = path
        if p.startswith("storage:"):
            p = os.path.join(storage, akey, p[8:])
        if not os.path.exists(p):
            continue
        out.setdefault(pid, []).append((akey, p, ctype or ""))
    return out


def notes_by_parent(cur):
    rows = cur.execute(
        "select parentItemID, note from itemNotes where parentItemID is not null"
    ).fetchall()
    out = {}
    for pid, note in rows:
        out.setdefault(pid, []).append(note or "")
    return out


def collection_map(cur):
    rows = cur.execute(
        "select ci.itemID, c.key, c.collectionName from collectionItems ci "
        "join collections c on c.collectionID=ci.collectionID"
    ).fetchall()
    out = {}
    for iid, ckey, cname in rows:
        out.setdefault(iid, []).append((ckey, cname))
    return out


def has_bilingual(cur, iid, key, atts, notes, root):
    for pat in ("*双语*.pdf", "*中英对照*.pdf", "*中英對照*.pdf", "*bilingual*.pdf"):
        if glob.glob(os.path.join(root, key, pat)):
            return "workspace"
    for _akey, _p, _c in atts:
        name = os.path.basename(_p).lower()
        if any(h in name for h in BILINGUAL_HINTS):
            return "attachment"
    for n in notes:
        if any(h in n for h in NOTE_HINTS):
            return "note"
    return ""


def page_count(path):
    try:
        import pymupdf
        d = pymupdf.open(path)
        n = d.page_count
        d.close()
        return n
    except Exception:
        return 0


def scan(db, storage, root, max_pages=40, include_cjk=False):
    con = connect(db)
    cur = con.cursor()
    fields = field_map(cur)
    atts = attachment_paths(cur, storage)
    notes = notes_by_parent(cur)
    cols = collection_map(cur)
    types = dict(cur.execute("select itemID, typeName from items i join itemTypes t on t.itemTypeID=i.itemTypeID"))

    out = []
    for iid, f in fields.items():
        tname = types.get(iid, "")
        if tname in SKIP_TYPES:
            continue
        title = (f.get("title") or "").strip()
        if not title:
            continue
        if not include_cjk and HAN.search(title):
            continue
        key = cur.execute("select key from items where itemID=?", (iid,)).fetchone()[0]
        pdfs = [a for a in atts.get(iid, []) if a[1].lower().endswith(".pdf")]
        if not pdfs:
            continue
        if max_pages:
            # 取最大那个 PDF 当主文件（有些条目挂了补充材料）
            pdfs.sort(key=lambda a: os.path.getsize(a[1]), reverse=True)
            n = page_count(pdfs[0][1])
            if n and n > max_pages:
                continue
        else:
            n = 0
        mark = has_bilingual(cur, iid, key, atts.get(iid, []), notes.get(iid, []), root)
        if mark:
            continue
        out.append({
            "key": key,
            "title": title,
            "year": (f.get("date") or "")[:4],
            "journal": (f.get("publicationTitle") or f.get("bookTitle") or "")[:40],
            "doi": f.get("DOI") or "",
            "pages": n,
            "mb": round(os.path.getsize(pdfs[0][1]) / 1e6, 2) if pdfs else 0,
            "pdf": pdfs[0][1],
            "collections": ["%s(%s)" % (n2, k2) for k2, n2 in cols.get(iid, [])],
            "type": tname,
        })
    con.close()
    out.sort(key=lambda r: (r["pages"] or 999, r["key"]))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--storage", default=DEFAULT_STORAGE)
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--max-pages", type=int, default=40)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--plan", type=int, default=0, help="生成 N 篇的批次计划（json）")
    ap.add_argument("--include-cjk", action="store_true", help="连中文标题条目一起列")
    ap.add_argument("--json", default="")
    a = ap.parse_args()

    if not os.path.exists(a.db):
        sys.exit("找不到 zotero.sqlite：%s" % a.db)
    rows = scan(a.db, a.storage, a.root, a.max_pages, a.include_cjk)
    if a.limit:
        rows = rows[:a.limit]

    print("%-10s %4s %5s %-30s %-46s %s" % ("key", "year", "pages", "journal", "title", "collections"))
    for r in rows:
        print("%-10s %4s %5s %-30s %-46s %s" % (
            r["key"], r["year"], r["pages"] or "?", r["journal"][:30],
            r["title"][:46], ",".join(r["collections"])[:40]))
    print("\n候选 %d 篇，合计 %d 页" % (len(rows), sum(r["pages"] or 0 for r in rows)))

    payload = {"candidates": rows, "total": len(rows), "pages": sum(r["pages"] or 0 for r in rows)}
    if a.plan:
        pick = rows[:a.plan]
        payload["plan"] = [{"key": r["key"], "pages": r["pages"], "pdf": r["pdf"]} for r in pick]
        print("计划 %d 篇 / %d 页：%s" % (len(pick), sum(r["pages"] or 0 for r in pick),
                                     " ".join(r["key"] for r in pick)))
    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)) or ".", exist_ok=True)
        with open(a.json, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print("写入 %s" % a.json)


if __name__ == "__main__":
    main()
