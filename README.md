# DeepSeek Robin-lite v2.4.0

从本机网页里的 **Agent 对话**开始。先讨论问题，准备好材料后切到**深度研究**，生成带来源记录的综述、候选假设排序和实验建议。拿到新数据后，可以回到同一对话比较前后两轮的判断。

Lite 借鉴 Robin 的研究流程，使用公开文献接口和自选模型，不调用 Edison 的 Crow、Falcon 或 Finch。**核对 DOI 和题名，只能确认引用指向哪篇论文。** 论文是否支持报告里的具体说法，需要回看原文。

[使用指南](deepseek_robin_lite/DEEPSEEK_ROBIN_LITE_GUIDE.md) · [示例背景](deepseek_robin_lite/examples/dry_amd_demo_context.md) · [版本记录](CHANGELOG.md)

## 安装并打开网页

推荐 Python 3.12（最低 3.11）。以下命令从 **`deepseek_robin_lite/` 的上一级目录**执行。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./deepseek_robin_lite
python -m deepseek_robin_lite.ui --port 7860
```

Windows PowerShell 用 `py -3.12 -m venv .venv` 和 `.\.venv\Scripts\Activate.ps1` 代替前两行。保留终端，打开 [本机网页](http://127.0.0.1:7860)。默认启动 FastAPI 聊天界面；要用经典 Gradio 表单，在启动命令末尾加 `--classic`。

**网页和 CLI 默认调用真实模型。** 先体验流程时，在右上角「研究设置」开启「离线演练」，无需密钥。正式使用前确认材料可以外发：所选服务会收到问题、近期对话和相关材料节选，深度研究还会使用数据摘要、访问外部文献数据库。

### 选一种模型接入

打开侧栏「模型接入」或顶部模型菜单，按手头的账号或密钥选择：

- **Qoder（本机默认）**：已配置代理时，直接选 DeepSeek、Kimi、GLM 或 MiniMax。
- **WorkBuddy**：默认「本机 CLI」（实验功能），无需填密钥。先用 `npm install -g @tencent-ai/codebuddy-code` 安装[官方 CLI](https://www.workbuddy.cn/docs/cli/quickstart)，在终端运行 `codebuddy` 登录国内站，确保启动 Robin 的终端能找到该命令。模型 ID 留空用 CLI 默认值，计划续跑时建议填固定 ID。已有授权网关可改选「反代 API」，填写下方三项，无需安装 CLI。
- **自定义 API**：填写支持 OpenAI Chat Completions 的服务地址（如 `https://api.example.com/v1`）、模型 ID 和 API Key。

WorkBuddy 和自定义 API 仅用于网页对话和深度研究。点「测试并使用」会发一次简短请求，可能消耗积分或产生费用。Robin 不会自动安装 CLI 或读取桌面凭证，单独登录桌面端不够。本机 CLI 一次返回完整回答，无法严格按界面设置限制输出长度。

每个服务只保留一组非 Qoder 接入，所有标签页共用，勿与他人共享。API Key 仅存于服务内存。点「清除」或停止服务会移除接入，不会退出官方 CLI；关闭网页不会清除。切换接入方式或外部模型时新建对话，继续旧对话请恢复原接入和模型 ID。详见[使用指南](deepseek_robin_lite/DEEPSEEK_ROBIN_LITE_GUIDE.md)。

### 开始对话和研究

1. 左侧新建对话。默认「对话」适合答疑和追问报告，不联网检索文献或核验 DOI。点方块可停止生成。
2. 需要综述时切到「深度研究」。在输入框添加[参考资料](deepseek_robin_lite/examples/dry_amd_demo_context.md)和[实验数据](deepseek_robin_lite/examples/dry_amd_experimental_results.csv)，写清研究目标。在「研究设置」核对 DOI 校验、检索与排序参数后发送。
3. 完成后可查看、下载报告与研究文件，切回「对话」追问，或添加新实验数据继续研究。左侧「研究档案」可打开同一输出根目录下有完整清单的既有研究。

默认输出根目录为 `robin_output/`，可用 `--output-base-dir` 指定。会话与上传文件保存在该目录的 `.agent/` 下。**删除对话会保留研究目录和上传原件。** 附件读取范围及续跑要求见[使用指南](deepseek_robin_lite/DEEPSEEK_ROBIN_LITE_GUIDE.md)。

## 用命令行跑离线示例

示例主题是干性年龄相关性黄斑变性（dry AMD）。输入包括一份背景材料和一张模拟数据表。安装好依赖后，下面的命令无需密钥，不访问文献服务或模型。

```bash
python -m deepseek_robin_lite.cli run \
  --goal "比较 dry AMD 中不同机制的证据与局限" \
  --disease "dry AMD" \
  --evidence-file deepseek_robin_lite/examples/dry_amd_demo_context.md \
  --data deepseek_robin_lite/examples/dry_amd_experimental_results.csv \
  --output-base-dir deepseek_robin_lite/examples/demo_output \
  --output-label amd_offline \
  --dry-run
```

终端会给出新建的运行目录。看 `cycle_1/status.json` 确认运行模式和状态，再看 `cycle_1/data_analysis/` 是否识别了输入。离线模式可以检查路径和输出结构，模拟报告不能用于科研结论。

## 真实运行：通过本机 Qoder

Robin 命令行研究、Notebook 和经典 Gradio 的真实运行都通过本机 Qoder；网页 Agent 选择 Qoder 时也用同一地址 `http://127.0.0.1:8788/v1`。

如果代理项目与仓库同级，从仓库根目录另开终端，检查服务：

```bash
cd ../qoder_fandai
npm run status
```

仅当服务未运行时执行 `npm start`。代理不在仓库同级目录时，在运行 Robin-lite 的终端设置 `QODER_HOME` 指向实际的代理项目目录。程序按模型读取代理目录下的 `.runtime/model-keys.json`，不用在网页或 Notebook 填密钥。

- **命令行**：回到仓库根目录，把离线示例里的 `--dry-run` 换成 `--model deepseek`，再将标签改为 `amd_live`。这会启动一次新运行。可选 `deepseek`（默认）、`kimi`、`glm`、`minimax`。
- **网页**：新建对话，确认「离线演练」已关闭。正式研究与演练不能在同一个研究项目中混用。
- **Jupyter**：执行 `python -m pip install -e "./deepseek_robin_lite[notebook]"`，运行 `jupyter lab`，打开 [demo](deepseek_robin_lite/notebooks/deepseek_robin_lite_demo.ipynb) 或 [自主研究模板](deepseek_robin_lite/notebooks/deepseek_robin_lite_agent.ipynb)。两者默认离线，改为 `DRY_RUN = False` 后才会调用模型。

CLI 和网页默认计划 5 条检索式、8 个候选、5 个实验，直接构造 `RobinLiteConfiguration` 的默认值为 20、20、8。检索式数量不等于有效论文数。扩大范围前先看检索结果的相关性和重复率。

## 怎么读结果

上面的 CLI 示例另存到 `deepseek_robin_lite/examples/demo_output/`。每次 `run` 都新建项目目录，包含一个 `RUN_ID` 和按顺序编号的 `cycle_N/`。**先确定要看的轮次和状态**，尤其是在最近一次运行中断后。

| 想确认什么 | 去项目目录找 |
| --- | --- |
| 这轮跑完了吗？ | `cycle_N/status.json`：`running`、`failed` 或 `completed`；同时检查是否为模拟运行 |
| 核心结论和下一步是什么？ | `ROBIN_LITE_FULL_REPORT.md`、`cycle_N/cycle_N_summary.md`、`cycle_N/experimental_recommendations.md` |
| 为什么候选顺序变了？ | `cycle_N/rankings/`、`cycle_N/closed_loop/experimental_feedback_update.md`；从第二轮起看 `cross_cycle_reflection.md` |
| 引用能对上原文吗？ | `cycle_N/literature_strategy/` 下的 `source_registry.json`、`source_tier_audit.csv`、`doi_validation_report.json` 和 `citation_audit/*.json` |
| 使用了哪些输入和设置？ | `run_provenance.json` 记录首次运行环境，`cycle_N/manifest.json` 记录该轮配置和输入；另看本轮 `data_analysis/`、`evidence/`、`prompts/` |

## 恢复或继续

一个 **Cycle** 对应一批输入。Cycle 内的 **Round 2** 只在有数据且满足触发条件时进行。它再次评估同一批输入，不能当成第二批独立实验。

网页上重试失败轮会自动沿用原模型和原演练设置，无需添加附件。用 WorkBuddy 或自定义 API 发起的研究，请在网页中继续。v2.4.0 兼容 v2.3.0、v2.3.1 的 Qoder 研究和 v2.3.1 的外部接口研究。以下命令用于 Qoder 项目，默认沿用上轮模型；有新数据时可用 `--model kimi` 等切换。`RUN_ID` 换成实际编号，也可以使用项目目录的完整路径。

```bash
python -m deepseek_robin_lite.cli list-runs --output-base-dir deepseek_robin_lite/examples/demo_output
```

- **本版任务失败**：先看 `debug/robin.log`。修复问题后，用原输入和配置恢复，离线示例的命令是 `python -m deepseek_robin_lite.cli cycle --continue-from RUN_ID --output-base-dir deepseek_robin_lite/examples/demo_output --dry-run`。
- **真实任务已完成，拿到了新数据**：在默认输出根目录下用 `python -m deepseek_robin_lite.cli cycle --continue-from RUN_ID --data D1.csv` 开启下一轮。自定义输出根目录时也要指定 `--output-base-dir`。
- **想换模式，或旧版缺少运行清单**：新建 `run`。不要把历史产物当作本版重新核验的结果。新建时若指定 `--no-resume`，将关闭提示缓存复用，也无法恢复失败轮。

更多选项见 `python -m deepseek_robin_lite.cli run --help` 和 `python -m deepseek_robin_lite.cli cycle --help`。
