# DeepSeek Robin-lite 使用指南 · v2.4.0

**第一次用，按 [README](README.md) 安装基础包，打开本机 Agent 网页。** 想逐格检查输入和输出，可以用第 2 节的 Jupyter 示例。

| 入口 | 默认模式 | 适合做什么 |
| --- | --- | --- |
| Agent 网页 | 真实，右上角「研究设置」可开启「离线演练」 | 对话、深度研究、追问报告、继续研究 |
| 两个 Notebook | 离线，`DRY_RUN = True` | 逐步核对材料、修改参数 |
| 命令行 | 真实，加 `--dry-run` 可离线 | 固定参数、恢复失败任务、追加数据 |

离线演练无需 Qoder 和密钥，不进行在线检索、DOI 核验或模型推理。真实对话和研究会把问题与相关材料发给所选模型服务；深度研究还会把检索词发给外部数据库。**先检查材料是否允许外发**，包括文件名、路径和样本标识。

## 1. 从对话开始

在 `deepseek_robin_lite/` 的上一级目录激活虚拟环境，启动：

```bash
python -m deepseek_robin_lite.ui --port 7860 --output-base-dir robin_output
```

打开 [本机页面](http://127.0.0.1:7860)，保留终端。左侧可新建、搜索或打开最近对话，也能进入「研究档案」。一个服务一次处理一个任务；同一输出目录只启动一个服务。需要经典 Gradio 表单时，在启动命令后加 `--classic`，试跑勾选 Dry-run。

### 选择模型接入

从侧栏「模型接入」或顶部模型菜单进入。**Qoder** 是本机默认选项，已配置代理时直接选择模型，配置步骤见第 3 节。没有 Qoder 可用 **WorkBuddy** 或 **自定义 API**。三种方式都能用于网页对话和深度研究。只想试用界面，在「研究设置」开启「离线演练」即可，无需测试接入。

#### 有 WorkBuddy 账号：本机 CLI（实验功能）

1. 在启动 Robin 的电脑上安装[官方 CodeBuddy Code](https://www.workbuddy.cn/docs/cli/quickstart)。用 npm 安装需 Node.js 18.20 或更高版本。在终端依次运行：

   ```bash
   npm install -g @tencent-ai/codebuddy-code
   codebuddy
   ```

2. 首次启动选择 **Log in via Chinese Site**，在浏览器完成登录。仅登录桌面端不够。Robin 不会自动安装软件或读取桌面登录凭证。确保启动 Robin 的进程能从 `PATH` 找到 `codebuddy`；若安装后更新了环境变量，请在新终端重启 Robin。
3. 网页选「WorkBuddy」下默认的「本机 CLI」，不用填密钥。模型 ID 留空时由 CLI 选择默认模型。计划多轮研究时建议从第一轮起填写明确的模型 ID，避免默认模型变化。
4. 点「测试并使用」，会发一次简短模型请求，可能消耗[账号积分](https://www.workbuddy.cn/docs/workbuddy/Pricing)。确认顶部模型后，新建对话，关闭「离线演练」即可使用。

Robin 通过 CLI 的[无头模式](https://www.workbuddy.cn/docs/cli/headless)调用模型。此接入一次返回完整回答，不支持逐字显示，也无法严格按网页设置限制最大输出长度。

#### 有网关或密钥：WorkBuddy 反代 API 或自定义 API

有已授权的 WorkBuddy 网关，选「WorkBuddy」下的「反代 API」；有其他服务商的密钥，选「自定义 API」。两者都无需安装 CLI，均要求服务兼容 OpenAI Chat Completions。

| 字段 | 填什么 |
| --- | --- |
| Base URL | 接口根地址，例如 `https://api.example.com/v1`。远程必须用 HTTPS；只有本机回环地址可用 HTTP，例如 `http://127.0.0.1:9000/v1`。本机 `8788` 留给 Qoder。地址不要带账号、密钥或查询参数。 |
| 模型 ID | 接口接受的模型标识，按服务商给出的大小写填写。此项会出现在会话和研究记录中。 |
| API Key | 该服务签发的密钥，只填在此栏。不要填写账号密码或桌面端登录凭据。 |

核对地址后点「测试并使用」。测试会发送一次简短请求，可能计费。成功后新建对话，确认顶部模型，关闭「离线演练」再发送。

#### 切换接入和恢复对话

每个本机服务只保留一组非 Qoder 接入，所有标签页共用。请勿与他人共用服务。Robin 仅把 API Key 保存在服务内存中。点「清除」或停止服务会移除接入，不会登出官方 CLI，也不会删除会话或报告。只关闭网页不会清除接入。

切换接入方式、外部服务地址或外部模型时，请新建对话。不同接入不共用对话历史。继续旧对话时，恢复原接入方式和模型 ID（原来留空则继续留空）；使用 API 时还需恢复原地址，密钥可以更换。测试通过后再打开原对话。

### 对话还是深度研究？

- **对话**：例如「这份报告中，哪些结论只来自摘要？」使用当前问题和已有材料回答，不联网查文献、不做 DOI 校验。离线对话只确认收到问题和附件。
- **深度研究**：例如「比较 dry AMD 中不同机制的证据与局限，区分论文观察和模拟数据」。在右上角「研究设置」确认离线演练、DOI 校验、检索和排序参数。首次研究会参考近期对话文字，之前聊天的附件需要重新添加。

添加附件时区分**参考资料**（TXT、MD、JSON、CSV、TSV、PDF）和**实验数据**（CSV、TSV、FCS）。FCS 只用于深度研究。一次最多 12 个文件，合计不超过 64 MiB，文件名不能重复。初次试用可开启离线演练，分别上传[示例背景](examples/dry_amd_demo_context.md)和[模拟数据表](examples/dry_amd_experimental_results.csv)后发起深度研究。

除 WorkBuddy 本机 CLI 外，普通对话的回答逐段显示。点方块可停止生成，可能要等到下一次响应或心跳才生效。未完成的回答不会用于后续追问。深度研究不提供中途停止。

同一标签页刷新后会回到当前对话。切换会话时会暂存草稿、附件和模型选择，刷新后未发送的内容会丢失。

**普通对话能读到什么？** 除当前问题外，模型最多收到以下节选。在同一对话中切换 Qoder 模型后，相关节选也会发给新选的模型。

| 内容 | 每次的读取范围 |
| --- | --- |
| 近期消息 | 前 8 条消息，每条最多 1,500 个字符；跳过演练消息和失败回复 |
| 当前研究报告 | 最近一轮状态为正式完成时，综合报告前 8,000 个字符 |
| 本次附件 | 每份最多 4,000 个字符，总计最多 12,000 个字符；PDF 只从前 3 页提取文字 |

需要逐句核对后文时，把相关段落附在问题里。深度研究另按本地证据索引和数据分析流程处理输入，见第 4 节。

### 查看和继续研究

完成后可在对话中查看或下载报告和研究文件。切回「对话」可继续追问。要比较新数据，留在原会话，添加新的**实验数据**，选择「深度研究」并说明本轮要比较什么。失败时按原模型、原演练设置重试，不要再次添加附件。更换研究问题或从演练转为正式研究，请新建对话。

「研究档案」只列出当前输出根目录下已登记在 `runs_index.json` 且 `RUN_ID` 匹配的直属项目。导入需要可识别的 `status.json` 和 `manifest.json`。v2.4.0 可继续 v2.3.0、v2.3.1 的 Qoder 研究和 v2.3.1 的外部接口研究。版本不兼容时仍可查看历史结果，请另建研究。要找 CLI 示例，启动时改用 `--output-base-dir deepseek_robin_lite/examples/demo_output`。

会话记录在输出根目录的 `.agent/threads/`，上传原件在 `.agent/uploads/`。删除对话会移除对话记录及其调试日志，**不会删除上传原件或研究目录**。重新导入研究不会还原已删除的聊天历史。清理上传文件前先核对研究清单，续跑可能仍需原件。

## 2. 安装 Jupyter，打开示例

以下命令从包含 `deepseek_robin_lite/` 的目录执行。推荐 Python 3.12。已有虚拟环境时，跳过创建步骤。

**macOS / Linux**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
```

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

激活环境后，两个平台执行相同命令：

```bash
python -m pip install -e "./deepseek_robin_lite[notebook]"
python -m ipykernel install --user --name deepseek-robin-lite --display-name "DeepSeek Robin-lite"
jupyter lab
```

1. 浏览器没有自动打开时，使用终端打印的本机地址。地址中的登录令牌不要分享。喜欢经典界面可改用 `jupyter notebook`。
2. 在左侧文件栏依次打开 `deepseek_robin_lite`、`notebooks`、[deepseek_robin_lite_demo.ipynb](notebooks/deepseek_robin_lite_demo.ipynb)。
3. 在 `Kernel → Change Kernel` 选择 `DeepSeek Robin-lite`。先确认参数格中 `DRY_RUN = True`，用 `Shift + Enter` 逐格运行。
4. 在输出中找到本次项目目录。示例写入 `deepseek_robin_lite/examples/demo_output/` 下的新目录，旧示例结果不能代表本次运行。

**检查第一轮**：打开 `cycle_1/status.json`，确认模拟模式和完成状态；对照 [示例表](examples/dry_amd_experimental_results.csv) 查看 `cycle_1/data_analysis/dry_amd_experimental_results_summary.md`，再到 `cycle_1/evidence/evidence_index.csv` 查找[背景材料](examples/dry_amd_demo_context.md)。示例表是模拟汇总数据，即使切换到真实模型，也不能据此推断药物疗效。

## 3. 接入本机 Qoder

Robin 命令行研究、Notebook 和经典 Gradio 不使用网页里的 WorkBuddy 或自定义 API。它们和网页的 Qoder 选项都需要已配置、已登录的本机 Qoder 代理才能真实运行。模型接口固定为 `http://127.0.0.1:8788/v1`，由程序从代理项目内的 `.runtime/model-keys.json` 选取对应凭证。无需将 API Key 写进 Notebook、命令行或 `.env`。

如果代理目录 `qoder_fandai/` 与仓库同级，另开终端，从仓库根目录执行：

```bash
cd ../qoder_fandai
npm run status
```

若服务未启动，在该终端运行 `npm start` 并保留进程。若已有请求，等待其结束；登录过期时先刷新桌面登录。若代理目录另有位置，或安装的是 wheel，在启动 Jupyter、网页或 CLI **之前**设置代理项目路径：

```bash
export QODER_HOME="/actual/path/to/qoder_fandai"
```

PowerShell 写法：`$env:QODER_HOME = "C:\actual\path\to\qoder_fandai"`。已经启动 Jupyter 时，设置后从同一终端重新启动服务，让新内核继承环境变量。

| 模型 | Notebook 的 `MODEL` / CLI 的 `--model` | 代理 ID |
| --- | --- | --- |
| DeepSeek（默认） | `deepseek` | `dmodel` |
| Kimi | `kimi` | `kmodel_latest` |
| GLM | `glm` | `gmodel` |
| MiniMax | `minimax` | `mmodel` |

DeepSeek、Kimi 和 GLM 默认使用 `max`，MiniMax 不指定思考档位。代理 ID 对应的模型版本以本机代理当前的模型清单为准。确认登录、用量和材料后，把示例的 `DRY_RUN` 改成 `False`，从参数格起依次重跑，避免继续使用上一次创建的配置对象。

## 4. 换成自己的问题

在 [deepseek_robin_lite_agent.ipynb](notebooks/deepseek_robin_lite_agent.ipynb) 的参数格里，分开写**希望回答的问题、已经观察到的事实和仍需验证的解释**。例如：

```python
QUESTION_GOAL = "在 dry AMD 文献中，哪些证据能区分细胞应激和炎症反应？"
DISEASE_NAME = "dry AMD"
CANDIDATE_GENERATION_GOAL = "按直接证据、反例和不确定性对机制假设排序。"
SUPPLEMENTAL_CONTEXT = "附表是教学模拟数据；请将模型推断与原文观察分开。"
LANGUAGE = "中文"
USE_LOCAL_EVIDENCE = True
MODEL = "deepseek"
DRY_RUN = True
```

### 哪些材料算本地证据？

`USE_LOCAL_EVIDENCE = True` 时，程序把以下内容切成片段，按当前任务检索。模型生成的综述、外部数据库记录不属于这份本地索引。

| 输入 | 建议内容 | CLI 对应入口 |
| --- | --- | --- |
| `SUPPLEMENTAL_CONTEXT` | 已知观察、分组、限制条件、基因列表 | 将材料整理成文件，用 `--evidence-file` |
| `SUPPLEMENTAL_FILE_PATHS` | 简短的纯文本或 Markdown 背景说明 | `--evidence-file` |
| `EVIDENCE_FILE_PATHS` | 可提取文字的 PDF、笔记、证据表等 | 可重复 `--evidence-file`，或 `--evidence-dir` 指向专门整理的目录 |
| `DATA_FILE_PATHS` | CSV、TSV 或 FCS；进入索引的是本地分析摘要 | 可重复 `--data` |

Notebook 和 Python 配置中的文件路径用绝对路径。CLI 会按启动目录解析相对路径。扫描版 PDF 需先提取文字。不要把整个项目目录或家目录当作证据目录。关闭本地检索也不代表禁用数据分析或模型外发。

先看 `evidence/evidence_index.csv` 的来源和预览，再看本轮 `prompts/` 实际取用了哪些片段。**进入索引不等于每次都会被选中。**

### 实验表怎么准备？

每个文件写清样本单位、对照、分组、读数单位和效应方向。使用有表头的 UTF-8 CSV/TSV。重复列名、空表和列错位应先修正。

| 材料 | 建议列名及解释边界 |
| --- | --- |
| 差异分析结果 | 例如 `gene,log2FoldChange,pvalue,padj`。优先使用给定的校正值；仅提供原始 p 值时，按文件中有效 p 值做 BH 校正。应提供未预筛选的结果表；不从原始 reads 重算差异表达。 |
| 流式汇总表 | 例如 `sample_id,group,mfi`。只有各组至少两条独立观测、分组与读数明确时才适合做双侧 Mann–Whitney U 检验，按文件内比较做 BH 校正。每组只有一行均值时，不把均值当作多个样本。 |
| 筛选表 | 如 `compound,z_score`。绝对 z 值达到 2 只作探索性标记，不等于显著性检验。 |
| FCS | 读取通道描述统计和中位数，不能代替补偿、门控或阳性判定。 |

配对、重复测量或存在批次效应的数据，请先用符合研究设计的统计方法处理，再提供结果和分组说明。先复核 `data_analysis/` 中的表类型、列名和样本定义，再解读排序。

### 首次真实运行的规模

| 入口 | 检索式 | 候选 | 实验 | 排序比较设置 |
| --- | ---: | ---: | ---: | ---: |
| CLI / 网页深度研究 | 5 | 8 | 5 | 20 |
| demo Notebook | 6 | 6 | 4 | 8 |
| 自主研究 Notebook / Python 默认 | 20 | 20 | 8 | 200 |

这些是计划参数。独立文献数可能因去重、筛选、正文可用性而更少；候选和实验的补充检索、排序与第二轮评估也会增加请求。先抽查相关性和来源，再决定是否增加 `LITERATURE_QUERY_COUNT`。

## 5. 用 CLI 运行研究

下面是从仓库根目录通过本机 Qoder 发起的小规模**真实**文献检索示例。此例未附实验数据，跳过数据反馈后的第二轮评估：

```bash
python -m deepseek_robin_lite.cli run \
  --model deepseek \
  --goal "Compare evidence for stress and inflammation in dry AMD" \
  --disease "dry AMD" \
  --evidence-file deepseek_robin_lite/examples/dry_amd_demo_context.md \
  --literature-queries 3 --candidates 3 --assays 2 \
  --falcon-subqueries 1 --ranking-pairs 3 --max-concurrent 1 \
  --output-label amd_literature
```

`--no-fulltext` 跳过文献全文获取，`--no-round-2` 跳过反馈后的第二轮评估。两者控制不同阶段。`--no-resume` 关闭提示缓存复用，失败时也不能恢复原轮次。使用同一输出标签再次 `run` 会创建新目录。

## 6. 核查一条引用

先看 `cycle_N/status.json` 是否为真实运行且已完成，再从 `ROBIN_LITE_FULL_REPORT.md` 或该轮综述挑一句影响结论的说法。进入相应的 `cycle_N/literature_strategy/`：

1. 例如，`pseudo_literature_review_context.md` 中的 `[Q1:P1]` 对应第一条检索的 `pseudo_reviews/query_01_*.md` 中的 `[P1]`。在 `citation_audit/query_01.json` 的 `citations` 查原句和标签，`removed` 列出被移除的标识。不同检索中的 `[P1]` 可能是不同论文。
2. 对照该文件的 `rows` 和本轮 `source_registry.json`，确认题名、DOI 或 PMID。`doi_validation_report.json` 记录核验结果，`verified_references.md` 只列核验通过的 DOI。仅保留 PubMed 记录不代表 DOI 已通过核验。
3. 初检结果在 `abstracts/*.json`，每条检索排名靠前的记录在 `source_tier_audit.csv`。查 `tier`、`included`、`status` 和 `reason`，确认哪些材料进入了综述。只有摘要时按摘要解读；有全文片段也不代表模型读过整篇论文。回到原文核对研究对象、分组、终点、方向和限制。
4. `candidate_passage` 是供查找的候选片段，`claim_support: not_assessed` 表示没有自动判断论文是否支持该主张。无直接证据时，把说法标为待验证假设。移除错误编号不会自动修正文意。

**再看排序是否可比**：打开对应 `cycle_N/rankings/*_pairwise_audit.json`，核对 `valid_pairs`（有效比较）、`invalid_pairs`（无效比较）和 `global_ranking`。若 `global_ranking` 为 `false`，没有足够的有效比较把所有条目连起来，不能按列表出现顺序解读优先级。模型排序也不是效果量或置信度。

## 7. 用 CLI 恢复失败任务，或追加新数据

本节用于 Qoder 项目。WorkBuddy 或自定义 API 的项目请在网页 Agent 中继续，见第 1 节。

`run` 建一个项目，`cycle` 继续同一项目。用 `python -m deepseek_robin_lite.cli list-runs` 找到编号，将以下示例中的 `RUN_ID` 换成实际值。使用自定义根目录时，`list-runs` 和 `cycle` 都传 `--output-base-dir`；也可将项目完整路径直接交给 `--continue-from`。

- **失败**：先检查 `cycle_N/status.json` 和 `debug/robin.log`。确认旧进程已停止，保留原文件、配置和模式，运行 `python -m deepseek_robin_lite.cli cycle --continue-from RUN_ID`。默认沿用上一轮模型，模拟任务还要显式加 `--dry-run`。恢复可能需要重新执行未完成的步骤。
- **完成**：提供新数据，运行 `python -m deepseek_robin_lite.cli cycle --continue-from RUN_ID --model deepseek --data D1.csv`。在新一轮的 `cross_cycle_reflection.md` 查看前后变化。
- **旧版缺少清单、想换模式或更改原输入**：新建项目。不要手改检查点、把旧报告移入新目录或同时写入同一项目。

## 8. 排错与留档

| 现象 | 先检查 |
| --- | --- |
| 找不到 `jupyter` 或导入失败 | 确认已激活正确环境并安装 `[notebook]`。在 Notebook 运行 `import sys; print(sys.executable)`，确认路径指向该虚拟环境。 |
| Qoder 连接或凭证报错 | 核对 `QODER_HOME`、本机服务状态和所选模型的登录授权，不打印凭证文件。 |
| WorkBuddy 本机 CLI 连接失败 | 在启动 Robin 的终端运行 `codebuddy`，确认命令可用、已登录国内站，所填模型在账号可用范围内。 |
| 自定义 API 或 WorkBuddy 反代 API 连接失败 | 核对服务地址、模型 ID 和密钥权限，确认支持 Chat Completions。 |
| 检索记录少、引用被移除 | 检查 `query_plan.md`、来源层级和核验失败原因。没有可用材料或没有可追溯引用的单条综述会被排除，所有检索均无有效结果时真实运行报错。网络超时不能证明论文不存在。 |
| 找不到 Round 2 文件 | 检查是否提供有效数据、启用反馈和第二轮。只有文献的运行跳过第二轮。 |

保留输入原件及分组说明、项目目录的 `RUN_ID`、`run_provenance.json`、`stage_done.json` 和完整的 `cycle_N/`。缓存用于减少重复调用，不能替代审计记录；删除缓存可能增加续跑成本。分享前检查输出、提示词、证据索引、日志和 Notebook 输出中是否含敏感信息，不打包凭证、缓存或历史研究数据。
