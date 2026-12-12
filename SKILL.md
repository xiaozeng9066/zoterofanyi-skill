---
name: zoterofanyi
description: 把 Zotero 文献库（或任意本地）的英文 PDF 做成「英文段 → 中文段」交错的双语 PDF，保留公式/表格/插图原样，脚注独立并附编号对照表，挂回对应 Zotero 条目，项目备注写进 Zotero 笔记。用于科研论文精读，要求学术级中文而非机翻。本 skill 会随每篇论文持续迭代（工程规则 / 术语表 / 黄金测试集 / 翻译记忆 / CHANGELOG），每篇收尾必须走完迭代协议，并以 git 提交 + 版本 tag 收口（CHANGELOG 版本号 = tag 名）。触发词：论文翻译、中英对照、双语 PDF、Zotero 文献双语化、二遍审校、术语统一、迭代 skill、GitHub 同步、跨机更新、全局 skill。
---

# Zotero 文献双语化（中英对照）

> **先读 `README.md`**：它是「这个仓库是什么 / 怎么装 / 怎么用 / 去哪查」的入口，
> 顶部状态表给出当前版本、规则编号、黄金集与翻译记忆的实测数字（规则 64 强制对账）。
> 本文是**全量规则与流水线正文**，篇幅长，按需查而不是通读。

> **WorkBuddy 继承版（2026-11-14 起；当前版本见 README 状态表）**：本目录 `~/.workbuddy/skills/zoterofanyi/` 是**唯一可写真源**，
> `~/.dsh/skills/zoterofanyi/`（DeepSeek Harness 原版）保留为**只读历史归档**，不再修改，避免两份分叉。
> WorkBuddy 环境的工具映射、Bash 版流水线、Zotero CLI 与迭代落地命令见 **`WORKBUDDY-ADAPTER.md`**——
> 加载本 skill 后应先读它。下方规则正文、脚本、黄金集、翻译记忆均为原样继承，继续按原协议迭代。

## 何时用

用户要求把**英文学术 PDF**译成中英对照，且要求：保留公式/表格/图片、术语一致、可挂回 Zotero 批注。
不适用于：纯网页、无文本层的扫描件（需 OCR 路线）、只需要摘要。

## Agent 快速通道（v2.29 默认路线，**先读这节**，别再往下翻流水线）

> 背景（2026-12-03 实测两篇）：一篇 9 页论文用了 **190 次工具调用 / 32.6M 输入 token / 31 分钟**，
> 一篇 22 页用了 176 次 / 18.1M / 92 分钟。逐条拆开后：**翻译+审校子代理只占 9%，91% 是主会话
> 自己来回跑命令**——每次往返都要把 200k token 的上下文重发一遍。慢和贵的根因是**往返次数**，
> 不是模型，也不是翻译本身。所以下面的路线是「命令尽量少、每次输出尽量短」。

**一篇论文只允许这 7 次模型动作（其余全是本地进程）**：

```bash
S=<skill>/scripts ; PY=<venv python> ; W=<work>   # 路径见 paths.py，不要手拼
# 0) 开工同步（必须）
"$PY" "$S/sync_now.py" --start

# 1) 一次跑完 抽取+装配+版面自检+分块+译前指南（含 meta 自动生成）
"$PY" "$S/pipeline.py" prepare --work "$W" --pdf "$W/source.pdf" \
      --item-key <ZoteroKey> --model "<当前模型名>"           # 0 token，约 1–2 分钟

# 2) 【模型】在**同一条消息里**并行发 N 个翻译子代理（N=chunk 数，逐个发＝串行，慢 N 倍）
#    提示词只要 6 行（见下「子代理提示词模板」），不要复述规则

# 3) 合并+机检+审校包（0 token）
"$PY" "$S/pipeline.py" check --work "$W"

# 4) 【模型】同一条消息里并行发 M 个审校子代理，每个只读 review_NNN.packet.md

# 5) 一条命令收尾：应用修订→Gate2→渲染→成品自检→回归六项→用量→快照→Zotero
"$PY" "$S/pipeline.py" deliver --work "$W" --label "<Author et al., 2026>" \
      --item-key <ZoteroKey> --snapshot fixtures_full

# 6) 【模型】只做三件机器做不了的事：看摘要里 manual 项、写 source_issues、迭代收口
"$PY" "$S/iterate_commit.py" -v vX.Y -m "..."
```

**一次跑多篇（v2.31 实测：10 篇 111 页）**：用 `batch.py`，一个阶段一条命令——
```bash
"$PY" "$S/scan_library.py" --json cand.json                  # 全库盘点：有 PDF、没双语版
"$PY" "$S/batch.py" plan --from-json cand.json --keys A,B,C --shard-count 1
"$PY" "$S/batch.py" prep    --batch batch.json --jobs 4       # 抽取→版面自检→Gate 1→分块→译卡
"$PY" "$S/batch.py" packs   --batch batch.json                # 打印「读某卡，照做」的一行提示词
#   一条消息发完全部译卡（一卡一子代理）→ trans_NNN.json
"$PY" "$S/batch.py" check   --batch batch.json --jobs 4       # 合并→QA→规则→审校包
#   一条消息发完全部审校包（一包一子代理）→ fix_NNN.json
"$PY" "$S/batch.py" deliver --batch batch.json --jobs 4 --snapshot fixtures_full
"$PY" "$S/batch.py" status  --batch batch.json                # 矩阵：门禁/自检/qa/rules/成品
```
实测：主会话 **0.9 次往返/页**、**0.26 分钟/页**、**0.19M token/页**。串行代理是反向优化（规则 97）。

**往返预算（硬指标，写进 metrics）**：≤ **40 次工具调用/篇**（含 Bash/Read/Edit/Agent）。
超了先问自己：这件事能不能让脚本做？——能，就改脚本，不要在对话里一步步试。

**明令禁止（这四条是 190 次往返的主要来源）**：
1. **逐页截图目视**。成品检查已脚本化（空页/图数/文本层/豆腐块/上标泄漏/题注编号），
   只有摘要里 `manual` 列出的条目才需要看图，且一次最多 2 张。
2. **逐个 grep 源脚本**「看看怎么实现的」。要改就 `--help` 或直接读需要的 30 行；
   要在对话里探索脚本实现，等于把代码库当上下文烧。
3. **为了「确认一下」重跑同一条命令**。输出写文件、只 `tail`；不确定就跑 `pipeline.py status`。
4. **串行派子代理**。所有 Agent 调用必须在同一条消息里；子代理之间无依赖。

**子代理提示词模板（6 行，不要加长）**：
```
你是学术论文英译中译者/译审。读 <绝对路径>，按其中规则完成，只写结果文件 <绝对路径>。
不改 en，不加译者注，数字/上标/术语严格照原文与术语表。
写完后只回一行：done <条数>。
```
（译者读 `chunk_NNN.json` + `TRANSLATION_GUIDE.md`；审校读 `review_NNN.packet.md`。）
子代理自己会读指南，**不要把规则抄进提示词**——抄一遍就是一份额外的上下文账单。


## 全局位置与路径约定（Windows 本机基线；跨机读者先看提示）

> **全局安装（v2.5 核实）**：本 skill 装在 **WorkBuddy 用户级目录**
> `~/.workbuddy/skills/zoterofanyi/`，对本机**所有项目 / 所有会话**可见，不是某个工作区的
> 项目级 skill。git 仓库也在同一用户级目录里，与 `%USERPROFILE%>/Desktop/zoterofanyi/`
> 这类论文产物文件夹**无关**：删掉或换掉工作区不会丢 skill。
> 2026-11-14 实测：`~/.workbuddy/skills/` 下只有这一个 skill，项目级 `.workbuddy/skills/`
> 不存在（不会被同名项目级 skill 覆盖），技能注册表的「已启用」列表里能看到它。
> 三条硬规矩：① 不要把 skill 复制进任何项目目录；② 同步只走用户级目录里的 git 仓库；
> ③ 项目级 `.workbuddy/memory/` 只放日志，不放 skill 资产。详见适配层第 8 节。

> **换电脑先看这里（v2.4 起，规则 56）**：下面这批 `%USERPROFILE%\.dsh\...` 是**开发机基线**，
> 不是通用常量。新机不要照抄：先跑 `python scripts/bootstrap.py` 生成 `local_config.json`，
> 再用 `python scripts/paths.py --shell bash`（或 powershell）取到本机的 `$PY / $S / $W / $K`；
> 40+ 脚本本身无硬编码路径，原样可用。同步与本地化详见 `PORTABILITY.md`、适配层第 7 节。

- 本 skill：`%USERPROFILE%\.workbuddy\skills\zoterofanyi\`（WorkBuddy 唯一真源；`~/.dsh/` 为只读归档）
- 脚本：`...\scripts\`；模板：`...\templates\`
- 主工具 Python（含 PyMuPDF）：`%USERPROFILE%\.dsh\runtimes\zb-translate\venv\Scripts\python.exe`（`ZB_PY` 可覆盖）
- MinerU Python（已装；双栏/表格/公式必需）：`%USERPROFILE%\.dsh\runtimes\mineru\venv310\Scripts\python.exe`（`MINERU_PY` 可覆盖）
- 默认工作目录：`<当前会话工作区>\zotero-translate\<条目key>\`（下含 `work\`、`reports\`、`assets\`）
  - 放在工作区内可直接写；若改用 `%USERPROFILE%\zotero-translate`，每次读写都要审批

> 本机没有 Git Bash：`.sh` 只是 macOS 入口。Windows 一律调用同名 `.py`（`build_pdf.py` / `regression_check.py` / `run_mineru.py`），
> 并且必须用上面的 venv Python；直接 `python xxx.py` 会用错解释器（缺 PyMuPDF）。

下文用 `$S`、`$PY`、`$W` 分别表示脚本目录、venv Python、本篇工作目录。

## 交付约定（默认，用户另有要求从其要求）

| 项 | 约定 |
|---|---|
| 格式 | **PDF**（Zotero 一等公民：高亮/批注/搜索/移动端同步）；块级 JSON 作真源 |
| 版式 | **段落交错**：英文段（灰）→ 中文段（黑），成对不跨页断开 |
| 公式 | **原图裁切**，绝不重排（公式字符常损坏，重排必错） |
| 表格 | **原图裁切** + 中文表注 + 中文列名对照 + **同位置不可见文本层**（表内数字可搜索/可复制，规则 102）；跨页表标注「上接前页」 |
| 插图 | 取 PDF **内嵌原图**（画质最高）+ 译图注；图内文字不译 |
| **脚注** | **独立块** + 标记「注 N ｜ 原文 p.X」 + **脚注编号对照表**（正文 `^{n}` ↔ 脚注双向核对） |
| 参考文献 | **不翻译**（`no_translate`），但**不得连带吞掉参考文献之后的附录** |
| 页码锚点 | 每页标「原文 p.X」 |
| 备注 | 写进**父条目**笔记（Zotero 不允许笔记挂附件下） |

## 一键编排（v2.15 起，首选入口；规则 66）

> **为什么**：下面的流水线原来是一步一个脚本，每步都要停下来看输出再决定下一步。
> 在对话式 Agent 里这等于每步一次模型往返——一篇论文 40+ 次，既慢又费 token。
> 真正需要模型判断的只有**翻译**和**审校**；抽取/装配/标记/门禁/合并/索引/排版全是确定性处理，
> 应该由一个本地进程一口气跑完（几秒，0 token）。

```bash
S=<skill>/scripts ; PY=<含 PyMuPDF 的 venv python> ; W=<论文工作区>

# 阶段一：源 PDF → Gate 1 通过 → 分块 + 翻译指南（0 token）
"$PY" "$S/pipeline.py" prepare --work "$W" --pdf "$W/source.pdf" \
      [--meta "$W/work/glossary_meta.json"] [--layout-fix "$W/work/fix_layout.py"]

#   → 并行派 N 个翻译子代理：读 chunks/chunk_NNN.json + chunks/TRANSLATION_GUIDE.md
#     写 chunks/trans_NNN.json（{"items":[{"id":..,"zh":..}]}）

# 阶段二：合并 → QA → 规则 → 审校分块 + 必查清单（0 token）
"$PY" "$S/pipeline.py" check --work "$W"

#   → 并行派 M 个审校子代理：读 review/review_NNN.json + review/CHECK_FINDINGS.md
#     写 fixes/fix_NNN.json

# 阶段三：应用修订 → 脚注索引 → Gate 2 → 出 PDF → 校验（0 token）
"$PY" "$S/pipeline.py" finish --work "$W" --out-pdf "$W/xxx_双语.pdf" --label "Author et al., 2026"

# 断点/进度一眼看清
"$PY" "$S/pipeline.py" status --work "$W"
```

要点：

- `prepare` 里 Gate 1 **不通过就退出码 2 并打印 BLOCK 明细**，绝不带病进入翻译。
- `check` 在译文不全时**拒绝合并**（防静默丢段）；`--allow-partial` 才能强行继续。
- `check` 生成的 `CHECK_FINDINGS.md` 已把 `qa.py` + `rules_check.py` 的 FAIL/WARN 全量归类，
  审校子代理只读这一个文件即可；它与源报告的条数**交叉校验**（规则 67），不一致会告警。
- `finish` 的 PDF 有两条路：先 `build_pdf.py`（HTML→Edge/Chromium，版式最好），
  产物无效则**自动回退** `build_pdf_reportlab.py`（reportlab + 内置 STSong-Light CID 字体，
  覆盖中文/希腊/重音，无需外部字体）。Edge 在受限沙箱里常以 STATUS_BREAKPOINT 静默失败，
  回退是常态而非异常。
- 下面这套分步命令**仍然有效**，用于排障或只重跑某一步；日常不要再逐步手工执行。

## 流水线（严格按序）

```powershell
# 环境（PowerShell；.py 必须用全局 venv 的 python 调用）
$S  = "$HOME\.dsh\skills\zoterofanyi\scripts"
$PY = "$HOME\.dsh\runtimes\zb-translate\venv\Scripts\python.exe"

# 0) 目录（放在当前工作区内，沙箱可写）
$W = "$PWD\zotero-translate\<key>"
New-Item -ItemType Directory -Force "$W\work", "$W\reports", "$W\assets" | Out-Null

# 1) 结构抽取（MinerU，本地模型，**0 token**）
#    首次运行会下模型（~1.9 GB），需要网络 + danger-full-access；之后可完全离线
#    脚本默认：GPU（有 CUDA 版 torch 时）、关表格识别、关公式识别、模型走本地（~/mineru.json）
#    ★ 2026-10-18 实测（Jia 2017，7 页）：CPU 全开 245s → GPU+关表/公式+本地模型 27s（9.3×），输出逐块一致
#    为什么关公式：开着时 MinerU 会把公式内联进正文并清空 equation 块 → 我们裁不到公式图
#    一次性准备（换机器时）：
#      pip install torch==2.14.1 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cu126
#      python -m mineru.cli.models_download -s modelscope -m pipeline     # 生成 ~/mineru.json
& $PY "$S\run_mineru.py" <原文.pdf> "$W\work\mineru" --lang en

# 2) 混合抽取：MinerU 出结构 + 原生文本层取字 + 区域裁图
#    PowerShell 不展开通配符，先解析出 middle.json 再传
$MIDDLE = (Get-ChildItem "$W\work\mineru" -Recurse -Filter "*_middle.json" | Select-Object -First 1).FullName
& $PY "$S\extract_mineru.py" <原文.pdf> $MIDDLE `
    --out-blocks "$W\work\blocks.json" --out-regions "$W\work\regions.json" --assets "$W\work\assets"

# 3) 脚注单独抽（不要依赖 MinerU 的 discarded_blocks，它只输出一部分）
& $PY "$S\extract_footnotes.py" <原文.pdf> --out "$W\work\footnotes.json"

# 4) 装配 + 注脚注入 + 参考文献标记 + 元信息
& $PY "$S\assemble.py" "$W\work\blocks.json" "$W\work\regions.json" --out "$W\work\skeleton.json"
& $PY "$S\inject_footnotes.py" "$W\work\skeleton.json" "$W\work\footnotes.json" --out "$W\work\skeleton_fn.json"
& $PY "$S\mark_sections.py" "$W\work\skeleton_fn.json"
& $PY "$S\apply_meta.py" "$W\work\skeleton_fn.json" <glossary_meta.json>

# 4b) 本篇特有的结构修补（图注挂回、跨页续句合并、作者单位补回…）→ 脚本放 $W\work\fix_layout.py
# 4c) 文本卫生 + 骨架门禁：**翻译前**必须 0 BLOCK，否则等于花钱译一份带残渣的骨架
& $PY "$S\sanitize.py" "$W\work\skeleton_fn.json" --report "$W\reports\sanitize.json"
& $PY "$S\preflight.py" "$W\work\skeleton_fn.json" --stage skeleton --assets "$W\work\assets" `
    --out "$W\reports\preflight_skeleton.json"

# 5) 分块翻译（子代理并行；缓存只重译变动块）
#    可选省钱：翻译前把 DSH 的 reasoningEffort 调低、派完立刻调回（见「成本控制」第 1 条；审校不要调低）
& $PY "$S\translate.py" emit "$W\work\skeleton_fn.json" --outdir "$W\work\chunks" --chars 9000 --cache "$W\work\cache.jsonl"
#    9000 字符/块（2026-10-18 A/B：同篇 8 块→5 块，翻译阶段费用 −56%，质量持平）
#    子代理提示词只需 6 条硬规则（数字/引用/术语/表题/标题/不写译者注），不要逐条罗列
#    ★ v2.2 起：提示词注入 tm/term_fixes.json 的历史审校纠正（✗ 错译 → ✓ 正译），
#      形成「审校纠正 → 下一篇不再犯」的闭环；每篇收尾用 scripts/build_memory.py 增量回流。
#    → 对每个 chunk 派一个子代理，产出 trans_NNN.json
& $PY "$S\translate.py" merge "$W\work\skeleton_fn.json" --chunks "$W\work\chunks" --out "$W\work\bilingual.json" --cache "$W\work\cache.jsonl"

# 6) 二遍审校（译者与审校者分离，只回需要改的条目）
#    --mode patch（默认）：审校者只回改动片段 edits[{find,replace}]，不重抄整段
& $PY "$S\emit_review.py" "$W\work\bilingual.json" --outdir "$W\work\review" --per-chunk 30 --mode patch
#    ★ 关键：派审校者之前，先跑 qa.py / rules_check.py，把**本块内的 FAIL 逐条写进该审校者的提示词**。
#      2026-10-18 A/B 实测：不喂机检结果时，`whether or not` 的否定、`could be observed` 的限定两处被漏掉；
#      喂了就会改。这一步是 0 token 的准备，却决定审校能不能抓到真问题。
#    → 子代理按 chunk 里自带的 fix_schema 产出 fix_NNN.json
& $PY "$S\apply_fixes.py" "$W\work\bilingual.json" --fixdir "$W\work\review" --out "$W\work\bilingual_fixed.json" --log "$W\reports\changes.json"

# 7) 脚注对照表 + 渲染 + PDF 自检
& $PY "$S\build_fn_index.py" "$W\work\bilingual_fixed.json" --out "$W\work\bilingual_idx.json" --report "$W\reports\fn_crossref.json"
& $PY "$S\build_pdf.py" "$W\work\bilingual_idx.json" <输出.pdf> "<标签>"
#    注意：DSH 的 workspace-write 沙箱内 Edge 无法启动（STATUS_BREAKPOINT），本步需 danger-full-access 审批
# 7b) 交付前自检（渲染 + 文本 + 图注编号 + 字符卫生，一次把返工项抓完）
& $PY "$S\preflight.py" "$W\work\bilingual_idx.json" --pdf <输出.pdf> `
    --assets "$W\work\assets" --out "$W\reports\preflight.json"

# 8) 回归检查（全绿才进入交付）
& $PY "$S\regression_check.py" <原文.pdf> "$W\work\regions.json" "$W\work\bilingual_idx.json" "$W\reports"

# 9) 挂回 Zotero（**Zotero 开着也能写**，首选官方 Local API，规则 74）
#    首选命令行（scripts/zotero_api.py，标准库零依赖，与 MCP 无关）：
#      $PY "$S\zotero_api.py" status                    # 探测 Local API / sqlite / bridge 可用性
#      $PY "$S\zotero_api.py" attach <条目key> <pdf> --title <显示名> [--replace]
#      $PY "$S\zotero_api.py" note <条目key> --title <标题> --text-file <备注.md>
#      $PY "$S\zotero_api.py" item|children|verify <条目key>  # 查（verify 是交付门禁）
#      $PY "$S\zotero_api.py" update <条目key> --field title=<新值> [--tag x]   # 改
#      $PY "$S\zotero_api.py" delete <条目key>                    # 删
#      $PY "$S\zotero_api.py" dedupe <条目key> [--apply]          # 清同名重复附件/笔记
#      $PY "$S\zotero_api.py" tidy   <条目key> --pdf <成品.pdf>   # 去重+覆盖+回读（推荐）
#      $PY "$S\zotero_api.py" selftest <条目key>                  # 增改查删四步连通性自检
#    启停 Zotero（Local API 的前置条件，规则 101）：
#      $PY "$S\zotero_ctl.py" status | ensure | start | stop [--force] | restart
#      ensure = 没开就拉起、已开就不动；start 会轮询到 API 就绪（实测 4.4 秒）；
#      stop 默认优雅关闭（Zotero 自己合并 -wal），--force 才强杀。
#    个人库与群组库（groups/<groupID>）**都支持增删改查**；库前缀自动解析（规则 95/100）。
#    注意：子命令直接跟脚本名，**没有 cli 层**；$S 已是 scripts 目录，不要再拼一层 scripts\。
#    写入路径（自动降级，无需人工干预）：
#      a) **Zotero 10 官方 Local API**（首选，Zotero 开着也能写）：localhost:23119/api/，
#         需用户先到 Zotero「设置 → 高级」勾选「允许其他应用与本机 Zotero 通信」，
#         首次写入会弹授权框（选 Always Allow）；官方维护、Zotero 升级不破。
#      b) sqlite 直写（Zotero 未运行时兜底，老路径）。
#      c) 旧 DSH Bridge 插件（仅历史兼容，Zotero 7+ 会禁用直接放进 profile 的插件，已弃用）。
#    `attach` 返回的 `via` 字段写明走了哪条路径；`--replace` 走三阶段上传覆盖同名旧附件。
#    坑与恢复见下面「Zotero 写回」一节。
#    注：`python` 一律用 DSH 自带解释器
#      %USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe

# 10) 用量与费用（每篇必做；跨客户端统一用 usage_report.py，DSH 环境才用 usage_from_sessions.py）
#    ★ 页数/模型名/耗时已自动（页数数 PDF、模型名读 work/model.txt、耗时按产物 mtime），
#      实际费用只能从服务商账单页抄，用 --actual-cost 传，勿估算冒充
#    ★ 模型名在 prepare 时自动落盘：pipeline.py prepare 传 --model "<实际模型名>"，之后这里无需再传
& $PY "$S\usage_report.py" "$W\work" --out "$W\reports\usage_artifacts.md"
#    → 产物字符折算估算（英文 3.2 / 中文 1.6 字符每 token），只含翻译+审校，不含编排；标注「非账单口径」
#    → 仅 DSH 环境（有 ~/.dsh/sessions）才用下面这条拿「会话口径＝账单口径」：
& $PY "$S\usage_from_sessions.py" --workdir $W --item-key <Zotero条目key> `
    --model <实际模型名> [--until <交付时刻 ISO>] `
    --out "$W\reports\usage.md" --json "$W\reports\usage.json"
#    → 从 ~/.dsh/sessions 里把「主会话 + 其全部子代理会话」的 usage 加起来
```

> 注：`prepare` 阶段推荐加 `--model "<当前模型>"` 把模型名写进 `work/model.txt`（规则 80），
> 之后 `usage_report.py` 缺省 `--pages`/`--model` 也会自动出「页数」「模型」两栏，无需人工填。

## 必须遵守的工程规则（全部是实测踩坑换来的）

### 抽取与版面
1. **不能用 `line["bbox"]` 推几何**：含 CambriaMath 的行 bbox 高 67pt（真实 15.8pt）。一律用 `span["origin"]` 基线。
2. **段落判定按「栏 × 字号」分组成流**，各自估行距。
3. **文字取原生文本层，不用 MinerU 的 OCR 文本**（实测双栏页 OCR 产生 72 个错词，如 `Objective→Ojecive`）。
4. **行内公式要按基线分组 + 组内按 x 排序重组**，否则得到 `where is a vector … Xic Fic`。
5. **上下标转 `^{}` / `_{}`**；**纯小字号碎片行必须并回相邻行**，否则 `10- to 18-` + 上标 `8` 会拼成 `188`。
6. **断行连字符要保留**（`-\n` → `-`）。
7. **表格/插图有嵌套子块**（`table_caption` / `table_body` / `table_footnote`），必须在子块层面取。
8. **公式 bbox 不含右缘编号**，要向右扩到栏宽。
9. **`discarded_blocks` 不能整类丢**：既有页码（该丢）也有脚注（必须留）。
10. **脚注编号在原生文本里常单独成行**，按字号+区域取行、再看首行是否纯编号。
11. **页脚带过滤**（y > 0.95H）可防页码混入正文，但脚注在 0.88–0.94H，别一起切掉。

### 结构
12. **跨页段落合并**：判据是"前一页末块 + 后一页首块、前块无终止标点、后块以小写/数字/汉字起首"；
    合并要英文与中文分别拼接（CJK 之间不加空格）。
13. **参考文献区按"参考条目形态"终止**，否则会把之后的附录表注一起标成不翻译（实测漏译 6 条）。
14. **脚注注入位置**：插在"起始页 > P 的第一个块之前"。不要用"页末触发"（跨页合并块会漏页/错位）。
15. **作者/机构/邮箱等元数据单独处理**，按"姓名（机构）"单行输出，不要与正文一起做上下标标记
    （否则渲染成 `AdelaideXiaobo` 黏连）。

### 翻译与校验
16. **模型只输出中文**（英文从抽取结果取），按段哈希缓存；**重译前用"已审校定稿"重建缓存**，
    否则会回退审校成果。`glossary_version` 在 `meta` 里而非顶层。
17. **覆盖率卡口**：缺任何一段直接报错，不许用原文占位。
18. **校验器先自证**：每次报错先问"是译文错还是尺子错"。实测首轮 50 个 FAIL 里 45 个是尺子错
    （逗号当小数点、中文区间、中文引用体、`OLS` 命中 `contROLS`、`no_translate` 被算缺失…）。
19. **不得信任 `no_translate` 标记**：必须反向检查该块是否真的像参考文献。
20. **`city/urban/rural` 要以英文为锚**：`urban dummy`→城镇虚拟变量，`city`→城市；否则误报。
21. **术语期望值以文档术语表为准**，检查器不要硬编码第二份清单；接受简称与"故意保留英文"。
22. **`suggest` 不要译"表明"**（应为"提示"）；`whether…might` 译"能否"已表达不确定性。
23. **数值比对按正文精度四舍五入**（表 0.169 ↔ 正文 0.17 是同值）；**排除年份与引用页码**。
24. **`0.39 to 0.50 percent` 与 `0.39% 至 0.50%` 同义**：比对要忽略 `%` 后缀。
25. **不确定术语不得擅自判定**（如 `translog`）：保留英文 + 译者注 + 列入待核对，并写术语例外表。
26. **原文疑似错误不得靠译文掩盖**（`casual`→`causal`、正文称"见表 A1"但 A1 无该明细）：单独立表记录。

### 渲染
27. **渲染器对未知块类型必须抛错**，不许静默丢内容（曾因缺 `figure` 分支丢掉整张插图）。
28. **脚注标记位置检查**：句中夹裸数字是硬错误；紧贴词语若与原文一致则保留并在报告说明。
29. **生成后必须校验中文文本层**（Zotero 高亮/搜索依赖 ToUnicode），不过则退出码非 0。

## 黄金测试集与护栏（改 skill 前必读）

`fixtures/` 里存着已验收的案例快照，用来保证**改一处不会弄坏另一处**：

| 案例 | 类型 | 守护什么 |
|---|---|---|
| `nie2015_full` | 完整双语 | 183 块 / 22 脚注 / 21 表 / 4 图 / 3 式；qa、rules、audit 的 FAIL 均为 0 |
| `pang2021_extract` | 仅抽取（双栏） | 读序正确；无 OCR 污染（不得出现 `Ojecive`/`learnig`/`Hospialhilehahillh`/`Dicuss`） |

```powershell
$PY = "$HOME\.dsh\runtimes\zb-translate\venv\Scripts\python.exe"
& $PY "$HOME\.dsh\skills\zoterofanyi\scripts\regression_suite.py" `
    --fixtures "$HOME\.dsh\skills\zoterofanyi\fixtures" --verbose
```

**护栏规则（硬性）**：
1. **任何脚本改动之后必须跑本套件**；
2. **只要有一个案例由 PASS 变 FAIL，这次改动不得合并**——
   要么改回脚本，要么确认新行为是预期的、再用 `snapshot_case.py` 更新 `expected.json`；
3. 每处理完一篇新文献，就为它**新增一个案例**（快照会同时记录当时的基线），
   案例越攒，后续革新的安全边界越厚。

```powershell
# 新增"完整双语"案例
& $PY "$S\snapshot_case.py" --kind full --bilingual <bilingual.json> --regions <regions.json> `
    --name <case名> --fixtures "$HOME\.dsh\skills\zoterofanyi\fixtures" --pdf-name "<原文文件名>"
# 新增"仅抽取"案例（守护读序与 OCR 污染）
& $PY "$S\snapshot_case.py" --kind extraction --blocks <blocks.json> --name <case名> `
    --fixtures "$HOME\.dsh\skills\zoterofanyi\fixtures" `
    --must-contain "Objective:" --must-not-contain "Ojecive"
```

> 注意：现有案例不含原文 PDF（版权与体积）。需要重跑表格交叉验证时，用 `--pdf-dir` 指向你自己的 PDF 目录。

## 成本与用量（每篇必记）

`usage_report.py` 的口径**故意保守**，因为它要能被人复核：

| 项 | 来源 | 说明 |
|---|---|---|
| 翻译/审校 token | 从产物 JSON 的字符数折算 | 英文 3.2 字符/token、中文 1.6 字符/token；**只含翻译与审校，不含 agent 编排上下文** |
| 耗时 | 产物文件写入时间推断，或 `--mineru-minutes/--trans-minutes/--review-minutes` 人工提供 | 目录里混有多轮时会偏大，必须标「推断」还是「人工提供」 |
| **实际费用** | **只能从服务商用量页抄** | `--actual-cost` 传入；拿不到就写「未记录」，**不得用估算值冒充** |

单篇基准（46 页，本 skill 开发时的实测）：

- 翻译 + 审校：**约 51k 输入 / 24k 输出 tokens**（含一次根因返工）；干净跑一遍约 **34k / 16k**
- 按 ¥2/¥8 每百万 token 折算：**¥0.2–0.3/篇**；按 ¥15/¥75 折算：**¥1.7–2.6/篇**
- 墙钟：MinerU 约 28 分钟 + 翻译 5 分钟 + 审校 1 分钟 + 渲染数秒 ≈ **40–50 分钟**
- **注意**：agent 编排（读文件、跑命令、派子代理、多轮对话）本身的开销**往往是翻译的十几倍**，
  只能从账单页看到。省钱的第一杠杆是**减少往返次数**（一次把要求说全），不是压翻译。

台账模板见 `templates/usage_log_template.md`：每篇记一行（日期/条目/页数/模型/token/耗时/实际费用）。

## 交付门槛（不得跳过）

- `regression_check.py` 全绿；任何 FAIL 必须处理或**明确列入验收报告**；
- **Zotero 回读门禁**：`zotero_api.py verify <item_key>` 必须 `ok: true`
  （附件有 `title` 字段、storage 文件字节数 > 0、笔记正文非空）；个人库与**群组库同样适用**
  （群组库的 `children` 端点恒返回 `[]`，`verify` 会自动退回 sqlite 读真值，规则 95/100）。
  （每个附件都有 `title` 字段、storage 文件存在且非空、笔记有标题与正文）；
- **交付时必须在对话里直接报本篇的用时 / token / 费用**（用户 2026-10-18 明确要求，不等追问）：
  **统一用 `usage_report.py` 口径**（跨客户端通用），跑
  `usage_report.py "$W/work" --out "$W/reports/usage_artifacts.md"`（页数/模型名/耗时已自动，
  见规则 80），报「翻译+审校 token（估算） / 各段耗时 / **模型名** / 可能费用」，
  并**明确标注这是产物估算、非账单口径**（规则 72）；实际费用只能由用户提供 `--actual-cost`，
  拿不到就写「未记录」，**不得用估算冒充**。`usage_from_sessions.py` 依赖 DSH 会话日志，
  **只在 DSH 环境可用**，WorkBuddy/换客户端后一律走 `usage_report.py`。
- 交付时明确区分：**已自动检查 / 已人工核对 / 仍待核对**；
- **未做句级校对、未逐页目视时，不得称"定稿"或"已核验"**；
- 段落级校对 ≠ 句级校对。

## 已知不支持 / 需用户确认

- 扫描版 PDF（无文本层）：需 OCR 或视觉模型路线
- 双栏期刊论文：阅读顺序由 MinerU 决定，需抽 1–2 页人工核对
- 公式可复制化：默认原图；若需 LaTeX 需逐条人工核对后才启用
- 表内文字翻译：默认不译；若需翻译须重建表格并逐格核对

## 自我迭代机制（每篇之后）——已升级为「迭代协议」，见文末专章

1. 跑 `regression_check.py`（本篇）与 `regression_suite.py`（黄金集），把新出现的 FAIL/WARN 归类：
   **译文错 / 尺子错 / 原文问题 / 新版面特性**；
2. 若是**尺子错** → 修检查器；若是**新版面特性** → 在"工程规则"里加一条；
3. 若是**原文问题** → 记入 `templates/source_issues_template.md` 实例；
4. 术语争议 → 记入 `templates/term_exceptions.json`；
5. 把本轮新增命令/参数写回本文件的流水线一节。

这样每处理一篇，skill 的"检测能力"就厚一层——但**不会自动发生**，必须有人（或代理）逐条裁决。

## 2026-10 新增：Springer / Scientific Reports 版式的 5 类特例（Dimitrov 2026，19 页，实测）

30. **降部残片**：`g/p/q/y/f` 在内容流里常是**独立单字 span**，bbox 探入下一段 clip 的顶部而基线在上方 → 得到 `g g Despite this…`、`p f q y p y To evaluate…` 这类前缀（实测 40 块）。
    判据：**基线在 `clip.y0` 之上 0.5pt 以外、且文本 ≤3 字符**，直接丢弃（本篇因此只掉 238 个噪声字符，正文一字未少）。
31. **图注排在次页页首**：Springer 把上页图的图注放在下一页顶部，前面带版面箭头 `◂Fig. N.`；MinerU 把它当正文块。
    必须挂回**上一页的 figure 块**（`caption_en`）并删除该正文块，否则图没有图注、正文多一段。
32. **跨页续句被图表块截断**：跨页合并不能只看相邻两块；中间隔着 figure/table 时也要合并（`…across all` + `frequencies with a 4 kHz notch`）。
    续句以**大写缩写**开头时（`…when only` + `AC thresholds are available`）小写判据失效，要按"前块无终止标点"补判。
33. **作者单位在 `discarded_blocks` 里**：既不是脚注也不是正文，漏掉就是整段丢失（作者机构 + 通讯邮箱）。
    补成 `kind=footnote` + 字母标记（如 `A`），渲染成「注 A ｜ 原文 p.1」。
34. **页脚"Received/Accepted"、DOI 断行、零宽字符**：`https://doi.org/1 0.1038/…`、`brc.nih r.ac.uk`、`Audiogram_GMM_ RNENT`、U+200B 都会原样进译文；交付前合并/清理。
    私用区符号（本篇通讯作者标记 U+F02A）在 Chromium 里渲染成豆腐块，要换成 `*`。

**脚注与正文引用必须分开判**：Sci Rep 正文的 `^{n}` **全是参考文献编号**，不是脚注；`extract_footnotes.py` 会把正文段落误判成脚注（本篇 3 条"脚注"全是正文）。
本篇结论是"无脚注"，因此 `build_fn_index` 的**数值**核对只应针对纯数字标记，缺脚注不构成 FAIL。

### 检查器/脚本的 6 处实测 bug（已修，改后必跑黄金集）

| 脚本 | 现象 | 修法 |
|---|---|---|
| `stamp.py` | 自检写死 `"同伴效应" in text`（属另一篇），任何其它论文都报"文本层异常"并 exit 2 | 改成与篇目无关的判据：中文字符 >200 且存在 ≥6 字连续中文串 |
| `build_fn_index.py` | `int(marker)` 遇字母标记（`A`）直接崩；无数字脚注时仍插空对照表 | 标记按字符串取键；数值交叉核对只对纯数字；无数字脚注不插表 |
| `qa.py` | `1.5 billion ↔ 15亿`、`450 million ↔ 4.5亿`、`1970s ↔ 20 世纪 70 年代`、`the 2 models ↔ 两个模型` 被判"数字丢失" | 加量纲/年代/中文数词等价判定（只在英文侧确实用了 billion/million 或 `Nd`s 时放行） |
| `extract_mineru.py` | 降部残片污染（见规则 30） | 丢「基线在 clip 之上且 ≤3 字符」的 span |
| `render.py` | 竖版图 `width:100%` 放大后超高 → Chromium 吐 2 页空白、整图消失；`h2` 可在页底被拆开；头部标题写死"试译样本"；术语表整表默认打印占近 2 页 | 图片改"高度封顶 820px、宽度自适应"；`h2.sec` 加 `break-inside/break-after: avoid`；标题读 `meta.doc_kind_label`；术语表读 `meta.print_glossary` |
| `regression_check.sh` | 本机 bash 把 `$name（` 里的中文括号当成变量名的一部分 → `unbound variable`，整条流水线跑不起来 | 变量一律加花括号 `${name}（` |

### 每篇用量（实测，不是估算）

Dimitrov 2026（19 页 / 11 图 3 表；翻译 11 块 + 审校 12 块；共 353 次模型调用）：

| 口径 | 数值 |
|---|---|
| prompt tokens（含缓存命中） | 34.86M（命中率 99.1%） |
| 输出 tokens | 0.25M |
| 空闲时段（deepseek-flash：1 / 0.02 / 4 元每百万） | **≈ ¥2.0 / 篇** |
| 高峰时段（2 / 0.04 / 8 元每百万） | **≈ ¥4.0 / 篇** |
| 其中翻译+审校子代理 | ¥0.82（41%） |
| 其中主会话编排（读文件、跑命令、多轮对话、返工） | ¥1.19（59%） |
| `usage_report.py` 的产物估算 | ≈ 42.5k 输入 + 16.1k 输出 ≈ **¥0.04** |

> **结论（修正本文档早先的"编排是翻译的十几倍"）**：实际是**约 50 倍**。
> `usage_report.py` 只数翻译/审校产物，**不能当成本**；真实费用只能按会话的 usage 记录或服务商账单算。
> 会话记录位置：`~/.dsh/sessions/<工作区>/<session-id>/session.v4.jsonl.zstd`，逐条 `assistant/message` 带
> `inputTokens / outputTokens / cacheReadTokens`，把本篇（主会话 + 其子代理会话）加起来即可。


## 2026-10 新增：PLOS ONE（2015 版式）的 9 类特例（Williams 2015，23 页，实测）

35. **左侧窄栏是期刊元信息**：p1–p2 的 `x<195` 区域是 Citation / Editor / Received / Copyright /
    Data Availability / Funding / Competing Interests，会与正文交错。做法：合并为**字母标记脚注**
    （`注 A`=作者/机构/邮箱，`注 B`=元信息，pages 跨 [1,2]），置于标题之后；机构名保留英文、说明性文字译中文。
36. **参考文献条目号独占一行**（`6.` / `Swinburn B, …`）。MinerU 会把整页并成一块、并与页眉黏连。
    做法：按原生文本层逐行重建，用"编号必须 == 期望值（递增）"判定新条目起点——比正则更稳。
    本篇实际 **70 条**（p23 首行是第 66 条，容易误判成 66 条）。
37. **表注（a/b/c/d）脱离表体变成正文段**，`doi:10.1371/…t00N` 单独成段。做法：按 y 位置挂回对应
    `table.note_en`，doi 行丢弃；表注在原文里的顺序要还原（不是按 MinerU 顺序）。
38. **跨页续句被整页表格截断**：`p6-4→p8-0`（表 2）、`p8-6→p9-0`（表 3）、`p10-3→p13-2`（表 5）、
    `p13-4→p16-0`（表 6）、`p18-1→p19-0`。assemble 的"相邻两块"判据失效 → 在 fix_layout 里手工合并，
    合并块保持在**首次出现的位置**（读者读完再翻表）。
39. **图表编号与文本层里的 doi 行**：`doi:10.1371/journal.pone.0145128.t003` 这类行是版式附属物，删。
40. **符号字体丢映射**：`\x01=≤`、`\x03=≥`、`\x04=≈`（实测：`1.04≤BMI-SDS<1.64`、`≥85th`、`medium (≈)`）。
    **必须裁图目视确认**再替换，不能靠猜——本篇正是靠裁那两行才定下来的。
41. **断行连字符残留**：`dis-eases`、`impor-tance`、`cross-classifi-cation` 等 13 个词的完整形式
    在本文只出现一次，词表法查不到 → 用**显式 ARTIFACTS 映射表**兜底（`fix_layout.py` 里那份）。
42. **表格题注的两种位置**：表 5/6 的"(Continued)"印在表体右上/下方并单独成段 → 并入表题成「（续）」；
    每页续段无题注 → 渲染器自动出「（上接前页表格，同一表格的续页）」。
43. **术语表条目不要写"（可作…）"这类解释**：`term_audit.py` 与 `qa.py` 按字面匹配，
    带解释的术语会被判"未按约定翻译"（本篇 `prevalence`、`BMI-SDS` 各误报一轮）。
    正确做法：术语表只放**最小可匹配词**，备选译法写进「术语例外表」。
    （2026-10-18 又踩一次：Moreira 篇把 `prevalence → 患病率（超重/肥胖语境可作…）` 写回术语表，误报 7 条。）

**本篇结论：无脚注**。`extract_footnotes.py` 检出的 6 条是表 2 的单元格文字（`0.40±0.38 …`），
`build_fn_index` 的数值核对只针对纯数字标记，缺数字脚注不构成 FAIL。

### Zotero 写回的 3 个坑（本篇实测，已修）

| 坑 | 现象 | 修法 |
|---|---|---|
| **附件缺 `title`** | 条目树里附件**显示为空**（"没有文件名"）；库里 441/449 个 PDF 附件都有 title，只有写错的那条没有 | `attach_file` 默认 `title = filename`；`verify_item` 把"有 title"设为硬门禁 |
| **stdio 编码** | Windows 上 MCP 客户端按 ANSI 解码，直接吐 UTF-8 中文 → 工具描述与结果全是乱码 | 输出一律 `ensure_ascii=True`（`\uXXXX`），输入固定按 UTF-8 解码 |
| **写锁** | Zotero **长期持有 sqlite 写锁**（实测运行期 40 次尝试 0 次成功），外部写入一律 `database is locked` | **不再要求关闭 Zotero**：走 **Zotero 10 官方 Local API**（见下）；仅在 Zotero 未运行时退回直接写库 |

### Zotero 挂回通道（2026-11-15 起，规则 74：Local API 优先）

- **首选：Zotero 10 官方 Local API**（`http://localhost:23119/api/`，读无认证、写需授权）：
  1. 前提：Zotero「设置 → 高级 → 允许其他应用与本机 Zotero 通信」勾选；未勾选时 `/api/` 返回 `403 Local API is not enabled`。
  2. 写授权：`POST /api/local/authorize`（带 `Zotero-Server-ID` 头，先 `GET /api/` 读它）弹「Allow / Always Allow / Deny」；
     Always Allow 的 32 字符 key 可持久化复用（按 server_id 分区存 `~/.workbuddy/zotero_local_key.json`）；
     否则一次性，收到 `401` 就重新授权。
  3. 每次写带 `Zotero-API-Key` 头；写请求缺 `Zotero-Server-ID` 返回 `428`。
  4. **替换已有附件** = 三阶段上传：`POST /<lib>/items/<key>/file`（`md5/filename/filesize/mtime` 放
     form body，`If-Match: <旧md5>` 触发替换）→ 上传字节 → `POST .../file`（`upload=<uploadKey>`）
     登记（`204`）。新增附件则先 `POST /<lib>/items` 建 attachment item（**体必须是数组**），
     再 `If-None-Match: *` 上传。
  5. **`<lib>` = `users/0` 或 `groups/<groupID>`**，按条目所属库解析（`_lib_prefix()`）。
     **群组库同样支持增删改查**（v2.32 纠正 v2.30 的误判，详见规则 95 / 100）：
     用 `users/0` 访问群组条目会 404；`.../children` 与列表端点对群组库恒返回 `[]`，
     所以子项清单要退回 sqlite（带 WAL）读，不能用空数组当「没挂上」。
- **五个子命令覆盖增删改查**：`attach`（增附件）/ `note`（增笔记）/ `item|children|verify`（查）/
  `update --field`（改）/ `delete`（删）/ `dedupe --apply`（清同名重复）。
- **兜底：sqlite 直写**（Zotero 未运行时）；锁库时给出「勾 Local API 或退 Zotero」的明确指引。
- **已弃用：DSH Zotero Bridge 插件**（`scripts/zotero_bridge/`）。原因：Zotero 7+ 会**主动禁用**
  「自己出现在 profile/extensions 目录里」的插件（必须 UI「Install Add-on From File」），
  且 `strict_max_version` 一越界（升 Zotero 10）就被 `appDisabled`。Local API 是官方路线，不再维护插件。
- **自检**：`$PY "$S\zotero_api.py" status` → `local_api.ok:true` 才走 Local API；
  挂完跑 `verify <条目key>`，`ok:true` 才算挂好（附件有 title + storage 字节数 > 0 + 笔记正文非空）。
- **Zotero 没开时不要判「写不进去」**：端口 `10061`（connection refused）= 软件没运行，不是权限。
  先 `$PY "$S\zotero_ctl.py" ensure`（没开就拉起，实测 4.4 秒到 API 就绪），再判断；
  `deliver` 已内置这一步（`ZB_NO_ZOTERO_START=1` 可关闭自动拉起）。收尾需要 Zotero 释放
  `-wal` 时用 `zotero_ctl.py stop`（优雅关闭），**别直接 `taskkill /F`**（规则 101）。

## 2026-10 新增：Nature / IJO 双栏版式的 6 类特例（Jia 2017，7 页，实测）

44. **双栏阅读顺序不能按 y 排序**：`assemble.py` 用 (page, y) 排序，双栏页会左右交错（本篇第一版骨架完全乱序，
    连摘要和方法都插错位置）。正解：**按 `blocks.json` 里 MinerU 的原始顺序**建列表，只把**通栏**图表按 y 插回。
45. **同一句出现两遍**：双栏块 bbox 重叠 + 跨页合并叠加，会得到重复段（本篇 4 处整块被包含、1 处段内尾段重复）。
    判据：块级"某块全文出现在另一块里"→ 丢短的；段内"末尾 k 字符与紧邻其前的 k 字符相同（k≥40）"→ 删后者。
    EN 与 ZH 各跑一遍（译文可能只重复其中一侧）。
46. **上标数字引用 `^{1}^{–}^{3}`**：相邻上标要合并成 `^{1–3}`；`^{19,20}Particularly` 要补空格；
    行首被甩出的裸数字（`25 have different impacts…`）要归位到**本块第一个句末**。
    可用 `^{}` 标记检验：qa 的"正文引用编号"会把它们当脚注编号，缺数字脚注不构成 FAIL。
47. **题注被 caption bbox 截断**：本篇四张表只剩 "Table 1."、图注丢了首字母。
    修法：在原文本里按 `^(Table|Figure) \d+\.` 找题注行，再**把同一 y（±3pt）的片段按 x 拼起来**（题注常被拆成"编号"+"正文"两个 span）。
    跨行图注（末尾 "Nanjing and" / 次行 "Xi'an."）要**向下多取 16pt**。
48. **表注脱离表体**：`Abbreviations: …` / `a…b…c…` 既不在 blocks.json 也不在表 bbox 内，
    要按 y 区间从原生文本重建，再挂到 `note_en/note_zh`；表注里的 a/b/c 是**上标**，抽取后成了行首裸字母，要还原成 `^{a}`。
49. **字形丢映射（务必裁图确认）**：本篇 `<` 印成 `o`（`*Po0.05`）、`>` 印成 `4`（零花钱档位 `410–30` = `>10–30`）。
    规律：只影响**符号字体**，正文数字正常；判据是上下文语义 + 300dpi 裁图目视，不能靠猜。

### 由本篇引起的 3 个流水线级修复（已改）

| 位置 | 问题 | 修法 |
|---|---|---|
| `qa.py` canon | `\s*-\s*`→`-` 无条件执行，把「—— 16 所」读成 `-16`、「~ 30%」读成 `-30%` | 只在**数字与数字之间**统一连接符；`PUNCT_MAP` 不再把 `—`/`–`/`~`/`～` 映射成 `-` |
| `qa.py` canon（同处） | 破折号当负号还导致"原文数字未出现"的假 FAIL | 同上；改后黄金集复跑 10/10 |
| `work/dedupe.py`（本篇新增，待收进 scripts） | 双栏重复段 | 块级包含 + 段内尾段重复折叠 |

### 2026-10 新增：BMC 双栏 + 通栏表的 2 类新特例（Moreira 2020，17 页，实测）

50. **通栏表可能被排成"左右两半"**：本篇 Table 3 在 p10 上左半=变量+Gross OR、右半=Adjusted Model I–III，
    MinerU 只把左半栏识别成 table → **右半（论文主结果）整块丢失**。
    判据：`table` 区域宽度明显小于版心（本篇 54–284pt，版心 57–539pt）时，**必须按通栏重裁**
    （`page.get_pixmap(clip=Rect(版心左右缘))`），否则 OR 值与变量对不上、甚至整列缺失。
51. **重建参考文献时不要整页 DROP**：用 `^p15-` 之类的正则一次性删整页，会把同页的
    Ethics approval / Consent for publication / Competing interests / Author details 一起删掉（本篇被审校者抓到）。
    正确做法：只删**参考文献段落**（从 "References" 标题之后的第一个 `N. Author` 开始），保留同页其他小节；
    删完用 `preflight` 的块数与"无章节归属块"提示核对。

**另**：题注跨行时按 y 邻接补全（`…of municipal` + `public schools in Northern Brazil, 2018`）；
表注字母数以原文为准（本篇表 1 是"首项无字母 + a–d"），不要为了对称自造字母。

### 2026-10 新增（第 3 批，3 篇一批）：两条硬规矩

52. **禁止用 PowerShell 写 `.py` 文件**。`Get-Content -Raw` 按 GBK 读 UTF-8 中文脚本、
    `Set-Content -Encoding UTF8` 再写回，会把中文字面量全部写成乱码且**不可逆**（字节已被吞）。
    2026-10-18 就是这样把 `rules_check.py` 写坏、花了一小时重建词表并把黄金集从 14/14 修回来。
    改脚本一律：`python -c` 内用 `open(p,'w',encoding='utf-8',newline='\n')`，或直接用 edit 工具。
53. **一次处理多篇时，按"每篇一个 work 目录 + 共用参数化修补脚本"组织**：
    `_generic/fix_generic.py`（CONFIG 按 paper_key 配 8 个字段）+ `_generic/make_glossaries.py`（共享术语底 + 专有术语）。
    3 篇 44 页的子代理费用 ¥1.18（单篇 ≈ ¥0.39，单篇处理时 ¥0.76）→ **批量摊薄有效**，
    但**审校 pass 不能省**：第 3 批为赶进度跳过了审校，只做到"翻译 + 机检"，不算达标交付。

## 2026-11 新增：WorkBuddy 继承 + 翻译记忆回流闭环（v2.2）

54. **翻译记忆必须增量合并，不得覆盖式重建**：`tm/term_fixes.json` / `error_patterns.json` 是历次审校纠正的
    累积资产；早期散落在工作区 `_generic/build_memory2.py` 用 `json.dump` 直接覆盖，重跑一次就会把
    未被本批 `changes.json` 覆盖的历史条目清空。现收编为 `scripts/build_memory.py`：按 `(wrong, right)`
    去重增量合并，支持 `--changes` glob 全量重建。每篇收尾跑一次，翻译前把清单注入子代理提示词——
    否则"迭代"只停在文档里，不会变成下一篇的质量提升。

**其余改动**：新增 `WORKBUDDY-ADAPTER.md`（工具映射 / Bash 版流水线 / Zotero CLI / 迭代七动作）；
确立 `~/.workbuddy/skills/zoterofanyi/` 为唯一真源，DSH 原版只读归档；
`usage_from_sessions.py` 依赖 DSH 会话日志，WorkBuddy 会话不可直接统计，费用改用
`usage_report.py` 产物估算并明确标注「非账单口径」，实际费用只能取用户提供的 `--actual-cost`。

## 2026-11 新增：每次迭代用 git 收口（v2.3，用户明确要求）

55. **每次迭代必须以 git 提交 + 版本 tag 结束**：skill 根目录本身是独立仓库，
    `CHANGELOG.md` 的版本号必须与 annotated tag 同名（如 `v2.3`）。收尾统一跑
    `scripts/iterate_commit.py -v v2.3 -m "<一句话说明>"`：脚本会检查 CHANGELOG 同版本条目、
    是否有实际文件改动、黄金集是否全绿、tag 是否重复，通过后才 add / commit / tag。
    **只在对话里说"已迭代"、没有 commit hash，一律不算完成**；禁止覆盖 tag、改写历史或擅自 push。
    理由：可迭代性依赖「能看清每次改了什么、能安全退回上一版」，口头约定跨会话会蒸发，
    脚本门禁不会。命令与版本坐标见 `WORKBUDDY-ADAPTER.md` 第 6 节。

## 2026-11 新增：跨机同步与本机本地化（v2.4，用户第三个要求）

56. **版本同步与本机配置必须分离，换机不改脚本**：git 仓库里只放与机器无关的资产
    （规则、脚本、黄金集、翻译记忆、模板）；所有本机路径只写进 `local_config.json`
    （`detect_env.py` 探测生成、`.gitignore` 排除、`paths.py` 统一读取，**绝不入库、绝不跨机复用**）。
    新机一律先跑 `python scripts/bootstrap.py`（clone/pull → 探测 → 生成配置 → 黄金集自检）再翻译；
    `$PY / $S / $W / $K` 由 `python scripts/paths.py --shell bash`（或 powershell）生成，
    禁止把本机绝对路径写回脚本、fixture 或文档示例。实测现有 40+ 脚本**零硬编码绝对路径**，
    所以新增的只是一层变量生成，不必改脚本。同步通道（私有 git 远端 / 云盘 bare 仓库 /
    离线 bundle）与隐私边界见 `PORTABILITY.md`、适配层第 7 节。
    ~~同步必须显式~~（v2.5 起被规则 57 取代）：v2.4 时 `iterate_commit.py` 默认不联网、
    只有 `--push` 才推；**用户第四个要求改为「云端永远最新」，故 v2.5 起默认自动同步**。
    不变的是：`bootstrap.py` 只在显式参数下写云盘，且绝不直接同步含 `.git` 的工作目录。

## 2026-11 新增：GitHub 云端同步与全局安装（v2.5，用户第四个要求）

57. **每次使用前后必须与云端交互，且云端最新由「回读校验」证明**：
    - **使用前（加载本 skill 后第一件事）**：`python scripts/sync_now.py --start`
      —— `fetch --prune --tags` → 只允许 `--ff-only` 快进 → 分叉立即 BLOCK 交人工裁决；
      离线只 WARN，本地版本照常可用（不阻断翻译）。
    - **使用后（每次迭代收尾）**：`scripts/iterate_commit.py -v <版本> -m "<说明>"`
      **默认自动推送**（有 origin 时），委托 `sync_now.py --end`：先查分叉 →
      `push origin main --follow-tags` → 用 `ls-remote` 回读远端 HEAD 与本地比对；
      没对齐就明确报「本地已提交、云端未更新」，绝不假装同步成功。
      `--no-push` 可临时退回纯本地；`--push` 变成「必须推送、无 origin 即 BLOCK」。
      尚未连接 GitHub 时自动降级为纯本地提交 + WARNING，**不阻断迭代**。
    - **一次性连接**：`scripts/connect_github.py`（凭据交给 GCM / GitHub 连接器，
      token 绝不写进 URL、配置或日志；默认建**私有**仓库）。其他电脑用
      `bootstrap.py --remote <url>` 引导，`sync_now.py --start` 取最新版本。
    - **全局性**：skill 与 git 仓库都在用户级目录 `~/.workbuddy/skills/zoterofanyi/`，
      本机所有项目可见；禁止把 skill 复制进项目目录，禁止用项目级同名 skill 覆盖。
    - **隐私结论（2026-11-14 全量审计）**：100 个入库文件里**无任何凭证 / token / 私钥 /
      口令**；只有公开论文片段、论文里的作者邮箱、文档示例路径。但 `fixtures/` 含
      7 篇论文约 36 万英文字符的正文摘录（≈6 万词），属于**公开论文的大段再分发**而非机密，
      仍有出版社版权/条款风险 → **建议私有仓库**，`--public` 需用户明确选择。

## 2026-11 追加：真实 GitHub 连接实测（v2.6，规则 58）

58. **GitHub App 连接器与本地 git 凭据是两套授权，互不替代**：
    - 实测（2026-11-14）：WorkBuddy 的 GitHub 连接器能取账户信息、搜索公开仓库，
      但 `POST /user/repos` 返回 `403 Resource not accessible by integration`，
      新建的**私有**仓库对它返回 `404`（App 只被授权安装时选定的仓库）。
      所以「自动建仓 + 推送」不能依赖连接器，必须走本地 **GCM 用户级凭据**
      （设备码授权一次，scopes `repo, workflow, gist`）。
    - 一次性落地：用该凭据建私有空仓 → `connect_github.py --remote <url>` 配 origin →
      `sync_now.py --end` 推 `main` + 全部 tag → `--status` 回读校验。
      token 只在系统凭据库 / 内存里，绝不写进 URL、`.git/config`、日志或入库文件。
    - **同步是否成功以 `sync_now.py --status` / `ls-remote` 回读为准，不以连接器能否看到仓库为准**；
      若要让连接器也管理新仓库，需用户到 GitHub App 安装设置把该仓库加入授权范围
      （或选 All repositories），这不是 skill 能自动完成的动作。
    - 本机已连接：`origin = https://github.com/xiaozeng9066/zoterofanyi-skill.git`（**private**，
      v2.5 首次推送全部资产 + 4 个 tag）。开工 `sync_now.py --start`，收尾 `iterate_commit.py`
      自动推；其他电脑 `bootstrap.py --remote <url>` 后 `paths.py --check` + 黄金集。
    - 设备码登录在无终端环境可能**静默完成且无任何输出**：判断凭据是否就绪要用
      `git credential fill` 实测，不能看命令 stdout；同理，push 的 exit 0 不等于云端最新，
      必须有回读校验。
    - 网络类瞬时故障（代理 CONNECT 502 / schannel 提前断连）由 `sync_now.py` **只对网络错误**
      有限重试 3 次并打印诊断；分叉 / 权限错误立即 BLOCK。仍失败时 `--start` 降级用本地版本，
      `--end` 明确报「本地已提交、云端未更新」+ 补推命令，恢复后跑 `--end` 即可，不需重新提交。
      v2.5 已把 21 个 fixture 里写死的本机 `source_pdf` 绝对路径清成
      `<WORKSPACE>/zotero-translate/<KEY>/source.pdf`，黄金集复跑仍 14/14 PASS。
    - 绝不 `push --force` / `reset --hard` / 自动合并冲突；多机同时改动造成分叉时，
      人工 merge 后再提交，云端最新以「回读 HEAD 一致」为准，不以「push 没报错」为准。

## 2026-11 新增：公开库的数据最小化（v2.7，用户第五个要求）

59. **公开库靠「删掉不必要的数据」保护，不靠加密；且必须新建干净历史**：
    - **审计结论**（102 个入库文件）：`fixtures/` 占 73.8% 体积，含 7 篇论文约
      **608 KB 英文正文**；`tm/error_patterns.json(+jsonl)` 含 9 条整句译文（最长 594 字符）；
      邮箱 42 处全是论文公开作者邮箱；**0 凭证 / 0 私钥 / 0 口令 / 0 原文 PDF**。
      风险维度是**公开论文的大段再分发（版权/条款）**，不是"机密泄露"——
      加密解决不了版权问题，**删掉才可以**。
    - **哪些必须留**：59 条规则 / 流水线 / 40+ 脚本 / 模板 / 术语表短词条 /
      CHANGELOG / **黄金集的结构与断言**（块数、页数、kind 分布、短断言串）。
      **哪些不必公开**：论文正文、整句译文、作者邮箱、PDF 名 / DOI / Zotero 条目 key。
    - **不加密的理由**：clone 后无密钥读不到 → 分享失效；密钥仍走私有通道；
      GitHub 网页/diff/CI/搜索全废；**最致命的是历史**：v2.2–v2.6 每个 tag 都含
      完整 `fixtures/`，加密当前文件擦不掉历史 blob。加密只适合**本地全量 fixture 归档**。
    - **绝不把现有私有仓库直接改 public，绝不 `filter-repo` / BFG + 强推**
      （规则 55 禁止改写历史、覆盖 tag、`push --force`）。公开仓库必须从
      `dist/public` 脱敏副本**单独建一条干净历史**；三种拓扑见 `PUBLIC-RELEASE.md` 第四节。
    - 落地：`scripts/public_sanitize.py --audit` 只读审计；
      `--all --out dist/public --update-expected` 生成副本并复跑黄金集；
      `--verify` 独立复验。副本 **14/14 PASS + 残留 0 处** 才能发布。
      `dist/` 已进 `.gitignore`；**私有主库保留全强度 fixtures，本机回归质量不降级**。
    - 合成 fixture 的六条实测约束（换了输入就会假 FAIL 或漏掉原文）：① 双语数字必须
      字面一致，否则 qa 报「译文出现原文没有的数字」；② 不能含 `^{}`，否则成对
      `caption_*` 被 audit 判「上标缺失」；③ **空字段必须保持空**（表格块
      `caption_en: ""`），否则 R5.1 判「有原文但无译文」；④ 短标题串也换成合成锚点
      并同步改 `expected.json`；⑤ **按字段名而非长度**判断（`regions.json` 里 78 字符
      的 `caption_en` 曾漏网），且 `legend`/`rows`/`raw_lines` 等**列表型**字段要递归处理；
      ⑥ 必须做「真源正文 → 副本全文」**全量交叉验证**（1374 条 / 0 命中），
      比率计算用 ASCII-only（汉字 `isalpha()` 也为 True，会误判中文备注）。
    - 5 个案例的 `qa/audit.fail` 由 1/5/7/3/5 变 0，是**脱敏后输入变干净的预期正确化**：
      按迭代协议更新**副本**的 expected.json 并在 CHANGELOG 写明理由，
      **私有主库的 expected.json 一个字节未动**。

> 完整论证、审计表、发布 SOP 与隐私边界见 `PUBLIC-RELEASE.md`（适配层第 9 节）。

60. **公开库若成为「唯一主库 / 日常同步目标」，隐私约束必须是每次提交的门禁，不是一次性发布动作**：
    - 隐患：公开主库下，每处理一篇新论文 `snapshot_case.py` 都会把**真实正文**写进 `fixtures/`，
      而 `iterate_commit.py` 默认自动推送 —— 发布时脱敏得再干净，**一次迭代后就失效**。
    - 落地：`--slim` 在副本写入 `PUBLIC-MODE.json`（私有真源不含，故不触发门禁）；
      `iterate_commit.py` 检测到 `mode=public` 就强制跑 `public_sanitize.py --gate`，
      扫描 `fixtures/` 的 `TEXT_KEYS` 与 `tm/` 整句对照，命中真实正文即 **BLOCK**，
      **不受 `--skip-regression` 影响**；提交信息记 `PublicGate:` 行。
      实测：私有真源被拦 1644 处、公开副本 PASS、注入 1 句真实正文立刻 BLOCK。
    - 真实全强度快照一律放 **`fixtures_full/`（gitignored）**，`fixtures/` 只放合成案例；
      本机跑全强度回归用 `regression_suite.py --fixtures fixtures_full`。
    - 禁止删除 `PUBLIC-MODE.json` 或改 `mode` 绕过门禁；新案例须先合成化再进 `fixtures/`。
      这条护栏随 clone 自动生效，不依赖本机配置或人的记性。

61. **代理是前置条件：GitHub 一律走代理，不能靠「直连绕过」**（v2.11 改写，v2.10 判断有误）：
    - 先把结论记死：**国内环境不可能绕过代理**。v2.10 曾把「直连更稳」写成规则，是误判：
      同一台机器相隔十几分钟的两次探测结论相反（一次「代理 502 / 直连 3/3 成功」，
      一次「代理 200 / 直连也 200」）；而且若本机装了系统级 TUN / 透明代理，
      `-c http.proxy=` 只是名义上绕开代理、实际仍被中转 —— 拿它当选路依据等于自欺。
    - 落地：`local_config.json` 的 `network` 段为 `mode: proxy-required` + `fallback: warn|block`。
      `sync_now.py` 固定「代理优先 → 逐个代理端点重试（每端点 2 次，退避 1.5s）→ 只有 `fallback=warn`
      才应急降级直连」；降级时必打印 `[WARN]`、`--status` 标「应急降级」、`--json` 记 degraded，
      **绝不静默把直连当常规路径**。`--strict-proxy` 让代理不通时直接 BLOCK，不做降级。
    - **代理端点会漂移**（v2.13 实测：同一天 14126 → 4661 → 7890，端口死了 ≠ 代理不可用）。
      `detect_env.py` 会扫本机常见代理端口，把**实测可通**的写进 `network.proxy_candidates`，
      `sync_now.py` 按候选逐个试。**换端口仍是走代理，只有 `direct` 那段才算绕过** ——
      不要把「换端点」和「绕代理」混为一谈，也不要用换端口来掩饰代理本身的问题。
    - 直连只保留两个用途：① 诊断 `--route direct`（判断「是不是代理把 GitHub 打挂了」）；
      ② 代理彻底不通时的应急兜底。两者都必须显式、可见、不得写成默认。
    - `bypass_hosts` 恒为空；`connect_github.py` 默认强制 `ProxyHandler`，不再对 `api.github.com` 绕代理。
      禁止改 `NO_PROXY` 把 GitHub 排除在代理之外，禁止 `.git/config` 写死代理，禁止强推。
    - 排查顺序：① `--status` 看候选端点与「实际走哪个」（`--json` 的 `endpoint` 字段）；
      ② 都不通查代理进程 / 节点；③ 只有怀疑代理限制 GitHub 时才 `--route direct` 对照；
      ④ 恢复后 `--end` 补推，**不要重新提交**。

62. **用户明确陈述的环境事实，优先于本机单次探测数据**（v2.11）：
    - 起因：v2.10 用「`git ls-remote` 直连 3/3 成功」推翻用户「我设过不让走代理？」的直觉，
      再被用户一句「不可能绕过代理走的，国内环境不允许」全盘纠正。
    - 规矩：涉及网络可达性、代理、白名单、账号权限这类**环境事实**，本机探测只能作为**佐证**，
      不能作为推翻用户陈述的依据；探测结果自相矛盾（同一 host 两次结论相反）时，
      本身就该按「不可靠」处理，而不是挑对自己有利的那次写进规则。
    - 写规则前先自问：这条结论如果错了，会不会让后续每篇论文都踩同一个坑？
      会 → 写成「默认严格 + 显式降级」，不要写成「按探测结果择优」。

63. **远端只保留一个主库；删除仓库是不可逆操作，必须「列清单 → 留底 → 最小权限 → 回读」**（v2.13）：
    - 用户 2026-11-14 要求清空 GitHub 上其他仓库、只留公开主库。这类操作先做四件事，缺一不可：
      ① **列清单让用户逐项确认**（不要从「其他都删」自行推断边界，尤其涉及带历史的归档库）；
      ② 删除前 `git clone --mirror` + `git bundle create <name>.bundle --all` 留底到
      `~/.workbuddy/backups/`，并在回复里报出 bundle 体积与 tag 数；
      ③ 用**最小权限**的 classic PAT（只要 `delete_repo`，7 天过期），token 存**本地文件**读取、
      **绝不出现在聊天/日志/配置**，用完立即 `rm` 并提醒用户去 Settings → Tokens 撤销；
      ④ 删完回读 `GET /user/repos` 核对剩余仓库，并 `ls-remote` 确认主库 HEAD/tag 未受影响。
    - **权限事实**：GCM 的 OAuth token 固定为 `repo, gist, workflow`，**没有 `delete_repo`**，
      且 GCM 2.9 不支持自定义 scope（`github login` 无 `--scopes`）。所以删仓库只能靠
      classic PAT（`/settings/tokens/new?scopes=delete_repo`）或网页操作，**不要试图用连接器或改 OAuth**。
    - 删除后必须同步改文档：凡写着「私有归档库 / archive 库」的段落（`SKILL.md`、`PUBLIC-NOTICE.md`、
      `PUBLIC-RELEASE.md`、`WORKBUDDY-ADAPTER.md`）一律改成「已删除 + 本机 bundle 路径」，
      否则下一个人（或未来的我）会去找一个不存在的仓库。
    - 禁止：批量删除时跳过确认、把 PAT 写进任何文件或命令行历史、未经备份就删带历史的库。

64. **README 与代码同源、同版本；首页过时等同 bug，靠门禁而不是靠自觉**（v2.14）：
    - 起因：公开库首页长期缺失，补写时若把「v2.13 / 14 案例 / 规则 63」写死，几次迭代后就会误导
      下一个人和下一次会话（**撒谎的首页比没有首页更糟**）。
    - 落地：`README.md` 顶部有机器可读状态表（`<!-- readme-state:start -->` 之间），
      `scripts/check_readme.py` 把它与真实来源逐项对齐：版本 ↔ `CHANGELOG.md` 首条、
      规则编号 ↔ `SKILL.md` 最大编号、案例数 ↔ `fixtures/*/expected.json` 计数、
      记忆条数 ↔ `tm/*.json` 长度、文档内路径 ↔ 是否真实存在。
      `iterate_commit.py` 把它作为**提交前门禁**（与公开模式门禁同级），不一致直接 BLOCK。
    - 数字用 `python scripts/check_readme.py --fix` 刷新；**说明文字只能人工同步**——
      凡是让「怎么用」发生变化的改动（新增脚本、改入口、改流程、改依赖、改仓库拓扑），
      必须同一次迭代里改 README 对应章节，否则下次看到的就是半真半假的文档。
    - 禁止：删状态表标记来绕过门禁、只改数字不改文字、把 README 写成第二份 `SKILL.md`
      （README 只讲「是什么 / 怎么装 / 怎么用 / 去哪查」，细节一律指向 `SKILL.md` 与适配层）。

65. **Zotero 桥接不通先查插件兼容门禁，别猜网络**（v2.15）：
    - 起因：`cli bridge` 长期返回 404，被当成「Zotero 没连上 / 网络问题」反复试探。
      真因是 `extensions.json` 里 `dsh-zotero-bridge@local` 的 `active:false, appDisabled:true`——
      它声明 `strict_max_version: 9.*`，而 Zotero 实际是 **10.x**，被 Zotero 主动禁用，端点从未注册。
    - 判据：`extensions.json` 里 `appDisabled:true` 或 `maxVersion` 低于当前大版本 = 插件被禁；
      同机可用的插件（如 Zotero One 写 `10.9.*`）是现成的对照物。
    - Zotero 自带的 `127.0.0.1:23119` 只开放 `/connector/*`（浏览器抓文献用），**没有写库 API**，
      不要在这上面继续探测。写库只有两条路：官方数据层（插件）或 Zotero 关闭时直写 sqlite。
    - 落地：`scripts/zotero_bridge/`（`manifest.json` + `bootstrap.js` + `install_bridge.py`），
      注册 `POST /dsh/bridge`（`ping / attach / note / delete`），走
      `Zotero.Attachments.importFromFile` 与 `new Zotero.Item("note")`；
      `--install` 写入 profile/extensions，`--check` 自检。**装完必须彻底重启 Zotero**。
    - 禁止：在 `--check` 未返回 `ok:true` 时声称「已连上 Zotero」；把 `strict_max_version` 写成
      正好等于当前版本（升级即失效），应覆盖整条版本线（当前 `10.9.*`）。

66. **确定性步骤下沉成本地进程，模型只做翻译与审校**（v2.15）：
    - 起因：流水线原本一步一脚本，每步都要看输出再决定下一步，一篇论文 40+ 次模型往返，
      既慢又费 token——慢的根因是**架构**而不是算力。
    - 判据：这一步需不需要语言判断？不需要（抽取/装配/标记/门禁/合并/索引/排版）就归 `pipeline.py`。
    - 落地：`scripts/pipeline.py` 三个子命令 `prepare / check / finish` + `status`，
      一条命令跑完一整段，失败以非零码退出并打印该步输出尾部，不静默跳过。
      PDF 两条路：`build_pdf.py`（HTML→Edge）优先，产物无效自动回退 `build_pdf_reportlab.py`。
    - 禁止：为「看得清楚」把机械步骤拆回逐步交互；新增脚本必须能被 pipeline 串起来。

67. **机器检查结果解析必须与源计数交叉校验**（v2.15）：
    - 起因：`qa.py` 的 `issues` 是 `[level, msg]` **数组对**而非对象，汇总脚本按 dict 解析，
      结果「终端打印 46 条、审校清单 0 条」——审校漏掉整整一半机器线索，且不报错。
    - 判据：任何「汇总/聚合」环节，都要有一个来自源头的独立计数可以对照。
    - 落地：`pipeline.py` 分别解析 `qa.py`（`results[].issues` 数组对）与
      `rules_check.py`（`findings[]` 对象），并与 `qa.py` 自报的 `fail/warn` 比对，
      不一致立即打印 `[!] qa 计数不一致` 告警。
    - 禁止：以解析结果为准静默通过；删掉交叉校验来「消除告警」。
68. **脚注正文不得泄漏进正文段落**（v2.16）：
    - 起因：Lim & Meer 2018 第 11 页，脚注「因为 −β(n−1) 恒为 1…」被版面提取并进正文段
      （`p11-3` 末尾突兀插入一句），同时又在脚注块 `p11-fn1` 重复出现——读者看到一句
      与前文逻辑无关的数学推导，且与脚注内容重复。
    - 判据：脚注是独立块，其正文若在非脚注正文块里重复出现，就是「泄漏/重复」。
    - 落地：`qa.py` 新增 `check_document()`——抽取每个脚注块中文的「数学公式指纹」
      （含 `= < > ± − β` 等符号的最长连续串，**不含**纯字母数字串以免把作者单位/邮编/邮箱误判），
      若该指纹原样出现在某正文块里即报 FAIL。实测：真案例命中、14 个黄金集无误报。
    - 禁止：把「数学公式指纹」放宽成「任意字母数字串」——合成案例 `p1-affiliations`（作者单位）
      会因此误报一整页。
69. **缩写术语首译给全称，之后一律用缩写；全称重复出现是冗余**（v2.16）：
    - 起因：Lim & Meer 2018 里「身体质量指数（BMI）」已在标题/摘要首译给全称，但后文
      「同伴身体质量指数（BMI）」这个长表达反复出现 5 次，读起来累赘。
    - 判据：glossary 里「中文全称（缩写）」形态的条目，其全称主体在本篇正文出现 >1 次，
      即说明没守住「首译后缩写」约定。
    - 落地：`qa.py` 新增 `check_abbreviation_fullname()`——对每个「全称（缩写）」术语条目，
      统计全称主体（去括注）在全文出现次数，>1 次报 WARN（不 BLOCK，因首次全称+后文
      缩写本就允许首尾各一次，属提示而非硬错）。
    - 禁止：把 WARN 升级成 FAIL 卡门禁——学术写作里「首译全称、结论段再强调一次全称」
      是正当的，只能提示、不能一刀切判错。
70. **人名上标必须渲染成真正的上标，宽表/宽图自动转横向页**（v2.16）：
    - 起因：用户反馈成品「人名上标不对」——reportlab 回退路线的 `norm()` 不处理 `^{x}`，
      作者名 `Flamme^{1}` 被原样打成字面 `^{1}`；宽表用 Image 硬塞 A4 竖版被压小。
    - 落地：`build_pdf_reportlab.py` 新增 `rich()`（先 HTML 转义，再 `^{x}`→`<super>`、`_{x}`→`<sub>`），
      正文/标题/图注/表题全走 `rich()`；宽高比 >1.25 的图/表自动切横向页（reportlab 双
      PageTemplate 竖+横；HTML 路线 `@page landscape` + `figure.landscape` + 纯标准库读 PNG 头）。
    - **关键踩坑（v2.17 修正）**：① reportlab 的 Paragraph 原生上标/下标标签是 `<super>`/`<sub>`，
      **不是** `<sup>`——用 `<sup>` 会被当未知标签忽略、上标数字退化成普通基线数字
      （v2.16 首版 `rich()` 用 `<sup>`，姓名 `Lim1` 数字没 rise）。② 横向切换不能只在
      「方向变化」时设 `NextPageTemplate`（它是一次性的）：连续多个宽表会溢出到下一页，
      溢出的页回落到默认竖版，导致宽表被塞进竖版、左右裁切。必须**每个图/表块都显式
      声明 `NextPageTemplate`**，方向变化时才加 `PageBreak`。
    - **横放表必须旋转回正（v2.18 修正）**：期刊论文常把「宽表」旋转 90° 排在竖版页上，
      MinerU/PyMuPDF 按原样裁图，抽出的 PNG 文字是**竖向**的，成品里表格「侧躺」没法读
      （Flamme 表 1 即如此，17 列宽表被横放）。`extract_mineru.py` 新增 `detect_rotated_table()`
      ——读表格区域原生文本的 `dir`，竖向字符占多数即判横放，PIL 旋转 ±90° 回正；转正后
      宽高比 >1 自动触发横向页。检测信号：横向文字 `dir≈(±1,0)`、竖向 `dir≈(0,±1)`。
    - **图表独占一页（v2.18 修正）**：图表若与正文共享页面，溢出换页会落到默认竖版
      （NextPageTemplate 一次性 + 正文夹在图表间），方向仍会漂移。最终方案：**每个图/表块
      无条件 `NextPageTemplate` 声明方向 + `PageBreak` 强制独占一页**，方向绝对可控，
      对「中英对照精读」也是更好的排版（图表不被挤）。
    - 禁止：只修一条路线（HTML/reportlab）——两条都必须支持，否则回退时又露馅。
      **渲染类 bug 必须读到成品 PDF 的字形坐标/页面方向才算验证通过**，光看回归计数不够
      （v2.16 就因只看回归绿、没验到成品，让上标/横向两个 bug 漏到用户面前）。
71. **GPU/CUDA 探测是「发挥机器性能」的第一步，必须可观测**（v2.16）：
    - 起因：用户质疑「没发挥电脑性能」，自查发现 40+ 脚本**零处**探测显卡。
    - 落地：`detect_env.py` 新增 `probe_gpu()`（nvidia-smi → torch.cuda → wmic 三级容错），
      写 `local_config.gpu`；`run_mineru.py` 本就有 `_cuda_ok()` 自动切 device，探测结果供展示+决策。
    - 禁止：把「探测到 CUDA」等同于「已经在用 GPU」——最终要看 run_mineru 实际走的 device。
72. **迭代必须有量化闭环，不能只记「做了什么」不记「改完快多少/省多少」**（v2.16）：
    - 起因：CHANGELOG 一直只记做了什么，导致不知道哪些规则真有用、哪些该删，违背「多快好省」。
    - 落地：`metrics.py`（collect/report/cost 三层，硬指标自动落盘 reports/metrics.json +
      timings.json wall-clock），`pipeline.py` StageTimer 埋点；mtime 反推加 floor=2000-01-01
      过滤 1980 年异常时间戳。
    - 禁止：拿 token 估算冒充账单口径（`usage_from_sessions.py` 在 WorkBuddy 无会话日志不可用），
      实际费用只能由用户提供 `--actual-cost`。
73. **「自动迭代」要做成机制而非靠 Agent 记性：每篇收尾强制产出一份基于数据的迭代待办**（v2.16）：
    - 起因：迭代协议写在文档里但靠自觉执行，用户要「保证在过程中自动迭代和优化」。
    - 落地：`iterate_audit.py` 每篇收尾自动对比本篇 metrics vs 历史基线，产出
      硬指标 / 趋势对比 / 迭代建议三部分，写入 reports/iterate_audit.md；接进 pipeline finish。
      关键口径：只与「完整新结构」篇对比，排除旧 DSH 残缺 metrics（否则把 12 篇 blocks=0
      的旧篇拉低均值，得出「本篇变差」的假象）。
    - 禁止：只在对话里总结「建议加规则」却不改文件——那不算迭代。
74. **Zotero 挂回首选官方 Local API，不再依赖自定义 Bridge 插件**（v2.19）：
    - 起因：用户升级到 Zotero 10 后挂回 404。排查发现旧 Bridge 插件 `dsh-zotero-bridge@local`
      的 `strict_max_version: 9.*` 被 Zotero 判定不兼容而 `appDisabled`；v2.15 新做的
      `dsh-bridge@zengf.local`（maxVersion 已正确）虽 xpi 复制进 profile/extensions，
      却因 **Zotero 7+ 会主动禁用「自己出现在 profile 目录里」的插件**（必须 UI
      「Install Add-on From File」安装）而从未加载 → `/dsh/bridge` 端点从未注册 → 404。
    - 落地：`scripts/zotero_api.py`（标准库零依赖）三路自动降级 —— Zotero 10 官方 Local API
      （读无认证、写经 `POST /api/local/authorize` 授权，三阶段上传替换附件）→ sqlite 直写
      （Zotero 未运行）→ 旧 Bridge（仅历史兼容）。Local API 是官方维护，升级不破。
    - 关键口径：挂回不通先跑 `status` 子命令看 `local_api.ok`；`Local API is not enabled` = 用户
      没勾「设置 → 高级 → 允许其他应用通信」，不是网络/权限问题。写请求必须带
      `Zotero-Server-ID`（先 `GET /api/` 读）否则 `428`；一次性授权 key 收到 `401` 要重新 authorize。
      三阶段上传的 `md5/filename/filesize/mtime` 与 `upload` 参数必须放 **form body**
      （`application/x-www-form-urlencoded`），放 query string 会裸 500（v2.20 实测）。
    - 禁止：再靠「直接复制 xpi 进 extensions 目录」装插件——Zotero 会静默禁用，白折腾。
75. **门禁要有统一入口和总纲，换机靠「一键体检」而不是靠记性**（v2.21）：
    - 起因：门禁（两道 preflight、黄金集、隐私、README 同源、git 收口、Zotero、代理、GPU）
      散落在 SKILL.md / 适配层 / README / 迭代协议四处，靠「记忆 + 协议」维系；换电脑时
      没人能一眼看清「这台机器该过哪些关、漏没漏关」，只能一个个手动跑脚本试。
    - 落地：`scripts/gate.py` 一条命令体检四类门禁（`resources` 软件/配置/Zotero/git/代理/GPU、
      `pipeline` 流程、`quality` 质量、`meta` 门禁自检），每项给 PASS/BLOCK/WARN/SKIP +
      缺失时的补救命令，最后给「就绪/部分就绪/未就绪」总判定；`--offline` 跳过联网、
      `--json` 供脚本消费，退出码 `1` = 有必需项缺失。总纲见 `GATES.md`。
    - **元门禁（你没想到的那一类）**：门禁脚本本身是「守门人」，守门人坏了没人拦。
      `gate.py meta` 校验 12 个门禁脚本可 import（语法有效、依赖可解析），防门禁静默失效；
      配合规则 70「渲染 bug 必须读到成品字形坐标才算验证通过」，堵住「回归绿了、成品没验」的缝。
    - **换机口诀**：`bootstrap.py --remote <url>` → `detect_env.py` → `gate.py` → 补齐 BLOCK → 开跑。
      四类门禁里只有**资源门禁不随 git 走**（本机路径/GPU/代理），其余三层由版本资产保证一致，
      所以换机真正要重新体检的只有资源这一层。
    - **体检必须自动化，不靠人工记得跑**（v2.22）：`bootstrap.py` 的 `localize()` 收尾时
      **自动**跑完 `detect_env` → `paths --check` → `gate.py resources` → 黄金集，把资源门禁的
      未就绪项直接汇总进引导报告（`[资源门禁] 未就绪 N 项：…`）。用户只需一条
      `bootstrap.py --remote <url>`，看完报告照「下一步」补齐即可，不存在「忘了跑 gate」。
    - **换模型 / 换客户端不能靠当前环境隐式假设**（v2.22）：脚本里凡是「需要某解释器/浏览器」
      的地方，一律**先读 `local_config.json` 的探测结果**（`mineru_python`/`browser`/`python`），
      读不到才回退环境变量 → 常见路径 → 报错。禁止在 `pipeline.py`/`run_mineru.py` 等主链路
      脚本里写死 `~/.dsh/runtimes/...` 之类的本机绝对路径——`detect_env` 探测了却没被消费，
      正是「换台电脑就崩」的直接根因（v2.22 已把 `mineru_python` 的硬编码改成配置优先）。
    - 禁止：把门禁结论写死在文档里当常量（每台机器不同）；新增门禁脚本不接进 `gate.py`，
      让它继续散落在「记得才跑」的灰色地带。

## 2026-11 新增：Springer 双栏系统综述 + Zotero 10 写回三连坑（v2.24，Lie 2016，22 页，实测）

76. **双栏读序必须由 MinerU 原始块序号贯通到装配，不能按 (page, y) 排序**（规则 44 的真正落地）：
    - 起因：Lie 2016（Springer 双栏）首轮骨架 15/22 页出现页内 id 序号回退——摘要 Results 段被排到
      Introduction 之后，Methods 与 Results 左右栏交错。根因是 `assemble.py` 里正文与图表的 sort
      都取 `(pno, y)`，双栏必然左右交错；而 `blocks.json` 的 paragraph 顺序本来就是正确读序。
    - 落地：`extract_mineru.py` 遍历 `para_blocks` 时用 `enumerate` 给每个 paragraph / region 写 `seq`
      （MinerU 顺序 = 左栏自上而下 → 右栏自上而下）；`assemble.py` 的 sort 改为 `(pno, seq)`，
      旧产物缺 `seq` 时退回 `10000+y`（等价于旧行为，向后兼容）。跨页续句合并发生在排序之前，
      排序改对后终稿顺序与合并时一致，还额外暴露出一处真实的跨页断句（H-续句 BLOCK）。
    - 判据：检查骨架每页数字 id 是否单调递增；不递增就是读序错，**不能进翻译**（译完再修要连译文一起改）。
    - 禁止：靠 y 坐标或 x 阈值猜栏；改 seq 不跑黄金集。
77. **同页多图被合并成一个 image block 时按内嵌图 bbox 拆分；图注尾部会被误判成脚注**：
    - 本篇 p3 有两张图（PRISMA 流程图 + 听阈图），MinerU 只输出一个 figure 区域（rect 覆盖整条右栏），
      图 2 图注尾部「percentile, 3–6 kHz, better ear by age…」被 `extract_footnotes.py` 判成「脚注 90」
      （marker 其实是「90 percentile」里的数字）。
    - 做法：`page.get_images(full=True)` + `get_image_rects(xref)` 取每张图真实 bbox 分别裁图；
      从原生文本层按图注区 clip 重建完整 caption；删除误判脚注块，同步 `regions.json` 保证回归计数一致。
    - 判据：某页 `blocks.json.images` 数 > 该页 figure 区域数，或 figure caption 编号不连续 → 必查。
78. **渲染器与外部 API 的「可选字段」必须兜底，写回成功一律以回读为准**（本轮三连坑）：
    - `render.py` 头部直接索引 `m['title_en']`，meta 没写全就 KeyError，整条 HTML 路线崩掉并静默回退
      reportlab（版式更差）→ 溯源字段统一 `m.get(k) or ""`。
    - Zotero 10 Local API 批量写响应是 `{"successful": {"0": {"key": ...}}}`（**字典**不是数组），
      旧代码 `obj["successful"][0]` 抛「解析新附件 key 失败」，但 attachment item 其实已建好 →
      统一 `_first_success_key()` 兼容 dict/list，并让「同名无 md5 的空壳附件」续传而非重复新建。
    - note 类型**没有 title 字段**：传了返回 HTTP 200，body 却是
      `failed: "'extra' is not a valid field for type 'note'"`，只看状态码就是「假成功」（笔记一条没建）。
      标题写进正文首行 `# ...`，并显式检查 `failed`。
    - 判据：写回后 `item <key>` / `/children` 回读到附件文件非空、笔记正文含标题，才算挂好；`ok:true` 不算。
    - 附带修尺子：`rules_check.py` 的 `NEG_EN` 加 `(?!-[a-z])`，避免行末断字 `Nor-wegian` 里的
      "Nor" 被当否定词报假 FAIL（本篇 p1-10）。

## 2026-11 新增：换模型 / 换客户端的普适性（v2.25，Hy4 模型回归测试实测）

79. **「换模型 / 换客户端」是回归测试，不是「应该能跑」的假设；四个隐式依赖必须显式化**：
    - 起因：用户用 Hy4 模型在新对话框跑「Occupational Noise Exposure and Hearing」（Lie 2016），
      反馈「成品效果差（似乎没弄完）、速度慢、token 多、没报用时/token/费用」。实测该篇**其实跑完了**
      （59 页、209 条翻译齐全、门禁 0 BLOCK、Zotero 挂回成功），「没弄完」是**版式降级 + 没报用量**
      造成的观感。真根因是四个「换环境后失效的隐式假设」：
    - ① **「主动报用量」断链**：`SKILL.md` 交付门槛还写「跑 `usage_from_sessions.py` 报费用」，
      但它依赖 DSH 会话日志，WorkBuddy/换客户端后跑不通；适配层说改用 `usage_report.py`，
      两处文档打架 → 「对话里主动报 token+费用」这条硬门槛没人执行。
      落地：交付门槛统一到 `usage_report.py` 口径（跨客户端通用），`--model` 必须显式传。
    - ② **模型名从没被记录**：`usage_from_sessions.py` 硬编码 `--model default=deepseek-flash`、
      SKILL.md 示例写死 `deepseek-flash`，换模型后模型栏空、费用单价算不出。
      落地：`usage_from_sessions.py`/`usage_report.py` 的模型名一律「命令行 > `local_config.json`
      的 `llm.model` > 兜底」，缺省时 `usage_report.py` 显式 `[WARN]` 而非静默「未记录」。
    - ③ **渲染降级静默**：HTML 路线 `KeyError` 崩掉后静默回退 reportlab（版式更差），报告里没醒目标注。
      落地：`pipeline.py` 记 `render_route`（`html` / `reportlab(html-failed)` / `reportlab(no-edge)`），
      写进 metrics 并在 FINISH 打印醒目标记「[!] 成品为 reportlab 降级版式」。
    - ④ **子代理超时盲重派**：换模型后超时/推理行为变了，审校 24 分钟含一次超时重派 15 分钟。
      落地：模型名进 `local_config.json`，后续可按模型配超时/档位（本轮先把模型名打通，超时策略待实测）。
    - 判据：交付时看 `usage_artifacts.md` 的「模型」栏是否有值、FINISH 输出是否有 `render_route`；
      模型栏「未记录」或渲染路线缺失 = 没走完这条规则。
    - 禁止：换模型/换客户端后仍用 `deepseek-flash` 的写死默认值；把「回退 reportlab」当正常路线
      不标注；交付时因「跑不通 usage_from_sessions」就干脆不报用量。

80. **「手动填写」能自动的一律自动，不能自动的降到最低成本并说清为什么**（v2.26）：
    - 起因：用户反馈「手动填写很困难，为何不能自动填」。此前 `usage_report.py` 的 `--pages`、
      `--model` 要人传；`local_config.json` 的 `llm.model` 字段在 v2.25 就建了却**从没人/机制填**，
      等于一个空壳。真问题是：脚本层拿不到「当前会话主模型」这个信息（WorkBuddy 环境变量里没有，
      只有 `WORKBUDDY_VLM_MODEL` 那个视觉模型），所以模型名**必须**由「派子代理那一刻」的 Agent 落盘。
    - 落地（按「能自动 → 半自动 → 不能自动」三级）：
      * **页数自动数**：`usage_report.py` 缺省 `--pages` 时用 PyMuPDF 从 `<work>/source.pdf`
        自动读 `page_count`，读不到才记「未记录」，不再要求人传。
      * **模型名自动落盘 + 四级兜底**：`pipeline.py prepare` 新增 `--model`，把值写进
        `<work>/model.txt`（只有派翻译子代理那一刻的 Agent 知道当前模型）；`usage_report.py`
        缺省 `--model` 时按「命令行 > work/model.txt > local_config.json.llm.model」四级解析，
        三级全空才 `[WARN]`。换模型/换客户端后，Agent 只需在 `prepare` 时多传一个 `--model`。
      * **实际费用不可程序化获取**：只有服务商账单页知道，任何脚本都拿不到（除非接账单 API）。
        这是**唯一**必须人工的一项，已降到「抄一个数」——`--actual-cost` 传一个数即可，
        拿不到就写「未记录」，绝不拿估算冒充。
    - 判据：交付时 `usage_report.py` 不带 `--pages` / `--model` 也能出「页数」与「模型」两栏有值
      （前提是 `prepare` 传了 `--model`）；「实际费用」栏应显示「未记录」或一个真实账单数，而不是估算。
    - 禁止：给 `usage_report.py` 加「猜模型名」的启发式（环境变量里没有主模型信息，猜了会错）；
      把「实际费用」用 token 估算值冒充；因为「填起来麻烦」就干脆不报用量（违背规则 79 ①）。
    - 补丁（v2.27 实测两处）：`_pdf_pages` 必须同时看 `<work>` 的**上一级**（调用方传 `<work>/work`，
      而 `source.pdf` 在 `<work>/`，只查传进来的目录会永远「未记录」）；`rv_out` 必须同时统计
      `fixes[].edits[].replace`（patch 模式默认形态），只认 `zh` 会把审校输出算成 0。

81. **原文文本层不可信时，换文本源；空格、断字、跨页、标题都要有判据**（v2.27，Biometrics 篇实测）：
    - 起因：Yang 2024（Biometrics 9 页）双栏统计论文，抽取后空格率只有 **0.062**（正常英文 0.15），
      正文成 `Softclassificationandregressionanalysisofaudiometric`，表注成
      `TABLE1Averagedhardandsoftclassificationresults`——译文与英文原文双双不可读。
    - 根因：该 PDF 由 InDesign 排版，**把空格单独编码成 span**（宽约 3.35pt，起点等于前一词末端、
      末端与后一词重叠），而 `native_in_rect` 里 `if not sp["text"].strip(): continue` 直接丢掉了这些
      span；词间空格只能靠 `gap > 0.28×字号` 兜底，而该 PDF 真实空格 gap 只有 **0.27×字号**，差 0.01 全丢。
    - 四级落地（缺一层就会在下一篇复发）：
      * **81a 保留空格 span 并判真假**：空格 span 起点恒等于前一词末端，区别在「后一词」是否真的前移。
        实测 4420 个空格 span 呈双峰：词内伪空格（kerning）间隔 ≈0，真实词间空格 1.5–3.1pt。
        阈值取 `0.13×字号`（9.5pt→1.24pt）落在两峰之间。
      * **81b 换文本源**：当 PDF 文本层把**单词切成碎片**（`clas sifica tion`，gap 达 1.5–2pt，
        调阈值已无解）或空格率 <0.10 时，用 `extract_mineru.py --text-source mineru`
        （`pipeline.py prepare --text-source mineru`）。代价是行内公式下标被拍平（π_{ijt}→πijt），
        但单词完整；9 个公式与 5 张表都是原图裁切，公式主体不受影响。
      * **81b-2 行末断字**：本篇 191 处行末连字符几乎全是排版断词（`phe-notype`、`es-timate`）。
        判据（宁留不错删）：右半大写起首（`Age-|Related`）、左半以数字结尾（`3-|year`）、
        或连起来正好是**本篇术语表里的词**（`older-normal`、`age-related`、`follow-up`）→ 保留连字符；
        其余去掉连字符还原成词。保护表来自 `<work>/glossary_meta.json` 的连字符词条。
      * **81c 跨页续句与标题**：跨页断句常被页首公式图打断（`…quanti` → 公式图 → `andcov(…)`），
        旧 `merge_cross_page` 要求 `out[-1]` 就是上一段，于是永远合不上（Gate 1 H-续句 BLOCK）。
        改为允许中间最多跳过 3 个 equation/figure/table；上一段以 `:;` 结尾仍不合并（`It follows that:` 那类）。
        另：文档大标题超过 90 字时旧逻辑判成正文（渲染后无大标题，J-标题 WARN），
        改为 MinerU 标 `mineru_type=title` 且首页首块即认 `kind=title`。
      * **81d 黏连闭集修复**：MinerU 个别位置漏空格，产出 `ofBiostatistics`、`oftheAmerican`、
        `StatisticalAssociation`（audit 判排版错误，本篇 8 条全是这类）。只做闭集修复：
        功能词黏连、`of + 大写词首`、形容词词尾(al|ic|ary|ive|ous) + 大写词首。实测 8 → 3 条。
    - 判据：抽取后先看**空格率**（`sum(text.count(' '))/len(text)`），正常 0.14–0.16；
      <0.10 就是文本层损坏，必须换文本源，不要靠调阈值硬修。
    - 禁止：把阈值一路调小到 0.05（词内伪空格会全部变成空格，`clas sifica tion` 反而更多）；
      在 PDF 文本层上做「猜词」修复；因为「MinerU 拍平下标」就不敢换文本源（单词完整更重要）。

82. **校验器的尺子也会错：数字等价、公式块、保留英文条目，三处都要先定性再改译文**（v2.27）：
    - 起因：本篇初检 qa FAIL 4 / WARN 27、rules 29 条，逐条定性后发现**没有一条是译文错**：
      4 个 FAIL 全来自 `1 in 3`→「三分之一」、`more than 1`→「一种以上」，
      以及公式被拍平后 `−20m=1`→`Σ_{m=1}^{20}`（译文比原文更规范）；21 条术语 WARN 里
      有「「OR」应为「OR」」这种自相矛盾告警，其余是**术语表 value 定得过死**。
    - 三处修法（改检查器 + 改术语表，不改译文）：
      * **数字 1 的中文数词**：`2–10` 早已放行，唯独 `1` 因「一」无处不在不敢放行。新增两条强形态：
        「一 + 量词（种/项/名/个/次…）」与「`1 in N` ↔ N 分之」。
      * **公式块数字**：公式密集块（Σ/^{/_{/希腊字母/`=` 合计 ≥3）里，原文数字是 `Σ_{l=2}^{3}`
        被拍平后的残渣（`3l=2`、`120`），译文若还原成规范 Σ 写法，逐字比对必然失败。
        降为 WARN 并写明「需人工核对」，**不静默放过、也不冤枉正确译文**。
      * **术语表三条纪律**：① `term_zh == term_en`（保留英文，如 OR/QDA）**不参与校验**，
        否则会报「「OR」应为「OR」」并逼译文把可读的「优势比」改回 OR；② value 必须是
        **最小可匹配词**（`estimate→估计` 而不是「估计值」、`correlation→相关` 而不是「相关性」、
        `metabolic→代谢`、`sensory→感觉`、`bootstrap→自助`），过死的名词形态会逼出翻译腔；
        ③ 术语表条目改动后必须**注入回 skeleton** 再重跑 check——`pipeline.py check` 会从
        `skeleton_fn.json` 重建 bilingual，只改 `glossary_meta.json` 会被覆盖（实测踩过）。
    - 判据：改完检查器后再看 FAIL 数；本篇 4 FAIL → 0，WARN 27 → 8，rules 29 → 10。
    - 禁止：为了让机检数字好看去改译文（那是拿译文迁就尺子）；把「降 WARN」当成「已核对」。

83. **翻译记忆回流要分层：跨词切片不进译前指南，本篇术语表优先于跨篇记忆**（v2.27，Biometrics 篇实测）：
    - 起因：`build_memory.py` 用**字符级 diff** 从审校 patch 里抽「错译 → 正译」，
      而 `pipeline.write_guide()` 把整个 `term_fixes.json` 原样塞进译前指南并写「**必须遵守**」。
      本篇回流抽出 13 条，其中 `由 → 以`、`定 → 设`、`略 → 更`、`分类 → 项`、`间 → 下二者`
      根本不是术语，是**句内切片**；一旦当全局替换指令下发，就是把正常句子改成病句。
      历史 82 条里同类占 51 条（`在 → 测量`、`学 → 图`、`会使 → 与`），属长期在污染译前指南。
    - 两条纪律（`build_memory.injectable()` + `pipeline.write_guide()`）：
      * **结构可注入性**：任一侧仅 1 字 / 边界是虚词（之的着了是在和与或由对为被把而则也就都更最不…）/
        含数字 / 左侧非中文且 <3 字符 → 判为跨词切片，**不入库**（完整句子与理由已在
        该篇 `reports/changes.json` 留档）。本篇 87 条里只有 36 条过筛，13 条新条目只剩 5 条。
      * **本篇术语表优先**：历史改法的 `wrong` 与本篇术语表任一 `zh` 互相包含即判冲突、不注入。
        本篇由此挡下 `函数→影响`、`数据→丰富信息`、`因素→物质`、`方案→研究`、
        `似然→可能性`——最后一条若真下发，下一篇统计论文会把「最大似然」全改成「最大可能性」。
      * 指南措辞从「必须遵守」改为「**参考示例，同语境才照做**」，并写明单位 / 统计术语 /
        机构缩写一律听术语表或保留原文（`dB → 分贝`、`kHz → 千赫` 这类历史条目本就不该全篇套）。
    - 判据：`build_memory.py` 打印「累计 N（可注入 X / 历史仅留档 Y）；跳过跨词切片 Z」；
      指南头部打印「可用 A 条 / 留档 B 条 / 与术语表冲突 C 条」。本篇实测 87 / 36 / 51 / 9（新跳），
      指南可用 31 条（5 条让位术语表）。
    - 回归：新增 `fixtures/mem_inject`（`kind: memory`，8 条合成 patch → 断言 2 注入 / 5 跳过 1 无片段），
      `regression_suite.py` 与 `snapshot_case.py` 都支持 `memory` 类型（靠 `build_memory --report` 的机器可读判定）。
      已反向验证：把「应注入」的条目写进 `must_reject` 会 FAIL，不是永远 PASS。
    - 禁止：为了让指南「看起来丰富」把留档条目也注入；删掉留档条目（它们是跨篇证据，只降级不删）。

## 2026-12 新增：Frontiers 单栏 + 软连字符断词 + 尺子三处（v2.28，Ye 2026，9 页，实测）

84. **软连字符（U+00AD）在行末表示「断词但不画连字符」，必须直接拼接**：
    - 起因：Ye 2026（Frontiers in Public Health，9 页单栏）抽取后正文成 `tran sition`、`deter mine`、
      `esti mates`、`perspec tive`、`mecha nisms`、`simul taneously`，全文 98 处——每处都是行末
      软连字符被删掉后，换行被 `\s+` 压成空格。
    - 根因：`clean()` 先 `translate` 掉 `\u00ad\u00ac`，再 `re.sub(r"\s+", " ", t)`；对「硬连字符」
      （`conse-quence`）有 `-\s*\n\s*` 专门保连字符，对**软连字符没有对应分支**。
    - 落地：`clean()` 开头先 `re.sub(r"[\u00ad\u00ac][ \t]*\n[ \t]*", "", text)` 直接接上，
      再删残留软连字符。实测：本文 98 处断词归零，句意恢复。
    - 判据：抽取后抽查 `\b[a-z]{2,6} (tion|sion|ment|ness|ity|ing|ive)\b` 这类「两段都不像词」的组合，
      或在 PDF 里数「行尾以 U+00AD 结束」的行数（本篇 98 行），两者应能对上。
    - 禁止：把软连字符统一替换成空格（等于把每个断词都拆成两个词）；也不要把它当硬连字符保留。

85. **qa 的数字比对要认「日期前导零」，否则每条日期都报数字丢失**：
    - 现象：`Received: 31 January 2021 / Accepted: 02 March 2021` 译作「2021 年 3 月 2 日」，
      qa 把 `02` 当普通数字，报 `原文数字未在译文中原样出现: ['02']`，直接 FAIL 卡交付。
    - 落地：`covered_by_equiv()` 加一条——`0\d` 形态且去零后的数字在译文里独立出现（`(?<!\d)2(?!\d)`）即放行。
      只认两位前导零（01–09），不碰 `0.05` 这类小数。
    - 连带：`fixtures_full/wang2021_full` 的 `qa.fail` 由 3 预期正确化为 2（该案例的第三条 FAIL 正是
      「02 March 2021」），按迭代协议更新副本基线并在 CHANGELOG 写明理由。

86. **「自动填」的探测顺序错，会把中间产物当源文件**（`usage_report.py` 页数）：
    - 现象：`usage_report.py <work>/work` 报「原文页数 34」，实际 9 页——它按
      `(w, w.parent, w/"work")` 逐层找 `source.pdf`，但每层又顺手 `glob("*.pdf")`，
      于是 `work/sample_raw.pdf`（34 页的渲染中间产物）先于 `../source.pdf` 被命中。
    - 落地：分两轮——**第一轮只找显式的 `source.pdf`（跨候选目录）**，都找不到才退到「目录里任意 PDF」。
    - 判据：换机器/换目录结构后先看 `usage_artifacts.md` 的「原文页数」是否等于源 PDF 页数；
      不等就是又命中了中间产物（`sample_raw.pdf`、旧版成品等）。
    - 禁止：靠 `--pages` 手动填来绕过（规则 80 的初衷就是「能自动的不许手动」）。

### 同轮附带修的三处（都属于「尺子/渲染」，不是译文错）

| 位置 | 现象 | 修法 |
|---|---|---|
| `rules_check.py` `HEDGE_EN` | `plausib\w+` 把 **plausibility**（数据合理性，如 anthropometric plausibility）当限定语，`plausible` 才该算 | 收窄为 `plausibl[ey]`；实测本篇 2 条假 FAIL 归零 |
| `rules_check.py` `HEDGE_ZH` | `could` 译作「是否有助于」、`could not verify` 译作「无法核实」都不在词表里，被判「未见限定词」 | 补 `是否 / 无法 / 难以`；本篇 2 条假 FAIL 归零（规则 82 同源） |
| `build_pdf_reportlab.py` | ① 「原文 p.X」样式写死 `fontName="Helvetica"`，中文渲染成**豆腐块** `■■ p.4`；② meta 标题与正文 title 块各印一遍；③ 人名行 en/zh 逐字相同也印两遍 | ① `src` 样式改 `CJK`；② meta 有标题时跳过正文 title 块；③ `norm(zh)==norm(en)` 时只印一次 |

> 本篇结论：Edge/Chromium 在本机 `--headless=new` 下**静默退出、不产 PDF**（连最小 HTML 也复现，
> 与沙箱无关），因此本机实际一直走 `reportlab` 回退路线。渲染类 bug 因此必须按规则 70
> 「读到成品字形坐标/截图」验证，光看回归计数会漏（本轮 `■■ p.4` 就是这样发现的）。

## 2026-12 新增：把「慢和贵」当成一等 bug 来修（v2.29，两篇实测倒查）

87. **成本的主因是主会话往返次数，不是翻译：先量往返，再谈优化**：
    - 实测（会话日志 `rawUsage` 逐条汇总，非估算）：Ye 2026（9 页）主会话 **190 次调用 /
      32.6M 输入 token / 90.6k 输出 / 31 分钟**；同一 session 里翻译+审校 31 个子代理合计
      只有 **5.8M 输入 / 754k 输出**。Lie 2016（22 页）主会话 176 次 / 18.1M。
    - **9 页比 22 页更贵（32.6M vs 18.1M）**，因为主会话**复用了上一轮的上下文**（起步就 150k+），
      而且 135 次调用里有大量「确认一下」。结论：单篇必须在**干净会话**里跑，且往返要有预算。
    - 判据：`metrics.json` 的 `minutes_total` 只统计脚本时间（0.19 分钟），所以「慢」100% 在编排层；
      只要主会话调用数 > 40，就说明有确定性工作没下沉。
    - 禁止：用「模型慢/网络慢」解释耗时而不看调用数；在长上下文会话里连跑多篇。

88. **确定性步骤必须一条命令跑完，禁止「跑一段→看输出→再跑一段」**：
    - 落地（v2.29 新增四个脚本/子命令，全部 0 token）：
      * `autometa.py`：从 Zotero 条目取标题/期刊/DOI/年份 + 从 `tm/base_glossary.json`（143 条跨篇底）
        **按本篇正文命中裁剪**注入术语，替代「读首页 → 手写 40–180 条术语」。实测 BMC 篇命中 77 条。
        `--domain <name>` 启用学科层（`tm/domains/<name>.json`），使该学科内译法稳定的词
        （regression / distribution / standard deviation…）不再被 AMBIGUOUS 跳过（规则 111）。
      * `layout_probe.py`：版面自检，auto 档（重复块/段内重复尾/标题重复/空块/字符卫生）直接原地修，
        report 档（题注混正文/降部残片/续句未合并）只报 id，接在 `prepare` 里自动跑。
        **判据必须防误删**：dup-block 只对 para↔para 且包含比 ≥1.6 生效（早版把 title 和
        「Supplementary material」小标题当重复删了）；题注判定要排除「Table 1 shows…」这类正文句。
      * `pipeline.py deliver`：应用修订→脚注索引→Gate2→渲染→**成品自检（带 --pdf）**→回归六项→
        用量→黄金集快照→Zotero 挂回+回读→打印 15 行摘要。以前这是 30–40 次往返。
      * `write_packets()`（在 `check` 里）：给每个审校子代理生成**单文件** `review_NNN.packet.md`
        （本块条目 + 本块 findings + 本块涉及术语），替代「读 25KB JSON + 全篇清单 + 13KB 指南」。
        实测单块 42KB → 22KB，且 findings 不跨块干扰。
    - 禁止：把 `deliver` 拆开手动跑；新增收尾步骤不接进 `deliver`。

89. **机器能力位要探测一次就缓存，不要每次「先试失败再回退」**：
    - 本机 Edge `--headless=new` 静默不产 PDF（v2.28 已确认）。旧 `finish` 每次仍先跑 HTML 路线、
      失败再回退 reportlab：白花 2 次往返 + 十几秒，且报告里说不清是「机器不行」还是「这次坏了」。
    - 落地：`pipeline.edge_capable()` 探测一次写入 `local_config.json` 的 `render.edge_headless_ok`
      （本地配置、不入库），之后直接选路；`--no-edge` 仍可强制。
    - 禁止：把「回退 reportlab」当异常反复重试；把能力位写进 git 资产（每台机器不同）。

90. **参考文献识别要覆盖「编号但无括注年份」的体例，且允许被分栏切开的续段**（v2.29，两篇实测）：
    - 现象：BMC 篇 `mark_sections` 一个块都没标（`no_translate=0`），22 条文献被送进翻译；
      Frontiers 篇 200 条待译里 34 条是文献。旧判据 `^[A-Z][^.]{0,60}\(\d{4}\)` 只认
      「姓 + (年份)」，而 Vancouver/AMA 体是 `1. Benedetti A, Abrahamowicz M. … Stat Med. 2020;39:…`，
      **没有括注年份**，第一条就判「文献区结束」。
    - 落地：`REF_NUM = ^\d{1,3}\.\s+[A-Z]` **且** 全文含 1950–2049 的年份；另允许
      「文献区内小写起首的块」继续标 `no_translate`（分栏/分页把一条文献切成两块，
      `p16-25 = "analysis of national school health surveys from 2000 to 2019…"`）。
      实测：BMC 2→3 块、Frontiers 1→36 块、其余三篇不变；待译条目 200→166。
    - 判据：`pipeline prepare` 打印的「待译条目」应显著小于「骨架块数」；两者接近或相等
      就是文献没被排除，先修 `mark_sections` 再花钱翻译。
    - 禁止：按页正则整页 DROP（规则 51）；把「参考文献区」写死成某个具体标题字符串。

91. **机检的「缺限定词 / 缺标点 / 缺数字」三类告警，先把元信息行与固定短语摘干净**（v2.29）：
    - R3.1：期刊首页元信息（CORRESPONDENCE + 邮箱、RECEIVED/ACCEPTED 日期、CITATION、
      running head、作者上标行、单位行）本来就不以句号结尾。旧判据只看「有没有 .!?」，
      而 `18092713165@163.com` 里的点让它被当成句子 → 一页 15 条 WARN。修法：先判 `meta_like`
      （含 `@`/http/doi/日期标签/`(年份)`）直接放行，再判跨页续句（下一块小写起首）。
    - R1.4：`physiologically plausible range/values` 是**数据合理性判断**，不是对结论的限定；
      `plausib[ey]` 命中的要先被 `HEDGE_NOISE` 摘掉，否则报假 FAIL。
    - qa 数字：`Grades 1–6 ↔ 一至六年级` 属区间端点的中文数词，加等价判定放行
      （与规则 82「一 + 量词」同源，但区间形态是 `一至六`，不在量词表里）。
    - 判据：WARN 集中在同一页且都是「作者行/日期行/邮箱行」→ 一定是尺子，不是译文。
    - 禁止：为了让数字好看去改译文；把 WARN 直接升成 BLOCK 卡门禁（这些形态是原文事实）。

92. **出版社家具整块丢弃，不要翻译也不要进 PDF**（v2.30，BMC 篇实测）：
    侧栏推广条（"Ready to submit your research" / "Choose BMC and benefit from" /
    "This article is protected by copyright" / "Downloaded from http"）常被文本层**印两遍**，
    出现在正文流里。判据必须是**固定短语**，不能用「一段话重复两次」——同一句结论出现在
    摘要与结论是正常的，启发式去重会删掉真内容。落地：`layout_probe.py` auto 档
    `publisher-furniture`（`prepare` 已调用），auto 明细里能看到删了哪个 id。

93. **三处容易把「正确译文」判成错的尺子**（v2.30，三篇共 4 条 FAIL，3 条是尺子错）：
    - 欧式小数：原文 `P < 0,01` 中文写 `P < 0.01`。**不能**在 en 上全局把「逗号+两位数字」
      换成小数点——引用编号 `[11,12]` 会变成 `[11.12]`，于是 11 与 12 双双「丢失」
      （v2.30 真实误伤）。只能在该数字的比对环节放行。
    - 年代 → 世纪：`the early 1900s ↔ 20 世纪初`，字面 1900 不存在，不该报数字丢失。
    - 英文序数上标：`5^{th} grade ↔ 五年级`，中文序数不用 th；只在译文出现「…年级 /
      第…」时放行，别把 `^{1,2}` 这类引用上标一起放过。
    - 中文否定词要含「而非 / 而不是」：`explained …, not by school characteristics ↔
      「…来解释，而非由学校特征来解释」` 曾被 R1.4 判成"译文未见否定"。

94. **机器已经算出来的结论，不要让模型手抄进笔记**（v2.30）：
    `pipeline.py deliver` 自动生成 `reports/项目备注.md`（条目/成品/门禁/机检/规模/已知事项/
    未做句级校对）并写入 Zotero 笔记。要改内容就改该模板，不要在对话里重写一遍——
    那是一次完整上下文往返，换来的只是同一批数字。

95. **群组文库的增删改查全部可用；「只读」是三个假象叠加造成的误判**（v2.30 曾误判，v2.32 纠正）：
    条目在 `libraryID>1` 的群组库时，API 路径是 `groups/<groupID>`（注意 **groupID ≠ libraryID**，
    本机 libraryID=5 → groups/5395376）。当时看到「写请求 20s 无响应 / 回读说没挂上」就下了
    「Local API 对群组库只读」的结论，**是错的**。2026-12-04 逐项复测，三个真原因：
    - ① 用 `users/0` 取群组条目必然 404 → 必须先 `_lib_prefix()` 解析到 `groups/<gid>`。
    - ② **POST 体必须是 JSON 数组**（`[{...}]`）。传单个对象返回 `400 Uploaded data must be a
      JSON array`——这条错误被当成「写不进去」，其实只是格式。
    - ③ `GET .../items` 与 `GET .../items/<key>/children` 对群组库**恒返回 `[]`**（单条目 GET 正常）。
      于是「明明挂上了」在回读里看不见 → 判定失败 → 重挂 → 一个条目堆了 5 份 14MB 副本。
    落地（v2.32）：`children_of()` = API 优先、空则读 sqlite；`attach` 按文件名 + md5 幂等，
    同名不同内容走三阶段替换；`verify` 读**真实文件字节数**；`pipeline.deliver` 不再降级，
    群组库与个人库走同一条路，摘要标注「群组文库 / 我的文库」。
    判据：`zotero_api.py verify <key>` 返回 `ok:true`，且两个库的条目都出现「1 份原文 + 1 份双语」。

96. **不要用临时脚本改 `chunk_*/trans_*/bilingual.json`，要改就改脚本并留回归案例**（v2.30 血泪）：
    本轮为了清掉「`en` 为空的图注条目」，用行内脚本按 `en` 为空过滤了 trans 文件，
    结果把**整个文件的合法条目一起清空**（5VGK/4IB2 全靠 `cache.jsonl` 才恢复，
    HEWNNG6D 有 27 条无缓存只能重译）。
    - 「全部条目命中缓存 → emit 产出 0 块」是**正常终态**，不是错误：`check` 现在先用
      `_uncached_tasks()` 核对覆盖，全覆盖就直接合并。
    - 数据修复只能做「加」或「删指定 id」，并在动手前把要删的 id 列出来；批量过滤一律
      先写 `--dry-run` 输出到文件看一眼。

97. **一个作业单元派一个子代理，不要把多个单元串给同一个子代理**（v2.31 实测，反直觉）：
    10 篇 111 页的 A 组把 4–6 个单元串给一个子代理，子代理侧 **0.327M token/页**；
    3 篇 31 页的 B 组一单元一子代理 **0.128M token/页**（省 61%）。原因：串行代理每完成一次
    工具调用都要把**累积上下文**重发一遍，省下的固定开销（系统提示约 2k）远小于涨上去的重发量。
    `brief.py --per-pack` 默认 1；只有「并发子代理数被平台卡死」时才合并。
    同时把提示词压到一句话：`读 <译卡> 并照它做，只回 done。`（45 字，实测足够——规则都在卡里）。

98. **批次是一等对象：plan 一次、每个阶段一条命令、多机按分片领取**（v2.31）：
    `batch.py plan --from-json <scan.json> --keys A,B,C --shard-count N` 建批次（复制 PDF、取元数据、
    算 label、按页数 LPT 贪心均分）；`prep/check/deliver --batch <json> --jobs N` 多进程跑完一个阶段；
    `packs` 打印可直接复制的派活清单；`status` 出矩阵；`export --shard i/N` 导出可搬运清单。
    换机器只换 `--shard`，产物路径不变即天然汇合。`doctor` 先报能力（CPU/内存/MinerU/渲染/Zotero），
    16 核 16 GB 上 `--jobs 4` 抽取 0.03 分钟/页——**并行度是免费的效率，不用就是浪费**。
    注意：`emit` 不会清理上一轮的 `chunk_*.json`，重发前必须先删，否则新旧块混在一起（本轮踩过）。

99. **`error_patterns` 只收泛化句式建议，不收具体论文整句**（v2.31，公开库硬约束）：
    整句必然含真实正文，进 `tm/` 就会被公开门禁拦；更麻烦的是 **git 历史擦不掉**。
    本轮 `build_memory` 把机构地址、缩略语表、方法学长句一并收成「整句模式」，
    24 条里 22 条必须清除。判据：`reason` 非空且不含具体研究内容（机构名/队列名/检索式）才收；
    `wrong/right` 只放合成示例。词级纠正（`term_fixes`）不受此限，它本来就是最小片段。

100. **Zotero 的「增删改查」四个动作各有必带的头/体，缺一个就伪装成「没权限」**（v2.32，逐项实测）：
     与群组库无关，个人库同样适用；四条全部在 `scripts/zotero_api.py` 里封好：
     | 动作 | 命令 | 必带 | 缺了会怎样 |
     |---|---|---|---|
     | 增（附件） | `attach <key> <pdf> [--title] [--replace]` | 数组体 + 三阶段 `file` 上传 | 对象体 → `400 must be a JSON array` |
     | 增（笔记） | `note <key> --title <t> --text-file <md>` | 数组体；note 无 title 字段 | 传 title → 200 + `failed`（假成功） |
     | 查 | `item <key>` / `children <key>` / `verify <key>` | 群组库列表端点为 `[]` | 只信 children → 误判「没挂上」 |
     | 改 | `update <key> --field title=... [--tag x]` | `If-Unmodified-Since-Version` | 缺 → `428` |
     | 删 | `delete <key>` | `If-Unmodified-Since-Version` | 缺 → `428`；别删库，走 API |
     | 去重 | `dedupe <key> [--apply]` | — | 不清会越积越多（同名同大小） |
     | 收拾 | `tidy <key> --pdf <成品>` | — | 去重 + 覆盖同名附件 + 回读，一条命令到位 |
     | 自检 | `selftest <key>` | — | 增改查删四步跑一遍，两库各测一次 |
     - **重复的真正来源是「重渲染」不是「群组库」**：同一篇每跑一次 `deliver` 都会重新渲染，
       字节不同 → md5 不同 → 旧逻辑无 `--replace` 就再挂一份。实测 10 篇里有 8 篇个人库条目
       各积了 3–5 份（个人库 `children` 是好的，照样重复）。现在同名不同内容**自动替换**，
       同 md5 直接 `skipped`；`tidy` 兜底清理历史遗留。
     - **sqlite 读取必须带 WAL**：旧 `_ro()` 只 `copyfile(zotero.sqlite)`，Zotero 10 的写操作先进
       WAL，副本里看不到刚挂的附件/笔记（这是「挂上了却回读不到」的第二个来源）。现在优先
       `file:...?mode=ro` URI 直连，失败才「主库 + `-wal` + `-shm` 三件一起复制」。
     - **Zotero 10 的 `itemAttachments` 没有 `filename` / `md5` 列**：文件名在 `path`
       （`storage:xxx.pdf`），散列在 `storageHash`。按 Web API 字段名写 SQL 会 `no such column`，
       被 `except` 吞成空清单——**任何「查询为空」的兜底都要先确认是真的空，还是 SQL 报错被吞**。
     - 判据：`verify` 的 `ok:true` 必须建立在「附件有 title + storage 文件字节数 > 0 + 笔记正文 > 20 字」
       三件事上；`dedupe` 之后同一条目只该剩 1 份原文 + 1 份双语 + 1 条说明笔记。

101. **Zotero 的启停是流水线能力，不是「让用户去点图标」**（v2.33，用户明确要求）：
     Local API 只存在于 Zotero 运行期间，端口 `10061` 是**软件没开**、不是权限问题——这条区分
     比修复本身更重要，否则「核对失败」会被误读成数据丢了。落地 `scripts/zotero_ctl.py`：
     | 命令 | 语义 | 实测 |
     |---|---|---|
     | `status` | 进程 + `local_api.ok` + `server_id` + exe 路径 | 三个 PID、API 200 |
     | `ensure` | 没开就开、已开不动（流水线默认动作） | `noop` / `started` |
     | `start [--wait 120]` | 拉起并轮询到 API 就绪 | **4.4 秒** |
     | `stop [--force]` | 默认优雅关闭（Zotero 自己合并 `-wal`） | `stopped` |
     | `restart` | 关→开，用于让 sqlite 落盘后再读 | 16 秒，PID 变化 |
     - **优雅关闭优先**：`taskkill /IM zotero.exe`（不带 `/F`）等价于点窗口关闭，`-wal` 会合并；
       `--force` 只在卡死时用，之后必须回读 sqlite 确认没丢最后一次写入。
     - **`deliver` 已内置 `ensure`**：挂回前先确认通道，失败才打印手工指引；批量跑机房机器
       （不允许弹窗）设 `ZB_NO_ZOTERO_START=1` 关闭自动拉起。
     - **不要为了读 sqlite 就让用户关软件**：Zotero 运行时读副本（带 WAL）就够；只有直写才要求退出。
     - 判据：任何「挂回失败」先 `zotero_ctl.py status`，`local_api.ok:false` 就先 `ensure`，
       确认通道活着再谈权限/数据——**先证明通道，再证明数据**（规则 100 的同一条道理）。

102. **表格「原图裁切」必须配一层不可见文本，否则等于不可检索**（v2.34，用户立项）
     起因是 v2.33 的首次对外横评（zoterofanyi vs pdf2zh-next/BabelDOC，3 篇 37 页）：
     三项决定性指标里本方两胜一负，**唯一完败的是表格数字可检索性**（对手 1.00/1.00/1.00，
     本方 0.795 / 0.344 / 0.230）。用户在 Zotero 里搜不到表里的数字、也选不中——
     对「可批注的学术存档」这是硬伤，与译文质量无关，纯粹是渲染工程。
     - 落地 `scripts/textlayer.py`：从**原 PDF 原生文本层**取表格 rect 内每个文本 run，
       按「图片实际绘制尺寸 / 原 rect 尺寸」等比映射成归一化 `(u, v, size_rel)`，
       渲染时在原地以 **PDF 文本渲染模式 3（不可见）**写回。两条渲染路线共用同一份几何：
       `build_pdf_reportlab.py` 的 `TextLayerImage.draw()` 里 `setTextRenderMode(3)`；
       `render.py` 用容器内 `color:transparent` 的绝对定位 span（Chromium 照样写进文本层）。
     - **三段判据，每条都踩过一次，不要合并简化**：
       ① 负号是独立 span（`'−'` + `'0.836 ('`），逐 span 写会被抽成 `- 0.836` → 负值永远搜不到，
          必须按「一侧是标点」拼成一个 run；
       ② 相邻单元格（`523.35` 与 `2137.58`）必须断开并**显式补一个空格**，否则抽成
          `523.352137.58`，两个数一起废；
       ③ 补的那个空格**不能被 `rstrip()` 吃掉**（第三版就是这里白改一轮）。
       判据是**字符类别**（两侧都是字母数字才断开补空格），不是像素间隙。
     - **符号必须折 ASCII**：U+2212（数学减号）不在 cp1252、也不在 STSong-Light 的 GB 子集，
       写进去丢字形、抽出来只剩 `0.061`。同类还有 U+2013/2014/2010、弯引号、NBSP/窄空格、
       fi/fl 连字。不可见图层里折 ASCII 不影响任何像素。
     - **像素不变是硬验收**：同输入 A/B（`ZB_NO_TABLE_TEXTLayer=1` 关闭）逐页 pixmap 的 md5
       **完全一致**，文本量 +5945 字符；另验新增词落在表格图片 bbox 内（实测 5 表 938 词全在框内）。
     - **渲染环境没有 PyMuPDF，不要往那里装**：reportlab 在 MinerU venv（无 PyMuPDF），
       PyMuPDF 在 `$PY`（无 reportlab）。所以 `pipeline.py finish` 在渲染**之前**用 `$PY` 跑
       `textlayer.py --out <work>/textlayer.json`，渲染器只读 JSON（缓存带失效判定：
       regions.json/原文比缓存新就丢弃）。`textlayer.py` 的 `import pymupdf` 必须在函数内
       延迟导入——模块顶层一导入，渲染侧整体失败，文本层静默消失。
     - 实测（三篇，同 JSON 同标签重渲染）：表格数字召回 **0.795→1.000 / 0.344→0.984 /
       0.230→1.000**（均值 0.456→0.995，对手 1.000）；正文数字、术语一致率、兼容汉字、页数
       全部不变；`cjk_ratio` 微降 0.001–0.005（多出的英文表格文本进分母，属真实副作用）。
       WSDET48Q 余下的 0.016 是页眉「(2026) 26:843」文章号被指标误判成表格行，与本改动无关。
       黄金集 16/16 PASS，成品自检 0 BLOCK。
     - 禁止：把表格从「原图」改成「重建表格」去换可检索性（版式必崩，规则 27 口径不变）；
       给 figure/equation 也加层（图注已是可见真文本、公式是图形符号，加了只制造重复搜索结果）；
       为了让指标好看把表格数字另抄一份到可见区。

103. **「删尾部噪声」的规则必须显式排除 DOI / URL**（v2.35，横评自查发现）
     起因：v2.34 交付后做十二维复测，`metrics_deep.py` 的 DOI 保留率只有 0.944 而不是 1.000。
     追下去发现是自己的 `sanitize.py` 第 2 条规则（删「句末标点后孤立的单字母」，用来清
     `clusters.f`、`(NIHL).i` 这类抽取噪声）把 `…/j.1467-789X.2008.00475.x` 的尾巴当噪声削掉了，
     36 条 DOI 坏了 2 条——**成品里的 DOI 直接失效，人眼完全看不出**，因为 `.` 与 `.x` 只差两个字符。
     - 判据要加一条：整段末尾若匹配 `(?:10\.\d{4,9}/|https?://|www\.)\S*$`，则不做「删尾字母」。
       只加 `if TAIL.search(t) and not LINKISH.search(t)` 一行即可，`clusters.f` 仍会被清。
     - 通用教训：**任何「末尾字符」启发式都会在标识符上误伤**。学术 PDF 里 DOI、ISSN、
       基金号、URL 的末位字母/数字都是有效载荷；写这类规则前先想「如果这段是标识符会怎样」。
     - 这类缺陷机器指标能抓（DOI 集合差集），人眼抓不到，所以横评的**复算脚本本身也是质检工具**，
       不要只在要写报告时才跑。
     - 修完必须回灌：改代码只对**新论文**生效，已交付的成品要把丢掉的字符补回 JSON（本次 2 处）、
       重渲染、`tidy` 重挂回 Zotero、`verify` 回读，不能只在 CHANGELOG 里说"已修复"。

104. **书章里「代码块」是第四类必须钉住的内容，判据要显式、要能断言**（v2.36，DSUR 第 3 章实测）
     期刊论文里 `no_translate` 基本只服务参考文献；整章讲 R 的书，第 3 章 531 块里有 **142 块是
     代码/输出**，漏钉一块就是把 `metallica<-c("Lars","James")` 译成中文，人眼一看就知道是机翻。
     - 判据（`fix_layout.py` 里实现，逐类计数并 `assert` 期望值，任何漂移立即停下）：
       ① 整块纯代码：赋值式起首（`^name[...]? <- `）、输出标记（`> ` / `[1]` / `[[1]]` / `[1,]`）、
          整块就是一句函数调用（`^name(.*)$`）、或纯代码多行；且**英文停用词占比低**（<0.18）——
          停用词比例是区分「代码」和「讲解代码的句子」的关键，只看 `<-` 会把正文里的 `<-` 说明句也钉死；
       ② 单标识符行：整块就一个对象名（`metallica`）、`a$b`、`a::b()`、`?f`；形态识别，不看内容；
       ③ 伪脚注：脚注块里**无句末标点且数字 token ≥40%** 的是数据框输出行，不是脚注
          （抽取器把页底小字当页脚注，渲染会变成「注 1：Ben 1977-07-03 Lecturer 5 10 …」）。
          但「改判成代码行」只是半个答案——**先判它是不是表格图的行文字**：若所在页有 `table` 块，
          这批行已经被表格图完整画出来了，必须**删除**，否则同一批数据在成品里出现两遍
          （一遍表格图、一遍 10 条散行，每条还各带一个「原文 p.X」）。本章第一版就是只改判不删，
          用户视角是「表格下面又抄了一遍」，第二次返工才修好。
       ④ 误判 heading：代码行天生「短、无句末标点、首字母大写」，完全符合 `para->heading` 的判据，
          所以 `layout_probe` 的两个 auto 修补（para->heading、merge-continue）**必须先排除
          `no_translate` 块**——否则刚钉住的代码会被提成小节标题，或把后一段散文吸进代码块导致整段漏译。
     - 钉住之后渲染用 `ref` 样式逐行排，不做代码高亮（报告 lab 无等宽 CJK，强上会缺字）。
     - 教训链（本章踩了四次）：判据永远要看「这一块整体是不是代码」，不要看「里面有没有代码记号」。

105. **书章的版面缺陷大多出在「页眉页码 / 栏目名 / 脚注编号」这三件小事上**（v2.36）
     - 页眉的阿拉伯数字会被抽成 `heading`（整页只有一个 `3`）：渲染层统一跳过
       `re.fullmatch(r"\d{1,4}", en)` 的 heading，**连它的「原文 p.X」一起跳过**，
       否则首页/正文之间会多出一个孤立数字（第 1、2 章成品里就有，属历史遗留）。
     - 标题块的「原文 p.X + 中文 + 英文」三行必须 `KeepTogether`：否则跨图表强制分页时，
       会出现「页尾一个中文小标题、下一页开头是它的英文」，读者对不上号。
     - 首页重复标题：`meta.title_zh/en` 已经在页首印过，正文首块的 `heading` 若同名必须跳过
       （只有 `kind=="title"` 才做去重是不够的——书章首块常常是 `heading`）。
     - 栏目名（`R's Souls' Tip 3.x`）原文是谐音双关，**保留英文原名**并在全篇统一；
       20 个分块会给出三种译法（英文 / 灵魂提示 / 中英混排），必须在合并后做一次全局统一，
       否则读者在目录和正文里看到两个名字。
     - 标题尾部的脚注编号被抽成散字（`3.4. Using R 1`）时统一成 `^{N}`：既与正文上标形态一致，
       也避免有的块保留、有的块丢掉（丢掉会触发 qa 的「原文数字未在译文中出现」FAIL）。

106. **「空白页」和「残页」是两级问题，不能混成一个 BLOCK**（v2.36）
     `preflight --stage full` 原来的判据是「无图且文本 <80 字符」一律 BLOCK。书章里图表独占页是
     设计如此，正文尾巴被挤到前一页末尾会产生**只有 1–2 行**的残页——内容没丢，只是浪费半页纸。
     混成一级的后果是：真正的内容丢失（整页空白）和正常的排版余量报同一个错，人会开始忽略这个门禁。
     - 两级：`<25 字符且无图` = BLOCK（真空白，必是渲染溢出丢内容）；`25–80 字符且无图` = WARN「残页」。
     - 残页本身能少则少：给正文样式加 `allowWidows=0, allowOrphans=0`（reportlab 5.x 支持），
       实测 107 页里 3 个残页降到 1 个，且不改变任何文字内容。

107. **改完 `chunks/trans_*.json` 必须重跑 `check`，`deliver` 不会替你重新合并**（v2.36 实测踩坑）
     本章交付后要做术语与体例的全局统一（`熔解→熔化`、栏目名统一英文），我直接改了
     `chunks/trans_*.json` 然后跑 `deliver`——**成品里那几处根本没变**。原因：`pipeline.py finish`
     只读 `work/bilingual.json`（由 `check` 产出），`deliver = finish + 自检 + 回归 + 挂回`，
     全链路没有任何一步会重新 merge。发现时 PDF 已经挂回 Zotero，白跑一轮渲染。
     - 正确顺序：改 `trans_*.json` → `check`（重算 bilingual + qa + rules + 审校包）→ `deliver`。
     - 判据：`reports/changes.json` 与 `work/bilingual.json` 的 mtime 必须晚于你最后一次改 trans；
       只看「deliver 打印了 46 条修订」会以为改动进去了，其实那是 fix 文件，不是 trans。
     - 顺带一条：全局统一（一词多译、栏目名、体例）**放在合并之后做一次**，不要指望 19 个审校包各自改齐
       ——它们互相看不见对方的分块，实测 13 个「R's Souls' Tip」标题出现 3 种译法。

108. **机检有两套口径：`check` 阶段（修订前）与成品（修订后）；报出的 FAIL 先分清是哪一套**（v2.36.2）
     第 2 章交付时报 `rules FAIL 2 / WARN 18`，实际拿 `bilingual_final.json` 重跑是 0 FAIL。
     根因：`qa.py` / `rules_check.py` 在 `check` 阶段跑，扫的是 `work/bilingual.json`（合并后、**应用 fix 之前**）；
     `pipeline.py finish` 只跑 Gate 2 / 渲染 / 回归，**不重跑 qa 与 rules**，所以 `reports/*.json`
     里的命中数是"修订前快照"。这些 FAIL 可能已被 29 条 fix 修掉了，也可能原文就那样（假阳性）。
     - 判据：想知道"成品到底还有没有这条问题"，必须对 `work/bilingual_final.json` 单独跑一遍
       `rules_check.py` / `qa.py`，不要直接引用 deliver 打印的数字。
     - 另外 `metrics.py` 的 `_count_qa_rule` 只认 `issues` / `results`，而 `rules_check.py` 写的是 `findings`
       → `rule_fail` / `rule_warn` 恒为 0，跨篇对比里看起来"一条规则问题都没有"。已补 `findings` 分支；
       重采后 ch02 = 0/23、ch03 = 0/37，与报告一致。
     - **也是同一天抓到的三处判据本身错**（不是译文错）：
       · `CAUSAL_EN` 只有 `cause[sd]?`，漏了 `causing`——原文 "causing the real bridge to be closed down"
         自带因果，译成「于是桥梁被关闭」反被判「相关提升为因果」；
       · `NEG_EN` 把习语 `more often than not` 里的 not 当否定——正译是「多数情况下」；
       · `HEDGE_ZH` 没有「大多」——`tend to be linear models` → 「大多是线性模型」被判限定词丢失。
     教训：**报 FAIL 的方向永远是先怀疑尺子**（规则 18/23/24 的老话），但这次是「尺子没错位、是尺子缺齿」，
     补齿比逐条人工裁决便宜得多；补完必须跑黄金集 16/16，确认没把真问题一起放过。



109. **`--layout-fix` 必须传骨架路径；书章通用修补脚本别一章一抄**（v2.37）
     `pipeline.py prepare --layout-fix <script>` 在 v2.37 起会把 `work/skeleton_fn.json` 作为**实参**
     传给修补脚本（`sh([PY, fix, work/"skeleton_fn.json"])`）。以前脚本自己 `Path.cwd()/"work"/...`
     推路径，换个 cwd 就 exit 2；现在脚本侧用 `nargs="?"` 兜底，两边都能跑。
     - 书章（同一本书切成 19 章的 DSUR 场景）不要再每章复制一份 `fix_layout.py`：用
       `scripts/book_chapter_fix.py`。它按**类别**处理而不写死数量，逐类打印命中供复核：
       纯代码 / 标识符 / R 控制台输出（`df$var`、`Output` 特征行、包清单 `boot car`、
       ggplot 链 `+ geom_…`）/ 伪脚注数据行（数字 token ≥40%）/ 误判成 heading 的代码 /
       段首残片（`a The next…` 的孤立单字母）/ 标题尾部脚注编号。
     - 自检门槛：被钉成 `no_translate` 的块若「≥5 个英文词且停用词占比 ≥0.35 且非多行」，直接
       AssertionError——防「一刀切把散文钉住」。**这是唯一能自动挡住误伤的门**，别删。
     - 挂 `no_translate` 的效果要抽查：长块必须是 ggplot 链、回归输出表、因子水平输出；散文块一律不该在内。

110. **书章渲染四坑：裸上标必须闭合 · 公式残渣 · 引号内否定 · APA 文献条目**（v2.37）
     - **裸上标**：原文 `"^2"` 这类没有 `{}` 的上标，`build_pdf_reportlab.py` 只替换开标签会产出
       `<super>` 而漏 `</super>`，reportlab 直接 `Parse error: saw </para> instead of expected </super>`
       → 崩溃。必须成对替换（`LONE_SUP_RE` 生成 `<super>…</super>`）。
     - **qa 公式块**：抽文本会把 `1.96` 拆成 `1 96 .`，qa 报「原文数字未在译文出现 ['1','96']」。
       判据补两条：含 `[−×±÷=]` 且英文词 ≤8；或匹配 `\d\s+\d{1,2}\s*\.[\s)×)]` 的小数残渣。
     - **引号内否定**：R 代码字符串 `"none"` / `"no"` 是参数值不是否定 → 判定前先剥引号内容。
       同理 `no musical affiliation` 是**因子水平名**（正文和输出都保留英文），加进 `NEG_NOISE`。
     - **APA 单条文献**：`Howell, D. C. (2006). …（Or you might prefer…）` 这类段落著录照录英文，
       后半句是推荐语；`_refs` 判据要认「`Surname, I. I. (year)` 起首」，否则 `might prefer`
       被判限定词丢失。
     - 顺带补齐的限定词口径：`It appears that…` → 「看来」算限定（进 `HEDGE_ZH`）；
       `as the name suggests` → 「顾名思义」不算（进 `HEDGE_NOISE`）；否定侧补「没」
       （「都没看懂」是 `none of this` 的正当译法）。
     教训：**书章里「看着像正文的代码/输出/因子水平」是假 FAIL 的最大来源**，每类都要在尺子上留齿，
     而不是逐条写 fix 掩盖。

111. **术语表三层：全局底 / 学科层 / 单篇专名；单篇经验不许直接进全局底**（v2.38）
     - 分层与归属：
       * `tm/base_glossary.json` = 跨领域通用，门槛「**≥2 篇独立文献确认**」；
       * `tm/domains/<domain>.json` = 学科层（一本书/一个领域沉淀），`autometa.py --domain` 启用；
       * `<work>/glossary_meta.json` = 单篇专名（量表名/缩写/人名/R 函数），**不入任何底**。
     - **一个 Zotero key 只投一票**：一本书拆成 ch01..ch19 后，每章都有 `glossary_meta.json` 且内容
       几乎相同；按文件累加会让这本书拿 19 票，在多数票裁决里压过真正独立的其它文献。
       `build_base_glossary.py` 必须先按 `(en, key)` 收敛，再按 key 投票（用 `_src_key` 取工作目录第一段，
       不是 `f.parent.parent.name`——后者对分章目录会取到 `ch04`，把一本书当 19 篇）。
     - **扫描必须认三种布局**：`KEY/work/`、`KEY/chNN/work/`、`KEY/chNN/<name>/work/`。
       只扫 `*/work/` 会整本漏掉所有分章书（DSUR 19 章就这样一次都没被扫过，底里连 anova 都没有）。
     - **不要用「删」处理歧义，用「档」**：R 操作词（console / script / data frame / workspace）对统计论文
       无用、对 R 教程有用 → 标 `software` 档而不是丢弃；`autometa` 按正文命中裁剪，统计论文里不出现
       console 就不会注入（沿用规则 82）。
     - **`AMBIGUOUS` 是领域相对的**：它对「threshold→听阈 / residual→残差」这类跨领域错配是必要的齿，
       但对统计书里的 regression / distribution / standard deviation 是反的（本学科译法稳定）。
       所以 `--domain` 命中的词要放行，未启用学科的篇目行为保持不变（回归 16/16 兜底）。
     - **回流不是每篇都跑**：单篇译完只更新该篇 `glossary_meta`；攒到 2–3 篇同类文献才跑一次
       `build_base_glossary.py`（`--diff` 先看），学科层用 `build_domain_glossary.py --diff` 复核后再写。
       冲突（本书内部同一 en 两种译法）一律丢弃不猜。

112. **本地 MT 路线（B 档）：能省上下文，但必须配四道机器齿**（v2.39，DSUR Ch19 全程实测）
     - 定位：`scripts/local_mt.py` 产出与子代理**同构**的 `trans_NNN.json`，`check/deliver` 原样接管。
       省的是**云端 token 与主会话上下文**，不是钱（一章省 ¥0.1 量级，见「成本控制」）。
     - **① `--work` 要指到 `<work>/work`**，不是章目录。指错时 `load_guide_terms` 静默返回空，
       术语表根本没进 prompt，整章术语漂移却没有一条报错——实测就是靠首块译文「多层」vs「多水平」发现的。
     - **② 纯代码块必须钉回原文**：小模型会把代码里的标识符也译掉
       （`randomInterceptSurgeryQoL` → `randomInterceptS 手术 QoL`），代码直接失效。
       `local_mt.py` 内置 `pass_code()`，`--fix-code` 可对已有 `trans_*.json` 补钉。
       注意只钉「真代码」（`<-` / `install.packages` / `library(` / 行首 `>`）——
       R **输出**块的标签是应该翻的（`Fixed effects:` → `固定效应：`）。
     - **③ 中英混排空格用脚本，不用模型**：`scripts/zh_normalize.py` 确定性补 CJK↔拉丁/数字空格，
       保护 `$...$`、`^{...}`、URL、LaTeX 命令。实测 427 条里 164 条要补，交给审校只会淹掉真错误。
     - **④ `scripts/mt_health.py` 是本地路线的门禁**：云端审校的 prompt 按云端译文行为调的，擅长
       抓「译错、漏译半句」，而小模型的错是**整段截断、术语静默替换、串块幻觉**，在审校眼里「读得通」。
       实测抓到的真事故：p22-0 整段被截成「手术）。」；p51-5 栏目名被幻觉成「图 3.1」。
       **阈值必须按块性质分档**：先判「结构性」（代码 / R 输出 / 公式 / 全大写栏目名 / 参考文献 /
       数字占比 >22% / 同 token 重复 ≥4 次的表格），这些块不参与散文比例判据；散文块才用
       长度比（中文字/英文字符：BLOCK <0.10、WARN <0.16、上限 0.55；实测该章中位 0.25、5% 分位 0.157）。
       不分档会得到 444 条 WARN、真问题被淹（首版教训）。标题类还要单独查**编号一致性**，长度看不出来。
     - **把体检结果并进审校包**：`pipeline.py packets --work <ch>` 重生成审校包，
       会以 `[本地MT BLOCK/WARN …]` 形式并进「机器检查命中」，审校子代理才看得见这些非典型错误。
     - **质量对照（DSUR Ch19，同一章同一人审校）**：qa FAIL 6 → 0、rules FAIL 3 → 0（97 块修订后），
       但**残余差异在「细节」而非「错误率」**：一词多义选错（class→节课、children→子节点、
       statistician→统计检验）、搭配生硬、偶发串块。这些只能靠审校逐条读，机器齿抓不到。
       结论：B 档可用于**长篇/系列书**（省上下文），不适合对文体要求极高的单篇；审校**绝不本地化**。
     - **只保留 B 一档，不另立「本地预翻 + 定点重译」的 A 档**（2026-12-12 定案，用户「只打算保留 1 个方案」，
       别再把这条翻出来试）。两条理由，都按修正后的口径：
       ① **质量**：A 相对 B 能多省的只有审校（金额口径约 17%，见「成本控制」表），而审校是**唯一**能抓
       「一词多义 / 搭配生硬 / 串块幻觉」的环节；`mt_health.py` 的判据是长度、编号、术语替换、语言比，
       **判不出选词对错**，定位不到就不会触发重译，残错直接进成品——Ch19 那 100 条修订里，
       机器齿能独立发现的不到两成。
       ② **B 的价值不在省钱**：一章省 ¥0.1 量级，绝对额可忽略；B 省的是**上下文**——翻译整步不占云端，
       主会话才装得下 19 章这种体量，系列书靠这个才跑得完。而 A 在这条上与 B 没有差别（都本地翻）。
       边界：单篇精译、文体要求高的仍走云端全量（原路线，不是第三档）；「全云端路线怎么省 token」属
       **编排层**议题，与本条无关，不要混进来（见「成本控制」新增的「编排到底在算什么」）。
       **记账纪律**：数字必须标口径（金额 / token），禁止把两套口径的百分比拼成一个区间（v2.40 犯过，已改）。


113. **优化动作先算代价、再小步实测**（v2.42；唯一台账 `OPTIMIZATION.md`，用户 2026-12-12 定）
     - **开跑前四项必填**：省什么 / 代价是什么（要具体，不写"可能变慢"这种空话）/ 能不能承受 / 能不能撤。
       缺一项不许动。代价包括**副作用**，例如关思考的"窗口内主会话也被降档"、写脚本的"错误是批量错"。
     - **一次只动一个变量**；样本 5 页 / 26 条量级（¥0.03–0.07），**测试费不得超过预期收益**；
       整章只在"已证明有效、要确认放大后不退化"时跑。
     - **判定线预先写死**：qa/rules FAIL 不得增加 · 黄金集 16/16 · 成品 preflight 不新增 BLOCK ·
       省 ≥15% 才算有效（否则是噪声）· 墙钟不恶化 >20%。三条全过 = 改；任一不过 = **撤并记原因**，
       不许事后改标准找理由。
     - **已定"不优化"**：审校云端全量（唯一能抓一词多义/搭配/串块的环节，约 17% 金额）、排版渲染（0 token）。
     - **已定"代价大于收益"**：把大文件读进主上下文——判断力会从"我发现的"退化成"脚本发现的"，
       而脚本只发现被写过判据的东西，**新型错误无人守**。要用"摘要 + 异常清单 + 3 条随机抽样"替代。
     - **关思考必须配回档断言**：切档本身便宜，危险的是**忘记调回**（之后全程低档、质量静默滑坡）。
       每次降档窗口结束后校验 `reasoningEffort=high`，写进收尾检查。

114. **本地 MT 的四个新坑（B 档，DSUR Ch11 实测）**
     - **① 「代码 + 说明」混排块不能整块钉回**。Ch11 是 R 教学章，p32-5 原文是
       `n<-c(9,8,13) then we can approximate the standard deviations ...`——`is_pure_code` 只数英文词（<60）
       就整块照抄，等于整句漏译。已改：先剔代码行，数剩余自然语言实词 **≥12 即判混排**，交模型译。
       纯代码块照旧钉回；R 输出栏目标签该译。
     - **② 自动术语表对全大写缩写不敏感**。本章 `ancova` 出现 **82 次**、`covariate` 116 次，
       而 `autometa --domain statistics` 生成的 67 条里 **ANCOVA 一条都没有**。凡 ANCOVA/ANOVA/ASE/ESE
       这类缩写，必须人工补进 `glossary_meta`（同时把 `glossary_version` 升一版，让缓存键失效）。
       另外 `key terms` / `self-test` / `further reading` 这类**栏目名会被当术语**，要删。
     - **③ `mt_accept.json`：人工确认清单**。`pass_code` 与 `is_structural` 是两套判据，互咬时会误报
       （Ch11 17 条 BLOCK 里 13 条是"正确保留"：纯代码 / R 输出 / 包名列表 / URL）。与其把两套判据调到
       一样，不如在 `work/mt_accept.json` 里逐条写 `why`，`mt_health` 读到就降为 ACCEPT。
       **禁止批量放行**——每条都要写理由。
     - **④ M7b 绝对截断要加词数门槛**。原判据 `cjk<20 且 latin_words≥10` 会把 14 词的短句
       （EN 82 字符 / ZH 41 字）误判成"只剩 17 字"。改为 `cjk<12 且 en 词数≥25`：
       真截断（Ch19 p22-0「手术）。」）EN 都是长段，短句本来不该用绝对判据。
     - **跨块一致性**：16 个审校子代理**独立裁决会打架**——Ch11 里 fix_007 把 ANCOVA 改回缩写、
       其余 9 块译「协方差分析」。所以派发前必须给一句**术语裁决**（"ANCOVA 一律译协方差分析，
       仅首次定义留括注"），派发后再扫一遍所有 `replace` 里含缩写保留的条目，统一回改。
       这是"子代理隔离"的固定代价（省上下文 → 一致性靠主会话兜）。

115. **返工归因：机械 / 术语 / 语义三分，修订条数不是质量指标**（v2.45，DSUR Ch11 实测 253 处）
     - **口径**：每章审校结束后，把 `fixes/fix_*.json` 的全部 `edits` 按 `reason` 归类，只看三桶：
       **机械**（中英空格、标点、代码格式）、**术语**（违反术语表 / 章内不统一）、**语义**（误译、漏译、
       生硬、幻觉）。**「修订了 N 条」不能当质量指标**——Ch11 253 条里 83% 是机械与术语，
       真语义错只有 26 条（10%），本地 MT 特有硬伤 13 条（全章 4.4%）。
     - **机械类必须脚本化，禁止交给审校**。Ch11 实测定量：同一本地路线，Ch18/Ch19 中英空格残留
       0 处与 2 处，Ch11 因为没跑 `zh_normalize.py` 残留 **477 处**；审校花 133 条修订只修掉一部分，
       仍剩 261 处进成品。现已固定：`pipeline check` 合并后自动规整、`pipeline finish` apply 后再规整一次
       （幂等），审校包硬规则写明「不要报中英空格」。重跑存量章用 `check --no-normalize`
       （旧 fix 的 `find` 基于未规整文本）。
     - **术语类可机械兜底**：`mt_health.py` 的 **M10** 读 `tm/lexicon/aliases.json`，
       只在「标准译法与别名**同章并存**」时报 WARN（整章统一用别名不报，那是风格）；不自动改写。
       别名表是**返工归因的产品化产物**：一次人工裁决 → 以后每章自动查。只收录"确证过的错误译法"。
       反向验证的副产品：Ch11 11 组别名里 15 块是审校**漏改**的（Viagra→伟哥 只在末段改了两处），
       说明 16 个子代理各自为政时同一术语覆盖率约 2/3。
     - **判据误报也是返工**：`M6` 报 67 条里 42 条是「ANCOVA 保留缩写」——合法体例，占全部 WARN 的 41%。
       已加**纯大写缩写豁免**（`[A-Z][A-Z0-9\-]{2,}` 不判漂移），WARN 101→70。缩写被**误译**成中文别名
       （协变量分析 / 正态回归）由 M10 精确抓。**降噪优先于加判据**：假阳性会挤掉真问题的注意力。
     - **归因结论要落成动作**，否则只是记账：本次三条结论直接改了 `pipeline.py` 两处、`mt_health.py` 两处、
       新增 `aliases.json`。详见 `OPTIMIZATION.md` 试验 3。

116. **规整脚本不得用控制字符做占位；机械判据要认「抽取残渣」（v2.46，DSUR Ch12 实测 113 处）**
     - **① `zh_normalize.py` 的占位必须用私用区字符，不能用 `\x00/\x01`**。旧版把保护区（`$...$`、
       `^{n}`、URL）替换成「等长 `\x00` + `\x01索引\x01`」，但 `_unmask` 只还原索引、不清 `\x00`——
       等于**每跑一次规整就往译文里写一批 NUL**。Ch12 实测 **61 块 / 1276 个 NUL**，且已**倒灌进 Ch11
       已交付的 PDF（574 个）**。改用 `\ue000索引\ue001`（Unicode 私用区）后，孤立占位可安全丢弃。
       **教训**：规整脚本是全流程最"无害"的一步，恰恰是最容易静默污染的一步；只要有占位/掩码机制，
       就必须有「跑完断言无控制字符」这一步。
     - **② `apply_fixes.py` 有三个会误杀正确修订的判据**，都已修：
       (a) **空 `edits` 数组被当成「整块清空」**（走 full 分支、`zh` 为空 → 报「译文为空」）。审校只写
       「此告警系误报」不写修订时就是空数组，应**跳过并计入 skipped**，不是拒绝；
       (b) **patch 模式拿 `len(new)/len(en)` 判长度比**，会把「输出 12 11→12.11」判成 1.40 异常。
       patch 应看改动幅度 `new/old`（0.5–2.0），full 才看 `new/en`（0.10–1.20）；
       (c) **短文本豁免**：`SELF-TEST → 自检` 的比值是 0.22，必被拒。`len(en) < 20` 时不判长度比。
     - **③ 参考文献块的 `zh` 也要豁免黏连判据**。`audit_document.py` 原来只豁免 `f == "en"`，于是
       人名驼峰 `MacDonald` 在 zh 里被 GLUED 正则当成「acDonald 黏连」→ FAIL，卡住交付。参考文献
       整段照录原文，zh/en 都是原文问题，一律降 WARN。
     - **④ `qa.py` 还有两类「抽取残渣」误报**（已修）：**汉字数字**（in my twenties ↔ 二十多岁，
       旧判据只认 2–10）；**小数点被抽取器吃掉**（原文 `Output 12 11` 实为 12.11，译文还原后
       12 和 11 双双判丢失）。
     - **⑤ 术语的双语境不能强行统一**。`factor` 在本书同时是「析因设计里的因素」和「R 的因子
       （数据类型/函数）」，术语表强制一个译法会让另一种语境变错。Ch12 已把 `factor` 从
       `glossary_meta` 与 `aliases.json` 一并移除，改由审校按语境判断——**这条也适用于任何
       「同一词在不同子系统里含义不同」的术语**（如 `level`：设计中的水平 / R 的层级）。
     - **⑥ 本地 MT 对「代码 + 参数名」的破坏是固定形态**：`by(...)` 被译成「按(」、`stat.desc` 保留但
       外层中文被改、`levels of factor A` 被译成「因子 A 的水平」、`gogglesData$attractiveness`
       中间被塞进 29 个 NUL。凡 `kind=para` 但内容以 R 命令/数据输出为主的块，**整块钉回原文**
       （`no_translate=True`）比让模型译更安全，钉回后逐条写 `mt_accept.json` 理由。
     - **⑦ 第二个产品化别名**：本章实测 `pints → 盎司`、`date → 葡萄干`、`independent variable →
       独立变量`、`general linear model → 广义线性模型`。前两个是一词多义的本地 MT 典型，
       后两个是术语统一。已全章扫平（`general linear model` 一律「一般线性模型」，
       不是「广义线性模型」——后者是 generalized linear model）。

117. **别名表分「风格」与「确证误译」两种严格度；句式陷阱单独收表（v2.47，DSUR Ch12 四条落地）**
     - **① M10 原来的判据「标准译法与别名同章并存」会漏掉真错译**。整章统一把 `pints` 全译成
       「盎司」时，标准译法「品脱」根本不在场 → `got_can` 为空 → 不报。而这恰恰是最该报的情况：
       错误的稳定性不是"风格"。修法：`aliases.json` 条目加 `"strict": true`，含义是**别名本身就是错，
       出现即报，不要求标准译法在场**；默认（无 `strict`）仍走"并存才报"，用于「均数/均值」这类
       真风格差异。判据输出区分「章内术语不一致」与「疑似误译」两种措辞，后者必带 `note`
       说明为什么错（审校据此裁决），**且必须是能一眼判死的词**——写不准的别名不要开 strict。
     - **② 修好判据后立刻暴露了旧条目里的假阳性**：`斜率同质性假设` 是假设的正式名称，本就正确，
       却被登记成「齐性」的别名，于是 Ch11 每章白报 4 块。**加判据前先跑一遍旧条目**，
       假阳性会挤掉真问题（与 M6 缩写豁免同一条教训）。已从别名剔除并加注。
     - **③ 句法类错误不能进术语表**。`both no alcohol and 2 pints` 被压成「既无酒精」，
       `both` 的两个成分少了一个——这不是词表能表达的。修法：`aliases.json` 新增 `pattern_traps`
       数组（`en_re` + `zh_bad_re` 同时命中才报，由 `mt_health.py` **M11** 判），首条
       `both` 的正则刻意收窄成 `既(?!然)(?![^。！？]{0,20}又)`：既排除「既然」，
       又放过合法的「既…又…」配对（那正是 both 的正确译法）。Ch12 全章 17 个 `both` 块，
       命中 1 块、假阳 0——**窄到只抓"单用既"这一个形态**，宁可漏不可假阳。
     - **④ 术语/句式判据必须豁免参考文献块**。`general linear model` 新条目上线后第一件事，
       是把 Ch11 **已交付**稿里的 p36-4 报出来：APA 文献标题
       *Introducing ANOVA and ANCOVA: A GLM approach* 被译作「一种广义线性模型方法」。
       按术语表该报，但文献标题按规定不译、改了也没意义。`audit_document.py` 原有的
       `_looks_like_refs` 只认「序号. 作者姓」式条目，捕不到 APA；已在 `mt_health.py` 补一条
       作者—年份制判据（≥2 处「姓, 首字母.」且 ≥3 个年份），M10/M11 统一跳过 `ref_ids`。
     - **⑤ 落库验证方法（不重跑流水线）**：拿**原始 MT 输出**（`bilingual.json`）和**终稿**
       （`bilingual_final.json`）各跑一遍 `mt_health.py`——原始稿必须命中、终稿必须干净，
       才算判据可用；再对**已交付的上一章**跑一遍做假阳性回归。Ch12 实测：
       原始稿命中 5 条（pint 2 块 / date 1 块 / GLM 3 块 / both 1 块 / output 2 块），
       终稿只剩 1 条历史遗留；Ch11 终稿 4 条降为 3 条。

118. **改已交付章：批量修订只能合成一份 fix；Zotero 笔记的「替换」比想象中危险（v2.48，Ch11 回改实测）**
     - **① 同一块被多份 fix 命中会互相回滚**。`apply_fixes.py` 的每条 fix 都拿**原始块**算 `new`，
       最后按文件名顺序整块覆盖：`fix_030` 把「伟哥→Viagra」改好，`fix_031` 只改「结果 11.8→输出 11.8」
       却把整块（含原文的「伟哥」）又写回去——实测 **4 处伟哥回魂**，成品 PDF 里还在。
       **规矩：一次术语统一只生成一份 fix 文件**，规则全写在里面（Ch11 最终是 `fix_040` 合 9 条规则 / 31 块）。
       拆分多份只适合「互不相干的块」。
     - **② 重交会留下陈旧备注，因为旧代码只在备注缺失时写**。`if not note.is_file(): write_project_note(...)`
       导致 Ch11 重交后 Zotero 笔记仍写「67 页 / 142 修订 / ch11_双语.pdf」，而实际是 69 页 / 173 修订 /
       `DSUR_Ch11_bilingual_zh_en.pdf`，同一章三条笔记互相矛盾。已改为**每次交付都重算**（`--note-file`
       自己给了文件时不覆盖）。
     - **③ 按标题删笔记必须先确认标题里带章节号**。Zotero note 没有 title 字段，只能拿正文首标题认；
       给 `note` 加 `--replace` 时若只按 `--title` 匹配，而 ch04–ch10 的备注标题都叫
       「Field et al., 2012 中英对照说明」，**一次删掉 7 条别的章节的笔记**（2026-12-12 实际发生，
       已用各章 `reports/项目备注.md` 全部恢复）。现在 `prune_same_heading_notes` 有硬闸门：
       标题里 `ch\d+` 匹配不上就拒绝按它删——**宁可留重复，不可误删**。
       连带把备注首行改成 `# <章节名> 中英对照说明 · <label>`，让标题天然唯一。
     - **④ 回改已交付章的验证顺序**（比新章多一步）：① 原始稿必须命中错译 → ② 改后终稿 M10/M11 必须干净 →
       ③ **成品 PDF 抽文本复核**（`pymupdf` 数关键词，别只看 json）→ ④ Zotero 回读附件/笔记数量与标题。
       第 ③ 步是这次唯一能发现「fix 互相回滚」的手段：json 里看着改完了，PDF 里还在。
     - **⑤ 修订账要能对上**：合成一份 fix 后数 173 条（原 142 + 31 块术语统一），
       笔记里的数字必须与 `reports/changes.json` 一致；多份 fix 重叠会让 174/198 这种虚高数字进备注。

## 成本控制（Dimitrov 2026 实测：会话口径 ¥2.44/篇，19 页）

| 项 | 金额 | 占比 |
|---|---|---|
| 编排（主会话 251 次调用，prompt 43.7M，命中率 99.3%） | ¥1.62 | 66% |
| 子代理（11 个翻译 + 12 个审校，共 150 次调用） | ¥0.82 | 34% |
| 其中**思考过程文本** 538k 字符 ≈ 154k tokens | — | 占输出 token 51% |

> 结论先说：**贵的不是翻译，是编排**。翻译+审校的"文本"只值 ¥0.13；剩下 95% 花在
> 读文件、跑命令、返回结果、返工与思考上。所以省钱要动编排，不要动审校标准。
> **口径纪律**：本表是**金额口径**（¥）。另有一套 **token 口径**（Ch19：输出/输入 token 的流向占比），
> 两套的百分比不可混用、不可相加——数字不同不是因为谁错了，是分母不同。

### 「编排」到底在算什么（v2.41，回答「为什么本地翻译了还是很贵」）

**编排 = 主会话（调度者）的每一次 API 往返。** 不是"思考费"，是**重复发送费**。

- LLM 没有持久记忆，每次工具调用都要把「当前全部上下文」重新发给模型计费。读一个文件、跑一条命令、
  拿回结果、决定下一步——是 4 次请求，而不是 1 次。
- 于是成本 ≈ **调用次数 × 当时的上下文长度**。上下文在长，所以它近似**平方增长**：
  第 200 次调用比第 20 次贵一个数量级，哪怕你只是让它 `ls` 一下。Ch07 那 251 次调用累计 43.7M prompt，
  就是这么来的（命中率 99.3% 已经把单价压到 1/10，仍占 66%）。
- **读进上下文的大文件会一直留在里面**：一份 500 条的 `chunks`/译文/审校包，读一次是几万 token，
  之后**每一步**都在为它重复付费。这是「上下文纪律」那三条规则存在的原因。

**「翻译输出 45%，本地翻译不就省下 45%」是错觉**，三处错位：

1. 45% 是**输出 token 的流向占比**，不是钱的占比。账单按「输入 token + 输出 token」两路计价，
   翻译子代理的**输入**（原文 + 术语表 + 系统提示 + 累积上下文）往往比它的输出更贵。
2. 45% 是**翻译子代理内部**的结构，不是全篇的 45%。流水线其余十几个阶段——prepare、分块、
   术语生成、机器检查、审校包、审校、apply_fixes、渲染、preflight、回归、挂回 Zotero——
   全在**主会话**里跑，本地翻译一个也省不掉。
3. 本地跑 Ch19 实测：省掉的只是「翻译子代理」这一块，约占总额 **20~30%**，不是 45%。
   （所以"省上下文"是真的，"省一大半钱"是假的。）

**真正的大钱，按可干预性排序**：

| 花钱的地方 | 量级（章级实测，v2.43） | 能不能动 |
|---|---|---|
| **上下文重发**（缓存读 61% + 未命中入 23%） | **84%**，平均 394k 上下文/调用 | 能动：少调用、不读大文件、长输出重定向 |
| 返工（同一段反复重译/重排） | Ch07 8 轮 ≈ ¥0.6，占 1/4 | 能动：要求一次说全 + preflight 前置 |
| 思考文本 | 占输出 47%，**只占金额 ≈7.5%** | 能动但收益小（短会话才 −60%） |
| 审校子代理 | 约 17% | **不动**：唯一能抓细节的环节，砍了就没人守 |
| 排版/渲染（reportlab） | 0 token | 不动：纯本地 |

> 用户体感「真正花钱的似乎不在你提到的范畴内」——**这个直觉是对的**。花的是**过程费**（我在读、
> 在想、在协调、在返工），不是**内容费**（译文本身）。所以对付费的正确姿势不是"换个便宜的翻译引擎"，
> 而是"让我少跑几趟、少读几遍、少返几次工"。

### 六个杠杆（按实测收益排序，均不牺牲质量）

1. **机械步骤关思考**（短会话 −60%；**章级上限 ≈7.5%，v2.43 复算修正**）
   > **口径警告（2026-12-12）**：下面那个 −60% 只在**短会话**成立（输出占金额 50–77%）。
   > 章级主会话实测（1110 次调用 / 平均 394k 上下文）金额构成是 **缓存重读 61% / 未命中入 23% / 输出 16%**，
   > 思考占输出 47% → 关思考理论上限 ≈ **7.5%**，够不上"省 ≥15%"的门槛。**别再把 −60% 当章级预期。**
   > 复算：`scripts/usage_breakdown.py`，数据与判定见 `OPTIMIZATION.md` 试验 1。

   同一份 5 页样本（26 条 / 15,947 字符），
   唯一变量是 provider 的 `thinking` / `reasoningEffort`：

   | 指标 | 开思考 | 关思考 | 变化 |
   |---|---|---|---|
   | 调用 / 未命中输入 / 缓存 / 输出 | 12 / 15,375 / 459,904 / 12,277 | 5 / 9,278 / 151,424 / 4,263 | 输出 **−65%** |
   | 费用（空闲价） | ¥0.0737 | ¥0.0294 | **−60%** |
   | 数字缺失 / 上标错 / 长度比异常 | 0 / 0 / 0 | 0(3 处"两种/两个"中文数词，属等价) / 0 / 0 | 未见质量下降 |

   **落地边界与实操（已两轮实测）**：
   - **子代理不能自己切档**：子代理沙箱 `workspace-write` 且审批禁用，连备份都写不进 `~/.dsh`；
     档位在子代理**启动时**由父会话固定，所以只能由**主会话**切。
   - 正确顺序：在 DSH 设置（或 `cordis.patch.yml` 的 `llm-deepseek-account.config.reasoningEffort`）里调到 `off` →
     派完**所有翻译**子代理 → **立刻**调回 `high`。窗口内主会话也被降档，只做"派子代理 / 等结果 / 跑脚本"。
   - 本机 DSH 的档位字段是 `reasoningEffort`（`off/low/high/max`），改完下一次请求即生效；
     `scripts/thinking_mode.sh` 是 macOS 旧配置（`llm-deepseek-account` 旧块 id）的写法，**Windows 上不要用**。
   - **审校与主编排不要关**（审校靠跨段一致性判断；本轮也没测审校关思考）。
   - 实测：5 页/26 条翻译，费用 ¥0.0737 → ¥0.0308（−58%），数字/上标/长度比零异常。
     完整报告：案例内 `work/ab/REPORT.md`。
2. **一次把版式要求说全 + `preflight.py` 兜底**：本篇 8 轮返工（图注落次页、跨页断句、竖版图吐空白页、
   页底拆标题、术语不一、汉字夹数字、URL 断行、脚注表空转）合计约 ¥0.6。
   现在这些全部进了 `preflight.py`，交付前一次跑完；同类问题不再进对话。
3. **上下文纪律**（三条硬规则）：
   - 长输出一律重定向到文件，只看 `tail -5` / `grep -c`（MinerU 进度条尤其致命）；
   - 不把 chunks/译文整段读进主上下文——子代理写文件，主会话只看条数与抽样 1–2 段；
   - 不重复读同一个大 JSON；要断言就写脚本，别靠"再看一眼"。
   本篇主会话平均每次调用 190k prompt（99% 命中缓存），把上下文压一半，编排费约省 25%。
4. **审校不降级、只瘦身**：本篇唯一的 high 级错误（整句从句漏译）是**全量**审校抓到的，
   按 qa 旗标筛选会漏掉——所以"审校覆盖面"不能砍。能砍的是输出形态：只回改动片段 + 理由，
   或一个子代理连做 2 个 chunk 摊薄固定开销。
5. **chunk 与模型档位**：6000 字符/块实测较优（11 块/19 页）；再大容易截断，再小固定开销占比高。
   跑脚本、格式检查、渲染一律用脚本（零 token），不要用模型"看一眼"。
6. **可复算，不猜**：每篇收尾跑 `usage_from_sessions.py`，把 token/费用/推理占比记进笔记与台账；
   下一轮优化用数据说话（哪一轮返工最贵，就去写哪一条断言）。

### 质量红线（省钱不许碰）
- 全量二遍审校（译者与审校者分离）；
- 术语表 + 术语审计；
- 图表裁剪与图注编号核对、脚注/引用交叉核对；
- `preflight.py` 全绿 + `regression_check.py` 全绿 + `regression_suite.py` 全 PASS。


## 费用顺序（先便宜的、后贵的）

```
抽取/装配（0 token）
  → 结构修补（0 token，本篇 fix_layout.py）
  → sanitize（0 token）
  → preflight --stage skeleton   ← 门禁：0 BLOCK 才允许花钱
  → 翻译（子代理，¥0.6 左右）
  → 审校 --mode patch（子代理）
  → 渲染 + preflight --stage full  ← 门禁：0 BLOCK 才交付
  → regression_check / regression_suite
```

**为什么门禁必须在翻译前**：本篇 8 轮返工里有 6 类是"骨架就错了"（图注混进正文、跨页续句没合并、
降部残片、零宽字符、URL 断行、作者单位丢失），如果译完才发现，返工要连译文一起改；
放在翻译前，这些全是 0 token 的脚本修。

---

# 迭代协议（永久，用户 2026-10 明确要求）

> WorkBuddy 会话中的具体落地命令（增量记忆回流、黄金集快照、回归复跑、CHANGELOG 追加、项目日志、
> **git 提交 + tag 收口 + 自动同步**）见 `WORKBUDDY-ADAPTER.md` 第 3 / 6 / 8 节。
> **加载 skill 后第一件事**：`python scripts/sync_now.py --start`（规则 57），确认拿到云端最新版本再开工。
> 协议本身不变：**必须改文件才算迭代**；2026-11-14 起再加一条：**必须留下 git commit hash 才算完成**（规则 55）；
> 已连接 GitHub 时还必须**回读远端 HEAD 与本地一致**，否则只算「本地已提交、云端未更新」。

## 目标函数（四个指标，按优先级）

| # | 指标 | 怎么衡量 | 现状基线 |
|---|---|---|---|
| 1 | **准确 / 学术表达规范** | 审校 high 级错误数；术语审计缺失数；点校抽查的错误率 | PLOS ONE 篇：high 1（漏引用 [51]）/ 术语 0（修表后） |
| 2 | **出错越来越少** | 返工轮数；`preflight`/`regression` 的 BLOCK/WARN 数 | 本篇 0 BLOCK；qa 2 条尺子误报 |
| 3 | **速度** | 墙钟：MinerU / 翻译 / 审校 / 编排 各段耗时 | 本篇 ≈ 75 min（MinerU 9 + 翻译 3 + 审校 8 + 其余为编排） |
| 4 | **token 与费用** | `usage_from_sessions.py`（会话口径，不是产物估算） | 本篇 ¥1.99 / 23 页 = ¥0.086/页，prompt 29.66M（命中 98.8%） |

> 顺序不可颠倒：**先准确，再少错，再快，最后才省**。省钱不许碰「质量红线」那条。

## 三种输入 → 三种落地动作（每次都要走完，不许只在对话里说说）

| 输入 | 落地动作（必须改文件，否则不算迭代） |
|---|---|
| **用户把译文给 ChatGPT/他人审校后反馈**（术语、语气、句式、学术规范） | ① 逐条判定：**接受 / 不接受（写理由）**；② 接受的写进**术语表**（`glossary_meta.json` + `templates/term_exceptions.json`）；③ 属于表达习惯的，改写进**翻译提示词模板**（本文件"翻译规范"块）；④ 记一行 CHANGELOG |
| **新文章遇到的版式/抽取/渲染问题** | ① 先进 `fix_layout.py`（本篇脚本）解决；② 若可泛化 → 变成 `scripts/` 里的规则或新参数；③ 在"工程规则"或"XX 版式特例"加编号条目；④ 为该篇加 fixture |
| **本篇的 FAIL/WARN** | 先判**尺子错 / 译文错 / 原文问题**：<br>尺子错 → 修检查器（改后**必跑黄金集**）；<br>译文错 → 改译文 + 记术语例外；<br>原文问题 → 记 `source_issues.md` |

## 黄金测试集的增长规则（硬性）

- 每处理一篇**新文献**：`snapshot_case.py` 加 **full + extract 两个案例**（本篇即 `williams2015_full` / `williams2015_extract`）；
- 每次**改脚本**：先跑 `regression_suite.py`，只要有一个案例由 PASS 变 FAIL 就不得合并；
- 修了尺子导致断言变化：确认是"预期的正确化"，再 `snapshot_case.py` 更新 `expected.json`，并在 CHANGELOG 写明理由；
- 目标是**案例数单调增长**：案例越厚，后续改动的安全边界越宽。

## 每次收尾必须写的五样

1. `reports/source_issues.md`（原文可疑处，逐条）
2. `reports/usage.md`（会话口径 token/费用，含"编排 vs 子代理"拆分；WorkBuddy 下按适配层第 1 节标注「非账单口径」）
3. `~/.workbuddy/skills/zoterofanyi/CHANGELOG.md` 追加一行：日期 / 篇目 / 四个指标的实测值 / 本轮学到的东西
   （`~/.dsh/` 原版为只读归档，不再写入）
4. **README 同步**（规则 64）：`README.md` 的状态表用 `scripts/check_readme.py --fix` 刷新；
   若本次改动影响「怎么用」（新增脚本、改流程、改依赖、改仓库拓扑），人工改对应章节。
   只改数字、说明文字照旧也算没做完——门禁拦的是数字，文字得自己负责。
5. **一次 git 提交 + 同名版本 tag + 自动同步**：`scripts/iterate_commit.py -v <版本> -m "<说明>"`，
   把本轮规则 / 术语 / 翻译记忆 / 黄金集 / CHANGELOG / README 的改动一起封存；CHANGELOG 版本号 = tag 名，
   **没有 commit hash 不算完成**（规则 55 / 适配层第 6 节）。v2.5 起脚本在提交后默认推送到
   origin 并回读校验远端 HEAD（规则 57 / 适配层第 8 节）；未连接云端时降级为本地提交 + WARNING。

> 1、2 是每篇论文的工作区产物（`zotero-translate/<key>/reports/`），**不进 skill 的 git 仓库**；
> 3、4 改的是 skill 目录内的文档（CHANGELOG / README），第 5 步把它们的改动一起提交。两者边界不要混。

## 本机 Zotero MCP（2026-10 起可用）

- 服务器：`%USERPROFILE%\.dsh\mcp\zotero_mcp.py`（仅标准库）；注册在 `profiles\desktop\cordis.patch.yml`
- 工具：`mcp__zotero__search_items / get_item / list_attachments / attach_file / create_note / append_note / read_note / verify_item`
- 写操作（attach/note）**必须先完全退出 Zotero**；读随时可用
- 交付前跑 `verify_item`，`ok: true` 才算挂好
