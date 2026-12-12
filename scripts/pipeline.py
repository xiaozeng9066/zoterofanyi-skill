#!/usr/bin/env python3
"""pipeline.py —— zoterofanyi 一键编排：把 16 个脚本收成 3 条命令。

为什么要有它
------------
流水线原本是一步一个脚本，每步都要停下来看输出、再决定下一步。
在对话式 Agent 里，这等于每步一次模型往返——一篇论文 40+ 次，既慢又费 token，
而且每次往返都要把上下文重新读一遍。真正需要模型智能的只有两件事：**翻译、审校**。
其余（抽取 / 装配 / 标记 / 门禁 / 合并 / 索引 / 排版）全是确定性文件处理，
应该由一个本地进程一口气跑完，几秒钟，零模型调用。

三个阶段
--------
  prepare  源 PDF → Gate 1 通过 → 译前分块 + 翻译指南        （纯本地，0 token）
  check    合并译文 → QA → 规则检查 → 审校分块 + 必查清单    （纯本地，0 token）
  finish   应用修订 → 脚注索引 → Gate 2 → 生成并校验 PDF     （纯本地，0 token）

典型用法
--------
  python pipeline.py prepare --work <论文工作区> --pdf <src.pdf>
  #   派 N 个翻译子代理，各读 work/chunks/chunk_NNN.json + TRANSLATION_GUIDE.md
  #   写出 work/chunks/trans_NNN.json
  python pipeline.py check   --work <论文工作区>
  #   派 M 个审校子代理，各读 work/review/review_NNN.json + CHECK_FINDINGS.md
  #   写出 work/fixes/fix_NNN.json
  python pipeline.py finish  --work <论文工作区> --out-pdf <成品.pdf> --label "Flamme et al., 2020"

任何一步失败都以非零码退出并把该步输出尾部打印出来，不会静默跳过。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
PY = sys.executable

# ── 阶段计时：把真实 wall-clock 写进 <work>/reports/timings.json（度量闭环用）──
def _timings_path(work):
    return Path(work) / "reports" / "timings.json"


def _read_timings(work):
    p = _timings_path(work)
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _write_timings(work, data):
    p = _timings_path(work)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class StageTimer:
    """在某个 pipeline 命令内记录各子阶段耗时，退出时累积进 timings.json。"""

    def __init__(self, work, stage):
        self.work = Path(work)
        self.stage = stage  # prepare / check / finish
        self.start = time.time()
        self.marks = []

    def mark(self, label):
        self.marks.append((label, time.time() - self.start))

    def done(self):
        dur = time.time() - self.start
        data = _read_timings(self.work)
        # 阶段累计（同名阶段取最近一次）
        data[self.stage] = round(dur, 2)
        data[self.stage + "_detail"] = [[l, round(t, 2)] for l, t in self.marks]
        data["_updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write_timings(self.work, data)
        return dur


# ────────────────────────────── 基础设施 ──────────────────────────────
def sh(cmd, needed=True, tail=0, env=None):
    """跑一个子进程；needed=True 时失败即中止。"""
    cmd = [str(c) for c in cmd]
    print("  $ " + " ".join(cmd))
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    if tail and out:
        for line in out.splitlines()[-tail:]:
            print("    " + line)
    if p.returncode != 0 and needed:
        print("\n[FAIL] 退出码 %d\n%s\n" % (p.returncode, out[-3000:]))
        raise SystemExit(p.returncode)
    return p.returncode, out


def load_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def blocks_of(path):
    d = load_json(path, {})
    if isinstance(d, dict):
        return d.get("blocks") or []
    return d or []


def gate(path):
    """读 preflight 报告，返回 (BLOCK 数, WARN 数, issues)。"""
    d = load_json(path, {}) or {}
    counts = d.get("counts") or {}
    blk = counts.get("BLOCK")
    warn = counts.get("WARN")
    issues = d.get("issues") or []
    if blk is None:  # 兼容无 counts 的旧格式
        blk = sum(1 for x in issues if str(x.get("level", "")).upper() == "BLOCK")
        warn = sum(1 for x in issues if str(x.get("level", "")).upper() == "WARN")
    return int(blk or 0), int(warn or 0), issues


def print_issues(issues, limit=40):
    for x in issues[:limit]:
        lv = str(x.get("level", "")).upper()
        if lv not in ("BLOCK", "FAIL", "WARN"):
            continue
        print("    [%s] %s %s | %s" % (lv, x.get("code") or x.get("check") or x.get("rule") or "",
                                      x.get("id", ""), str(x.get("msg") or x.get("message") or "")[:160]))


def write_guide(work, meta_path):
    """生成译前指南：本篇术语表 + 历史词级纠正 + 整句错误模式 + 硬规则。"""
    gm = load_json(meta_path, {}) or {}
    gl = gm.get("glossary") or []
    tf_all = load_json(SKILL / "tm" / "term_fixes.json", {}) or {}
    ep = load_json(SKILL / "tm" / "error_patterns.json", {}) or {}
    title = gm.get("title_en") or "本文"
    # 规则 83：① 只注入 build_memory.mark() 判为可注入的条目；
    # ② 本篇术语表优先于跨篇记忆——历史改法与本篇术语表撞车时，听术语表的。
    # 跨词切片（「由 → 以」「分类 → 项」）写成「必须遵守」会把正常句子改成病句；
    # 「似然 → 可能性」「dB → 分贝」这类也只在一篇的某个语境下成立，不能全局套用。
    gl_zh = set()
    for row in gl:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            gl_zh.add(str(row[1]))
        elif isinstance(row, dict):
            gl_zh.add(str(row.get("zh") or ""))
    gl_zh.discard("")

    def clash(w):
        w = str(w or "")
        if not w:
            return False
        return any(w == z or w in z or z in w for z in gl_zh)

    if isinstance(tf_all, list):
        tf, n_archived, n_clash = [], 0, 0
        for x in tf_all:
            if not x.get("inject", True):
                n_archived += 1
            elif clash(x.get("wrong")):
                n_clash += 1
            else:
                tf.append(x)
    else:
        tf, n_archived, n_clash = tf_all, 0, 0
    L = ["# 翻译指南 · %s" % title, "",
         "> 本文件由 pipeline.py 自动生成，含本篇术语表与历史审校记忆。逐条遵守。", "",
         "## 一、本篇术语表（严格统一，value 是最小可匹配词）", ""]
    for row in gl:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            L.append("- %s -> %s" % (row[0], row[1]))
        elif isinstance(row, dict):
            L.append("- %s -> %s" % (row.get("en") or row.get("term"), row.get("zh")))
    L += ["", "## 二、历史审校词级纠正（参考示例，不是全局替换规则）", "",
          "> 可用 %d 条（另有 %d 条跨词切片已留档、%d 条与本篇术语表冲突已让位，均不注入）。" %
          (len(tf), n_archived, n_clash),
          "> 这些是**其他论文**审校时把 A 改成 B 的实例，只在语境相同时参考；",
          "> 与本篇术语表冲突的以术语表为准；单位（dB / kHz）、统计术语（似然、置信区间）、",
          "> 机构缩写一律按本篇术语表或保留原文，**不得**照搬下面某一条去全局替换。", "",
          json.dumps(tf, ensure_ascii=False, indent=1), "",
          "## 三、历史整句错误模式（tm/error_patterns.json，避免重犯）", "",
          json.dumps(ep, ensure_ascii=False, indent=1), "",
          "## 四、硬性规则", "",
          "1. 学术级中文，不是机翻；句子完整、术语统一，按中文习惯重组长句，但不得增删信息。",
          "2. 保留上标编号 ^{1} ^{2} 25^{th} 原样；数字、百分比、单位、p 值、DOI 与原文完全一致。",
          "3. 参考文献区、表格/插图原图不译；标题、图注、表题、表注、正文段落须译。",
          "4. 机构名/期刊缩写/法规机构缩写按术语表或保留英文缩写。",
          "5. 不确定术语保留英文并加简短译者注，不硬造译名。",
          "6. 输出每个 item 的 id 原样，zh 为对应中文；不改动 en。",
          "7. 中文里汉字与阿拉伯数字之间留一个空格（如「增加 10.8 个百分点」）。", ""]
    out = Path(work) / "chunks" / "TRANSLATION_GUIDE.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    return out, len(gl)


def find_reportlab_python():
    """找一个能 import reportlab 的解释器。

    优先级：local_config.json 的 mineru_python（detect_env 探测，换机最稳）
    → 历史硬编码路径（旧机兼容）→ 当前 $PY。每条都先验证能 import reportlab。
    """
    cands = []
    try:
        cfg = json.loads((SKILL / "local_config.json").read_text(encoding="utf-8"))
        mp = cfg.get("mineru_python")
        if mp:
            cands.append(mp)
    except Exception:
        pass
    cands += [
        os.path.expanduser("~/.dsh/runtimes/mineru/venv310/Scripts/python.exe"),
        os.path.expanduser("~/.dsh/runtimes/mineru/venv/Scripts/python.exe"),
        PY,
    ]
    for c in cands:
        if not c or not os.path.isfile(c):
            continue
        try:
            subprocess.run([c, "-c", "import reportlab"], capture_output=True, timeout=30, check=True)
            return c
        except Exception:
            continue
    return None


def dedup_block_ids(path):
    """同一页有多个表格/图时，脚注会被各自从 1 编号 → 出现多个 `p5-fn1`。

    重复 id 的后果不是"多几条"而是**译文错配**：merge 按 id 写回，后一条拿到前一条的
    译文，于是 qa 报"原文数字未在译文中出现"（实测 MH5STNIG 30 条 FAIL 全由此而来）。
    必须在 emit 之前改名，让 chunk/trans/merge 全链路唯一。
    """
    doc = load_json(path, {}) or {}
    blocks = doc.get("blocks") or []
    seen, n = {}, 0
    for b in blocks:
        i = str(b.get("id") or "")
        if not i:
            continue
        seen[i] = seen.get(i, 0) + 1
        if seen[i] > 1:
            b["id"] = "%s-r%d" % (i, seen[i])
            n += 1
    if n:
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return n


# ────────────────────────────── prepare ──────────────────────────────
def cmd_prepare(a):
    W = Path(a.work).resolve()
    work, reports = W / "work", W / "reports"
    work.mkdir(parents=True, exist_ok=True)
    reports.mkdir(parents=True, exist_ok=True)
    timer = StageTimer(W, "prepare")
    pdf = Path(a.pdf).resolve() if a.pdf else W / "source.pdf"
    meta = Path(a.meta).resolve() if a.meta else work / "glossary_meta.json"
    if not pdf.is_file():
        raise SystemExit("源 PDF 不存在：%s" % pdf)
    # meta 缺失时自动生成草稿（标题/期刊/DOI/年份来自 Zotero 条目，术语来自跨篇基础底）。
    # 这一步以前是「读首页 → 抄元信息 → 手写 40 条术语」，十几次模型往返、全是确定性劳动。
    if not meta.is_file():
        print("[0/8] 自动生成 meta 草稿（autometa）")
        cmd = [PY, HERE / "autometa.py", "--work", W]
        if a.item_key:
            cmd += ["--item-key", a.item_key]
        sh(cmd, tail=20, needed=False)
    if not meta.is_file():
        raise SystemExit("缺少 meta（术语表/标题）：%s（autometa 也没生成出来）" % meta)

    # 模型名落盘：只有「派翻译子代理那一刻」的 Agent 知道当前模型，这里把它写进 work/model.txt，
    # 后续 usage_report.py 自动读取，换模型/换客户端不靠人记得传 --model（规则 79 的落地另一半）。
    if a.model:
        (work / "model.txt").write_text(a.model.strip() + "\n", encoding="utf-8")
        print("[model] 已记录本篇模型：%s" % a.model.strip())

    blocks = work / "blocks.json"
    regions = work / "regions.json"
    assets = work / "assets"
    fn = work / "footnotes.json"
    skel = work / "skeleton.json"
    skel_fn = work / "skeleton_fn.json"

    print("\n[1/8] MinerU 抽取")
    mids = list((work / "mineru").rglob("*_middle.json"))
    if mids and not a.force:
        print("  复用已有：%s" % mids[0])
        middle = mids[0]
    else:
        if a.no_mineru:
            raise SystemExit("没有 MinerU 输出且指定了 --no-mineru")
        sh([PY, HERE / "run_mineru.py", pdf, work / "mineru", "--lang", a.lang], tail=6)
        mids = list((work / "mineru").rglob("*_middle.json"))
        if not mids:
            raise SystemExit("MinerU 跑完但没找到 *_middle.json")
        middle = mids[0]

    print("\n[2/8] 结构化抽取（正文块 / 区域 / 裁图）")
    sh([PY, HERE / "extract_mineru.py", pdf, middle,
        "--out-blocks", blocks, "--out-regions", regions, "--assets", assets,
        "--dpi", a.dpi, "--text-source", a.text_source], tail=4)

    print("\n[3/8] 脚注抽取")
    sh([PY, HERE / "extract_footnotes.py", pdf, "--out", fn], tail=3)

    print("\n[4/8] 装配骨架")
    sh([PY, HERE / "assemble.py", blocks, regions, "--out", skel], tail=4)

    print("\n[5/8] 注入脚注 / 标记章节 / 套用元数据")
    sh([PY, HERE / "inject_footnotes.py", skel, fn, "--out", skel_fn], tail=3)
    sh([PY, HERE / "mark_sections.py", skel_fn, "--out", skel_fn], tail=3)
    sh([PY, HERE / "apply_meta.py", skel_fn, meta, "--out", skel_fn], tail=3)

    if a.layout_fix:
        print("\n[5b] 本篇版面修补：%s" % a.layout_fix)
        # 必须把骨架路径传进去：v2.37 之前不传，修补脚本只能靠自己所在目录猜，
        # 脚本放在 work/ 里（第 3 章）能用，收进 skill/scripts 后就「找不到 skeleton_fn.json」
        # 直接 error 退出（第 4–10 章实测，七章全部 exit 2）。
        sh([PY, Path(a.layout_fix).resolve(), work / "skeleton_fn.json"], tail=8)

    n_dup = dedup_block_ids(skel_fn)
    if n_dup:
        print("  [5b] 重复块 id 去重：%d 个（同页多表的脚注各自从 1 编号，不修会致译文错配）" % n_dup)

    print("\n[5c] 版面自检 + 通用安全修补（layout_probe，0 token）")
    sh([PY, HERE / "layout_probe.py", skel_fn, "--apply",
        "--report", reports / "layout_issues.json"], tail=14, needed=False)

    print("\n[6/8] 清洗 + Gate 1（skeleton）")
    sh([PY, HERE / "sanitize.py", skel_fn, "--report", reports / "sanitize.json"], tail=3)
    sh([PY, HERE / "preflight.py", skel_fn, "--stage", "skeleton",
        "--assets", assets, "--out", reports / "preflight_skeleton.json"], tail=4)
    blk, warn, issues = gate(reports / "preflight_skeleton.json")
    print("  Gate 1: BLOCK=%d WARN=%d" % (blk, warn))
    if blk:
        print_issues(issues)
        print("\n[STOP] Gate 1 未通过，先修版面再继续（不要带病翻译）。")
        return 2

    print("\n[7/8] 译前分块")
    chunks = work / "chunks"
    chunks.mkdir(parents=True, exist_ok=True)
    for old in chunks.glob("chunk_*.json"):
        old.unlink()
    sh([PY, HERE / "translate.py", "emit", skel_fn, "--outdir", chunks,
        "--chars", str(a.chars), "--cache", work / "cache.jsonl"], tail=4)

    print("\n[8/8] 生成翻译指南")
    gpath, ngl = write_guide(work, meta)

    chunk_files = sorted(chunks.glob("chunk_*.json"))
    n_items = 0
    n_chars = 0
    for cf in chunk_files:
        c = load_json(cf, {}) or {}
        items = c.get("items") or []
        n_items += len(items)
        n_chars += sum(len(x.get("en") or "") for x in items)

    print("\n" + "=" * 62)
    print("PREPARE 完成 — Gate 1 通过（0 BLOCK）")
    print("  骨架块数      : %d" % len(blocks_of(skel_fn)))
    print("  待译条目      : %d 条 / %d 英文行" % (n_items, n_chars))
    print("  分块          : %d 个（%s）" % (len(chunk_files), ", ".join(p.name for p in chunk_files)))
    print("  术语表        : %d 条" % ngl)
    print("  翻译指南      : %s" % gpath)
    timer.done()
    print("\n  下一步（必须一次派完，见规则 87）：")
    print("    在**同一条消息里**并行发出 %d 个翻译子代理（逐个发＝串行，慢 %d 倍）：" % (len(chunk_files), len(chunk_files)))
    for cf in chunk_files:
        print("      读 %s + %s/TRANSLATION_GUIDE.md → 写 %s/trans_%s.json"
              % (cf.name, chunks.name, chunks.name, cf.stem.split("_")[-1]))
    print("    全部写完后运行：pipeline.py check --work %s" % W)
    print("=" * 62)
    return 0


# ────────────────────────────── check ──────────────────────────────
def collect_level_items(obj, out):
    """把任意嵌套结构里带 level 的条目收集出来。"""
    if isinstance(obj, dict):
        lv = str(obj.get("level") or obj.get("severity") or "").upper()
        if lv in ("FAIL", "WARN", "BLOCK", "PASS", "INFO"):
            out.append(obj)
            return
        for v in obj.values():
            collect_level_items(v, out)
    elif isinstance(obj, list):
        for v in obj:
            collect_level_items(v, out)


def write_findings(work, qa_p, rules_p):
    q = load_json(qa_p, {}) or {}
    r = load_json(rules_p, {}) or {}
    # qa.py 的 issues 是 [level, msg] 数组对（不是对象），必须单独解析，
    # 否则整类线索会被静默丢掉——审校清单少一半，属于必须拦住的质量事故。
    groups = {}
    for res in q.get("results") or []:
        bid = res.get("id") or ""
        for iss in res.get("issues") or []:
            if isinstance(iss, (list, tuple)) and len(iss) >= 2:
                lv, msg = str(iss[0]).upper(), str(iss[1])
            elif isinstance(iss, dict):
                lv = str(iss.get("level") or iss.get("severity") or "").upper()
                msg = str(iss.get("msg") or iss.get("message") or "")
            else:
                lv, msg = "WARN", str(iss)
            if lv not in ("FAIL", "BLOCK", "WARN"):
                continue
            m = re.match(r"^([^:：]{1,24})[:：]", msg)
            ck = m.group(1).strip() if m else "qa"
            groups.setdefault((lv, ck), []).append((bid, msg[:220]))

    rule_items = []
    for f in r.get("findings") or []:
        lv = str(f.get("level") or "").upper()
        if lv in ("FAIL", "BLOCK", "WARN"):
            rule_items.append((lv, f.get("rule") or f.get("check") or "rule",
                               f.get("id") or "",
                               str(f.get("msg") or f.get("message") or f.get("evidence") or "")[:220]))

    n_fail = sum(len(v) for k, v in groups.items() if k[0] in ("FAIL", "BLOCK"))
    n_warn = sum(len(v) for k, v in groups.items() if k[0] == "WARN")
    # 与 qa.py 自报的计数交叉校验，避免解析口径变化再次静默丢条目
    expect_f, expect_w = q.get("fail"), q.get("warn")
    if isinstance(expect_f, int) and isinstance(expect_w, int) and (expect_f, expect_w) != (n_fail, n_warn):
        print("  [!] qa 计数不一致：自报 FAIL %s / WARN %s，实际解析 %d / %d（已按解析结果生成清单）"
              % (expect_f, expect_w, n_fail, n_warn))

    L = ["# 二遍审校必查清单", "",
         "> 由 pipeline.py 从 qa.py / rules_check.py 实测结果自动生成。",
         "> 清单内每条必须逐条处理：能修的给 fix；确认属误报的也要在回复里点名说明。", ""]
    L.append("## 一、qa.py 命中（FAIL %d / WARN %d）" % (n_fail, n_warn))
    L.append("")
    for (lv, ck), items in sorted(groups.items()):
        L.append("### [%s] %s —— %d 条" % (lv, ck, len(items)))
        for bid, msg in items[:60]:
            L.append("- %s : %s" % (bid, msg))
        L.append("")
    L += ["## 二、rules_check.py 命中（%d 条）" % len(rule_items), ""]
    n_rule = 0
    for lv, ck, bid, msg in rule_items:
        L.append("- [%s %s] %s | %s" % (lv, ck, bid, msg))
        n_rule += 1
    if not n_rule:
        L.append("- （无）")
    L += ["", "## 三、审校重点（除清单外还要通读全块）", "",
          "1. 术语统一：以 TRANSLATION_GUIDE.md 第一节术语表为准。",
          "2. 因果词：原文是相关/预测/一致表述时，译文不得出现「导致/造成/使得」。",
          "3. 比较级：原文 less/more/higher/lower than，译文必须体现比较。",
          "4. 数字一致：数字、百分比、单位、p 值、DOI 必须与原文一致；不得凭空新增。",
          "5. 上标 ^{1} ^{2} 原样保留；汉字与数字间留一个空格。",
          "6. 段末无终止标点的 WARN 多为作者行/单位行/跨页续句，属原文形态则不改。",
          "7. 机构名、期刊名、单位符号（dB/kHz 等）保留英文属正常，不算漏译。",
          "8. 英文数词转阿拉伯数字（Four -> 4）属正常，不算凭空新增数字。",
          "9. 只做最小必要修改，不要整段重写（除非确实错得离谱）；不改 en。", ""]
    out = Path(work) / "review" / "CHECK_FINDINGS.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    n_fail = sum(len(v) for k, v in groups.items() if k[0] in ("FAIL", "BLOCK"))
    n_warn = sum(len(v) for k, v in groups.items() if k[0] == "WARN")
    return out, n_fail, n_warn, n_rule


def write_packets(work, meta_path, qa_p, rules_p, health_p=None):
    """为每个审校分块生成**单文件**审校包：条目 + 本块 findngs + 本块用到的术语。

    为什么：以前一个审校子代理要读 3 个文件（review_NNN.json 14KB + 全篇 CHECK_FINDINGS.md
    + 13KB 翻译指南），多数内容与它这一块无关。实测一个审校 agent 因反复读文件跑到 12 次调用、
    50 万 input token。合成一个包后：1 次读、上下文体量减半、findings 不再跨块干扰。

    health_p：local MT 路线必传。小模型的整条漏译、术语静默替换、长度异常在云端审校眼里
    「读得通」，必须由 mt_health.py 单独检出后并进 findings，否则审校会漏。
    """
    review = Path(work) / "review"
    gm = load_json(meta_path, {}) or {}
    gl = []
    for row in gm.get("glossary") or []:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            gl.append((str(row[0]), str(row[1])))
        elif isinstance(row, dict):
            gl.append((str(row.get("en") or ""), str(row.get("zh") or "")))

    q = load_json(qa_p, {}) or {}
    r = load_json(rules_p, {}) or {}
    by_id = {}
    for res in q.get("results") or []:
        bid = res.get("id") or ""
        for iss in res.get("issues") or []:
            if isinstance(iss, (list, tuple)) and len(iss) >= 2:
                lv, msg = str(iss[0]).upper(), str(iss[1])
            elif isinstance(iss, dict):
                lv, msg = str(iss.get("level") or "").upper(), str(iss.get("msg") or "")
            else:
                continue
            if lv in ("FAIL", "BLOCK", "WARN"):
                by_id.setdefault(bid, []).append("[%s] %s" % (lv, msg[:200]))
    for f in r.get("findings") or []:
        lv = str(f.get("level") or "").upper()
        if lv in ("FAIL", "BLOCK", "WARN"):
            bid = f.get("id") or ""
            by_id.setdefault(bid, []).append("[%s %s] %s" % (
                lv, f.get("rule") or "", str(f.get("msg") or f.get("evidence") or "")[:200]))

    if health_p and Path(health_p).is_file():
        h = load_json(health_p, {}) or {}
        for f in h.get("findings") or []:
            lv = str(f.get("level") or "").upper()
            if lv in ("FAIL", "BLOCK", "WARN"):
                bid = f.get("id") or ""
                by_id.setdefault(bid, []).append("[本地MT %s %s] %s" % (
                    lv, f.get("code") or "", str(f.get("msg") or "")[:200]))

    made = []
    for rp in sorted(review.glob("review_*.json")):
        items = (load_json(rp, {}) or {}).get("items") or []
        if not items:
            continue
        text = " ".join(str(i.get("en") or "") for i in items).lower()
        L = ["# 审校包 %s（%d 条）" % (rp.stem.replace("review_", "分块 "), len(items)), "",
             "> 逐条对照 EN 与 ZH，**只回需要改的片段**。输出写到：%s" %
             (Path(work) / "fixes" / rp.name.replace("review_", "fix_")), "",
             "> fix 格式：{\"fixes\":[{\"id\":\"块id\",\"edits\":[{\"find\":\"原文片段\",\"replace\":\"改后\","
             "\"reason\":\"一句理由\",\"severity\":\"high|mid|low\"}]}]}；find 必须在 zh 中**唯一出现**。", "",
             "> 硬规则：数字/百分比/单位/p 值/DOI 与原文完全一致；上标 ^{n} 原样；不改 en；"
             "不整段重写（除非错得离谱）；机构名与 dB/kHz 等保留英文属正常。", "",
             "> **不要报中英/中数之间的空格**：已由 `zh_normalize.py` 按规则统一（汉字与拉丁词、"
             "数字之间恒为一个半角空格）。这类修订纯属浪费审校预算（规则 115）。", ""]

        flagged = [(i, by_id.get(i.get("id") or "")) for i in items]
        flagged = [(i, f) for i, f in flagged if f]
        if flagged:
            L += ["## 一、机器检查在本块命中的问题（逐条处理，确认误报也要在 reason 里说明）", ""]
            for i, fs in flagged:
                L.append("### %s" % (i.get("id") or ""))
                for x in fs:
                    L.append("- %s" % x)
                L.append("")
        else:
            L += ["## 一、机器检查在本块无命中（仍需通读全块）", ""]

        used = []
        for en, zh in gl:
            if en and en.lower() in text:
                used.append("- %s -> %s" % (en, zh))
        if used:
            L += ["## 二、本块涉及的术语（以本节为准，已按篇内统一）", ""] + used[:80] + [""]

        L += ["## 三、待审条目", ""]
        for i in items:
            L.append("### id=%s  kind=%s" % (i.get("id") or "", i.get("kind") or ""))
            L.append("EN: %s" % str(i.get("en") or "").replace("\n", " "))
            L.append("ZH: %s" % str(i.get("zh") or "").replace("\n", " "))
            L.append("")
        pp = rp.with_suffix(".packet.md")
        pp.write_text("\n".join(L), encoding="utf-8")
        made.append(pp)
    return made


def _uncached_tasks(skel_fn, cache_path):
    """返回骨架里「缓存也覆盖不到」的任务 id 列表（空列表＝全部已缓存）。

    与 translate.py 的 emit 用同一套 key_of / tasks_of，避免两处口径漂移。
    """
    sys.path.insert(0, str(HERE))
    from translate import key_of, tasks_of          # noqa: WPS433
    doc = json.loads(Path(skel_fn).read_text(encoding="utf-8"))
    gv = (doc.get("meta", {}) or {}).get("glossary_version") or doc.get("glossary_version") or "v0"
    cache = {}
    cp = Path(cache_path)
    if cp.is_file():
        for line in cp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                cache[rec["key"]] = rec["zh"]
    out = []
    for it in doc.get("blocks", []):
        for task_id, _dst, text in tasks_of(it):
            if text.strip() and key_of(text, gv) not in cache:
                out.append(task_id)
    return out


def cmd_check(a):
    W = Path(a.work).resolve()
    work, reports = W / "work", W / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    timer = StageTimer(W, "check")
    skel_fn = work / "skeleton_fn.json"
    chunks = work / "chunks"
    trans = sorted(chunks.glob("trans_*.json"))
    need = sorted(chunks.glob("chunk_*.json"))
    if not need:
        # 全部条目命中缓存时 emit 会「待译 0 条 → 0 块」，这是**正常终态**（例如重跑一篇
        # 已经翻过的论文，或上一轮 cache.jsonl 已覆盖全文）。过去这里直接报「先跑 prepare」，
        # 逼人重译一遍，纯属浪费。只要缓存能覆盖全部待译文本，就跳过分块直接合并。
        unc = _uncached_tasks(skel_fn, work / "cache.jsonl")
        if unc:
            raise SystemExit("没有分块文件，且缓存只覆盖部分条目（缺 %d 条，例如 %s）；"
                             "先跑 prepare 重新分块。" % (len(unc), ", ".join(unc[:5])))
        print("[i] 全部条目命中缓存（cache.jsonl），无需新译文，直接合并。")
    if len(trans) < len(need):
        missing = [c.stem.replace("chunk_", "") for c in need
                   if not (chunks / ("trans_" + c.stem.replace("chunk_", "") + ".json")).is_file()]
        print("[!] 还有 %d 块没译：%s" % (len(missing), ", ".join(missing)))
        if not a.allow_partial:
            raise SystemExit("译文不全，拒绝合并（防止静默丢段）。")

    bil = work / "bilingual.json"

    print("\n[1/5] 合并译文")
    sh([PY, HERE / "translate.py", "merge", skel_fn, "--chunks", chunks,
        "--out", bil, "--cache", work / "cache.jsonl"], tail=4)

    # 合并后立刻做确定性规整：汉字与拉丁词/数字之间的空格是**纯规则**能定的部分，
    # 交给审校只会每块多一条无意义 WARN。DSUR ch11 实测：不规整时 477 处缺空格，
    # 审校花 133 条修订只修掉一部分，仍剩 261 处进成品（规则 115）。幂等，可重跑。
    if a.no_normalize:
        print("  · 跳过中文规整（--no-normalize）")
    else:
        print("  · 中文规整（中英/中数空格，纯规则）")
        sh([PY, HERE / "zh_normalize.py", bil], tail=2, needed=False)

    print("\n[2/5] QA")
    sh([PY, HERE / "qa.py", bil, "--out", reports / "qa.json"], tail=3, needed=False)

    print("\n[3/5] 规则检查")
    rc = [PY, HERE / "rules_check.py", bil, "--out", reports / "rules_check.json",
          "--augmented", reports / "rules_augmented.json"]
    exc = SKILL / "templates" / "term_exceptions.json"
    if exc.is_file():
        rc += ["--term-exceptions", exc]
    sh(rc, tail=4, needed=False)

    print("\n[4/5] 生成审校分块（patch 模式）")
    review = work / "review"
    review.mkdir(parents=True, exist_ok=True)
    for old in review.glob("review_*.json"):
        old.unlink()
    sh([PY, HERE / "emit_review.py", bil, "--outdir", review,
        "--per-chunk", str(a.per_chunk), "--mode", "patch"], tail=4)

    print("\n[5/5] 汇总必查清单 + 生成单文件审校包")
    fpath, n_fail, n_warn, n_rule = write_findings(
        work, reports / "qa.json", reports / "rules_check.json")
    packets = write_packets(work, work / "glossary_meta.json",
                            reports / "qa.json", reports / "rules_check.json",
                            health_p=reports / "mt_health.json")

    rfiles = sorted(review.glob("review_*.json"))
    n_rev = sum(len((load_json(p, {}) or {}).get("items") or []) for p in rfiles)
    print("\n" + "=" * 62)
    print("CHECK 完成")
    print("  合并条目      : %d" % len(blocks_of(bil)))
    print("  qa            : FAIL %d / WARN %d" % (n_fail, n_warn))
    print("  规则检查      : %d 条命中" % n_rule)
    print("  审校分块      : %d 个 / %d 条" % (len(rfiles), n_rev))
    print("  必查清单      : %s" % fpath)
    print("  审校包        : %d 个（每个含 本块 findings + 本块术语 + 待审条目）" % len(packets))
    print("\n  下一步（必须一次派完）：在同一条消息里并行发 %d 个审校子代理" % len(rfiles))
    for p in packets:
        print("    读 %s → 写 %s" % (p.name, p.name.replace(".packet.md", ".json")
                                     .replace("review_", "fix_")))
    print("    全部写完后运行：pipeline.py deliver --work %s ..." % W)
    timer.done()
    print("=" * 62)
    return 0


# ────────────────────────────── packets ──────────────────────────────
def cmd_packets(a):
    """只重生成审校包：并入 mt_health 结果，不改动 qa/rules 报告。"""
    W = Path(a.work).resolve()
    work, reports = W / "work", W / "reports"
    hp = Path(a.health) if a.health else reports / "mt_health.json"
    made = write_packets(work, work / "glossary_meta.json",
                         reports / "qa.json", reports / "rules_check.json",
                         health_p=hp)
    print("审校包 %d 个%s" % (len(made), "（已并入 %s）" % hp.name if hp.is_file() else "（无 mt_health）"))
    for p in made:
        print("  读 %s → 写 %s" % (p.name, p.name.replace(".packet.md", ".json")
                                    .replace("review_", "fix_")))
    return 0


# ────────────────────────────── finish ──────────────────────────────
def cmd_finish(a):
    W = Path(a.work).resolve()
    work, reports = W / "work", W / "reports"
    timer = StageTimer(W, "finish")
    bil = work / "bilingual.json"
    fixed = work / "bilingual_fixed.json"
    final = work / "bilingual_final.json"
    if not bil.is_file():
        raise SystemExit("缺少 bilingual.json，先跑 check")

    print("\n[1/5] 应用修订")
    fixdir = work / "fixes"
    if fixdir.is_dir() and any(fixdir.glob("fix_*.json")):
        sh([PY, HERE / "apply_fixes.py", bil, "--fixdir", fixdir,
            "--out", fixed, "--log", reports / "changes.json"], tail=6)
    else:
        print("  没有 fix 文件，直接沿用合并结果")
        fixed.write_text(bil.read_text(encoding="utf-8"), encoding="utf-8")

    print("\n[2/5] 中文规整（apply 之后再补一次中英/中数空格，幂等）")
    sh([PY, HERE / "zh_normalize.py", fixed], tail=2, needed=False)

    print("\n[2/5] 脚注索引")
    sh([PY, HERE / "build_fn_index.py", fixed, "--out", final,
        "--report", reports / "fn_index.json"], tail=3, needed=False)
    if not final.is_file():
        final.write_text(fixed.read_text(encoding="utf-8"), encoding="utf-8")

    print("\n[3/5] Gate 2（full）")
    sh([PY, HERE / "preflight.py", final, "--stage", "full",
        "--assets", work / "assets", "--out", reports / "preflight_full.json"], tail=4)
    blk, warn, issues = gate(reports / "preflight_full.json")
    print("  Gate 2: BLOCK=%d WARN=%d" % (blk, warn))
    if blk:
        print_issues(issues)
        print("\n[STOP] Gate 2 未通过，禁止交付。")
        return 2

    if a.skip_pdf:
        print("\n[4/5] 跳过 PDF（--skip-pdf）")
        timer.done()
        return 0

    print("\n[4/5] 生成双语 PDF")
    out_pdf = Path(a.out_pdf).resolve() if a.out_pdf else (W / (W.name + "_双语.pdf"))
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if out_pdf.is_file():
        out_pdf.unlink()
    label = a.label or ""

    # 表格透明文本层（v2.34）：让「原图裁切」的表格重新可搜索/可复制。
    # 必须在渲染**之前**用带 PyMuPDF 的 $PY 算好落盘——渲染走的是另一个解释器
    # （MinerU venv，只有 reportlab），它读 <work>/textlayer.json，自己算不了。
    # 0 token、纯本地；失败只 WARN，不阻断交付（顶多是表内文字搜不到，不该让整篇失败）。
    try:
        sh([PY, HERE / "textlayer.py", final, "--out", str(Path(final).parent / "textlayer.json")],
           tail=3, needed=False)
    except Exception as e:
        print(f"  [WARN] 表格文本层预计算失败（{e}）：表内文字将不可搜索")

    # 首选 HTML->PDF（版式最好）；本机 Edge 常被沙箱打死，失败自动回退 reportlab。
    # render_route 记录实际走的路线：HTML 版式最好；回退 reportlab 属「版式降级」，必须显式标注
    render_route = "html" if not a.no_edge else "reportlab(no-edge)"
    ok_pdf = False
    if not a.no_edge:
        sh([PY, HERE / "build_pdf.py", final, out_pdf, label], tail=4, needed=False)
        ok_pdf = out_pdf.is_file() and out_pdf.stat().st_size > 10240
        if not ok_pdf:
            render_route = "reportlab(html-failed)"
            print("  [!] HTML 渲染路线没产出有效 PDF（Edge/Chromium 不可用），回退 reportlab —— 版式降级")

    if not ok_pdf:
        rp = find_reportlab_python()
        if not rp:
            print("  [FAIL] 找不到带 reportlab 的解释器。请 pip install reportlab 或用 --no-edge 之外的机器生成。")
            return 3
        sh([rp, HERE / "build_pdf_reportlab.py", final, out_pdf, label], tail=4)
        ok_pdf = out_pdf.is_file() and out_pdf.stat().st_size > 10240

    if not ok_pdf:
        print("  [FAIL] PDF 生成失败")
        return 3

    print("\n[5/5] 校验成品")
    info = {"path": str(out_pdf), "bytes": out_pdf.stat().st_size}
    try:
        import fitz
        d = fitz.open(str(out_pdf))
        txt = "".join(pg.get_text() for pg in d)
        info["pages"] = d.page_count
        info["cjk_chars"] = len(re.findall(r"[\u4e00-\u9fff]", txt))
        info["has_text_layer"] = info["cjk_chars"] > 500
    except Exception as e:
        info["verify_error"] = str(e)

    print("\n" + "=" * 62)
    print("FINISH 完成 — Gate 2 通过（0 BLOCK）")
    print("  %-14s: %s" % ("render_route", render_route))
    if render_route.startswith("reportlab"):
        print("  [!] 注意：成品为 reportlab 降级版式（HTML 路线不可用），上标/横向等细节可能不如 HTML 版")
    for k in ("path", "bytes", "pages", "cjk_chars", "has_text_layer"):
        if k in info:
            print("  %-14s: %s" % (k, info[k]))
    if "verify_error" in info:
        print("  verify        : %s" % info["verify_error"])

    # 度量埋点：采集本篇硬指标落盘（跨篇/跨版本对比用）
    timer.done()
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("metrics", HERE / "metrics.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        data = m.collect(W, skill_version=m._git_version(), label=label)
        data.update(m.estimate_tokens(data))
        data["pdf_pages"] = info.get("pages", data.get("pdf_pages", 0))
        data["cjk_chars"] = info.get("cjk_chars", data.get("cjk_chars", 0))
        data["render_route"] = render_route
        m.record(W, data)
        print("\n  metrics       : 已记录（%d 块 / %d 译条 / %d 修订 / 门禁 %d-%d / %d 图）"
              % (data.get("blocks", 0), data.get("translated_items", 0),
                 data.get("fixes", 0), data.get("gate1_block", 0), data.get("gate2_block", 0),
                 data.get("images", 0)))
        # 自动迭代审计：本篇指标 vs 历史，产出趋势 + 迭代建议（保证「自动迭代」）
        try:
            spec2 = importlib.util.spec_from_file_location("iterate_audit", HERE / "iterate_audit.py")
            ia = importlib.util.module_from_spec(spec2)
            spec2.loader.exec_module(ia)
            audit_path = ia.audit(W, W.parent)
            print("  iterate_audit : %s" % audit_path)
        except Exception as e:
            print("  iterate_audit : 失败（%s）" % e)
    except Exception as e:
        print("\n  metrics       : 采集失败（%s）" % e)

    print("\n  下一步：挂回 Zotero（zotero_mcp.py cli attach / note / verify），然后走迭代协议。")
    print("=" * 62)
    return 0


# ────────────────────────────── status ──────────────────────────────
def cmd_status(a):
    W = Path(a.work).resolve()
    work, reports = W / "work", W / "reports"
    def mark(p):
        p = Path(p)
        return "OK  " if p.is_file() and p.stat().st_size > 0 else " -- "
    print("\n工作区：%s" % W)
    print("  %s source.pdf" % mark(W / "source.pdf"))
    print("  %s work/blocks.json" % mark(work / "blocks.json"))
    print("  %s work/skeleton_fn.json" % mark(work / "skeleton_fn.json"))
    print("  %s reports/preflight_skeleton.json (Gate 1)" % mark(reports / "preflight_skeleton.json"))
    chunks = sorted((work / "chunks").glob("chunk_*.json")) if (work / "chunks").is_dir() else []
    trans = sorted((work / "chunks").glob("trans_*.json")) if (work / "chunks").is_dir() else []
    print("  %s 分块 %d 个 / 已译 %d 个" % ("OK  " if chunks and len(trans) >= len(chunks) else " -- ", len(chunks), len(trans)))
    print("  %s work/bilingual.json" % mark(work / "bilingual.json"))
    reviews = sorted((work / "review").glob("review_*.json")) if (work / "review").is_dir() else []
    fixes = sorted((work / "fixes").glob("fix_*.json")) if (work / "fixes").is_dir() else []
    print("  %s 审校分块 %d / fix 文件 %d" % ("OK  " if reviews and len(fixes) >= len(reviews) else " -- ", len(reviews), len(fixes)))
    print("  %s work/bilingual_final.json" % mark(work / "bilingual_final.json"))
    g2 = reports / "preflight_full.json"
    if g2.is_file():
        blk, warn, _ = gate(g2)
        print("  %s reports/preflight_full.json (Gate 2: BLOCK=%d WARN=%d)" % ("OK  " if blk == 0 else "FAIL", blk, warn))
    else:
        print("  --  reports/preflight_full.json (Gate 2)")
    pdfs = sorted(W.glob("*.pdf"))
    for p in pdfs:
        print("  OK   %s (%.1f MB)" % (p.name, p.stat().st_size / 1048576))
    return 0


# ────────────────────────────── deliver ──────────────────────────────
LPCFG = SKILL / "local_config.json"


def _cfg():
    try:
        return json.loads(LPCFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _cfg_save(cfg):
    try:
        LPCFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def edge_capable(force_probe=False):
    """Edge/Chromium 无头打印是否可用——探测一次记进 local_config，之后不再重试。

    规则：本机 `--headless=new` 会静默退出不产 PDF（v2.28 实测）。以前每次渲染都先试
    HTML 路线、失败再回退，白花两次往返 + 十几秒；现在把结论缓存成机器能力位。
    """
    cfg = _cfg()
    r = cfg.get("render") or {}
    if not force_probe and "edge_headless_ok" in r:
        return bool(r["edge_headless_ok"])
    exe = ((cfg.get("browser") or "") or "").strip()
    ok = False
    if exe and Path(exe).is_file():
        try:
            import tempfile
            td = Path(tempfile.mkdtemp(prefix="edgeprobe"))
            html = td / "t.html"
            html.write_text("<html><body><h1>中文 probe</h1></body></html>", encoding="utf-8")
            out = td / "t.pdf"
            p = subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-sandbox",
                                "--print-to-pdf=%s" % out, html.as_uri()],
                               capture_output=True, timeout=45)
            ok = out.is_file() and out.stat().st_size > 1024
        except Exception:
            ok = False
    cfg.setdefault("render", {})["edge_headless_ok"] = ok
    cfg["render"]["probed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _cfg_save(cfg)
    print("  [render] Edge 无头打印探测：%s（已记入 local_config，后续不再试）"
          % ("可用" if ok else "不可用 → 直接用 reportlab"))
    return ok


def write_project_note(path, work, out_pdf, a, extra):
    """生成 `reports/项目备注.md`（挂到 Zotero 条目的笔记）。

    只写机器**已经确定**的事实，写不清的地方明确写「待人工核对」，不粉饰。
    """
    import datetime
    pdf = Path(out_pdf) if out_pdf else None
    size = ("%.2f MB" % (pdf.stat().st_size / 1048576)) if pdf and pdf.is_file() else "?"
    lines = [
        "# %s 中英对照说明%s" % (Path(work).name,
                                " · %s" % a.label if a.label else ""),
        "",
        "- 条目 / 工作区：`%s` ｜ `%s`" % (a.item_key or "-", Path(work).name),
        "- 成品：`%s`（%s 页 / %s）" % (pdf.name if pdf else "-", extra.get("pages", "?"), size),
        "- 生成日期：%s" % datetime.date.today().isoformat(),
        "- 门禁：Gate 1 %s BLOCK ／ Gate 2 %s BLOCK；成品自检 BLOCK %s / WARN %s"
        % (extra.get("g1", "?"), extra.get("g2", "?"), extra.get("pf_block", "?"),
           extra.get("pf_warn", "?")),
        "- 机检：qa FAIL %s / WARN %s ｜ rules FAIL %s / WARN %s ｜ 回归 %s"
        % (extra.get("qa_fail", "?"), extra.get("qa_warn", "?"),
           extra.get("rule_fail", "?"), extra.get("rule_warn", "?"), extra.get("reg", "?")),
        "- 规模：%s 块 / %s 条译文 / %s 条审校修订（独立审校子代理全量覆盖，非抽样）"
        % (extra.get("blocks", "?"), extra.get("items", "?"), extra.get("fixes", "?")),
        "",
        "**已知事项**",
        "",
    ]
    manual = extra.get("manual") or []
    if manual:
        lines += ["- %s" % m for m in manual]
    else:
        lines.append("- 无脚本可判的遗留项")
    lines += [
        "- 表内文字不译（保留原图裁切）；公式原图保真不重排；参考文献不译。",
        "- 未做句级人工校对：机检覆盖数字/术语/引用/上标/版面，语义通顺性仍需人读。",
    ]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _digest(work, reports, out_pdf, render_route, extra):
    """把一整轮的关键数字压成一块 15 行内的摘要——主会话只读这一块。"""
    def cj(p, k, d=0):
        v = load_json(p, {}) or {}
        return v.get(k, d) if isinstance(v, dict) else d

    print("\n" + "#" * 62)
    print("# DELIVER 摘要（本块即全部结论，无需再翻报告）")
    print("#" * 62)
    print("  成品          : %s" % out_pdf)
    if out_pdf and Path(out_pdf).is_file():
        print("  体积/页数     : %.2f MB / %s 页"
              % (Path(out_pdf).stat().st_size / 1048576, extra.get("pages", "?")))
    print("  渲染路线      : %s%s" % (render_route,
          "  [!] 降级版式" if str(render_route).startswith("reportlab") else ""))
    print("  Gate 1 / 2    : %s / %s BLOCK" % (extra.get("g1", "?"), extra.get("g2", "?")))
    print("  成品自检      : BLOCK %s / WARN %s（preflight --pdf）"
          % (extra.get("pf_block", "?"), extra.get("pf_warn", "?")))
    print("  回归六项      : %s" % extra.get("reg", "未跑"))
    print("  qa / rules    : FAIL %s / WARN %s ｜ FAIL %s / WARN %s"
          % (extra.get("qa_fail", "?"), extra.get("qa_warn", "?"),
             extra.get("rule_fail", "?"), extra.get("rule_warn", "?")))
    print("  块数/译条/修订: %s / %s / %s" % (extra.get("blocks", "?"), extra.get("items", "?"),
                                             extra.get("fixes", "?")))
    print("  用量(产物估算): 输入 %s / 输出 %s tokens ｜ 模型 %s"
          % (extra.get("tin", "?"), extra.get("tout", "?"), extra.get("model", "?")))
    if extra.get("att") or extra.get("note") or extra.get("verify"):
        print("  Zotero        : 附件 %s ｜ 笔记 %s ｜ 回读 %s"
              % (extra.get("att", "-"), extra.get("note", "-"), extra.get("verify", "-")))
    if extra.get("snapshot"):
        print("  黄金集快照    : %s" % extra["snapshot"])
    if extra.get("manual"):
        print("\n  仍需人工看一眼（脚本判不了的部分）：")
        for m in extra["manual"]:
            print("    - %s" % m)
    print("\n  报告：%s" % reports)
    print("#" * 62)


def cmd_deliver(a):
    """finish + 成品自检 + 回归 + 用量 + 快照 + Zotero 挂回，一条命令跑完整个收尾。

    为什么：以前收尾是 30–40 次「跑一段 → 看输出 → 再跑一段」，每段一次模型往返，
    每次都要重发整个上下文。这些步骤没有任何一步需要模型判断。
    """
    W = Path(a.work).resolve()
    work, reports = W / "work", W / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    extra = {}

    # 渲染路线：沿用机器能力位，不再「先试 HTML、失败回退」
    no_edge = a.no_edge or not edge_capable()
    ns = argparse.Namespace(work=str(W), out_pdf=a.out_pdf, label=a.label,
                            skip_pdf=False, no_edge=no_edge)
    rc = cmd_finish(ns)
    if rc:
        return rc
    out_pdf = str(Path(a.out_pdf).resolve()) if a.out_pdf else str(W / (W.name + "_双语.pdf"))
    final = work / "bilingual_final.json"
    if not final.is_file():
        final = work / "bilingual_fixed.json"

    # 成品自检（必须带 --pdf：空页/图数/文本层只有给了 PDF 才查得到）
    print("\n[post 1/5] 成品自检（preflight --pdf）")
    sh([PY, HERE / "preflight.py", final, "--stage", "full", "--assets", work / "assets",
        "--pdf", out_pdf, "--out", reports / "preflight_pdf.json"], tail=12, needed=False)
    pf = load_json(reports / "preflight_pdf.json", {}) or {}
    cnt = (pf.get("counts") or {})
    extra["pf_block"], extra["pf_warn"] = cnt.get("BLOCK", 0), cnt.get("WARN", 0)
    manual = [x.get("msg", "")[:100] for x in (pf.get("issues") or [])
              if x.get("level") in ("BLOCK", "WARN")][:6]
    extra["manual"] = manual

    # 回归六项
    extra["reg"] = "跳过"
    if not a.no_regression:
        print("\n[post 2/5] 回归检查（qa/rules/audit/term/table/fn）")
        rc2, out2 = sh([PY, HERE / "regression_check.py", W / "source.pdf",
                        work / "regions.json", final, reports], tail=3, needed=False)
        ok = sum(1 for ln in out2.splitlines() if "PASS" in ln.upper() or "OK" in ln.upper())
        extra["reg"] = "退出码 %d（PASS/OK 行 %d）" % (rc2, ok)

    # 用量
    print("\n[post 3/5] 用量报告（usage_report）")
    sh([PY, HERE / "usage_report.py", work, "--out", reports / "usage_artifacts.md"],
       tail=6, needed=False)
    u = load_json(reports / "usage_artifacts.md.json", {}) or {}
    m = load_json(reports / "metrics.json", {}) or {}
    # 终稿口径以「回归时重跑的 qa/rules」为准：metrics.json 是 finish 那一刻的，
    # 早于成品自检与可能的补丁，拿它当结论会报出已经修掉的旧 FAIL（本篇 qa 1 → 0）。
    qa = load_json(reports / "reg_qa.json", {}) or {}
    rr = load_json(reports / "reg_rules.json", {}) or {}
    rf = sum(1 for x in (rr.get("findings") or []) if str(x.get("level", "")).upper() in ("FAIL", "BLOCK"))
    rw = sum(1 for x in (rr.get("findings") or []) if str(x.get("level", "")).upper() == "WARN")
    extra.update({
        "blocks": m.get("blocks"), "items": m.get("translated_items"), "fixes": m.get("fixes"),
        "qa_fail": qa.get("fail", m.get("qa_fail")), "qa_warn": qa.get("warn", m.get("qa_warn")),
        "rule_fail": rf, "rule_warn": rw,
        "g1": m.get("gate1_block"), "g2": m.get("gate2_block"),
        "tin": u.get("tokens_in_est") or m.get("tokens_in_est"),
        "tout": u.get("tokens_out_est") or m.get("tokens_out_est"),
        "pages": m.get("pdf_pages") or u.get("pages"),
        "model": (work / "model.txt").read_text(encoding="utf-8").strip()
        if (work / "model.txt").is_file() else (u.get("model") or "未记录"),
    })

    # 黄金集快照
    if a.snapshot:
        print("\n[post 4/5] 黄金集快照（%s）" % a.snapshot)
        name = a.snapshot_name or W.name.lower()
        sh([PY, HERE / "snapshot_case.py", "--kind", "full", "--bilingual", final,
            "--regions", work / "regions.json", "--name", name,
            "--fixtures", a.snapshot, "--pdf-name", "source.pdf"], tail=4, needed=False)
        if (Path(a.snapshot) / name / "expected.json").is_file():
            extra["snapshot"] = "%s/%s" % (a.snapshot, name)
    else:
        print("\n[post 4/5] 黄金集快照：跳过（--snapshot <fixtures 目录> 可开启）")

    # Zotero
    if a.item_key:
        sys.path.insert(0, str(HERE))
        import zotero_api as zac                      # noqa: WPS433
        lib = zac._lib_prefix(a.item_key)
        # 2026-12-04 纠正：群组文库（`groups/<gid>`）的增删改查**全部可用**，以前的
        # 「只读 → 跳过自动挂回」是误判。当时的三个假象：① 用 users/0 取群组条目必然 404；
        # ② POST 体必须是**数组**，传对象报 400（不是权限问题）；③ `.../children` 对群组库
        # 恒返回 []，于是「挂好了也看不出来」，重跑就再挂一份（DBY8C6LM 曾堆 5 份 14MB）。
        # 现在子项清单走 API → sqlite 兜底，附件比对 md5 幂等，回读也读真实文件大小。
        tag = "群组文库" if lib != "users/0" else "我的文库"
        print("\n[post 5/5] 挂回 Zotero（%s · %s）" % (a.item_key, tag))
        # Local API 只在 Zotero 运行时存在。以前「挂回失败」经常只是软件被关了（端口 10061
        # 拒绝连接），却容易被读成权限或数据问题。这里先 ensure（没开就拉起），失败才降级。
        # 不想被自动拉起就设 ZB_NO_ZOTERO_START=1（批量跑机房机器时用）。
        if not os.environ.get("ZB_NO_ZOTERO_START"):
            ctl = HERE / "zotero_ctl.py"
            if ctl.is_file():
                rc0, out0 = sh([PY, ctl, "ensure", "--wait", "60"], tail=0, needed=False)
                if rc0 != 0:
                    print("  Zotero 未就绪（%s）→ 仍尝试写入，失败请手工启动后重跑 deliver"
                          % (out0.strip().splitlines() or ["启动失败"])[-1][:90])
        title = a.attach_title or ("%s_中英对照.pdf" % (a.label or W.name))
        rc3, out3 = sh([PY, HERE / "zotero_api.py", "attach", a.item_key, out_pdf,
                        "--title", title] + (["--replace"] if a.replace else []),
                       tail=6, needed=False)
        try:
            obj3 = json.loads(out3) or {}
        except Exception:
            obj3 = {}
        att = obj3.get("attachment_key") or obj3.get("key")
        extra["att"] = att or "失败"
        if obj3.get("skipped"):
            extra["att"] = "%s（已存在，%s）" % (att, obj3["skipped"])
        note = Path(a.note_file).resolve() if a.note_file else (reports / "项目备注.md")
        if not a.note_file:
            # 每篇都自动写一份项目备注（用户习惯在 Zotero 里看这条笔记）。内容是脚本
            # 已经算出来的全部结论，不该再让模型照着报告手抄一遍（v2.30 / 规则 94）。
            # **每次交付都重算**（v2.48）：旧版 `if not note.is_file()` 只在缺失时写，
            # 于是 Ch11 重交后备注仍写「67 页 / 142 修订 / ch11_双语.pdf」，
            # 而实际成品是 69 页 / 167 修订 / DSUR_Ch11_bilingual_zh_en.pdf，
            # Zotero 里三条笔记各说各话。
            write_project_note(note, W, out_pdf, a, extra)
        if note.is_file():
            rc4, out4 = sh([PY, HERE / "zotero_api.py", "note", a.item_key,
                            "--title", (a.label or W.name) + " 中英对照说明",
                            "--text-file", note] + (["--replace"] if a.replace else []),
                           tail=4, needed=False)
            try:
                extra["note"] = (json.loads(out4) or {}).get("note_key") or "已写"
            except Exception:
                extra["note"] = "失败"
        # 回读门禁：附件有 title、storage 文件非空、笔记有正文（规则 78）
        rc5, out5 = sh([PY, HERE / "zotero_api.py", "verify", a.item_key], tail=0, needed=False)
        try:
            v = json.loads(out5 or "{}")
        except Exception:
            v = {}
        if v.get("ok"):
            extra["verify"] = "%d 附件 / %d 笔记，文件非空" % (len(v.get("attachments") or []),
                                                         len(v.get("notes") or []))
        else:
            extra["verify"] = "需回读确认：%s" % ("；".join(v.get("problems") or []) or "回读失败")
            print("[!] Zotero 回读未通过：%s" % extra["verify"])
    else:
        print("\n[post 5/5] Zotero：跳过（--item-key 可开启）")

    render_route = "html" if not no_edge else "reportlab"
    extra["elapsed_min"] = round((time.time() - t0) / 60, 1)
    _digest(work, reports, out_pdf, render_route, extra)
    (reports / "deliver.json").write_text(
        json.dumps(extra, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def main():
    ap = argparse.ArgumentParser(description="zoterofanyi 一键编排")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare", help="源 PDF -> Gate 1 -> 分块 + 翻译指南")
    p.add_argument("--work", required=True, help="论文工作区目录")
    p.add_argument("--pdf", default="", help="源 PDF（默认 <work>/source.pdf）")
    p.add_argument("--meta", default="", help="术语表/元数据（默认 <work>/work/glossary_meta.json）")
    p.add_argument("--lang", default="en")
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--chars", type=int, default=6000, help="每块英文上限字符")
    p.add_argument("--layout-fix", default="", help="本篇版面修补脚本路径（在 apply_meta 之后执行）")
    p.add_argument("--no-mineru", action="store_true", help="复用已有 MinerU 输出")
    p.add_argument("--force", action="store_true", help="忽略已有输出，全部重跑")
    p.add_argument("--model", default="", help="本篇实际用的 LLM 模型名（落盘到 work/model.txt，供用量自报自动读取）")
    p.add_argument("--item-key", default="", help="Zotero 条目 key（autometa 用它取标题/期刊/DOI，最准）")
    p.add_argument("--text-source", choices=["pdf", "mineru"], default="pdf",
                   help="原文文字来源：pdf=原生文本层（默认，保留上下标）；"
                        "mineru=MinerU 行文本（PDF 文本层把单词切碎时用，见规则 81b）")
    p.set_defaults(func=cmd_prepare)

    c = sub.add_parser("check", help="合并译文 -> QA/规则 -> 审校分块与清单")
    c.add_argument("--work", required=True)
    c.add_argument("--per-chunk", type=int, default=20)
    c.add_argument("--allow-partial", action="store_true", help="允许译文不全时强行合并（不推荐）")
    c.add_argument("--no-normalize", action="store_true",
                   help="跳过中文空格规整（仅用于重跑存量章：旧 fix 的 find 基于未规整文本）")
    c.set_defaults(func=cmd_check)

    f = sub.add_parser("finish", help="应用修订 -> Gate 2 -> 生成并校验 PDF")
    f.add_argument("--work", required=True)
    f.add_argument("--out-pdf", default="")
    f.add_argument("--label", default="", help="页脚标签，如 'Flamme et al., 2020'")
    f.add_argument("--skip-pdf", action="store_true")
    f.add_argument("--no-edge", action="store_true", help="跳过 HTML 渲染，直接用 reportlab")
    f.set_defaults(func=cmd_finish)

    s = sub.add_parser("packets", help="只重生成审校包（bilingual 已合并时，用于并入 mt_health 结果）")
    s.add_argument("--work", required=True)
    s.add_argument("--health", default="", help="mt_health.json；默认 <work>/reports/mt_health.json")
    s.set_defaults(func=cmd_packets)

    s = sub.add_parser("status", help="显示各阶段产物就绪情况")
    s.add_argument("--work", required=True)
    s.set_defaults(func=cmd_status)

    d = sub.add_parser("deliver", help="finish + 成品自检 + 回归 + 用量 + 快照 + Zotero（一条命令收尾）")
    d.add_argument("--work", required=True)
    d.add_argument("--out-pdf", default="")
    d.add_argument("--label", default="")
    d.add_argument("--no-edge", action="store_true")
    d.add_argument("--no-regression", action="store_true")
    d.add_argument("--item-key", default="", help="Zotero 条目 key；给了就自动挂回并回读")
    d.add_argument("--note-file", default="", help="备注 md（默认 reports/项目备注.md）")
    d.add_argument("--attach-title", default="", help="附件显示名（默认 <label>_中英对照.pdf）")
    d.add_argument("--replace", action="store_true", help="覆盖同名旧附件")
    d.add_argument("--snapshot", default="", help="黄金集目录（如 fixtures_full）；给了就快照本篇")
    d.add_argument("--snapshot-name", default="")
    d.set_defaults(func=cmd_deliver)

    a = ap.parse_args()
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
