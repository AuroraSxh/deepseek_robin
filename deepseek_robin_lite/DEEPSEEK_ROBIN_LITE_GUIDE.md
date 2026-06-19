# DeepSeek Robin-lite 图文使用手册

这份手册是给“拿到压缩包的人”看的。目标是让对方不需要理解 Robin 原始代码，也能从解压、安装 Jupyter、打开 notebook、填写问题，到读懂输出结果，完整跑完一轮 DeepSeek Robin-lite。

DeepSeek Robin-lite 的定位很明确：它不是 Edison/Crow/Finch 的等价替代，而是一个更轻、更透明、能交付给别人复现的 Robin-like 文献、候选、实验数据反哺流程。它用 20 条文献检索式、本地 evidence store、Crossref source table、DOI 校验、本地实验数据摘要和 pairwise ranking 来约束 DeepSeek，尽量把“模型会编”的风险压低。

## 1. 一张图看懂它在做什么

```mermaid
flowchart LR
    U[你的研究问题<br/>背景/gene list/数据表] --> E[本地 Evidence Store]
    E --> Q[20 条文献检索式]
    Q --> C[Crossref 真实文献记录]
    C --> D[DOI 校验]
    E --> DS[DeepSeek v4 pro]
    C --> DS
    D --> DS
    DS --> H[候选机制/靶点/策略]
    H --> R[Pairwise Ranking]
    R --> A[实验验证方案]
    A --> X[实验结果反哺]
    X --> F[最终报告]
```

你提供越清楚的背景和证据，它越像一个有边界的研究助理；你只给一句很宽泛的问题，它就更容易变成普通 LLM 综述。

## 2. 打开压缩包后先看哪里

解压后应该看到：

```text
deepseek_robin_lite_v4pro_package/
└── deepseek_robin_lite/
    ├── README.md
    ├── DEEPSEEK_ROBIN_LITE_GUIDE.md
    ├── requirements.txt
    ├── .env.example
    ├── notebooks/
    │   ├── deepseek_robin_lite_agent.ipynb
    │   └── deepseek_robin_lite_demo.ipynb
    ├── examples/
    └── *.py
```

推荐阅读顺序：

1. `README.md`：快速跑起来。
2. `notebooks/deepseek_robin_lite_demo.ipynb`：先跑 dry-run 示例。
3. `notebooks/deepseek_robin_lite_agent.ipynb`：填自己的研究问题。
4. 本手册：遇到安装、Jupyter、参数和输出问题时查。

## 2.1 我们如何逼近 Robin 的 Crow/Falcon/Finch 闭环

原 Robin 的闭环可以概括为：

```mermaid
flowchart TD
    CF[Crow/Falcon<br/>文献检索和候选生成] --> EXP[实验执行]
    EXP --> FINCH[Finch/Edison<br/>flow cytometry/RNA-seq 数据分析]
    FINCH --> UPDATE[根据真实实验结果<br/>更新下一轮假设]
    UPDATE --> CF
```

DeepSeek Robin-lite 不能直接调用 Edison agents，所以采用透明替代：

| 原始角色 | Lite 版近似 | 不能声称的事情 |
|---|---|---|
| Crow/Falcon | DeepSeek + Crossref + DOI validation + 本地 evidence RAG | 不能声称做了 Edison/Crow 实时检索 |
| Finch | `data_analysis.py` 读取 CSV/TSV，识别 RNA-seq/flow/screen-like 结果并提取方向性和 top hits | 不能声称重新分析了未提供的原始 FCS 或 raw counts |
| 闭环更新 | `closed_loop.py` 把实验摘要、候选排序、实验策略一起输入 DeepSeek，输出 promote/demote/retire 和下一轮实验 | 不能把模型解释当作无需复核的事实 |

每次运行会写出：

```text
agent_architecture.md
closed_loop/three_agent_architecture.md
closed_loop/experimental_feedback_update.md
closed_loop/closed_loop_manifest.md
```

## 3. 安装 Python 环境

进入解压后的目录：

```bash
cd /path/to/deepseek_robin_lite_v4pro_package
```

创建虚拟环境：

```bash
python -m venv .venv
source .venv/bin/activate
```

如果 `python` 命令不可用：

```bash
python3 -m venv .venv
source .venv/bin/activate
```

安装依赖：

```bash
pip install -r deepseek_robin_lite/requirements.txt
```

`requirements.txt` 已包含运行 notebook 需要的包：

```text
jupyterlab
notebook
nbconvert
ipykernel
openai
pandas
choix
pypdf
```

## 4. 配置 DeepSeek API key

复制示例配置：

```bash
cp deepseek_robin_lite/.env.example .env
```

编辑 `.env`：

```bash
DEEPSEEK_API_KEY=your_deepseek_api_key_here
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-pro
```

注意：

- 打包文件里不应该出现真实 API key。
- `.env` 只放在自己机器上，不要发给别人。
- 主 notebook 里默认 `DEEPSEEK_API_KEY = ""`，如果你临时填进去，分享前要清空。

## 5. 安装并打开 Jupyter Notebook

安装依赖后，保持虚拟环境激活：

```bash
source .venv/bin/activate
jupyter lab
```

正常情况下浏览器会自动打开 JupyterLab。若没有自动打开，终端会显示一个带 token 的地址：

```text
http://localhost:8888/lab?token=xxxxxxxx
```

复制到浏览器即可。

如果你更习惯经典 Notebook 界面，也可以运行：

```bash
jupyter notebook
```

两种方式都能打开 `.ipynb` 文件。推荐 JupyterLab，因为左侧文件浏览器更直观。

## 6. 怎么打开我们的 ipynb 文件

在 JupyterLab 左侧文件栏中依次点开：

```text
deepseek_robin_lite
notebooks
deepseek_robin_lite_demo.ipynb
```

先运行 demo，确认环境没问题。demo 默认 `DRY_RUN=True`，不会调用 DeepSeek，也不需要 API key。

demo 同时带了一个小型示例实验结果表：

```text
deepseek_robin_lite/examples/dry_amd_experimental_results.csv
```

它模拟一个 flow-cytometry-like summary，让你能看到 `data_analysis/` 如何识别 high-signal treatments，以及 `closed_loop/` 如何把这些结果写进下一轮假设更新。

确认 demo 正常后，再打开主 notebook：

```text
deepseek_robin_lite/notebooks/deepseek_robin_lite_agent.ipynb
```

运行方式：

- 点击顶部的 `Run` 按钮逐个 cell 运行。
- 或菜单选择 `Run -> Run All Cells`。
- 第一次建议逐个 cell 运行，便于发现路径或 key 配置问题。

## 7. 选择 notebook kernel

如果右上角 kernel 不是你的虚拟环境，先在终端运行：

```bash
python -m ipykernel install --user --name deepseek-robin-lite --display-name "DeepSeek Robin-lite"
```

然后在 notebook 菜单中选择：

```text
Kernel -> Change Kernel -> DeepSeek Robin-lite
```

判断 kernel 是否正确的简单方法：运行第一个 import cell 不报 `ModuleNotFoundError`。

## 8. 推荐的第一次运行方式

第一次不要急着让 DeepSeek 真跑。保持：

```python
DRY_RUN = True
```

它会帮你检查：

- 输出目录能否创建
- 文件路径是否存在
- prompt 是否写进了你的研究背景
- 本地 evidence 是否被读取
- Crossref/DOI 审计结构是否正常生成

确认没问题后，再设为：

```python
DRY_RUN = False
```

## 9. 主 notebook 怎么填

核心参数如下：

| 字段 | 建议写法 | 它影响什么 |
|---|---|---|
| `QUESTION_GOAL` | 用一段话写清楚科学问题 | 决定整轮探索方向 |
| `DISEASE_NAME` | 可以是疾病、细胞类型、系统或研究对象 | 保留 Robin 的 disease_name 语义 |
| `CANDIDATE_GENERATION_GOAL` | 明确要找靶点、机制、药物、实验策略还是 rescue 方案 | 控制候选生成范围 |
| `SUPPLEMENTAL_CONTEXT` | 直接粘贴背景、gene list、实验现象、返修限制 | 进入 evidence store |
| `SUPPLEMENTAL_FILE_PATHS` | markdown/txt/pdf/csv 文件的绝对路径 | 补充背景和证据 |
| `EVIDENCE_FILE_PATHS` | 你特别希望 RAG 检索的证据文件 | 强化本地证据约束 |
| `DATA_FILE_PATHS` | CSV/TSV 表格 | 会先做本地摘要再进入 evidence |
| `LANGUAGE` | `"中文"` 或 `"English"` | 控制输出语言 |
| `CLOSED_LOOP_UPDATE` | `True` / `False` | 是否用实验数据更新下一轮假设 |
| `EXPERIMENTAL_RESULT_GOAL` | 一句话说明这些实验结果要回答什么 | 控制 closed-loop update 的解释重点 |

示例：

```python
QUESTION_GOAL = "Explore direct versus MYC-mediated mechanisms by which METTL16 loss impairs T cell proliferation."
DISEASE_NAME = "METTL16-deficient T cell proliferation defect"
CANDIDATE_GENERATION_GOAL = "Prioritize experimentally testable rescue mechanisms and candidates under revision-time constraints."
LANGUAGE = "中文"
LITERATURE_QUERY_COUNT = 20
```

路径务必用绝对路径：

```python
SUPPLEMENTAL_FILE_PATHS = [
    "/Users/your_name/project/background.md"
]

DATA_FILE_PATHS = [
    "/Users/your_name/project/differential_expression.csv"
]
```

如果有 flow cytometry summary、RNA-seq DE 表、screening hits 或 rescue assay 表，放进 `DATA_FILE_PATHS`。Lite 版会把它们当作真实实验反馈，而不是普通背景材料。

## 10. USE_LOCAL_EVIDENCE 具体指什么

当：

```python
USE_LOCAL_EVIDENCE = True
```

这些内容会进入本地 evidence store：

- `SUPPLEMENTAL_CONTEXT`
- `SUPPLEMENTAL_FILE_PATHS`
- `EVIDENCE_FILE_PATHS`
- `DATA_FILE_PATHS` 的本地摘要

这些内容会被切成小片段，并在每个阶段按当前任务检索相关片段注入 prompt。

不属于本地 evidence 的内容：

- DeepSeek 自己写出来的综述
- 没通过 Crossref 的 DOI
- 用户没有提供的外部网页
- Crossref 搜不到的文献记录

这就是为什么建议把关键实验现象、返修限制、gene list 和你已经确认的事实直接放进 `SUPPLEMENTAL_CONTEXT` 或本地文件里。

## 11. 为什么默认检索 20 条文献 query

真实 Robin 的 Edison/Crow 后端可以主动做强文献检索。Lite 版没有这个后端，所以用更宽的 query set 补覆盖面：

```python
LITERATURE_QUERY_COUNT = 20
```

并同时启用：

```python
VALIDATE_DOIS = True
CROSSREF_LITERATURE_SEARCH = True
CROSSREF_ROWS_PER_QUERY = 5
```

每一条文献 query 的处理逻辑是：

```mermaid
sequenceDiagram
    participant Q as Query
    participant CR as Crossref
    participant DS as DeepSeek
    participant DOI as DOI validator
    participant OUT as 输出

    Q->>CR: 检索真实文献记录
    CR-->>Q: DOI/title/journal/year
    Q->>DS: source table + 本地 evidence
    DS-->>Q: pseudo-review
    Q->>DOI: 提取并校验 DOI
    DOI-->>OUT: verified_references.md + doi_validation_report.json
```

重要边界：DOI 存在只说明这篇论文真实存在，不等于证明它支持模型写出的每个机制 claim。因此报告仍然需要你按 source ID 和本地 evidence 复核关键论断。

## 12. 完整运行逻辑

```mermaid
flowchart TD
    START[启动 notebook] --> CFG[读取参数和 API 设置]
    CFG --> DATA[分析 CSV/TSV 数据]
    DATA --> EVID[构建本地 Evidence Store]
    EVID --> FRAME[研究框架]
    FRAME --> PLAN[生成 20 条文献检索式]
    PLAN --> CROSS[Crossref 检索 source table]
    CROSS --> LIT[DeepSeek 写文献综述]
    LIT --> DOI[DOI 提取与校验]
    DOI --> MAP[机制图]
    MAP --> CAND[候选生成]
    CAND --> CDET[候选详细报告]
    CDET --> CRANK[候选 pairwise ranking]
    CRANK --> ASSAY[实验策略]
    ASSAY --> ADET[实验详细报告]
    ADET --> ARANK[实验 pairwise ranking]
    ARANK --> LOOP[实验数据反哺下一轮假设]
    LOOP --> FINAL[最终报告]
```

## 13. 输出目录怎么读

每次运行都会生成：

```text
robin_output/<OUTPUT_LABEL>_<timestamp>/
```

典型结构：

```text
robin_output/test_run_2026-05-24_10-00-00/
├── README.md
├── ROBIN_LITE_FULL_REPORT.md
├── prompts/
├── evidence/
├── data_analysis/
├── closed_loop/
│   ├── three_agent_architecture.md
│   ├── experimental_feedback_update.md
│   └── closed_loop_manifest.md
├── literature_strategy/
│   ├── query_plan.md
│   ├── pseudo_reviews/
│   ├── verified_references.md
│   └── doi_validation_report.json
├── analyses/
│   ├── research_framing.md
│   └── mechanistic_map.md
├── candidate_hypotheses/
│   ├── candidate_generation_summary.md
│   └── detailed/
├── assay_hypotheses/
│   ├── assay_generation_summary.md
│   └── detailed/
└── rankings/
    ├── candidate_ranked.md
    ├── assay_ranked.md
    ├── candidate_pairwise_results.csv
    └── assay_pairwise_results.csv
```

阅读顺序建议：

1. `ROBIN_LITE_FULL_REPORT.md`：先看结论和整体故事线。
2. `literature_strategy/verified_references.md`：看哪些文献是真实 DOI。
3. `rankings/candidate_ranked.md`：看候选排序和 pairwise 胜负。
4. `candidate_hypotheses/detailed/`：看 top candidate 的详细假设。
5. `rankings/assay_ranked.md`：看实验优先级。
6. `closed_loop/experimental_feedback_update.md`：看真实实验数据如何改变下一轮假设。
7. `prompts/`：如果结果奇怪，回头看 prompt 是否给错背景。

## 14. 推荐参数组合

如果 DeepSeek API 成本不是主要问题，建议：

```python
DRY_RUN = False
CANDIDATE_COUNT = 20
ASSAY_COUNT = 8
LITERATURE_QUERY_COUNT = 20
DETAILED_CANDIDATE_COUNT = 10
DETAILED_ASSAY_COUNT = 8
RANKING_PAIR_COUNT = 60
USE_LOCAL_EVIDENCE = True
VALIDATE_DOIS = True
CLOSED_LOOP_UPDATE = True
CROSSREF_LITERATURE_SEARCH = True
CROSSREF_ROWS_PER_QUERY = 5
MAX_CONCURRENT_REQUESTS = 3
MAX_TOKENS_PER_SECTION = 5000
LANGUAGE = "中文"
```

如果网络或 API 不稳定：

```python
MAX_CONCURRENT_REQUESTS = 1
REQUEST_TIMEOUT_SECONDS = 120
MAX_RETRIES = 4
```

## 15. 常见问题排查

### Jupyter 命令不存在

确认依赖安装在当前环境：

```bash
source .venv/bin/activate
pip install -r deepseek_robin_lite/requirements.txt
which jupyter
```

### Notebook 里 import 失败

通常是 kernel 选错。重新注册：

```bash
python -m ipykernel install --user --name deepseek-robin-lite --display-name "DeepSeek Robin-lite"
```

然后在 notebook 里切换 kernel。

### 文件路径找不到

把所有输入文件路径改成绝对路径。不要写：

```python
SUPPLEMENTAL_FILE_PATHS = ["background.md"]
```

改成：

```python
SUPPLEMENTAL_FILE_PATHS = ["/Users/your_name/project/background.md"]
```

### DeepSeek API 报错

检查三件事：

```bash
cat .env
```

确认存在：

```text
DEEPSEEK_API_KEY=...
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-pro
```

再把 notebook 里的 `MAX_CONCURRENT_REQUESTS` 改成 `1`，避免并发导致不稳定。

### 输出为空或很短

先看：

```text
prompts/
```

确认 prompt 里确实包含你的背景、gene list 和目标。再看：

```text
literature_strategy/doi_validation_report.json
rankings/*_pairwise_raw/
```

里面通常能看到模型调用失败、空响应或 DOI 校验失败的线索。

## 16. 打包前安全检查

交给别人之前运行：

```bash
rg -n "sk-[A-Za-z0-9]|DEEPSEEK_API_KEY\\s*=\\s*\\\"sk-|api_key\\s*=\\s*\\\"sk-" deepseek_robin_lite
```

应该没有任何真实 key。

不要打包：

```text
.env
.deepseek_robin_lite_cache/
robin_output/
__pycache__/
*.pyc
```

可以打包：

```text
deepseek_robin_lite/
deepseek_robin_lite/.env.example
deepseek_robin_lite/requirements.txt
deepseek_robin_lite/notebooks/
deepseek_robin_lite/examples/
```

## 17. 最短使用心法

先跑 demo，确认 Jupyter 和环境能工作；再把自己的科学问题、背景、gene list 和数据路径填进主 notebook；先 `DRY_RUN=True` 看 prompt 和目录；最后 `DRY_RUN=False` 生成完整报告。读结果时先看最终报告，再查 verified references 和 ranking，关键 claim 必须回到 source table 和本地 evidence 复核。
