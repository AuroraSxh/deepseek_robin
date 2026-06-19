# 干性年龄相关性黄斑变性 demo context

这是 DeepSeek Robin-lite 的填写示例材料，用来演示如何准备 `SUPPLEMENTAL_FILE_PATHS` 或 `EVIDENCE_FILE_PATHS`。这个例子使用公开、通用的疾病机制场景。

## 研究背景

研究目标是为干性年龄相关性黄斑变性（dry age-related macular degeneration, dry AMD）生成可验证的治疗候选假设和实验设计。

## 已知观察

- dry AMD 涉及视网膜色素上皮（RPE）压力、补体激活、线粒体功能障碍、脂质代谢异常、慢性炎症和光感受器退化。
- 关键风险因素包括年龄、遗传背景、氧化应激、Bruch membrane 改变、drusen accumulation 和免疫微环境变化。
- 候选治疗方向可以包括补体调控、抗氧化/线粒体保护、脂质处理、炎症调节、自噬/溶酶体功能和 RPE survival pathways。

## 希望 Robin-lite 重点比较的问题

1. 哪些机制最可能产生可干预、可验证的 therapeutic candidates？
2. 哪些候选药物、pathway 或 perturbation 具有较好的实验可行性？
3. 哪些体外、类器官或动物实验能区分 primary disease mechanism 和 secondary stress response？

## 建议输出语言

中文。

## 本地证据限制

这个 demo 只有少量背景信息，不包含真实 omics 表格。真实项目中建议再加入：

- RPE RNA-seq 或 proteomics 差异分析表
- complement 或 inflammation marker summary
- drug screening hits
- cell viability、phagocytosis、mitochondrial readout 表格
