#!/usr/bin/env python3
"""zotero_api.py — Zotero 挂回工具（Zotero 10 官方 Local API 优先，标准库零依赖）。

为什么又写一个：旧挂回依赖两个都不可靠的通道——
  * `~/.dsh/mcp/zotero_mcp.py` 直接写 sqlite，前提是「Zotero 未运行」，一开软件就锁库；
  * `zotero_bridge` 插件注册 /dsh/bridge，但 Zotero 7+ 会主动禁用「自己出现在 profile
    目录里」的插件，且 strict_max_version 一越界（如升到 Zotero 10）就被 appDisabled。
  Zotero 10 起提供了官方本地写 API（localhost:23119/api/），读无需认证、写只需用户在
  设置里勾选「允许其他应用与本机 Zotero 通信」+ 首次写入点一次授权，官方维护、升级不破。

写路径（按可用性自动降级）：
  1. Local API（Zotero 10+，Zotero 开着也能写）—— 首选，本工具主路径。
  2. sqlite 直写（Zotero 未运行时）—— 兜底。
  3. 旧 bridge 插件（若用户已装且生效）—— 兼容旧环境。

Local API 写授权流程（官方 v3/local_api）：
  * 先 GET /api/ 读 Zotero-Server-ID 头（写请求必须带，缺失返回 428）。
  * POST /api/local/authorize {appName} → Zotero 弹「Allow / Always Allow / Deny」，
    批准后返回 {key, remember}；Always Allow 的 key 可复用，否则一次性（写一次耗一个）。
  * 每次写带 Zotero-API-Key: <key>；收到 401 就再 authorize 一次。
  * 替换已有附件 = 三阶段上传（If-Match: <旧md5> 触发替换）：
      ① POST /users/0/items/<key>/file?md5=&filename=&filesize=&mtime= + If-Match → 得 uploadKey
      ② POST /api/local/uploads/<uploadKey> 传文件字节 → 201
      ③ POST /users/0/items/<key>/file?upload=<uploadKey> + If-Match → 204

用法：
  python scripts/zotero_api.py search "school context"
  python scripts/zotero_api.py item <KEY>
  python scripts/zotero_api.py attach <KEY> "<pdf路径>" --title "中英对照" [--replace]
  python scripts/zotero_api.py note <KEY> --title "翻译项目备注" --text-file note.md
  python scripts/zotero_api.py status           # 探测 Local API / sqlite / bridge 可用性
  python scripts/zotero_api.py authorize        # 手动触发一次写授权（Always Allow）
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ZOTERO_DIR = os.environ.get("ZOTERO_DIR") or os.path.join(os.path.expanduser("~"), "Zotero")
DB_PATH = os.path.join(ZOTERO_DIR, "zotero.sqlite")
STORAGE = os.path.join(ZOTERO_DIR, "storage")
LOCAL_API_BASE = "http://127.0.0.1:23119/api/"
BRIDGE_URL = "http://127.0.0.1:23119/dsh/bridge"
APP_NAME = "zoterofanyi"
KEYS = "23456789ABCDEFGHIJKLMNPQRSTUVWXYZ"
CONTENT_TYPES = {
    ".pdf": "application/pdf", ".epub": "application/epub+zip", ".html": "text/html",
    ".txt": "text/plain", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
}
TYPE_ATTACHMENT, TYPE_NOTE = 3, 28


class ZoteroError(Exception):
    pass


# ─────────────────────────────── Local API 底层 ───────────────────────────────
def _http(method, path, body=None, headers=None, timeout=20):
    """对 Local API 发请求。path 相对 LOCAL_API_BASE（不带开头的 /api/）。"""
    url = LOCAL_API_BASE + path.lstrip("/")
    data = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers = dict(headers or {})
            headers.setdefault("Content-Type", "application/json")
        else:
            data = body
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            hdrs = dict(r.headers)
            return r.status, hdrs, raw
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _server_id():
    """读 Zotero-Server-ID（写请求必须带）。返回 None 表示 Local API 未开启。"""
    status, hdrs, body = _http("GET", "/", timeout=5)
    if status == 403:
        return None, "Local API is not enabled"
    if status != 200:
        return None, "GET /api/ -> HTTP %d" % status
    return hdrs.get("Zotero-Server-ID"), None


def local_api_status():
    sid, err = _server_id()
    if err:
        return {"ok": False, "reason": err}
    return {"ok": True, "server_id": sid}


def _authorize_once(server_id):
    """POST /api/local/authorize 弹 Zotero 授权对话框，返回 (key, remember)。"""
    status, hdrs, body = _http(
        "POST", "local/authorize",
        body={"appName": APP_NAME},
        headers={"Zotero-Server-ID": server_id}, timeout=60)
    try:
        obj = json.loads(body.decode("utf-8"))
    except Exception:
        obj = {}
    if status == 200 and obj.get("key"):
        return obj["key"], bool(obj.get("remember"))
    if status == 403 and obj.get("denied"):
        raise ZoteroError("用户在 Zotero 对话框里拒绝了写授权（denied）")
    raise ZoteroError("授权失败：HTTP %d %s" % (status, obj.get("error") or body[:200]))


def _authorize():
    """授权并尽量复用：优先读持久化 key 文件（含 server_id），否则现场弹窗。"""
    sid, err = _server_id()
    if err:
        raise ZoteroError(err + "。请先到 Zotero 设置 → 高级 → 勾选「允许其他应用与本机 Zotero 通信」。")
    # 持久化 key（按 server_id 分区，避免换库后误用旧 key）
    keyfile = os.path.join(os.path.expanduser("~"), ".workbuddy", "zotero_local_key.json")
    cached = {}
    if os.path.isfile(keyfile):
        try:
            cached = json.load(open(keyfile, encoding="utf-8"))
        except Exception:
            cached = {}
    if cached.get("server_id") == sid and cached.get("key"):
        return sid, cached["key"]
    key, remember = _authorize_once(sid)
    if remember:
        os.makedirs(os.path.dirname(keyfile), exist_ok=True)
        json.dump({"server_id": sid, "key": key}, open(keyfile, "w", encoding="utf-8"))
    return sid, key


def _local_get(path, timeout=15):
    status, hdrs, body = _http("GET", path, timeout=timeout)
    if status != 200:
        raise ZoteroError("GET %s -> HTTP %d" % (path, status))
    return json.loads(body.decode("utf-8"))


def _local_write(method, path, server_id, key, body=None, retry=True, extra=None):
    headers = {"Zotero-Server-ID": server_id, "Zotero-API-Key": key}
    if extra:
        headers.update(extra)
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, hdrs, raw = _http(method, path, body=body, headers=headers)
    if status == 401 and retry:
        # 一次性 key 被消耗 → 重新授权一次再试
        key, _ = _authorize_once(server_id)
        headers["Zotero-API-Key"] = key
        status, hdrs, raw = _http(method, path, body=body, headers=headers)
    return status, hdrs, raw


def _item_version(item_key):
    """读条目当前 version（PATCH/DELETE 必带 If-Unmodified-Since-Version，否则 428）。"""
    it = _local_get("%s/items/%s?format=json" % (_lib_prefix(item_key), item_key))
    return (it.get("version") if isinstance(it, dict) else None), it


# ─────────────────────────────── sqlite 兜底（Zotero 未运行时）───────────────────────────────
def _rw(timeout=20):
    try:
        con = sqlite3.connect(DB_PATH, timeout=timeout, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("BEGIN IMMEDIATE")
        return con
    except sqlite3.OperationalError as e:
        raise ZoteroError("Zotero 资料库被占用（%s）。Zotero 正在运行，但 Local API 不可用，"
                          "请勾选 Local API 设置或退出 Zotero 后重试。" % e)


def _ro():
    """只读连接（Zotero 运行中也能读）。

    2026-12-04 修的根因：旧实现只 `shutil.copyfile(DB_PATH)`，**不带 `-wal`**。
    Zotero 10 的写操作先进 WAL，主库文件是旧的 → 新挂的附件/笔记在副本里根本不存在
    （表现是「刚挂上去，回读却说没挂上」，甚至误判群组库只读）。
    现在优先用 `file:...?mode=ro` URI 直连（只读不抢写锁，WAL 一并可见），
    直连失败才退回「主库 + -wal + -shm 三个文件一起复制」。
    """
    try:
        p = Path(DB_PATH).resolve().as_posix()
        con = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return con
    except sqlite3.Error:
        pass
    fd, path = tempfile.mkstemp(suffix=".sqlite", prefix="zot-")
    os.close(fd)
    for suffix in ("", "-wal", "-shm"):
        src = DB_PATH + suffix
        if os.path.isfile(src):
            shutil.copyfile(src, path + suffix)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def _new_key(con):
    while True:
        k = "".join(KEYS[int(uuid.uuid4().hex[i:i + 2], 16) % 32] for i in range(0, 16, 2))
        if not con.execute("SELECT 1 FROM items WHERE key=?", (k,)).fetchone():
            return k


def _item_by_key_sql(con, key):
    r = con.execute("SELECT * FROM items WHERE key=?", (key,)).fetchone()
    if not r:
        raise ZoteroError("item not found: %s" % key)
    return r


# ─────────────────────────────── 读：Local API 优先，sqlite 兜底 ───────────────────────────────
def search_items(query, limit=20):
    if local_api_status()["ok"]:
        try:
            out = _local_get("users/0/items?q=%s&limit=%d&format=json" %
                             (urllib.request.quote(query), limit))
            rows = []
            for it in out:
                d = it.get("data", {})
                rows.append({
                    "key": d.get("key"), "type": d.get("itemType"),
                    "title": d.get("title"), "doi": d.get("DOI"),
                    "date": d.get("date"),
                })
            rows = [r for r in rows if r["key"]]
            # `users/0/items` 只搜个人库；群组库的列表/搜索端点在本机返回空，
            # 所以「搜不到」不等于「库里没有」——退回 sqlite 全库搜（规则 95）。
            if rows:
                return rows
        except ZoteroError:
            pass
    # sqlite 兜底
    con = _ro()
    try:
        q = "%" + query + "%"
        rows = con.execute(
            "SELECT DISTINCT i.key, i.itemID FROM items i "
            "JOIN itemData d ON d.itemID=i.itemID "
            "JOIN itemDataValues v ON v.valueID=d.valueID "
            "WHERE v.value LIKE ? LIMIT ?", (q, limit * 3)).fetchall()
        out = []
        for r in rows:
            t = con.execute(
                "SELECT v.value FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
                "JOIN fields f ON f.fieldID=d.fieldID "
                "WHERE d.itemID=? AND f.fieldName='title'", (r["itemID"],)).fetchone()
            doi = con.execute(
                "SELECT v.value FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
                "JOIN fields f ON f.fieldID=d.fieldID "
                "WHERE d.itemID=? AND f.fieldName='DOI'", (r["itemID"],)).fetchone()
            out.append({"key": r["key"], "title": t["value"] if t else "",
                        "doi": doi["value"] if doi else ""})
        return out
    finally:
        con.close()


_LIB_MEMO = {}


def _lib_prefix(item_key):
    """条目所在库的 Local API 前缀：`users/0`（我的文库）或 `groups/<gid>`（群组文库）。

    为什么需要（2026-12-03 实测）：三篇验证里有两篇的条目在 libraryID=5 的**群组文库**，
    Local API 对群组条目只认 `/groups/<gid>/items/<key>`，一律用 `users/0` 会返回 404——
    表现是「条目元信息取不到、附件挂不上去」，而条目本身在 sqlite 里完全正常。
    群组映射从 groups 表读（libraryID → groupID）；读库失败时退回 users/0，不阻断主流程。
    """
    if item_key in _LIB_MEMO:
        return _LIB_MEMO[item_key]
    prefix = "users/0"
    try:
        con = _ro()
        try:
            r = con.execute(
                "SELECT i.libraryID AS lib, g.groupID AS gid FROM items i "
                "LEFT JOIN groups g ON g.libraryID = i.libraryID WHERE i.key=?",
                (item_key,)).fetchone()
        finally:
            con.close()
        if r and r["gid"]:
            prefix = "groups/%s" % r["gid"]
    except Exception:
        pass
    _LIB_MEMO[item_key] = prefix
    return prefix


def _children_sql(item_key):
    """从 sqlite（只读）取子项：附件 + 笔记。

    为什么需要（2026-12-04 实测）：Local API 的**列表类端点对群组文库返回空数组**
    （`groups/<gid>/items`、`.../children` 都是 `[]`），但**单个条目 GET 正常**。
    如果只信 `children`，群组库刚挂好的附件会被判「没挂上」，进而重复挂一遍。
    """
    out = []
    con = _ro()
    try:
        r = con.execute("SELECT itemID FROM items WHERE key=?", (item_key,)).fetchone()
        if not r:
            return out
        pid = r["itemID"]
        # 注意：Zotero 10 的 itemAttachments **没有 filename / md5 列**，
        # 文件名取自 `path`（`storage:xxx.pdf`），散列在 `storageHash`。
        # 早期按 Web API 的字段名写 SQL，每次都抛 no such column，被 except 吞成空清单。
        for row in con.execute(
                "SELECT i.itemID, i.key, i.dateAdded, a.contentType, a.path, a.storageHash, a.linkMode "
                "FROM items i JOIN itemAttachments a ON a.itemID=i.itemID "
                "WHERE a.parentItemID=?", (pid,)):
            fn = (row["path"] or "")
            if ":" in fn:
                fn = fn.split(":", 1)[1]
            fn = os.path.basename(fn)
            t = con.execute(
                "SELECT v.value FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
                "JOIN fields f ON f.fieldID=d.fieldID "
                "WHERE d.itemID=? AND f.fieldName='title'", (row["itemID"],)).fetchone()
            out.append({"data": {"key": row["key"], "itemType": "attachment",
                                 "contentType": row["contentType"],
                                 "filename": fn, "title": (t["value"] if t else fn),
                                 "md5": row["storageHash"], "linkMode": row["linkMode"],
                                 "dateAdded": row["dateAdded"]}})
        for row in con.execute(
                "SELECT i.key, n.title FROM itemNotes n JOIN items i ON i.itemID=n.itemID "
                "WHERE n.parentItemID=?", (pid,)):
            out.append({"data": {"key": row["key"], "itemType": "note",
                                 "title": row["title"]}})
    finally:
        con.close()
    return out


def children_of(item_key):
    """子项清单：Local API 优先，返回空（群组库列表端点已知返回 []）时退回 sqlite。"""
    try:
        got = _local_get("%s/items/%s/children?format=json" % (_lib_prefix(item_key), item_key))
        if isinstance(got, list) and got:
            return got
    except ZoteroError:
        pass
    try:
        return _children_sql(item_key)
    except Exception:
        return []


def _get_item_local(key):
    """通过 Local API 取条目（含附件/笔记清单）。"""
    lib = _lib_prefix(key)
    it = _local_get("%s/items/%s?format=json" % (lib, key))
    return it, children_of(key)


def get_item(key):
    if local_api_status()["ok"]:
        try:
            it, children = _get_item_local(key)
            d = it.get("data", {})
            out = {"key": key, "type": d.get("itemType"), "title": d.get("title"),
                   "doi": d.get("DOI"), "date": d.get("date"), "fields": d,
                   "attachments": [], "notes": []}
            for c in children:
                cd = c.get("data", {})
                if cd.get("itemType") == "attachment":
                    out["attachments"].append({"key": cd.get("key"),
                                               "contentType": cd.get("contentType"),
                                               "filename": cd.get("filename"),
                                               "title": cd.get("title"),
                                               "md5": cd.get("md5"),
                                               "linkMode": cd.get("linkMode"),
                                               "dateAdded": cd.get("dateAdded")})
                elif cd.get("itemType") == "note":
                    out["notes"].append({"key": cd.get("key"), "title": cd.get("title")})
            return out
        except ZoteroError:
            pass
    # sqlite 兜底
    con = _ro()
    try:
        it = _item_by_key_sql(con, key)
        out = {"key": key, "type": "?", "fields": {}, "attachments": [], "notes": []}
        # 字段
        for r in con.execute(
                "SELECT f.fieldName, v.value FROM itemData d "
                "JOIN fields f ON f.fieldID=d.fieldID "
                "JOIN itemDataValues v ON v.valueID=d.valueID WHERE d.itemID=?",
                (it["itemID"],)):
            out["fields"][r["fieldName"]] = r["value"]
        out["title"] = out["fields"].get("title")
        out["doi"] = out["fields"].get("DOI")
        # 附件
        for r in con.execute(
                "SELECT i.key, a.contentType, a.path FROM itemAttachments a "
                "JOIN items i ON i.itemID=a.itemID WHERE a.parentItemID=?", (it["itemID"],)):
            out["attachments"].append({"key": r["key"], "contentType": r["contentType"],
                                       "filename": (r["path"] or "").split(":", 1)[-1]})
        # 笔记
        for r in con.execute(
                "SELECT i.key, n.title FROM itemNotes n JOIN items i ON i.itemID=n.itemID "
                "WHERE n.parentItemID=?", (it["itemID"],)):
            out["notes"].append({"key": r["key"], "title": r["title"]})
        return out
    finally:
        con.close()


# ─────────────────────────────── 写：Local API 优先 ───────────────────────────────
def attach_file(item_key, file_path, filename=None, title=None, replace=False):
    """挂回：Local API 优先，sqlite 兜底。"""
    if not os.path.isfile(file_path):
        raise ZoteroError("文件不存在：%s" % file_path)
    filename = filename or os.path.basename(file_path)

    # 1) Local API
    if local_api_status()["ok"]:
        return _attach_via_local_api(item_key, file_path, filename, title, replace)

    # 2) sqlite 直写（Zotero 未运行）—— 锁库时给出明确指引
    try:
        return _attach_via_sqlite(item_key, file_path, filename, title)
    except ZoteroError as e:
        raise ZoteroError(
            "%s\n\n无法写回 Zotero。两条路任选其一：\n"
            "  A) 到 Zotero 设置 → 高级 → 勾选「允许其他应用与本机 Zotero 通信」，"
            "再重跑本命令（会弹一次授权，选 Always Allow）。\n"
            "  B) 彻底退出 Zotero，再重跑本命令（走 sqlite 直写）。" % e)


def _first_success_key(obj):
    """Zotero 10 Local API 的批量写响应是 {"successful": {"0": {"key": ...}}}，
    而 Web API/旧版是 {"successful": [{"key": ...}]} 或直接是数组。
    早期只按列表取 [0]，遇到字典形态就抛「解析新附件 key 失败」——
    实际上附件 item 已经建好了，重跑又会建一个空壳，造成重复附件。
    """
    succ = None
    if isinstance(obj, dict):
        succ = obj.get("successful") or obj.get("success")
        if succ is None and obj.get("key"):
            return obj["key"]
    elif isinstance(obj, list):
        succ = obj
    if isinstance(succ, dict):
        for k in sorted(succ, key=lambda x: int(x) if str(x).isdigit() else 0):
            if isinstance(succ[k], dict) and succ[k].get("key"):
                return succ[k]["key"]
    elif isinstance(succ, list):
        for it in succ:
            if isinstance(it, dict) and it.get("key"):
                return it["key"]
    return None


def _attach_via_local_api(item_key, file_path, filename, title, replace):
    md5 = hashlib.md5(open(file_path, "rb").read()).hexdigest()
    fsize = os.path.getsize(file_path)
    mtime = int(os.path.getmtime(file_path) * 1000)
    sid, key = _authorize()

    # 定位目标附件（替换 / 空壳续传 / 完全相同则跳过）或决定新建
    target_key, old_md5 = None, None
    try:
        _, children = _get_item_local(item_key)
        for c in children:
            cd = c.get("data", {})
            if cd.get("itemType") == "attachment" and cd.get("filename") == filename:
                if replace:
                    target_key, old_md5 = cd.get("key"), cd.get("md5")
                    # 同名但内容不同 = 新一版成品 → 走替换（三阶段 If-Match），
                    # 而不是再建一个附件。不这样的话，每重跑一次 deliver 就多一份十几 MB 的旧版。
                elif not cd.get("md5"):
                    # 上次建了 attachment item 但上传没走完（例如响应解析失败）：
                    # 复用这个空壳继续上传，避免再建一个同名空附件。
                    target_key = cd.get("key")
                elif cd.get("md5") == md5:
                    # 同一个文件已经挂过（重跑 deliver）→ 直接跳过，保证幂等。
                    # 群组库的 children 列表曾经恒为 []，导致每重跑一次就多一份 14MB 副本。
                    return {"ok": True, "via": "local-api", "attachment_key": cd.get("key"),
                            "parent": item_key, "title": cd.get("title") or filename,
                            "skipped": "same-md5"}
                else:
                    # 同名、内容不同、且没显式 --replace：仍按「发布这一版」处理（替换）。
                    target_key, old_md5 = cd.get("key"), cd.get("md5")
                break
    except ZoteroError:
        pass
    replacing = bool(target_key and old_md5)

    attach_key = target_key
    if not target_key:
        # 新建 attachment item
        status, hdrs, raw = _local_write("POST", "%s/items" % _lib_prefix(item_key), sid, key,
                                         body=[{"itemType": "attachment",
                                                "parentItem": item_key,
                                                "linkMode": "imported_file",
                                                "title": (title or filename),
                                                "contentType": CONTENT_TYPES.get(
                                                    os.path.splitext(filename)[1].lower(),
                                                    "application/octet-stream"),
                                                "filename": filename}])
        if status not in (200, 204):
            raise ZoteroError("建附件失败 HTTP %d：%s" % (status, raw[:300]))
        try:
            attach_key = _first_success_key(json.loads(raw.decode("utf-8")))
        except Exception:
            attach_key = None
        if not attach_key:
            raise ZoteroError("解析新附件 key 失败：%s" % raw[:300])

    # 阶段①：POST /file 拿 uploadKey（参数在 form body，不是 query string，否则 Zotero 10 返回裸 500）
    import urllib.parse as _up
    form1 = _up.urlencode({"md5": md5, "filename": filename, "filesize": fsize,
                           "mtime": mtime}).encode("utf-8")
    hdr1 = {"Zotero-Server-ID": sid, "Zotero-API-Key": key,
            "If-Match" if replacing else "If-None-Match": old_md5 if replacing else "*",
            "Content-Type": "application/x-www-form-urlencoded"}
    status, hdrs, raw = _http("POST", "%s/items/%s/file" % (_lib_prefix(item_key), attach_key),
                              body=form1, headers=hdr1)
    if status == 401:
        key, _ = _authorize_once(sid)
        hdr1["Zotero-API-Key"] = key
        status, hdrs, raw = _http("POST", "%s/items/%s/file" % (_lib_prefix(item_key), attach_key),
                                  body=form1, headers=hdr1)
    if status != 200:
        raise ZoteroError("阶段①授权上传失败 HTTP %d：%s" % (status, raw[:300]))
    auth = json.loads(raw.decode("utf-8"))
    if auth.get("exists") == 1:
        return {"ok": True, "via": "local-api", "attachment_key": attach_key,
                "parent": item_key, "title": title or filename, "skipped": "exists"}

    # 阶段②：上传字节
    up_url = auth["url"]
    if up_url.startswith("/"):
        up_url = "http://127.0.0.1:23119" + up_url
    data = open(file_path, "rb").read()
    req = urllib.request.Request(up_url, data=data,
                                 headers={"Content-Type": "application/octet-stream"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            if r.status != 201:
                raise ZoteroError("阶段②上传失败 HTTP %d" % r.status)
    except urllib.error.HTTPError as e:
        raise ZoteroError("阶段②上传失败 HTTP %d：%s" % (e.code, e.read()[:300]))

    # 阶段③：登记 uploadKey（upload 参数同样放 form body）
    form3 = _up.urlencode({"upload": auth["uploadKey"]}).encode("utf-8")
    hdr3 = {"Zotero-Server-ID": sid, "Zotero-API-Key": key,
            "If-Match" if replacing else "If-None-Match": old_md5 if replacing else "*",
            "Content-Type": "application/x-www-form-urlencoded"}
    status, hdrs, raw = _http("POST", "%s/items/%s/file" % (_lib_prefix(item_key), attach_key),
                              body=form3, headers=hdr3)
    if status not in (200, 204):
        raise ZoteroError("阶段③登记失败 HTTP %d：%s" % (status, raw[:300]))
    return {"ok": True, "via": "local-api", "attachment_key": attach_key,
            "parent": item_key, "title": title or filename, "replaced": replacing}


def _attach_via_sqlite(item_key, file_path, filename, title):
    ext = os.path.splitext(file_path)[1].lower()
    con = _rw()
    try:
        parent = _item_by_key_sql(con, item_key)
        # 幂等：同名同大小 → 跳过
        for r in con.execute(
                "SELECT i.key FROM itemAttachments a JOIN items i ON i.itemID=a.itemID "
                "WHERE a.parentItemID=? AND a.path=?", (parent["itemID"], "storage:" + filename)):
            disk = os.path.join(STORAGE, r["key"], filename)
            if os.path.exists(disk) and os.path.getsize(disk) == os.path.getsize(file_path):
                con.execute("ROLLBACK")
                return {"ok": True, "skipped": "已存在同名同大小附件", "attachment_key": r["key"],
                        "parent": item_key}
        key = _new_key(con)
        item_id = con.execute("INSERT INTO items (itemTypeID, libraryID, key, dateAdded, dateModified, "
                              "clientDateModified, clientDateAdded) VALUES (?,?,?,?,?,?,?)",
                              (TYPE_ATTACHMENT, parent["libraryID"], key,
                               int(time.time() * 1000), int(time.time() * 1000),
                               int(time.time() * 1000), int(time.time() * 1000))).lastrowid
        dest_dir = os.path.join(STORAGE, key)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, filename)
        shutil.copyfile(file_path, dest)
        md5 = hashlib.md5(open(dest, "rb").read()).hexdigest()
        mtime = int(os.path.getmtime(dest) * 1000)
        con.execute(
            "INSERT INTO itemAttachments (itemID, parentItemID, linkMode, contentType, charsetID, path, "
            "syncState, storageModTime, storageHash) VALUES (?,?,0,?,NULL,?,0,?,?)",
            (item_id, parent["itemID"], CONTENT_TYPES.get(ext, "application/octet-stream"),
             "storage:" + filename, mtime, md5))
        title = (title or filename).strip()
        fid = con.execute("SELECT fieldID FROM fields WHERE fieldName='title'").fetchone()
        if title and fid:
            con.execute("INSERT OR IGNORE INTO itemDataValues (value) VALUES (?)", (title,))
            vid = con.execute("SELECT valueID FROM itemDataValues WHERE value=?", (title,)).fetchone()[0]
            con.execute("INSERT OR REPLACE INTO itemData (itemID, fieldID, valueID) VALUES (?,?,?)",
                        (item_id, fid["fieldID"], vid))
        con.execute("COMMIT")
        return {"ok": True, "attachment_key": key, "parent": item_key, "file": dest,
                "title": title}
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        con.close()


def note_heading(note_html):
    """从笔记正文取首个 h1/h2 当标题（Zotero note 没有 title 字段，只能从正文认）。"""
    m = re.search(r"<h[12][^>]*>(.*?)</h[12]>", note_html or "", re.S)
    return re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else ""


def prune_same_heading_notes(item_key, headings):
    """删掉父条目下「正文首标题命中 headings」的旧笔记，返回被删 key 列表。

    为什么需要（v2.48，Ch11 重交实测）：note 没有 --replace，每重交一次就多一条同名笔记，
    三次重交堆了 3 条，页面数/修订数各写各的，Zotero 里互相矛盾。

    **闸门：标题必须含章节号（ch04 / ch11 这类）才允许按它删**。2026-12-12 实测事故：
    ch04–ch10 的备注标题都叫「Field et al., 2012 中英对照说明」，按标题删会一次干掉 7 条
    别的章节的笔记。没有章节号的通用标题一律不删——宁可留重复，不可误删。
    """
    want = set()
    for h in headings:
        h = (h or "").strip()
        if h and re.search(r"ch\s*\d+", h, re.I):
            want.add(h)
    if not want:
        return []
    out = []
    try:
        kids = children_of(item_key)
    except ZoteroError:
        return []
    for c in kids:
        d = c.get("data") or c
        if d.get("itemType") != "note":
            continue
        if note_heading(d.get("note")) in want:
            try:
                delete_item(d.get("key"))
                out.append(d.get("key"))
            except ZoteroError:
                pass
    return out


def create_note(item_key, title, text):
    """建笔记：Local API 优先，sqlite 兜底。"""
    if local_api_status()["ok"]:
        sid, key = _authorize()
        # Zotero 10 Local API 的 note 类型**没有 title 字段**：传了会返回 HTTP 200
        # 但 body 里是 failed: "'extra' is not a valid field for type 'note'"，
        # 早期只看状态码就返回 ok:true，笔记其实一条都没建。笔记标题由正文首行决定，
        # 故把 title 作为第一行 # 标题并进 markdown（已有标题时不重复添加）。
        md = text or ""
        if title and not md.lstrip().startswith("# "):
            md = "# %s\n\n%s" % (title, md)
        note_html = _wrap_note(_md_to_html(md))
        body = [{"itemType": "note", "parentItem": item_key, "note": note_html}]
        status, hdrs, raw = _local_write("POST", "%s/items" % _lib_prefix(item_key), sid, key, body=body)
        if status not in (200, 204):
            raise ZoteroError("建笔记失败 HTTP %d：%s" % (status, raw[:300]))
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            obj = {}
        failed = obj.get("failed") if isinstance(obj, dict) else None
        if failed:
            raise ZoteroError("建笔记被 Zotero 拒绝：%s"
                              % json.dumps(failed, ensure_ascii=False)[:300])
        nk = _first_success_key(obj)
        return {"ok": True, "via": "local-api", "note_key": nk, "parent": item_key,
                "title": title}
    try:
        con = _rw()
    except ZoteroError as e:
        raise ZoteroError(
            "%s\n\n无法写回 Zotero。两条路任选其一：\n"
            "  A) 到 Zotero 设置 → 高级 → 勾选「允许其他应用与本机 Zotero 通信」，"
            "再重跑本命令（会弹一次授权，选 Always Allow）。\n"
            "  B) 彻底退出 Zotero，再重跑本命令（走 sqlite 直写）。" % e)
    try:
        parent = _item_by_key_sql(con, item_key)
        key = _new_key(con)
        item_id = con.execute("INSERT INTO items (itemTypeID, libraryID, key, dateAdded, dateModified, "
                              "clientDateModified, clientDateAdded) VALUES (?,?,?,?,?,?,?)",
                              (TYPE_NOTE, parent["libraryID"], key,
                               int(time.time() * 1000), int(time.time() * 1000),
                               int(time.time() * 1000), int(time.time() * 1000))).lastrowid
        con.execute("INSERT INTO itemNotes (itemID, parentItemID, note, title) VALUES (?,?,?,?)",
                    (item_id, parent["itemID"], _wrap_note(_md_to_html(text)), title or ""))
        con.execute("COMMIT")
        return {"ok": True, "note_key": key, "parent": item_key, "title": title}
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        con.close()


def delete_item(item_key, version=None):
    """删除条目（附件 / 笔记 / 普通条目均可）。增删改查的「删」。

    Zotero 10 的 DELETE 必须带 `If-Unmodified-Since-Version`，缺了返回 **428**
    （早期误当成「权限不足 / 群组库只读」，其实是没带版本头）。
    """
    if not local_api_status()["ok"]:
        raise ZoteroError("删除需要 Zotero 正在运行且已开启 Local API（不做 sqlite 直删，避免误删）")
    sid, key = _authorize()
    if version is None:
        version, _ = _item_version(item_key)
    if version is None:
        raise ZoteroError("取不到条目 version，无法安全删除：%s" % item_key)
    status, _hdrs, raw = _local_write(
        "DELETE", "%s/items/%s" % (_lib_prefix(item_key), item_key), sid, key, body=None,
        extra={"If-Unmodified-Since-Version": str(version)})
    if status not in (200, 204):
        raise ZoteroError("删除失败 HTTP %d：%s" % (status, raw[:300]))
    return {"ok": True, "via": "local-api", "deleted": item_key, "library": _lib_prefix(item_key)}


def update_item(item_key, fields=None, tags=None, version=None):
    """更新条目字段（增删改查的「改」）。PATCH 需要版本头，否则 428。

    fields 例：`{"title": "新标题"}`；tags 传字符串列表（整体替换）。
    """
    if not local_api_status()["ok"]:
        raise ZoteroError("更新需要 Zotero 正在运行且已开启 Local API")
    sid, key = _authorize()
    if version is None:
        version, _ = _item_version(item_key)
    payload = dict(fields or {})
    if tags is not None:
        payload["tags"] = [{"tag": t} for t in tags if t]
    if not payload:
        raise ZoteroError("没有要更新的字段")
    status, _hdrs, raw = _local_write(
        "PATCH", "%s/items/%s" % (_lib_prefix(item_key), item_key), sid, key, body=payload,
        extra={"If-Unmodified-Since-Version": str(version)})
    if status not in (200, 204):
        raise ZoteroError("更新失败 HTTP %d：%s" % (status, raw[:300]))
    return {"ok": True, "via": "local-api", "updated": item_key, "fields": list(payload)}


def verify_item(item_key):
    """回读门禁：附件有 title、storage 文件存在且非空、笔记有正文。

    只信「GET 成功」不够（规则 78）：要读到实际文件大小才算挂好。群组库的列表端点
    返回空数组，子项清单走 `children_of()`（API → sqlite 兜底）。
    """
    d = get_item(item_key)
    storage = os.path.join(os.path.dirname(_status()["db"]), "storage")
    atts, notes, problems = [], [], []
    for a in d.get("attachments") or []:
        fn = a.get("filename") or ""
        p = os.path.join(storage, a.get("key") or "", fn) if (a.get("key") and fn) else ""
        size = os.path.getsize(p) if p and os.path.isfile(p) else 0
        atts.append({"key": a.get("key"), "title": a.get("title"), "filename": fn,
                     "bytes": size})
        if not a.get("title"):
            problems.append("附件 %s 缺 title" % a.get("key"))
        # linked_url（网页快照 / PubMed entry）本来就没有本地文件，不算缺件（规则 100）
        if size <= 0 and str(a.get("linkMode") or "").startswith("imported"):
            problems.append("附件 %s 文件缺失或为空（%s）" % (a.get("key"), p or "无路径"))
    for n in d.get("notes") or []:
        try:
            full = _local_get("%s/items/%s?format=json" % (_lib_prefix(item_key), n["key"]))
            body = (full.get("data") or {}).get("note") or ""
        except ZoteroError:
            body = ""
        notes.append({"key": n.get("key"), "title": n.get("title"), "chars": len(body)})
        if len(body.strip()) < 20:
            problems.append("笔记 %s 正文为空" % n.get("key"))
    return {"ok": not problems, "key": item_key, "library": _lib_prefix(item_key),
            "title": d.get("title"), "attachments": atts, "notes": notes,
            "problems": problems}


def dedupe_item(item_key, apply=False):
    """清掉同一条目下**同名同类**的重复附件/笔记，每组只留最新一个。

    为什么会有重复（2026-12-04 实测）：群组库的 `.../children` 恒返回空数组，
    旧代码据此判断「没挂上」→ 每次重跑 deliver 都重新挂一份。DBY8C6LM 就这样堆了
    5 份 14MB 的双语 PDF + 5 条同标题笔记。`--replace` 也失效（找不到旧附件可比 md5）。
    """
    d = get_item(item_key)
    buckets, plan = {}, []
    for a in d.get("attachments") or []:
        buckets.setdefault(("att", a.get("filename") or a.get("key")), []).append(a)
    for n in d.get("notes") or []:
        buckets.setdefault(("note", n.get("title") or n.get("key")), []).append(n)
    for (kind, _label), rows in buckets.items():
        if len(rows) < 2:
            continue
        rows = sorted(rows, key=lambda r: (r.get("dateAdded") or "", r.get("key") or ""),
                      reverse=True)
        for r in rows[1:]:
            plan.append({"kind": kind, "key": r.get("key"),
                         "filename": r.get("filename"), "title": r.get("title")})
    out = {"key": item_key, "library": _lib_prefix(item_key), "duplicates": plan,
           "applied": []}
    if apply:
        for p in plan:
            try:
                delete_item(p["key"])
                out["applied"].append(p["key"])
            except ZoteroError as e:
                out.setdefault("errors", []).append("%s: %s" % (p["key"], e))
    return out


def selftest(item_key):
    """在该条目上跑一遍增→改→查→删（用的是临时笔记，跑完即删）。

    为什么要有：这几个动作各自都带一个必填头/体（数组体、`If-Unmodified-Since-Version`），
    缺了会伪装成「没有权限」。一条命令跑通四步，比读文档靠得住（规则 100）。
    """
    steps = []
    nk = None
    try:
        n = create_note(item_key, "__zotero_api_selftest__", "第一版")
        nk = n["note_key"]
        steps.append({"step": "create", "ok": True, "key": nk})
        u = update_item(nk, fields={"note": "<p>第二版</p>"})
        steps.append({"step": "update", "ok": u["ok"]})
        it = _local_get("%s/items/%s?format=json" % (_lib_prefix(item_key), nk))
        body = (it.get("data") or {}).get("note") or ""
        steps.append({"step": "read", "ok": "第二版" in body})
        d = delete_item(nk)
        steps.append({"step": "delete", "ok": d["ok"]})
        nk = None
        return {"ok": all(s["ok"] for s in steps), "key": item_key,
                "library": _lib_prefix(item_key), "steps": steps}
    except ZoteroError as e:
        return {"ok": False, "key": item_key, "library": _lib_prefix(item_key),
                "steps": steps, "error": str(e)}
    finally:
        if nk:
            try:
                delete_item(nk)
            except ZoteroError:
                pass


def tidy_item(item_key, pdf_path="", title="", apply=True):
    """一条命令把条目收拾干净：去重 → 用工作区成品覆盖同名附件 → 回读。

    用法场景：同一个条目被重复 deliver 过（每次重渲染字节不同，旧代码会再挂一份），
    或者群组库 `children` 返回空导致「挂了看不见」而反复重挂。
    """
    out = {"key": item_key, "library": _lib_prefix(item_key)}
    out["dedupe"] = dedupe_item(item_key, apply=apply)
    if pdf_path and os.path.isfile(pdf_path):
        keep_title = title
        if not keep_title:
            for a in (get_item(item_key).get("attachments") or []):
                if a.get("filename") == os.path.basename(pdf_path) and a.get("title"):
                    keep_title = a["title"]
                    break
        try:
            out["attach"] = attach_file(item_key, pdf_path, title=keep_title, replace=True)
        except ZoteroError as e:
            out["attach"] = {"ok": False, "error": str(e)}
    out["verify"] = verify_item(item_key)
    return out


def _wrap_note(body):
    return '<div class="zotero-note znv1">%s</div>' % body


def _md_to_html(md):
    """够用的 Markdown 子集（同 zotero_mcp.py）。"""
    lines = (md or "").replace("\r\n", "\n").split("\n")
    out, i = [], 0
    def esc(s):
        s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
        return s
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if not s:
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            def cells(line):
                return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            head = cells(s)
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(cells(lines[i])); i += 1
            out.append("<table><thead><tr>" + "".join("<th>%s</th>" % esc(c) for c in head) +
                       "</tr></thead><tbody>" + "".join("<tr>" + "".join("<td>%s</td>" % esc(c) for c in r) +
                                                        "</tr>" for r in rows) + "</tbody></table>")
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            lvl = min(len(m.group(1)) + 1, 6)
            out.append("<h%d>%s</h%d>" % (lvl, esc(m.group(2)), lvl)); i += 1; continue
        if s.startswith(("- ", "* ", "• ")):
            items = []
            while i < len(lines) and lines[i].strip().startswith(("- ", "* ", "• ")):
                items.append("<li>%s</li>" % esc(lines[i].strip()[2:].strip())); i += 1
            out.append("<ul>%s</ul>" % "".join(items)); continue
        out.append("<p>%s</p>" % esc(s)); i += 1
    return "\n".join(out)


# ─────────────────────────────── CLI ───────────────────────────────
def _status():
    la = local_api_status()
    sql_ok = os.path.isfile(DB_PATH)
    br = {"ok": False}
    try:
        import urllib.request as _u
        req = _u.Request(BRIDGE_URL, data=json.dumps({"op": "ping"}).encode(),
                         headers={"Content-Type": "application/json"}, method="POST")
        with _u.urlopen(req, timeout=3) as r:
            br = {"ok": True, "resp": r.read().decode()[:200]}
    except Exception as e:
        br = {"ok": False, "error": str(e)[:120]}
    return {"local_api": la, "sqlite_exists": sql_ok, "bridge": br,
            "db": DB_PATH}


def main():
    ap = argparse.ArgumentParser(description="Zotero 挂回（Local API 优先）")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("status")
    sub.add_parser("authorize")
    p = sub.add_parser("search"); p.add_argument("query"); p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("item"); p.add_argument("key")
    p = sub.add_parser("attach"); p.add_argument("key"); p.add_argument("file")
    p.add_argument("--title"); p.add_argument("--filename"); p.add_argument("--replace", action="store_true")
    p = sub.add_parser("note"); p.add_argument("key"); p.add_argument("--title"); p.add_argument("--text-file")
    p.add_argument("--replace", action="store_true", help="先删同名（正文首标题）旧笔记再建")
    p = sub.add_parser("children"); p.add_argument("key")
    p = sub.add_parser("verify"); p.add_argument("key")
    p = sub.add_parser("delete"); p.add_argument("key")
    p = sub.add_parser("dedupe"); p.add_argument("key"); p.add_argument("--apply", action="store_true")
    p = sub.add_parser("selftest"); p.add_argument("key")
    p = sub.add_parser("tidy"); p.add_argument("key")
    p.add_argument("--pdf", default=""); p.add_argument("--title", default="")
    p = sub.add_parser("update"); p.add_argument("key")
    p.add_argument("--field", action="append", default=[], metavar="NAME=VALUE",
                   help="要改的字段，可重复，如 --field title=新标题")
    p.add_argument("--tag", action="append", default=[], help="整组替换标签，可重复")

    a = ap.parse_args()
    try:
        if a.cmd == "status":
            print(json.dumps(_status(), ensure_ascii=False, indent=2)); return 0
        if a.cmd == "authorize":
            sid, key = _authorize()
            print(json.dumps({"ok": True, "server_id": sid, "key_len": len(key)}, ensure_ascii=False, indent=2))
            return 0
        if a.cmd == "search":
            print(json.dumps(search_items(a.query, a.limit), ensure_ascii=False, indent=2)); return 0
        if a.cmd == "item":
            print(json.dumps(get_item(a.key), ensure_ascii=False, indent=2)); return 0
        if a.cmd == "attach":
            print(json.dumps(attach_file(a.key, a.file, a.filename, a.title, a.replace),
                             ensure_ascii=False, indent=2)); return 0
        if a.cmd == "note":
            body = open(a.text_file, encoding="utf-8").read() if a.text_file else sys.stdin.read()
            pruned = []
            if a.replace:
                # 笔记的实际标题是正文首个 # 行；只按 --title 匹配会永远匹配不上。
                h1 = next((ln[2:].strip() for ln in (body or "").splitlines()
                           if ln.startswith("# ")), "")
                pruned = prune_same_heading_notes(a.key, [a.title or "", h1])
            r = create_note(a.key, a.title or "", body)
            if pruned:
                r["pruned"] = pruned
            print(json.dumps(r, ensure_ascii=False, indent=2)); return 0
        if a.cmd == "children":
            print(json.dumps(children_of(a.key), ensure_ascii=False, indent=2)); return 0
        if a.cmd == "verify":
            r = verify_item(a.key)
            print(json.dumps(r, ensure_ascii=False, indent=2)); return 0 if r["ok"] else 1
        if a.cmd == "delete":
            print(json.dumps(delete_item(a.key), ensure_ascii=False, indent=2)); return 0
        if a.cmd == "tidy":
            print(json.dumps(tidy_item(a.key, a.pdf, a.title), ensure_ascii=False, indent=2)); return 0
        if a.cmd == "selftest":
            r = selftest(a.key)
            print(json.dumps(r, ensure_ascii=False, indent=2)); return 0 if r["ok"] else 1
        if a.cmd == "dedupe":
            print(json.dumps(dedupe_item(a.key, apply=a.apply), ensure_ascii=False, indent=2)); return 0
        if a.cmd == "update":
            fields = {}
            for kv in a.field:
                if "=" not in kv:
                    raise ZoteroError("--field 需要 NAME=VALUE：%s" % kv)
                k, v = kv.split("=", 1)
                fields[k.strip()] = v
            print(json.dumps(update_item(a.key, fields=fields,
                                         tags=(a.tag if a.tag else None)),
                             ensure_ascii=False, indent=2)); return 0
    except ZoteroError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        return 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
