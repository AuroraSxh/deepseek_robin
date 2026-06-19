# 🧬 DeepSeek Robin-lite v2.1.4

> Robin 风格的科研发现 agent — 真实 PubMed / Crossref / Semantic Scholar 检索 + DeepSeek 推理 + Falcon 风格深度报告 + Finch 真统计 + **Cycle/Round 嵌套闭环（真湿实验循环）** + **RUN ID 多项目管理** + 数据驱动假设演化。

**v2.1.4 新增 — v2.1.3 后续 hotfix：**

- 🧵 **Candidates/Assays detail 阶段改串行**：v2.1.3 在 Windows + SOCKS 代理下 ThreadPoolExecutor 会在 candidate detail 阶段无声死锁（写好 prompt 后永远等不到 future），v2.1.4 改成串行 + per-call try/except + 进度打印，慢一点但永远进展
- 📝 **全局错误日志 `<run_dir>/debug/robin.log`**：之前 "出错只能靠猜，`_FAILED.md` 也没生成"。现在所有 except 站点（candidates / assays / falcon / `call_deepseek` 重试 / `_mark_cycle_failed`）都写 type + message + 完整 traceback 到日志文件，启动时 print 路径
- ⏱️ **`call_deepseek_many` 加 per-future 超时**：并发模式下每个 future 限时 `read_timeout × retries + 30s`，超时则 cancel + 串行重跑一次（ranking / literature 仍可并发，但不会再永远卡住）
- 🚫 **移除 v2.1.3 的 SIGINT/SIGTERM signal handler**：在 Windows 多线程下不稳，反而是问题来源；仅保留 atexit flush

**v2.1.3 新增 — 稳定性 hotfix（Windows 用户必升）：**

- 🌐 **自动绕过 Windows 代理**：`ui.py` 启动前把 `localhost/127.0.0.1` 加进 `NO_PROXY`，不再 Gradio 502 启动失败
- 🛡️ **三层兜底**：单 section 失败 → 写 `[Section unavailable]` 占位；单 candidate 失败 → 写 `_FAILED.md` 占位继续下一个；单 cycle 失败 → 写 `cycle_failed.txt` 保留之前 cycle 全部产物
- 💾 **Candidate-level resume**：`stage_done.json` 现在细到 `cycle_N.round_N.falcon_candidates.candidate_NN`，rerun 时已完成的 candidate **跳过**不重消耗 token（之前 1.9M tokens 报废，现在只补未完成的）
- 🔁 **metrics 持久化**：atexit flush（v2.1.4 移除 signal handler 部分）
- 🪟 **`MAX_PATH=260` 修复**（v2.1.2 起）：候选名长 + Windows 不再 `FileNotFoundError`

历史功能（仍可用）：

- **v2.1.1 RUN ID**：每个 run 自动生成短可记忆 ID（`dryamd-K9Q2X8`），几个月后多项目并行也不会串

```
$ python -m deepseek_robin_lite.cli list-runs
📂 robin_output 下的 runs（3 个，按更新时间倒序）:

  dryamd-K9Q2X8  Cycle 3  2026-10-22  dry age-related macular degeneration
  mash-P3RT7B    Cycle 2  2026-09-04  MASH liver fibrosis
  lung-N5WD2K    Cycle 1  2026-08-12  IPF

# 用 ID 直接接力（不用记完整路径！）
$ python -m deepseek_robin_lite.cli cycle --continue-from dryamd-K9Q2X8 --data D4.csv
```

**v2.1.0 核心：Cycle = 一次有新湿实验数据的外环，Round = cycle 内 LLM 自我反思（2 轮）。**

```
启动 Cycle 1 (D₀ 可选)
   ├── Round 1 → closed_loop → Round 2 (内部自我反思)
   └── experimental_recommendations.md  ← 给研究员的"下一波湿实验单"
        │
        ▼
   💡 研究员做湿实验
        │
        ▼
   📥 拖入新数据 D₁ + 点「启动下一个 Cycle」
        │
        ▼
启动 Cycle 2
   ├── cross_cycle_reflection.md  ← 拿 D₀→D₁ 对比 + Cycle 1 闭环 → 综合反思
   ├── Round 1 → closed_loop → Round 2 (在新数据上重做)
   └── experimental_recommendations.md  ← 下一波

(可继续 Cycle 3, 4, ...)
```

**v2.0.0 验证结果（与 Robin reference 对比）：**

| 指标 | v2.0.0 | Robin reference | 比值 |
|---|---|---|---|
| 候选 Falcon 报告 | 3,412 词 | 2,127 词 | **×1.60** |
| Assay Falcon 报告 | 2,724 词 | 1,500 词 | **×1.82** |
| Per-query 综述 | 1,092 词 | 1,176 词 | **×0.93** |
| 引用密度（DOI） | 9 | 8 | **×1.13** |
| References block | 100% | 100% | ✓ |

---

## 📋 目录

1. [它能做什么](#它能做什么)
2. [架构图](#架构图)
3. [快速上手（Web UI）](#快速上手web-ui)
4. [使用流程详解](#使用流程详解)
5. [RUN ID 多项目管理](#run-id-多项目管理)
6. [CLI 用法](#cli-用法)
7. [输出文件结构](#输出文件结构)
8. [安装](#安装)
9. [常见问题](#常见问题)

---

## 它能做什么

输入一个**研究目标 + 疾病名 + 可选的实验数据 CSV**，自动跑完整个发现循环：

```
研究目标 ────►  ① 文献检索   ──►  ② 机理图   ──►  ③ 候选生成  ──►  ④ Falcon 深度报告
                  (R1 abstract +     (DeepSeek)       (8 候选 JSONL)    (5 子查询 × 4 论文,
                   R2 fulltext)                                          章节分段生成)
                                                                              │
                                                                              ▼
本地实验数据 ►  ⑤ Finch 真统计  ──►  ⑥ 闭环反馈  ──►  ⑦ Round 2 候选/实验
   (CSV/FCS)     (Mann-Whitney+BH,    (Promoted/        (候选 _experimental,
                  DEG, z-score)        Demoted/Retired)  深度同 R1)
                                                                              │
                                                                              ▼
                                                                      ⑧ 整合报告
```

**输出**：~30+ 文件，覆盖 Round 1/2 全部产物，与原版 Robin 输出结构 100% 对齐 — 包括 `ranked_therapeutic_candidates.csv`、Falcon 详细报告、per-query 综述、闭环更新、token usage、provenance、整合报告。

---

## 架构图

### 三 agent 闭环（Crow / Falcon / Finch + 闭环回灌）

```
                          ┌──────────────────────────────┐
                          │   研究目标 + 疾病 + 数据      │
                          └──────────────┬───────────────┘
                                         ▼
   ┌─────────────────────────────────────────────────────────────────┐
   │                       Round 1（首轮发现）                        │
   ├─────────────────────────────────────────────────────────────────┤
   │                                                                  │
   │  🔍 Crow-like              🦅 Falcon-like         🦌 Finch-like  │
   │  文献检索 + 综述           候选 + 深度报告        本地数据统计   │
   │  ┌─────────────────┐      ┌─────────────────┐    ┌─────────────┐│
   │  │ PubMed E-utils  │      │ 候选生成 (JSONL)│    │ RNA-seq DEG ││
   │  │ Crossref /works │ ───► │ Falcon × N      │ ◄──│ Flow + MWU  ││
   │  │ Semantic Scholar│      │ subqueries × K  │    │ Screen z    ││
   │  │ PMC OA fulltext │      │ papers/section  │    │ consensus   ││
   │  └─────────────────┘      └─────────────────┘    └─────────────┘│
   │           │                       │                      │      │
   │           └───────────┬───────────┘                      │      │
   │                       ▼                                  │      │
   │              📊 候选排名 (Bradley-Terry)                 │      │
   │                       │                                  │      │
   └───────────────────────┼──────────────────────────────────┼──────┘
                           ▼                                  │
                  🔄 闭环反馈 (closed_loop)  ◄─────────────────┘
                  Promoted / Demoted / Retired / Merged 候选桶
                           │
                           ▼
   ┌─────────────────────────────────────────────────────────────────┐
   │             Round 2（_experimental，基于反馈重做）               │
   │  候选 → Falcon → 排名 → 实验 → Falcon → 排名 (全部 _experimental)│
   └─────────────────────────────────────────────────────────────────┘
                           │
                           ▼
                  📄 ROBIN_LITE_FULL_REPORT.md
```

### 文献检索两轮管道（**v2.0.0 核心改进**）

```
研究目标
   │
   ▼
DeepSeek 生成 N 条 PubMed-ready query
   │
   ▼
┌─────────────────────────────────────────────────────────────┐
│  Round 1：abstract 海选                                     │
│  ┌───────────┐  ┌──────────┐  ┌──────────────────┐         │
│  │ PubMed    │  │ Crossref │  │ Semantic Scholar │         │
│  │ esearch+  │  │ /works   │  │ graph/v1/paper   │         │
│  │ efetch    │  │          │  │ /search          │         │
│  └─────┬─────┘  └────┬─────┘  └────────┬─────────┘         │
│        │             │                  │                    │
│        └─────────────┴──────────────────┘                   │
│                      │                                       │
│                      ▼                                       │
│        合并去重 → Paper(pmid, doi, abstract, ...)            │
│                      │                                       │
│                      ▼                                       │
│        BM25 rerank → top-K（默认 K=8）                       │
└──────────────────────┬───────────────────────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────────────────────┐
│  Round 2：full text 分层抓取（top-K only）                  │
│                                                              │
│    PMC OA (efetch db=pmc)                                   │
│         │ fail                                              │
│         ▼                                                   │
│    EuropePMC fullTextXML                                    │
│         │ fail                                              │
│         ▼                                                   │
│    Unpaywall PDF (需要 email)                               │
│         │ fail                                              │
│         ▼                                                   │
│    bioRxiv / medRxiv jatsxml                                │
│         │ fail                                              │
│         ▼                                                   │
│    abstract_only （诚实降级）                               │
│                                                              │
│  全文只进 LLM 输入 + 本地 cache，不写回最终报告              │
└─────────────────────────────────────────────────────────────┘
                       │
                       ▼
              📋 source_tier_audit.csv
              （每条引用都能在 PubMed 点开）
```

### 候选 Falcon 深度报告（**章节分段生成，避免长上下文截断**）

```
对每个 top 候选：

  1. DeepSeek 提议 N=5 条机制子查询
     例：S1PR5 mechanism / FTY720 retinal pharmacology /
         AMD in vivo models / clinical trials / biomarkers

  2. 对每条子查询：
     a) 真实检索 → 拿到 abstract + 部分 fulltext
     b) DeepSeek 写 ~1000 词叙述综述 → query_N_M_<verb>.txt
                                       (PaperQA 风格内联引用 + APA References)

  3. 用所有 5×4=20 篇证据，按 5 章节分段生成深度报告：
        Proposal for <候选>                ◄── opener
        ├── Overview of Therapeutic Candidate     (1 次 DeepSeek 调用)
        ├── Therapeutic History                   (1 次, 带前序段落)
        ├── Mechanism of Action                   (1 次, 带前序)
        ├── Expected Effect                       (1 次, 带前序)
        ├── Overall Evaluation                    (1 次, 带前序)
        └── ## References                         (代码自动附加)

  4. 输出：
     therapeutic_candidate_N_<short>.txt          ← Robin 风格命名
     candidate_NN_<full_slug>.md                  ← Markdown 镜像
```

---

## 快速上手（Web UI）

### 1. 启动 UI

```bash
python -m deepseek_robin_lite.ui
```

浏览器自动打开 `http://127.0.0.1:7860`，主界面如下（v2.1：含「启动下一个 Cycle」区）：

![UI 主界面 v2.1](screenshots/ui_v21_main.png)

**关键字段：**

| 区域 | 字段 | 说明 |
|---|---|---|
| 🔐 DeepSeek 连接 | **API Key** | 必填；password 字段；**只存内存，不写日志/文件** |
| 🔐 DeepSeek 连接 | Base URL | 默认 `https://api.deepseek.com`，第三方代理可改 |
| 必填 | **研究目标** | 必填；多行；英文中文都行 |
| 必填 | 疾病/系统名 | 可选；用于 PubMed 检索关键词 |
| 必填 | 候选生成具体目标 | 可选；进一步聚焦候选 |
| 输入文件 | 本地证据文件 | 拖拽 md/txt/pdf/csv；进入 BM25 evidence store |
| 输入文件 | 实验数据文件 | 拖拽 CSV/TSV/FCS；**触发 Round 2 闭环** |
| 输入文件 | 联系邮箱 | NCBI/Unpaywall politeness header |

### 2. 展开高级参数（按需）

![高级参数 + 运行进度](screenshots/ui_running.png)

| 滑块 | 默认 | 含义 |
|---|---|---|
| 文献查询数 | 5 | DeepSeek 生成多少条 PubMed 查询 |
| 候选数 | 8 | JSONL 输出多少个候选 |
| 实验数 | 5 | 多少个验证实验设计 |
| 排序 pair 数 | 20 | Bradley-Terry pairwise 比较次数 |
| **Falcon 子查询数** | **5** | 每个候选展开多少机制子查询（v2 升 2→5） |
| **每子查询论文数** | **4** | 每子查询检索多少论文（v2 升 2→4） |
| ☑ Round 2 闭环 | on | 闭环反馈后重新生成候选/实验 |
| ☑ Round 2 抓全文 | on | 关掉则只用 abstract |
| ☑ DOI 校验 | on | Crossref 验证 DOI |
| max_tokens | 6500 | 单次 DeepSeek 输出上限 |
| 并发请求数 | 2 | DeepSeek 并发数（建议 ≤3 防 429） |
| ☐ Dry-run | off | 勾选则不调用 DeepSeek 只验证 pipeline |

### 3. 启动 + 自动刷新进度

点击 **🚀 启动 wet run**，右侧每 5 秒自动刷新：

```
✅ 18/18 阶段完成（100%）  •  已运行 13.0 分钟

████████████████████ 100%

已完成阶段：
- ✓ data_analysis
- ✓ research_framing
- ✓ literature
- ✓ mechanistic_map
- ✓ candidates_round1
- ✓ falcon_candidates_round1
- ✓ candidate_ranking_round1
- ✓ assays_round1
- ✓ falcon_assays_round1
- ✓ assay_ranking_round1
- ✓ closed_loop
- ✓ candidates_round2
- ✓ falcon_candidates_round2
- ✓ candidate_ranking_round2
- ✓ assays_round2
- ✓ falcon_assays_round2
- ✓ assay_ranking_round2
- ✓ integrated_report

🎉 运行完成。详见右侧文件链接。
```

**关闭浏览器不会中断后端任务**，再打开同一 URL 进度继续显示。

---

## 使用流程详解

### 完整工作流（6 步）

```
                  ┌─────────────────────────┐
                  │  1. 启动 UI            │
                  │  python -m ...ui        │
                  └────────────┬────────────┘
                               ▼
                  ┌─────────────────────────┐
                  │  2. 填 API Key + 研究   │
                  │     目标 + 疾病名       │
                  └────────────┬────────────┘
                               ▼
                  ┌─────────────────────────┐
                  │  3. (可选) 拖入实验数据 │
                  │     CSV → 触发 Round 2  │
                  └────────────┬────────────┘
                               ▼
                  ┌─────────────────────────┐
                  │  4. 点击 🚀 启动 wet run│
                  │     (后台 thread)        │
                  └────────────┬────────────┘
                               ▼
                  ┌─────────────────────────┐
                  │  5. 等待 30 min ~ 几小时│
                  │     (取决于网络 + 候选数)│
                  └────────────┬────────────┘
                               ▼
                  ┌─────────────────────────┐
                  │  6. 打开输出目录读报告  │
                  │     ROBIN_LITE_FULL_*.md│
                  └─────────────────────────┘
```

### 典型耗时（参考 wetrun7 实测）

| 配置 | 总 token | 实际耗时 |
|---|---|---|
| Dry-run（不调用 DeepSeek） | 0 | ~30 秒 |
| 8 候选 / 5 实验 / 5 sub × 4 paper | 13.6M | ~13 小时 |
| 同上配置 + cache 命中（已跑过相同 prompt） | < 1M | ~10 分钟 |

DeepSeek 调用全部带磁盘 cache（`.deepseek_robin_lite_cache/`）— 跨 run 共享，二次跑同 prompt 秒级返回。

---

## RUN ID 多项目管理

每个 run 启动时自动获得一个**短可记忆 ID**，例如：

- `dryamd-K9Q2X8`
- `mash-P3RT7B`
- `lungfibrosis-N5WD2K`

**为什么需要：** 几个月后多个项目并行，`robin_output/deepseek_robin_lite_ui_2026-10-22_11-42-09/` 这种长路径根本看不出是哪个项目。RUN ID 让你一眼分辨。

### ID 格式

```
<label-slug>-<6-char base32>
       ↑              ↑
   你的项目名       不撞 ID 后缀
                  (去掉 0/O/1/I/L 易混字符)
```

- **永久不变**：一个 run 从 Cycle 1 到 Cycle N 始终用同一个 ID
- **几乎不撞**：32⁶ ≈ 10 亿组合
- **可复制保存**：双击即可全选

### 它在哪里

| 位置 | 说明 |
|---|---|
| 终端输出 | Cycle 1 跑完会打印 `📋 RUN ID: dryamd-K9Q2X8` |
| `run_dir/RUN_ID` 文件 | 一行文本（方便 grep/脚本读） |
| `run_dir/README.md` | 第一段就显示 ID + 接力命令 |
| `run_dir/run_provenance.json` | `run_id` 字段 |
| `robin_output/runs_index.json` | 全部 run 的 ID → 元信息映射 |
| UI 进度区顶部 | `🔑 RUN ID: dryamd-K9Q2X8 ← 复制保存` |
| UI 启动下一 cycle 区 | 最近 runs 表格 + RUN ID 输入框 |

### 列出所有 runs

```bash
python -m deepseek_robin_lite.cli list-runs
```

输出：
```
📂 robin_output 下的 runs（3 个，按更新时间倒序）:

  dryamd-K9Q2X8  Cycle 3  2026-10-22 11:42  dry age-related macular degeneration
                   robin_output/deepseek_robin_lite_ui_2026-08-12_09-15-22
  mash-P3RT7B    Cycle 2  2026-09-04 14:08  MASH liver fibrosis
                   robin_output/mash_2026-09-04_14-08-31
  lung-N5WD2K    Cycle 1  2026-08-12 09:15  IPF
                   robin_output/lung_2026-10-22_11-42-09

继续某一个：
  python -m deepseek_robin_lite.cli cycle --continue-from <run_id> --data D_new.csv
```

### 用 ID 接力 cycle（不用记完整路径）

```bash
# 直接给 ID
python -m deepseek_robin_lite.cli cycle --continue-from dryamd-K9Q2X8 --data D4.csv

# 给完整路径也行（向后兼容）
python -m deepseek_robin_lite.cli cycle --continue-from /full/path/to/run_dir --data D4.csv
```

CLI 解析顺序：
1. 看是不是已存在的目录路径
2. 在 `<output-base-dir>/runs_index.json` 里查 ID
3. 遍历 `<output-base-dir>/*/RUN_ID` 文件匹配

---

## CLI 用法

### 启动 Cycle 1（新 run）

```bash
python -m deepseek_robin_lite.cli run \
  --goal "Identify therapeutic candidates for dry AMD that enhance RPE phagocytosis" \
  --disease "dry age-related macular degeneration" \
  --candidate-goal "find small molecules that restore RPE phagocytosis" \
  --data /path/to/D0_flow_results.csv \
  --evidence-dir /path/to/evidence \
  --email researcher@example.org \
  --output-base-dir robin_output \
  --output-label my_run \
  --literature-queries 5 \
  --candidates 8 \
  --assays 5 \
  --ranking-pairs 20 \
  --falcon-subqueries 5 \
  --max-tokens 6500 \
  --max-concurrent 2
```

Cycle 1 跑完会停在 `robin_output/my_run_<时间戳>/cycle_1/experimental_recommendations.md`。

### 继续 Cycle 2、3、4... （做完湿实验后）

```bash
# 用 RUN ID（推荐）
python -m deepseek_robin_lite.cli cycle \
  --continue-from dryamd-K9Q2X8 \
  --data /path/to/D1_new_wet_data.csv

# 或用完整路径（向后兼容）
python -m deepseek_robin_lite.cli cycle \
  --continue-from robin_output/my_run_<时间戳> \
  --data /path/to/D1_new_wet_data.csv
```

### 列出所有 runs

```bash
python -m deepseek_robin_lite.cli list-runs
```

会自动：
1. 读 Cycle 1 的闭环反馈 + 顶级候选
2. 拿 D₁ → 跑跨 cycle 综合反思 (`cycle_2/cross_cycle_reflection.md`)
3. 跑 Round 1 + 闭环 + Round 2（基于反思 + 新数据）
4. 出新一波 `cycle_2/experimental_recommendations.md`
5. 更新顶层快照指向 cycle_2

可以无限往下：`cli cycle --continue-from <run_dir> --data D2.csv` 起 Cycle 3，依此类推。

`--dry-run` 加在最后用于不烧 token 走完整 pipeline 验证。
`--resume` 配合相同 `--output-label`，能从 DeepSeek cache 接着跑。
API key 从环境变量 `DEEPSEEK_API_KEY` 或 `.env` 读取（CLI 不直接接受 key）。

---

## 输出文件结构（v2.1 Cycle 嵌套 + 双轨 + RUN ID）

```
robin_output/
│
├── runs_index.json                               ★ 全部 RUN ID → 元信息索引 (v2.1.3)
│
└── <label>_<timestamp>/                          ← 一个 run（含多 cycle）
    │
    ├── RUN_ID                                    ★ 一行：dryamd-K9Q2X8
    ├── README.md                                 ★ 顶部就是 RUN ID + 接力命令
    ├── ROBIN_LITE_FULL_REPORT.md                 ★ 跨所有 cycle 最终整合
    ├── stage_done.json                           ★ 嵌套 checkpoint：cycle_1.round_1.candidates 等
    ├── run_metrics.json                          ★ token / cache / retries 累计
    ├── run_metrics_summary.md
    ├── run_provenance.json                       ★ run_id / model / seed / 依赖版本
    ├── agent_architecture.md
    │
    ├── cycle_1/                                  ★ Cycle 1 完整产物（演化历史）
    │   ├── data_analysis/                          ← D₀
    │   ├── analyses/research_framing.md
    │   ├── analyses/mechanistic_map.md
    │   ├── literature_strategy/
    │   │   ├── query_plan.md                       ← N 条 PubMed query
    │   │   ├── source_tier_audit.csv               ← 全部检索到的论文 + tier
    │   │   ├── abstracts/                          ← Round 1 abstract 缓存
    │   │   ├── fulltext_excerpts/                  ← Round 2 全文片段
    │   │   └── pseudo_reviews/query_NN_<slug>.md   ← 每条 query 的 grounded review
    │   ├── candidate_hypotheses{,_experimental}/   ← Round 1/2 候选 JSONL + 摘要
    │   ├── therapeutic_candidate_detailed_hypotheses{,_experimental}/   ← Falcon 深度报告
    │   ├── therapeutic_candidate_literature_reviews{,_experimental}/    ← per-query 综述
    │   ├── assay_hypotheses{,_experimental}/
    │   ├── experimental_assay_detailed_hypotheses{,_experimental}/
    │   ├── experimental_assay_literature_reviews{,_experimental}/
    │   ├── ranked_therapeutic_candidates{,_experimental}.csv            ← Robin schema
    │   ├── therapeutic_candidate_ranking_results{,_experimental}.csv    ← Winner/Loser/Analysis/...
    │   ├── experimental_assay_ranking_results{,_experimental}.csv
    │   ├── therapeutic_candidates_summary{,_experimental}.txt
    │   ├── experimental_assay_summary{,_experimental}.txt
    │   ├── closed_loop/
    │   │   ├── experimental_feedback_update.md     ← Promoted/Demoted/Retired 决策
    │   │   └── three_agent_architecture.md
    │   ├── evidence/                                ← BM25 chunks
    │   ├── rankings/                                ← pairwise raw + errors
    │   ├── prompts/                                 ← 所有发给 DeepSeek 的完整 prompts
    │   ├── data_analysis/<8-hash>/                  ← Robin-aligned 镜像
    │   │   ├── consensus_results.csv
    │   │   └── flow_results/flow_results_N.csv
    │   ├── data_analysis/results_<timestamp>.json
    │   ├── experimental_recommendations.md         ★ 给研究员的"下一波湿实验单"
    │   └── cycle_1_summary.md                      ★ 本 cycle 紧凑摘要
    │
    ├── cycle_2/                                  ★ Cycle 2 完整产物（含新湿实验数据）
    │   ├── cross_cycle_reflection.md              ★ Cycle 1→2 综合反思（Cycle 2+ 才有）
    │   ├── data_analysis/                          ← D₁ 新湿实验数据
    │   ├── ... (同 cycle_1 全部结构)
    │   ├── experimental_recommendations.md         ★ 下一波湿实验单
    │   └── cycle_2_summary.md
    │
    ├── cycle_3/, cycle_4/, ...                    (可继续)
    │
    └── === 顶层快照（双轨：以下文件 = 最后一个 cycle 的完整复制，跟 v2.0 / Robin schema 100% 对齐）===
        ├── candidate_hypotheses{,_experimental}/
        ├── therapeutic_candidate_detailed_hypotheses{,_experimental}/
        ├── therapeutic_candidate_literature_reviews{,_experimental}/
        ├── assay_hypotheses{,_experimental}/
        ├── experimental_assay_detailed_hypotheses{,_experimental}/
        ├── experimental_assay_literature_reviews{,_experimental}/
        ├── ranked_therapeutic_candidates{,_experimental}.csv
        ├── therapeutic_candidate_ranking_results{,_experimental}.csv
        ├── experimental_assay_ranking_results{,_experimental}.csv
        ├── therapeutic_candidates_summary{,_experimental}.txt
        ├── experimental_assay_summary{,_experimental}.txt
        ├── experimental_recommendations.md
        ├── closed_loop/, data_analysis/, literature_strategy/, evidence/, rankings/, analyses/
```

**★ 标记的是 Robin reference 对齐的关键文件。**

---

## 安装

### 步骤 1：依赖

```bash
cd deepseek_robin_lite
pip install -r requirements.txt
```

主要依赖：
- `openai>=1.0` — DeepSeek API（OpenAI 兼容）
- `httpx` — HTTP 客户端
- `pandas` — 数据分析
- `choix` — Bradley-Terry 排名
- `rank-bm25` — 检索重排
- `pysbd` — 句子分割
- `json-repair` — 截断 JSON 修复
- `defusedxml` — NCBI XML 解析
- `gradio>=4.20` — Web UI

可选（更强检索）：
- `sentence-transformers` — embedding rerank
- `flowio` / `fcsparser` — 真 FCS 文件读取
- `scipy` — Mann-Whitney + BH

### 步骤 2：拿 DeepSeek API Key

- 注册 https://platform.deepseek.com
- 控制台生成 API key（形如 `sk-...`）
- **不要**写到 `.env`、commit、贴到聊天里
- 用 UI 启动时直接粘贴到 password 字段即可

### 步骤 3：（可选）初始化检查

```bash
# Dry-run 走完整 pipeline 但不调用 DeepSeek，验证安装
python -m deepseek_robin_lite.cli run \
  --goal "smoke test" --disease "test" \
  --dry-run --candidates 2 --assays 1 --falcon-subqueries 1
```

应该看到 18 个 stage 在 30 秒内全部 ✓，输出在 `robin_output/...`。

---

## 常见问题

### Q1: 跑一次完整 wet run 要多少钱？

按 DeepSeek 公开定价（截至 2026-05）：
- v4-pro：input ¥1/M tokens, output ¥2/M tokens
- wetrun7 实测：12.9M prompt + 649K completion ≈ **¥14.2**

如果用 cache 命中（同 prompt 二次跑）大概 ¥1 以内。

### Q1b: Windows 启动 UI 报 `502` (Gradio startup-events failed)？

**v2.1.3 已修。** Windows 系统代理（Clash / V2RayN / IE Proxy 等）把 `127.0.0.1` 也走代理，Gradio 启动后调自己的健康检查被代理拦返回 502。v2.1.3 启动前自动把 `localhost/127.0.0.1/0.0.0.0/::1` 加到 `NO_PROXY` 和 `no_proxy`，**不需要再手动 `set NO_PROXY=...`**。

### Q1c: Falcon 阶段进程"无声"消失了？

**v2.1.3 已修。** v2.1.2 之前一个 candidate 的 `search_abstracts` 或 `fetch_fulltext` 抛非 RuntimeError 异常（SOCKS 代理重置、PDF 解析挂等）会逃出整个 Falcon 阶段，进程退出。v2.1.3：

- 每个 candidate / assay 用 `try/except Exception` 隔离，失败写 `*_FAILED.md` 占位继续下一个
- 整 cycle 兜底，写 `cycle_failed.txt` 保留之前 cycle 产物
- 续跑直接用 `cli cycle --continue-from <RUN_ID> --data ...`：stage_done.json 里已完成的 candidate 自动跳过，**不重新消耗 token**

### Q2: DeepSeek 连接经常断怎么办？

v2.0.0 的 **Resilience layer 已经处理**：
- `httpx.TransportError`（含 RemoteProtocolError "peer closed connection"）自动重试
- 指数退避 + jitter
- 单个候选/assay 的 Falcon 报告失败 → 写 "Section unavailable" 占位，**不杀整个 pipeline**
- 整批失败也会捕获到 `*_failure.txt` sidecar

如果还是连不上，把 `--max-concurrent` 从 2 降到 1。

### Q3: Round 2 没触发？

Round 2 闭环需要：
- `--data /path/to/your_data.csv`（实验数据文件存在）
- 配置 `round_2_enabled=True`（默认）

如果不传 `--data` 或数据为空，整个 closed-loop 阶段会写 "no experimental data" 占位，跳过 R2。

### Q4: 检索到的引用是真实存在的吗？

**是。** v2.0.0 全部用真实 NCBI E-utilities / Crossref / Semantic Scholar API 检索。`source_tier_audit.csv` 里每个 PMID 都能在 `https://pubmed.ncbi.nlm.nih.gov/<pmid>/` 点开。
DeepSeek 写的报告里如果出现没在检索结果里的 PMID/DOI，会被 `_drop_unverified_citations` 自动剥离。

### Q5: 把这个包发给同事，他需要做什么？

1. 把整个 `deepseek_robin_lite/` 目录或 `deepseek_robin_lite_v2.0.0_package.zip` 发给他
2. 他 `pip install -r requirements.txt`
3. 他 `python -m deepseek_robin_lite.ui`
4. 他在 UI 顶部填**自己的** API key

**完全不需要 `.env`、不需要环境变量、不需要任何配置文件。** Key 只在他的浏览器→他的后端内存里。

### Q6: 关掉浏览器后端会停吗？

不会。Pipeline 跑在后端 Python 线程里，浏览器只是看进度的窗口。关掉浏览器再打开同一 URL，进度区会接着显示。

### Q7: 几个月后回来怎么找到自己之前的 run？

```bash
python -m deepseek_robin_lite.cli list-runs
```

按更新时间倒序列出所有 RUN ID + 疾病 + cycle + 路径。然后：

```bash
python -m deepseek_robin_lite.cli cycle --continue-from <你的 ID> --data D_new.csv
```

或者在 UI 里点「🔃 刷新 RUN 列表」按钮看，每条都有 ID 可复制。

### Q8: 怎么知道一切跑正常？

3 个文件：
- `stage_done.json` — 18 阶段时间戳；少于 18 个就是被打断
- `run_metrics.json` — `failures` 应该是 0；`retries` 几次都正常
- `closed_loop/experimental_feedback_update.md` — Promoted/Demoted/Retired 分桶 → 闭环工作

---

## License + 致谢

- 项目灵感来自 **Robin** (FutureHouse) — Crow/Falcon/Finch 三 agent 闭环科研发现
- 引擎：**DeepSeek v4-pro**
- 检索：NCBI / Crossref / Semantic Scholar / Europe PMC / Unpaywall / bioRxiv

详细变更见 `CHANGELOG.md`。
