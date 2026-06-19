# DeepSeek Robin-lite 运行结果

- 科学目标: 为干性年龄相关性黄斑变性生成高优先级 therapeutic candidates，并提出能区分主要致病机制和继发应激反应的验证实验。
- 疾病/系统名: dry age-related macular degeneration
- 候选生成目标: 寻找 dry AMD 中可干预、可验证的治疗候选方向，重点比较补体调控、线粒体保护、脂质处理、自噬/溶酶体功能和 RPE survival pathways。
- 模型: deepseek-v4-pro
- Base URL: https://api.deepseek.com
- Dry run: True
- 本地证据片段数: 4
- 已分析数据表数量: 1
- 闭环实验反馈更新: True
- DOI 校验: True
- Crossref 文献检索: True

输出文件:
- prompts/: 发送给 DeepSeek 的完整 prompts
- literature_strategy/: 文献检索策略、Crossref source table 和 DOI 审计
- literature_strategy/pseudo_reviews/: 每个 query 的本地证据伪综述
- literature_strategy/verified_references.md: Crossref 验证过的 DOI references
- literature_strategy/doi_validation_report.json: DOI 校验审计记录
- analyses/: 研究框架和机制图
- candidate_hypotheses/: 候选生成输出
- candidate_hypotheses/detailed/: 每个候选的详细报告
- assay_hypotheses/: 验证实验输出
- assay_hypotheses/detailed/: 每个实验的详细报告
- rankings/: pairwise comparison CSV、raw response、error audit 和排名表
- evidence/: 从用户文件/上下文构建的本地证据片段
- data_analysis/: CSV/TSV 数据表的本地摘要
- closed_loop/: 实验数据反哺下一轮假设的闭环更新
- agent_architecture.md: Crow/Falcon/Finch-like 三 agent 近似架构说明
- ROBIN_LITE_FULL_REPORT.md: 最终整合报告