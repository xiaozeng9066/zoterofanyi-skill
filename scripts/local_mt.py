#!/usr/bin/env python3
"""本地 MT 驱动：用本机 Ollama（默认 Hy-MT3 7B）产出 trans_NNN.json。

定位：替换"一卡一子代理"的**翻译**环节，不触碰 en、不改流水线其余阶段。
输出与子代理产物完全同构（{"items":[{"id","zh"}]}），check/deliver 可原样接管。

适用前提与边界（实测结论，勿跳过）：
  * 省的是**云端 token 与主会话上下文**，不是钱（一章省 ¥0.1 量级）；
  * 术语必须强注入（术语表放在 prompt 末尾 + 明令禁止同义词），否则遵守率会掉到 70% 以下；
  * 小模型会**静默漏条**与**术语静默替换**，因此必须配 mt_health.py 体检 + 云端全量审校；
  * 8GB 显存上 num_ctx 超过 8192 有 OOM 风险（llama-server 会以 exit 5 退出）。

用法：
  python local_mt.py --chunk work/chunks/chunk_001.json --work .
  python local_mt.py --all --work . --batch 4
  python local_mt.py --all --work . --suffix _local   # 与子代理产物并存以便 A/B
"""
import argparse, glob, json, re, sys, time, urllib.error, urllib.request
from pathlib import Path

SYS = (
    "你是学术文献英译中译者，读者是中文专业读者。规则：\n"
    "1) 只输出译文：不要解释、不要复述原文、不要加译者注、不要用引号包住整句译文。\n"
    "2) 原样保留 ^{N} 上标、$...$ 公式、代码、函数名、变量名、包名、数字与统计符号。\n"
    "3) 术语表里出现的英文，译文必须使用给定中文，**禁止换成任何同义词或近义表达**；"
    "表里没有的才用本领域通行译名。人名、机构名、软件包名、函数名保留英文原样。\n"
    "4) heading / title / 图表 caption 同样要译，保留原编号（如 3.2.、FIGURE 3.1 → 图 3.1）。\n"
    "5) 标记 no_translate=true 的项（纯代码、纯输出、纯数字），zh 原样等于 en。\n"
    "6) 输入每一项都必须出现在输出里，一项都不能省；很短、很像标签、或者只是数字的项也要给出。\n"
    "7) 原文的否定（not / cannot / without / never / no）与限定（may / might / suggests / appears）"
    "必须在译文里保留，不得加强成断言。\n"
    "输出必须是 JSON 对象：{\"items\":[{\"id\":\"原id\",\"zh\":\"译文\"}]}，"
    "条数、顺序、id 与输入严格一致，不要加 markdown 代码块。\n"
    "自检后再输出：输出 items 的数量必须等于输入 items 的数量。"
)


def load_guide_terms(p: Path):
    terms = []
    if not p or not Path(p).is_file():
        return terms
    for line in Path(p).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^-\s*(.+?)\s*->\s*(.+?)\s*$", line.strip())
        if m:
            en, zh = m.group(1).strip(), m.group(2).strip()
            if en and zh and en.lower() != zh.lower():
                terms.append((en, zh))
    return terms


def relevant_terms(terms, text, cap=60):
    low = text.lower()
    hit = [(en, zh) for en, zh in terms
           if re.search(r"(?<![A-Za-z])" + re.escape(en.lower()) + r"(?![A-Za-z])", low)]
    hit.sort(key=lambda p: -len(p[0]))   # 长术语优先，避免 predictor 覆盖 predictor variable
    return hit[:cap]


def ollama(payload, model, temp=0.1, num_predict=2048, num_ctx=8192,
           timeout=1800, fmt="json", keep_alive="30m"):
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": SYS},
                     {"role": "user", "content": payload}],
        "stream": False,
        "format": fmt,
        "keep_alive": keep_alive,
        "options": {"temperature": temp, "num_predict": num_predict, "num_ctx": num_ctx},
    }).encode()
    req = urllib.request.Request("http://127.0.0.1:11434/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            d = json.loads(f.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from None
    return d["message"]["content"], time.time() - t0, d


def parse_items(raw):
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"```\s*$", "", s).strip()
    obj = json.loads(s)
    items = obj.get("items") or obj.get("translations") or [] if isinstance(obj, dict) else obj
    out = {}
    for x in items:
        if isinstance(x, dict) and x.get("id") is not None:
            out[str(x["id"])] = (x.get("zh") or "").strip()
    return out


def translate_batch(batch, terms, model, retries=2, num_ctx=8192):
    head = ""
    if terms:
        head = ("【术语对照表 · 必须逐条使用，禁止替换成同义词】\n"
                + "\n".join(f"{e} = {z}" for e, z in terms) + "\n\n")
    payload = {"items": [{"id": b["id"], "kind": b.get("kind"),
                          "no_translate": bool(b.get("no_translate")), "en": b.get("en", "")}
                         for b in batch]}
    txt = head + "【待译条目】\n" + json.dumps(payload, ensure_ascii=False) \
        + "\n\n输出前自查：上面术语表里的每个英文，译文是否都用了等号右边的写法。"
    last = ""
    for attempt in range(retries + 1):
        try:
            raw, dt, meta = ollama(txt, model, temp=0.1 if attempt == 0 else 0.0, num_ctx=num_ctx)
        except RuntimeError as e:
            last = str(e)
            time.sleep(2)
            continue
        try:
            return parse_items(raw), dt, meta, None
        except Exception as e:
            last = f"{type(e).__name__}: {e} | head={raw[:150]!r}"
    return {}, 0.0, {}, last


# 纯 R 代码：必须原样照抄。本地模型会把代码里的标识符也译掉
# （实测 randomInterceptSurgeryQoL -> randomInterceptS 手术 QoL），那会让代码彻底失效。
PURE_CODE = re.compile(
    r"(^|\n)\s*>"
    r"|<-"
    r"|install\.packages|library\(|require\(|setwd\(|read\.delim|read\.csv"
)
CODE_MARK = re.compile(
    r"(^|\n)\s*>|<-|install\.packages|library\(|require\(|"
    r"\b(?:lm|gls|lme|nlme|lmer|glmer|anova|summary|update|logLik|confint|ranef|fixef|poly|"
    r"corAR1|ggplot|qplot)\("
)


def is_pure_code(en):
    """只有「确实是代码」的块才照抄：R 赋值 / install / library / 控制台输入。
    R 输出的标签是应该翻译的（Fixed effects: -> 固定效应：），不在其列。

    v2.44（Ch11 实测）：**「代码 + 说明」混排块不能整块钉回**。本章 p32-5 原文是
    `n<-c(9,8,13) then we can approximate the standard deviations ...`，整块照抄等于整句漏译。
    所以先剔掉代码行、数剩下的自然语言词：≥12 个实词就判混排，交给模型译（代码由 qa 的数字/标识符校验兜）。
    """
    en = en or ""
    if not PURE_CODE.search(en):
        return False
    prose = 0
    for line in en.splitlines():
        s = line.strip()
        if not s or s.startswith((">", "+")) or "<-" in s:
            continue
        t = re.sub(r"[A-Za-z_][\w.]*\s*[\(\[]", " ", s)   # 去掉函数调用名
        prose += len(re.findall(r"[A-Za-z]{2,}", t))
    if prose >= 12:
        return False
    # 有一句以上真正的散文词就不算纯代码（防止"正文里提到 lm()"被照抄）
    return len(re.findall(r"[A-Za-z]{2,}", en)) < 60


def pass_code(items_in, zh_map):
    """把纯代码块的译文钉回原文，返回被钉回的 id 列表。"""
    fixed = []
    for b in items_in:
        if is_pure_code(b.get("en")) and zh_map.get(b["id"]) != b.get("en"):
            zh_map[b["id"]] = b.get("en", "")
            fixed.append(b["id"])
    return fixed


def run_chunk(chunk_path, guide, out_path, model, batch_size, num_ctx=8192, verbose=True):
    d = json.loads(Path(chunk_path).read_text(encoding="utf-8"))
    items = d["items"]
    terms_all = load_guide_terms(Path(guide)) if guide else []
    zh, t_tot, n_tok, fails = {}, 0.0, 0, []

    batches, cur, curlen = [], [], 0
    for b in items:
        L = len(b.get("en") or "")
        if cur and (len(cur) >= batch_size or curlen + L > 2200):
            batches.append(cur)
            cur, curlen = [], 0
        cur.append(b)
        curlen += L
    if cur:
        batches.append(cur)

    for bi, batch in enumerate(batches, 1):
        text = "\n".join(x.get("en") or "" for x in batch)
        got, dt, meta, err = translate_batch(batch, relevant_terms(terms_all, text), model,
                                            num_ctx=num_ctx)
        t_tot += dt
        n_tok += meta.get("eval_count", 0) + meta.get("prompt_eval_count", 0)
        if err:
            fails.append(f"batch{bi} {err}")
            got = {}
        lack = [b for b in batch if not str(got.get(b["id"], "")).strip()]
        if lack:
            fails.append(f"batch{bi} 漏 {len(lack)} 条 -> 逐条补 {[b['id'] for b in lack]}")
            for b in lack:
                g1, d1, m1, e1 = translate_batch([b], relevant_terms(terms_all, b.get("en") or ""),
                                                 model, num_ctx=num_ctx)
                t_tot += d1
                n_tok += m1.get("eval_count", 0) + m1.get("prompt_eval_count", 0)
                if g1 and str(g1.get(b["id"], "")).strip():
                    got.update(g1)
                else:
                    fails.append(f"{b['id']} 单条仍失败 {e1}")
        zh.update(got)
        if verbose:
            print(f"  batch {bi}/{len(batches)}  {len(batch)} 条  {dt:.0f}s  got={len(got)}", flush=True)

    missing = []
    for b in items:
        if b.get("no_translate"):
            zh[b["id"]] = b.get("en", "")
        elif not zh.get(b["id"], "").strip():
            missing.append(b["id"])
            zh[b["id"]] = b.get("en", "")   # 兜底占位并记账，绝不静默丢段

    code_fixed = pass_code(items, zh)

    out = {"items": [{"id": b["id"], "zh": zh[b["id"]]} for b in items]}
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"chunk": Path(chunk_path).name, "items": len(items), "batch": len(batches),
            "sec": round(t_tot, 1), "tokens_local": n_tok, "code_pinned": len(code_fixed),
            "missing": missing, "fails": fails, "out": str(out_path)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunk")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--work", default=".")
    ap.add_argument("--guide", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--suffix", default="")
    ap.add_argument("--model", default="hy-mt3:7b")
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--fix-code", action="store_true",
                    help="不翻译，只把已有 trans_*.json 里的纯代码块钉回原文")
    a = ap.parse_args()

    if a.fix_code:
        work = Path(a.work)
        n = 0
        for c in sorted(glob.glob(str(work / "chunks" / "chunk_[0-9]*.json"))):
            stem = Path(c).stem.replace("chunk_", "trans_") + a.suffix
            tp = Path(c).with_name(stem + ".json")
            if not tp.is_file():
                continue
            src = json.loads(Path(c).read_text(encoding="utf-8"))
            d = json.loads(tp.read_text(encoding="utf-8"))
            zh_map = {x["id"]: x.get("zh", "") for x in d.get("items") or []}
            fixed = pass_code(src["items"], zh_map)
            if fixed:
                d["items"] = [{"id": x["id"], "zh": zh_map[x["id"]]} for x in d["items"]]
                tp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
                n += len(fixed)
                print(f"  {tp.name}: 钉回 {len(fixed)} 条 {fixed[:6]}", flush=True)
        print(f"纯代码钉回合计 {n} 条")
        return 0

    if not a.all and not a.chunk:
        ap.error("需要 --chunk 或 --all")

    work = Path(a.work)
    guide = Path(a.guide) if a.guide else work / "chunks" / "TRANSLATION_GUIDE.md"
    reps = []
    if a.all:
        for c in sorted((work / "chunks").glob("chunk_[0-9]*.json")):
            out = c.with_name(c.stem.replace("chunk_", "trans_") + a.suffix + ".json")
            print(f"[{c.name}]", flush=True)
            reps.append(run_chunk(c, guide, out, a.model, a.batch, a.ctx))
    else:
        out = Path(a.out) if a.out else Path(a.chunk).with_name(
            Path(a.chunk).stem.replace("chunk_", "trans_") + a.suffix + ".json")
        reps.append(run_chunk(a.chunk, guide, out, a.model, a.batch, a.ctx))

    tot_s = sum(r["sec"] for r in reps)
    tot_t = sum(r["tokens_local"] for r in reps)
    miss = sum(len(r["missing"]) for r in reps)
    fi = sum(len(r["fails"]) for r in reps)
    print(f"\n== 合计 {len(reps)} 块 / {sum(r['items'] for r in reps)} 条 / {tot_s:.0f}s "
          f"/ 本机 {tot_t} tok / 缺译 {miss} / 异常 {fi}")
    print(json.dumps({"summary": {"chunks": len(reps), "items": sum(r["items"] for r in reps),
                                  "sec": round(tot_s, 1), "tokens_local": tot_t,
                                  "missing": miss, "anomalies": fi}, "detail": reps},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
