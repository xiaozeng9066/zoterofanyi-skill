#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""scan_todo.py —— 列出某个 Zotero 分类里「还没有中英对照版」的条目（只读）。

为什么要有这个脚本：每轮开工前都要「找一篇还没翻过的」，过去是在对话里翻收藏夹、
手工比对附件名，一次要花好几次往返（每次往返都要重发上下文）。这个脚本把
「分类 → 条目 → 子附件/笔记 → 是否已有双语版」一次查完，输出表格，人一眼就能挑。

判定「已有双语版」的规则（任一命中即认为已翻过）：
  1. 子附件标题或文件名含 双语 / 中英对照 / bilingual
  2. 条目下有笔记，正文含「中英对照 / 双语 PDF」
普通 PDF 附件不算。

实现要点：**一次分页拉全分类（含子项）再按 parentItem 归并**，
不要逐条目问 children —— 本机实测每请求约 3 秒，100 条逐个问会直接超时。

用法：
  python scripts/scan_todo.py --collection CMKF7FAY
  python scripts/scan_todo.py --collection CMKF7FAY --todo-only
  python scripts/scan_todo.py --collection CMKF7FAY --json reports/todo.json
"""
import argparse
import json
import sys
import time
import urllib.parse
import urllib.request

BASE = "http://localhost:23119/api/users/0"
BILINGUAL_HINTS = ("双语", "中英对照", "中英對照", "bilingual")
NOTE_HINTS = ("中英对照", "中英對照", "双语 PDF", "雙語 PDF")


def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"Zotero-API-Version": "3"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def all_items(ckey, cap=1000):
    """分页拉全分类下的所有对象（顶层条目 + 子附件 + 笔记）。"""
    out, start = [], 0
    while start < cap:
        q = urllib.parse.urlencode({"limit": 100, "start": start})
        batch = get("%s/collections/%s/items?%s" % (BASE, ckey, q))
        if not batch:
            break
        out.extend(batch)
        start += len(batch)
        if len(batch) < 100:
            break
        time.sleep(0.1)
    return out


def strip_tags(html):
    buf, skip = [], False
    for ch in html or "":
        if ch == "<":
            skip = True
        elif ch == ">":
            skip = False
        elif not skip:
            buf.append(ch)
    return "".join(buf)


def build(ckey):
    objs = all_items(ckey)
    by_parent = {}
    tops = []
    for o in objs:
        d = o.get("data", {})
        if d.get("itemType") == "note" and d.get("parentItem"):
            by_parent.setdefault(d["parentItem"], []).append(d)
        elif d.get("itemType") == "attachment" and d.get("parentItem"):
            by_parent.setdefault(d["parentItem"], []).append(d)
        elif not d.get("parentItem"):
            tops.append(d)

    rows = []
    for d in tops:
        if d.get("itemType") in ("note", "attachment"):
            continue
        kids = by_parent.get(d["key"], [])
        pdfs, has_bi, has_note = [], False, False
        for k in kids:
            if k.get("itemType") == "note":
                txt = strip_tags(k.get("note"))
                if any(h in txt for h in NOTE_HINTS):
                    has_note = True
                continue
            title = k.get("title") or ""
            fname = k.get("filename") or ""
            if k.get("contentType") == "application/pdf" or fname.lower().endswith(".pdf"):
                pdfs.append(title or fname)
                if any(h in (title + fname).lower() for h in BILINGUAL_HINTS):
                    has_bi = True
        rows.append({
            "key": d.get("key"),
            "type": d.get("itemType"),
            "year": (d.get("date") or "")[:4],
            "title": (d.get("title") or "").strip(),
            "authors": "; ".join((c.get("lastName") or c.get("name") or "")
                                 for c in d.get("creators", [])[:3]),
            "publication": d.get("publicationTitle") or d.get("bookTitle") or "",
            "numPages": d.get("numPages") or "",
            "doi": d.get("DOI") or "",
            "pdfs": pdfs,
            "bilingual": has_bi or has_note,
            "via": "attachment" if has_bi else ("note" if has_note else ""),
        })
    rows.sort(key=lambda r: (r["bilingual"], r["year"], r["title"]))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--collection", required=True, help="Zotero 分类 key")
    ap.add_argument("--todo-only", action="store_true")
    ap.add_argument("--json", help="完整结构写到该文件")
    a = ap.parse_args()

    try:
        rows = build(a.collection)
    except Exception as e:
        print("无法访问 Zotero Local API：%s" % e)
        print("请确认 Zotero 已启动，且 设置 → 高级 里允许其他应用访问。")
        return 2
    if not rows:
        print("分类 %s 下没有条目（或 key 不对）。" % a.collection)
        return 1

    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)

    todo = [r for r in rows if not r["bilingual"]]
    print("分类 %s：共 %d 条，已翻 %d 条，待翻 %d 条"
          % (a.collection, len(rows), len(rows) - len(todo), len(todo)))
    print("-" * 104)
    for r in (todo if a.todo_only else rows):
        flag = "OK" if r["bilingual"] else "--"
        print("%-9s %-5s %-4s %-5s %s" % (r["key"], r["year"], r["numPages"] or "?",
                                          flag, r["title"][:72]))
        pdfs = " | ".join(p[:50] for p in r["pdfs"]) if r["pdfs"] else "（无 PDF 附件）"
        print("%-9s %-5s %-4s %-5s   PDF: %s" % ("", "", "", "", pdfs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
