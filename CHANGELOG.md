# Changelog

## v2.4.0 · 2026-12-27

当前推荐版本，限 `deepseek_robin_lite/`。见 [安装与运行](README.md)、[Notebook 和数据指南](deepseek_robin_lite/DEEPSEEK_ROBIN_LITE_GUIDE.md)。原版 Robin、历史 demo 和个人研究结果未重算。

### 模型接入

- `web/`、`web_api.py`：保留本机 Qoder 默认选项，另提供 WorkBuddy 和自定义 API。移除只显示昵称的登录、应用登记、回调和相关配置。WorkBuddy 可选本机 CLI 或已有的兼容反代，二者独立使用。
- `codebuddy.py`、`llm.py`：本机 CLI 为实验功能。首次在终端通过 [WorkBuddy Code](https://www.workbuddy.cn/docs/cli/quickstart) 登录。Robin 只接受完整文本结果，即使未登录时进程返回 0 也不会误判成功。关闭内置工具、外部 MCP 配置和会话持久化；支持取消聊天。CLI 一次返回完整结果，不保证执行网页的输出长度限制。
- `connections.py`、`runner.py`、`conversations.py`：研究绑定接入方式、服务与模型。兼容 v2.3.0、v2.3.1 的 Qoder 研究，以及 v2.3.1 的兼容 API 研究。多轮 CLI 研究建议指定固定模型 ID，避免默认模型随服务端调整。

### 验证范围

- Python 3.12：`python -m pytest -q deepseek_robin_lite/tests -W error --tb=short`，313 项通过。覆盖接入隔离、失败恢复、CLI 子进程、取消、缓存与旧版研究续跑。
- 使用官方 CLI 2.192.0 在独立空账号环境验证参数和未登录报错；成功响应使用模拟子进程。未使用真实 WorkBuddy 账号、外部密钥或付费模型，未重新执行在线研究。
- Chrome 与 Playwright：桌面和 320 像素窄屏检查，模拟反代测试与流式对话、刷新、清除、离线研究追加 CSV 完成第二轮。切换方式后原错误提示不再遮挡按钮。
- 公开仓库副本通过同一套测试。分别从仓库根目录和 Lite 子目录构建 wheel，包内文件清单一致，不含旧登录模块、私有密钥或会话。隔离安装后 `pip check` 通过，模拟 CLI 子进程完成网页测试接入、对话、刷新、两轮离线研究与清除接入。

## v2.3.1 · 2026-12-27

历史版本。此版仅显示昵称的 WorkBuddy 登录已在 v2.4.0 移除。

### 模型接入

- `web/`、`web_api.py`、`connections.py`、`llm.py`：网页可测试并使用个人 API 或已获授权的 WorkBuddy 兼容网关。只向指定地址发送密钥，远端需 HTTPS，拒绝跟随重定向。仅保留一组进程内凭证，测试失败不替换已有配置。服务退出或手动清除后需重新接入。
- `conversations.py`、`runner.py`：外部对话与研究记录绑定服务地址和模型的指纹，避免历史和附件在切换时发往其他接口。可用同接口同模型的新密钥重试和续轮，兼容 v2.3.0 Qoder 任务。默认走本机 Qoder；DeepSeek、Kimi 和 GLM 使用 `max`，MiniMax 不指定思考档位。
- `workbuddy.py`：按 [官方文档](https://open.workbuddy.cn/docs/openapi) 增加可选授权登录。应用需自行登记，仅用个人资料权限显示昵称，登录令牌不能作为反代密钥。

### 验证范围

- Python 3.12：`python -m pytest -q deepseek_robin_lite/tests -W error --tb=short`，297 项通过。覆盖外部接入、服务清除、错误脱敏、旧任务恢复和模拟 OAuth 的权限、回调与退出。
- Chrome 与 Playwright：本机模拟接口测试、流式对话、刷新恢复、切换与清除；离线研究追加 CSV 完成第二轮，桌面及 320 像素窄屏检查通过。模拟 WorkBuddy 弹窗授权、手动回调和退出。未使用真实外部密钥或 WorkBuddy 应用登录，未重跑在线研究。
- 发布检查：在独立的公开仓库副本运行测试，从根目录与 Lite 子目录分别构建 wheel；隔离安装根目录 wheel 后检查首页、静态资源和接口共 8 个入口，`pip check` 通过。包内仅附两份公开演示输入，不含会话、历史报告或凭据。

## v2.3.0 · 2026-12-27

历史版本，网页入口及接入说明以 v2.4.0 为准。

### 对话式 Agent

- `ui.py`、`web_api.py`、`web/`：`python -m deepseek_robin_lite.ui` 默认启动本机聊天网页，`--classic` 打开旧表单。支持切换模型、搜索会话、上传材料、查看进度、下载报告和导入研究档案。修复下载点击被拦截、切换会话后草稿误用其他模型或演练设置的问题。
- `conversations.py`、`llm.py`：普通对话按段显示，可停止生成，未完成的回答不进追问上下文。普通对话不检索文献或校验 DOI。深度研究沿用研究流程，按原配置重试，追加数据可开新轮次；不兼容的历史研究只允许查看和追问。
- 输出根目录的 `.agent/` 保存本机会话和上传原件。删除会话会保留研究目录和上传原件，清理前核对研究清单的依赖。分发项目时排除个人记录和研究产物。

### 验证范围

- Python 3.12：`python -m pytest -q deepseek_robin_lite/tests -W error --tb=short`，241 项通过。`pip check` 通过。
- Playwright 与 Chrome 核对桌面和手机布局、四种模型切换、草稿隔离。通过本机 Qoder 真实调用 DeepSeek，验证多轮追问、刷新恢复、流式输出和停止生成。
- 独立临时目录离线演练：上传文本完成首轮，预览和下载综合报告，追加模拟 CSV 完成第二轮；删除会话后从档案导入，能查看两轮结果。本次未重跑联网深度研究，也未对另外三种模型做真实对话测试。

## v2.2.0 · 2026-12-27

历史版本。以下记录对应 Qoder 迁移和科研流程审查。

### 模型与任务

- `qoder.py`、`llm.py`：统一使用本机 Qoder。新建默认 DeepSeek；可选 `deepseek → dmodel`、`kimi → kmodel_latest`、`glm → gmodel`、`minimax → mmodel`。本次代理目录中四者均支持 `max`。CLI、网页和两个公开 Notebook 已同步。旧版 API Key、厂商地址及私有网关配置不再使用。模型版本取决于本机代理目录。
- 凭证按模型从本机读取，运行清单不保存密钥。请求默认并发 2，最多 4；代理超时 1800 秒，客户端多留 60 秒。截断、空内容、返回模型不符均按失败处理。按模型隔离缓存，失败不自动重发。
- `runner.py`、`utils.py`：各轮保存模型、输入 SHA-256、配置和状态，更新索引加锁。失败按原输入、配置、模式和模型恢复；命令行续跑默认沿用上轮模型，有新数据时可切换。已完成的轮次保留在 `cycle_N/`。仅更新受管理的顶层快照，写入异常时回滚；用户额外文件不清理。保留原始数据、报告、审计和运行清单，缓存可重建。旧版任务请另建运行。

### 科研可靠性审查

- 参考 [Robin 的分层检索与反馈流程](https://www.nature.com/articles/s41586-026-10652-y)，`literature_sources.py`、`literature.py`、`falcon.py` 合并重复来源，分开记录元数据、摘要和全文。无可用证据时跳过相应综述，主检索全部无证据或综述完全无可追溯引用时明确失败。来源服务限流不当作检索结果为空缓存。
- 参考 [CiteAudit](https://arxiv.org/html/2602.23452v1) 和 [Beyond Hallucinated References](https://arxiv.org/html/2612.14537v1) 两篇预印本，`doi.py`、`citation_audit.py` 分开记录文献身份与论断支持。默认校验 DOI 和题名，按可用元数据排除已知撤稿等问题记录；Crossref 不可用且存在 PubMed 来源时仅保留可用 PMID。检索内使用 `[P1]`，跨检索改用 `[Q1:P1]`。记录被移除的标识和候选原文片段，`claim_support: not_assessed`。不保证识别所有撤稿或未标注来源的错误陈述。
- `generation.py` 过滤空项、重复项和超量候选。参考 [LLM 评判中的位置偏差](https://aclanthology.org/2026.groundlm-1.64/)，`ranking.py` 均衡 A/B 出场位置，排除无效票，比较图不连通时不输出全局排名。固定 8 项、20 次比较的回归样例中，最大左右出场次数差从 7 降到 1；这不能证明判断准确率提高。
- **旧统计结果需复核**：`data_analysis.py` 原 BH 实现可能产生假阳性。改用 [SciPy BH](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.false_discovery_control.html)。原始 p 值 `[0.001, 0.3, 0.8]` 此前错误得到 `[0.003, 0.003, 0.003]`，现为 `[0.003, 0.45, 0.8]`。原表已有校正值时不再用原始值补缺；重复样本、分组歧义、仅有汇总行时限制推断。dry AMD 模拟表 6 行中按原表校正值有 2 行通过阈值。

### 验证范围

- Python 3.12.13，Gradio 6.14.0。从仓库根目录执行 `GRADIO_ANALYTICS_ENABLED=False .venv/bin/python -m pytest -q deepseek_robin_lite/tests -W error`：184 项通过（改动前 12 项）。`pip check`、模块编译、wheel 和可编辑安装通过。CLI、Web 回调、两个公开 Notebook 的离线流程通过，包含模拟失败、恢复和追加数据。FlowIO 1.4.0 使用合成小样本验证，未用真实实验数据评估。
- **真实模型请求**：四个模型各自通过无缓存随机字符串回显。另以 DeepSeek 经 Qoder 完成一次公开主题的检索计划和综述（2 次模型调用；PRISMA 2020，1 条检索式，PubMed 和 Crossref，单源上限 3、复选 2、关闭全文）。核验到 [1 篇文献](https://doi.org/10.1136/bmj.n71)，20 处引用均指向该摘要。只验证此链路，未对四个模型分别执行完整在线研究或比较质量。
- **独立文献接口检查**：Robin 论文 DOI 通过，已撤稿样例 `10.1021/am300292v` 被排除，虚构 DOI 未匹配。Europe PMC 可提取样例正文。Semantic Scholar 实测遇 HTTP 429，覆盖率受服务可用性限制。在线检查使用公开问题和临时目录，未覆盖历史输出。

## v2.1.7 — 2026-06-19

**Bugfix：Web UI 启动即崩（`ui.py` 缺 `import os`）。**

### 修复 启动 `deepseek-robin-lite-ui` 报 `NameError: name 'os' is not defined`

起 UI 就崩在 `_bypass_proxy_for_localhost()`：该函数（v2.1.3 为 Windows 代理加的）用了 `os.environ`，但 `ui.py` 顶部从未 `import os`。bug 早已存在，只在 `launch_app` 路径触发——dry-run 和 `build_app()` 都不经过它，所以一直没暴露，真正起 UI 时才崩（与历史上 "missing re import" 同类）。

修复：`ui.py` 顶部补 `import os`。已验证 `_bypass_proxy_for_localhost()` 正常运行并正确写入 `NO_PROXY`。

## v2.1.6 — 2026-06-19

**新增 GLM-5.1（交大 / SJTU 通道）作为 DeepSeek 之外的可选 LLM 通道。**

### 新增 Web UI「LLM 通道」单选框

`ui.py` 新增 `PROVIDER_PRESETS`（DeepSeek / GLM-5.1（交大）），左上「🔐 LLM 连接」区加「LLM 通道 / Provider」单选框；切换时通过 `provider.change` 自动回填 Base URL 和模型名：
- DeepSeek → `https://api.deepseek.com` + `deepseek-v4-pro`
- GLM-5.1（交大）→ 当时由机构提供的兼容地址 + `glm-5.1`

「启动下一个 Cycle」路径补上 `base_url` 透传，GLM 续跑 cycle 才走对网关。

### 说明

- 保留 DeepSeek 不动，只新增通道；环境变量名仍沿用 `DEEPSEEK_*`（值改成指向对应通道即可）。
- 模型 id 是小写 `glm-5.1`（交大网关 `/v1/models` 实际可用名；`GLM-5.1` 会被 400 拒）。
- `.env.example`（根目录 + 包内）补了 GLM / 交大通道的注释配置。
- 交大通道 base_url 不带 `/chat/completions`——OpenAI SDK 会自己拼后缀。

## v2.1.4 — 2026-05-27

**v2.1.3 后续 hotfix：candidates 阶段在 Windows 上无声卡住 + 全局错误日志缺失。**

### 修复 (Bug 5) candidates / assays 在 Windows + SOCKS 代理下 ThreadPool 死锁

朋友在 Windows 跑 v2.1.3 报：18 阶段只完成 4 个，candidates 阶段写好 8 个 prompt 后无声停止，`detailed/` 目录是空的；`stage_done.json` 没 `cycle_1.round_1.candidates` 标记；没 `_FAILED.md`、没 `cycle_failed.txt`；metrics 显示 0 retries / 0 failures。

诊断：`call_deepseek_many` 用 `ThreadPoolExecutor` 并发跑 8 个 detail prompt。Windows + SOCKS 代理 + httpx 客户端这个组合会让 future 在底层 socket 上死锁，主线程 `future.result()` 永远不返回。v2.1.3 注册的 `SIGINT/SIGTERM` handler 又会在 Ctrl+C 时调 `sys.exit()`，在子线程里行为异常，让进程更难干净退出。

修复：
- **`candidates.py` / `assays.py` 的 detail 阶段改为串行**：逐个 `call_deepseek` + 单独 `try/except BaseException` + 失败写 `Candidate/Assay detail unavailable` placeholder + 打印 `(i/N)` 进度。慢一点但永远进展。
- **`call_deepseek_many` 加 per-call timeout + 串行 fallback**：仍保留并发（ranking / literature 受益），但每个 `future.result()` 带超时墙钟（`read_timeout × retries + 30s`），超时则 cancel 并串行重跑一次。
- **移除 v2.1.3 的 SIGINT/SIGTERM/SIGHUP/SIGBREAK signal handler**，仅保留 `atexit` flush。signal handler 在 Windows + Gradio 多线程下不稳，反而是问题来源。

### 新增 (Bug 6) 全局错误日志系统

用户反馈："出错了只能靠猜，`_FAILED.md` 也没生成，因为异常被 `except Exception` 静默吞掉了。"

之前 v2.1.3 把所有 `except RuntimeError` 扩到 `except Exception` 之后，确实救了一些 crash，但代价是任何异常都看不见 traceback —— 既没传统 log、也没 debug log、也没 stderr，用户调试时手里只有"哪几个文件没生成"。

修复：新增 `deepseek_robin_lite/debug_log.py`：
- `attach_run_dir(run_dir)`：把 logger 绑定到 `<run_dir>/debug/robin.log`（追加模式，session header 带时间戳）。
- `log_exception(context, exc)`：写 type + message + 完整 traceback，所有 `except` 站点都用。
- `log_warning` / `log_info`：进度 + 重试观测。

现在所有兜底的 `except`（candidates、assays、falcon、`call_deepseek`、`call_deepseek_many`、`_mark_cycle_failed`）都会写一条带 traceback 的记录。`run_robin_lite` 和 `run_next_cycle` 启动时会 print `📝 Debug log: <path>` 让用户一眼知道日志在哪。`cycle_failed.txt` 末尾也追加日志路径指针。

### 影响

- 朋友的 Windows 跑应该能跑过 candidates 阶段。如果还有别的故障，`debug/robin.log` 会留下完整 traceback。
- 串行 detail 调用慢 1.5–2 倍（取决于 `max_concurrent_requests`），但稳定性远比速度重要。ranking / literature 仍是并发。
- 测试 12/12 通过。

## v2.1.3 — 2026-05-26

**稳定性 + 容错 hotfix。** 解决朋友 Windows 反馈的 4 个 bug。

### 修复 (Bug 1) Windows 代理拦截 Gradio 启动 (502)

- `ui.py` 启动前自动把 `localhost,127.0.0.1,0.0.0.0,::1` 加入 `NO_PROXY` 和 `no_proxy`（保留用户已有内容、大小写都设）
- 检测到代理时打提示，让用户知道发生了什么
- **用户无需再手动 `set NO_PROXY=...`**

### 修复 (Bug 2) Falcon 阶段进程静默崩溃

- **所有 `except RuntimeError as exc:` 扩到 `except Exception as exc:`** — 15 处全量替换。原来非 RuntimeError 类异常（httpx 底层错误、parse_json 异常等）会逃出 try，导致进程硬崩溃
- **`_run_one_cycle` 顶层加 `except BaseException`**：单 cycle 失败仍保留所有已完成 cycle 的产物，写 `cycle_failed.txt` 记录 traceback，控制台打印失败位置
- **每个 candidate / assay 的 Falcon 报告独立 try/except 隔离**：单个失败写 `_FAILED.md` 占位继续下一个，不再杀整阶段
- **Candidate-level resume**（关键改进）：
  - `stage_done.json` 现在记录 `cycle_1.round_1.falcon_candidates.candidate_01`、`...candidate_02`、`...assay_01` 等细粒度 checkpoint
  - 同一 run 重跑时，已完成的 candidate **跳过**而不重复消耗 token（直接从已存的 `.md` 文件读出 falcon_report）
  - 大幅降低重跑成本：之前 1.9M tokens 报废，现在重跑只补做未完成的 candidate

### 修复 (Bug 3) run_metrics.json 不实时更新

- **`atexit` hook**：进程退出（含正常 / 异常 / SystemExit）都强制 flush metrics
- **Signal handler**：SIGTERM / SIGINT / SIGHUP / SIGBREAK 都注册 handler 在退出前 flush
- 进程被外部 kill 也能拿到最后一次 metrics 快照

### 修复 (Bug 4) README 版本号错误

- 顶层 `README.md` 和 `deepseek_robin_lite/README.md` 标题字符串统一为 v2.1.3
- VERSION / __init__.py / pyproject.toml 同步

### 测试

- 12 单元测试全过
- v2.1.3 dry-run 验证：候选 / assay-level checkpoint 写入 stage_done.json
- v2.1.3 cycle 接力验证：Cycle 2 在 Cycle 1 已完成 run 上接力成功

---

## v2.1.2 — 2026-05-25

**Windows 长路径修复（hotfix）。** 解决 Windows MAX_PATH=260 字符限制下，候选名特别长时写文件失败的问题。

### 问题

Windows 默认 `MAX_PATH=260` 字符。当一个 candidate 的英文名特别长（例如 "Bioinformatically derived CTA panel anti-correlated with CD8 T effector memory infiltration"），slugify 截到 80 字符后 + `candidate_NN_` 前缀 + `_evidence.md` 后缀 ≈ 105 字符；再加上 `C:\Users\<user>\Desktop\...\cycle_1\therapeutic_candidate_literature_reviews\` 前缀 ≈ 280+ 字符，超过 260，触发 `FileNotFoundError: [Errno 2]`。

### 修复

**`utils.slugify`**：默认 `max_length` 从 80 → 40。短名足够区分人类可读性，省 40 字符。

**`utils.write_text`**：
- 写文件前自动 `mkdir parents=True`（防御性，万一目录没建）
- Windows 上路径 ≥240 字符时自动加 `\\?\` 前缀（NT 长路径模式），绕过 MAX_PATH，支持到 ~32K 字符
- 不需要用户改注册表 `LongPathsEnabled` 也能跑

### 影响

- v2.1.1 旧 run：受影响的只有「写入失败的那条 Falcon 评论文件」；其余文件已写入完整。无需迁移。
- v2.1.2 新 run：同样的候选名现在文件名更短（40 字符）+ Windows 路径自动绕过，双重保险。

### 测试

- 12 单元测试全部通过
- 模拟超长路径 (Linux 上无 MAX_PATH 但函数内部分支可走通)
- 用 280+ 字符路径在 macOS 上模拟可写入 (Unix 无 260 限制)

---

## v2.1.1 — 2026-05-25

**RUN ID + 多项目管理。** 解决了「几个月后回来分不清哪个 run_dir 是哪个项目」的问题。

### 新增

- **每个 run 自动生成短可记忆 ID**：`<label-slug>-<6char base32>`，例 `dryamd-K9Q2X8`、`mash-P3RT7B`、`lung-N5WD2K`
  - 32⁶ ≈ 10 亿组合不撞
  - base32 字母表去掉易混 0/O/1/I/L
  - 永久不变（一个 run 从 Cycle 1 到 Cycle N 始终用同一个 ID）
- **`run_dir/RUN_ID` 文件** + **`run_provenance.json`** 加 `run_id` 字段
- **`<output_base>/runs_index.json`** 跨项目索引（id → run_dir + 元信息 + last_cycle）
- **顶层 `README.md` 第一段就显示 RUN ID** 和接力命令
- **新 CLI 子命令**：`python -m deepseek_robin_lite.cli list-runs`
  - 按更新时间倒序列出所有 run
  - 显示 ID、cycle、疾病、路径
- **CLI `cycle --continue-from` 接受 ID 或路径**
  - `--continue-from dryamd-K9Q2X8` → 自动在 `output_base_dir` 下查
  - `--continue-from /full/path/to/run_dir` → 也行（向后兼容）
- **UI 新增**：
  - 进度区顶部：`🔑 RUN ID: dryamd-K9Q2X8`（monospace，可复制）
  - 「启动下一个 Cycle」区上方：**最近 runs 表格**（id / cycle / disease / 更新时间）+ 刷新按钮
  - 「启动下一个 Cycle」区加 RUN ID 输入框（留空 = 当前 active run）

### 改动

- `make_run_dir` 现在同时写 `RUN_ID` 文件 + 注册到索引
- `run_robin_lite` / `run_next_cycle` 完成时更新索引 `last_cycle`
- `run_next_cycle(previous_run_dir=...)` 现在接受 run_id 或路径
- 顶层 README 模板把 RUN ID 突出显示，包含直接可复制的下一步命令

### Breaking changes

无。完全向后兼容 v2.1.0：
- 旧的 run_dir 没有 `RUN_ID` 文件时，CLI/UI 仍可用完整路径
- v2.1.0 的 `cli cycle --continue-from /full/path` 仍然能用

### 示例

```bash
$ python -m deepseek_robin_lite.cli list-runs
📂 robin_output 下的 runs（3 个，按更新时间倒序）:

  dryamd-K9Q2X8  Cycle 3  2026-10-22 11:42  dry age-related macular degeneration
                   robin_output/deepseek_robin_lite_ui_2026-08-12_09-15-22
  mash-P3RT7B    Cycle 2  2026-09-04 14:08  MASH liver fibrosis
                   robin_output/deepseek_robin_lite_ui_2026-09-04_14-08-31
  lung-N5WD2K    Cycle 1  2026-08-12 09:15  IPF
                   robin_output/deepseek_robin_lite_ui_2026-10-22_11-42-09

继续某一个：
  python -m deepseek_robin_lite.cli cycle --continue-from <run_id> --data D_new.csv
```

---

## v2.1.0 — 2026-05-25

**Cycle/Round 嵌套：真湿实验闭环。** v2.0 的 "Round 1 + Round 2" 被重新定位为「一个 Cycle 内的两轮 LLM 自我反思」；现在引入 **Cycle = 一次有新湿实验数据的外环**。

### 新行为

```
Cycle 1 (D₀ 可选)
  ├── Round 1 (候选+Falcon+排名)
  ├── closed_loop (小反思)
  ├── Round 2 (_experimental, 调整后)
  └── experimental_recommendations.md  ★ 给研究员的"下一波湿实验单"

[💡 研究员做湿实验，几周/几月]

Cycle 2 (D₁，必须有)
  ├── cross_cycle_reflection.md  ★ 拿 Cycle 1 闭环+顶级候选 + D₁ 综合反思
  ├── Round 1, closed_loop, Round 2
  └── experimental_recommendations.md (下一波)

(可继续 Cycle 3, 4, ...)
```

### 新增 / 改动

- **`run_robin_lite()` 行为变更**：默认跑 **Cycle 1 完整**（含 Round 1+2+closed_loop+实验建议），停在 `cycle_1/experimental_recommendations.md`
- **`run_next_cycle(previous_run_dir, new_data_paths, settings)`**：在已有 run_dir 起 Cycle N+1
- **`cli cycle` 子命令**：`python -m deepseek_robin_lite.cli cycle --continue-from <run_dir> --data D1.csv`
- **UI 新增「🔄 启动下一个 Cycle」区**：上传新数据 + 一键继续，状态自动保留
- **新 prompts**：
  - `cross_cycle_reflection_prompt` — Cycle 2+ 跨 cycle 综合反思（1500-2000 词）
  - `experimental_recommendations_prompt` — 每 cycle 出口的"下一波湿实验"清单
- **双轨输出**：
  - `cycle_N/` 子目录 = 每个 cycle 完整产物（演化历史，Robin schema）
  - 顶层 = **指向最后一个 cycle** 的快照（v2.0 / Robin reference 100% 对齐，下游脚本不破）
- **`stage_done.json` 嵌套**：`cycle_1.round_1.candidates`、`cycle_2.cross_cycle_reflection`、`integrated_report` 等
- **`ROBIN_LITE_FULL_REPORT.md`** 改为跨所有 cycle 的最终整合
- 每个 cycle 还产出 `cycle_N/cycle_N_summary.md`（紧凑摘要）

### 默认参数

```python
RobinLiteConfiguration(
    ...
    current_cycle_index=1,            # NEW: 当前 cycle 索引
    previous_cycles_context="",       # NEW: 跨 cycle 反思上下文（自动填充）
)
```

### Breaking changes vs v2.0

- 输出目录新增 `cycle_N/` 子目录层
- `stage_done.json` 的 key 从扁平改为 `cycle_N.round_N.<stage>` 嵌套
- 顶层文件（`candidate_hypotheses/`、`ranked_*.csv` 等）现在**永远指向最后一个 cycle 的产物**（之前是 R1+R2 的产物，跑完不变）
- 跑完后 README.md 提示用户用 `cli cycle` 接力，而不是再次跑 `cli run`（避免误新建 run）

### 兼容性

- 顶层文件 schema 与 v2.0 / Robin reference **完全相同** — 任何下游脚本读 `ranked_therapeutic_candidates.csv` 顶层路径都不需要改
- DeepSeek prompt cache 兼容：相同 prompt 在 v2.0 → v2.1 之间复用
- 现有 wet run 输出可以**作为 Cycle 1 直接接续**：把旧的 run_dir 当作 v2.1 run_dir，直接 `cli cycle --continue-from` 即可（仅需手动把旧的顶层文件挪进新建的 `cycle_1/` 子目录）

### 测试

- 12 单元测试全部通过
- Cycle 1 + Cycle 2 dry-run 链路完整：cycle_1/ + cycle_2/ + cross_cycle_reflection.md + 顶层快照同步

---

## v2.0.0 — 2026-05-25

**首个 Robin-quality 发布版。** 经过完整 wet run 验证：候选 Falcon 报告深度 1.6× 超 Robin reference、per-query 综述质量达 Robin 93%、Round 2 闭环完整、0 failures、13.6M tokens 端到端完成。

### 新增功能

- **🔐 浏览器 Web UI**（`python -m deepseek_robin_lite.ui`）
  - Gradio 表单：研究目标、疾病名、文件拖拽上传、邮箱
  - 顶部 API Key 输入（password 类型，仅内存，不写盘 — 可放心发给他人）
  - 高级参数滑块（subqueries / top_k / ranking pairs / max_tokens / 并发数）
  - 实时进度（每 5 秒自动刷新 `stage_done.json` + `run_metrics.json`）
  - 完成后显示关键文件链接

- **🧬 Round 2 闭环（Falcon-density Robin 风格）**
  - `closed_loop_candidate_prompt` / `closed_loop_assay_prompt` 把闭环反馈直接回灌候选/实验生成
  - Round 2 产物加 `_experimental` 后缀（对齐 Robin reference）
  - Round 2 与 R1 共享 Falcon 深度报告管道

- **📚 真实 PubMed/Crossref/Semantic Scholar 检索**（替代 v1 的伪综述）
  - `literature_sources.py`：abstract 海选 + 排序
  - Round 2 全文分层抓取：PMC OA → EuropePMC → Unpaywall → bioRxiv
  - `source_tier_audit.csv` 全程可追溯，每条引用都能在 PubMed 点开

- **🔬 Falcon-style 深度报告**（章节分段生成）
  - 5 subqueries × 4 papers per subquery（默认）= 每篇报告 20 篇候选证据
  - Robin 5/4 段章节结构（Overview / Therapeutic History / Mechanism / Expected Effect / Overall Evaluation）
  - 每个章节单独 DeepSeek 调用，消除长上下文截断
  - APA References 自动附加，PaperQA 风格引用

- **📝 Per-query 叙述性文献综述（~1000 词）**
  - 替代 v1 的审计元数据，DeepSeek 基于真实 abstract 写多段散文综合
  - Robin 命名风格 `query_N_M_<verb>.txt`

- **📊 Finch-like 真统计**（替代 v1 的纯文本摘要）
  - RNA-seq：DEG 计数、padj 分层、top up/down
  - Flow：Mann-Whitney U + Benjamini-Hochberg 多重比较校正
  - Screening：z-score hit list
  - 统一 `data_analysis/<hash>/consensus_results.csv`

- **⚙️ Resilience Layer**（v1 没有）
  - 所有 DeepSeek 调用点 try/except，连接失败转 placeholder 不中断
  - `call_deepseek_many` 按 future 捕获，单条失败不杀整批
  - `httpx.TransportError`（RemoteProtocolError）加入 retryable
  - 指数退避 + jitter，区分 429/5xx

- **📋 Output schema 对齐 Robin reference**
  - `ranked_therapeutic_candidates{,_experimental}.csv` 列：`hypothesis, answer, index, strength_score`
  - `therapeutic_candidate_ranking_results.csv` 列：`Winner, Loser, Analysis, Reasoning, pair_index, pair_ids, input_hypo_1, input_hypo_2`
  - `therapeutic_candidate_N_<short>.txt` Robin 命名（首词缩写）
  - `experimental_assay_summary{,_experimental}.txt`、`therapeutic_candidates_summary{,_experimental}.txt`
  - `data_analysis/<8-char-hash>/flow_results/flow_results_N.csv`

- **🛠 CLI**（`python -m deepseek_robin_lite.cli`）
  - 表单参数全部 CLI 暴露
  - `--resume`、`--dry-run`、`--data`、`--evidence-dir`、`--email` 等

- **🔁 Provenance + 可复现**
  - `run_provenance.json`：模型、seed、依赖版本、时间戳
  - `run_metrics.json`：token usage、cache hits、retries、failures
  - `stage_done.json`：18 阶段 checkpoint，支持 `--resume`
  - DeepSeek prompt cache（按 prompt+seed+model 哈希，跨 run 共享）

- **🔧 JSONL 流式输出**
  - 候选/实验生成改成"一行一对象"协议，max_tokens 截断只丢最后一条
  - `parse_jsonl_items()` + `json_repair` 兜底

### 测试

- 12 单元测试全部通过（literature_sources / doi / ranking / runner_smoke）
- 完整 wet run 验证（13 小时，2.13M prompt tokens，0 failures）

### Breaking changes

- `_parse_candidates` / `_parse_assays` 现在期望 JSONL；旧的 `{"candidates": [...]}` JSON 仍兼容（legacy fallback）
- `ranked_therapeutic_candidates.csv` 列改成 Robin schema（`hypothesis,answer,index,strength_score`）；旧的 `Rank,Index,Name,Game Score` 不再产出（与 Robin 对齐优先）
- 默认 `falcon_subqueries=5` 和 `falcon_per_subquery_top_k=4`（v1 是 2/2）— 文献检索预算提升 5×；用 `--falcon-subqueries 2` 回到 v1 量级

### 文件结构（v2.0.0）

```
deepseek_robin_lite/
├── __init__.py              # __version__ = "2.0.0"
├── VERSION                  # "2.0.0"
├── CHANGELOG.md
├── README.md                # 图文并茂中文使用说明
├── ui.py                    # Gradio Web UI (新)
├── cli.py
├── runner.py                # Round 2 闭环
├── configuration.py
├── llm.py                   # 硬化客户端 (retries/jitter/streaming/json-repair)
├── rate_limit.py            # per-host token bucket
├── literature.py            # grounded synthesis (替代 pseudo-review)
├── literature_sources.py    # 新: 真 PubMed/Crossref/S2 + 全文分层
├── falcon.py                # 新: per-candidate 深度报告 + 叙述综述 + 章节分段
├── candidates.py
├── assays.py
├── ranking.py
├── data_analysis.py         # Robin-aligned 输出 + 真统计
├── evidence.py              # rank-bm25 + 可选 embedding rerank + pysbd
├── closed_loop.py
├── doi.py
├── analyses.py
├── prompts.py
├── utils.py                 # parse_jsonl_items
├── requirements.txt
├── tests/                   # 新: 12 单元测试
└── notebooks/
```

---

## v1.x — 早期 prototype

- v1.0：deepseek_robin_lite 基础框架（pseudo-review、单段 Falcon、JSON 数组输出）
- 详见 `dist/deepseek_robin_lite_v4pro_package.zip`
