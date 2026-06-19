Research goal:
为干性年龄相关性黄斑变性生成高优先级 therapeutic candidates，并提出能区分主要致病机制和继发应激反应的验证实验。

Disease / biological context name:
dry age-related macular degeneration

Candidate generation goal:
寻找 dry AMD 中可干预、可验证的治疗候选方向，重点比较补体调控、线粒体保护、脂质处理、自噬/溶酶体功能和 RPE survival pathways。

User-provided supplemental context:
重点要求：每个候选都要说明证据强度、主要混杂因素和 decisive validation。

Project notes:
[none]

Supplemental file paths:
- /Users/aurorasxh/codex_test/Robin/deepseek_robin_lite/examples/dry_amd_demo_context.md

Evidence file paths:
- /Users/aurorasxh/codex_test/Robin/deepseek_robin_lite/examples/dry_amd_demo_context.md

Retrieved local evidence snippets:
[Evidence 1]
Source: /Users/aurorasxh/codex_test/Robin/deepseek_robin_lite/examples/dry_amd_demo_context.md
Chunk: dry_amd_demo_context.md::1
# 干性年龄相关性黄斑变性 demo context 这是 DeepSeek Robin-lite 的填写示例材料，用来演示如何准备 `SUPPLEMENTAL_FILE_PATHS` 或 `EVIDENCE_FILE_PATHS`。这个例子使用公开、通用的疾病机制场景。 ## 研究背景 研究目标是为干性年龄相关性黄斑变性（dry age-related macular degeneration, dry AMD）生成可验证的治疗候选假设和实验设计。 ## 已知观察 - dry AMD 涉及视网膜色素上皮（RPE）压力、补体激活、线粒体功能障碍、脂质代谢异常、慢性炎症和光感受器退化。 - 关键风险因素包括年龄、遗传背景、氧化应激、Bruch membrane 改变、drusen accumulation 和免疫微环境变化。 - 候选治疗方向可以包括补体调控、抗氧化/线粒体保护、脂质处理、炎症调节、自噬/溶酶体功能和 RPE survival pathways。 ## 希望 Robin-lite 重点比较的问题 1. 哪些机制最可能产生可干预、可验证的 therapeutic candidates？ 2. 哪些候选药物、pathway 或 perturbation 具有较好的实验可行性？ 3. 哪些体外、类器官或动物实验能区分 primary disease mechanism 和 secondary stress response？ ## 建议输出语言 中文。 ## 本地证据限制 这个 demo 只有少量背景信息，不包含真实 omics 表格。真实项目中建议再加入： - RPE RNA-seq 或 proteomics 差异分析表 - complement 或 inflammation marker summary - drug screening hits - cell viability、phagocytosis、mitochondrial readout 表格

[Evidence 2]
Source: [data_analysis_context]
Chunk: [data_analysis_context]::2
ty | adj_p_val | std_error | p_val | interpretation | | --- | --- | --- | --- | --- | --- | | MitoQ | 1.72 | 0.018 | 0.12 | 0.004 | increased RPE survival marker signal | | Trehalose | 1.55 | 0.033 | 0.14 | 0.011 | autophagy-linked rescue-like signal | | Fenofibrate | 1.33 | 0.09 | 0.09 | 0.04 | possible lipid-metabolism signal | | MCC950 | 1.21 | 0.16 | 0.1 | 0.08 | modest inflammasome-linked signal | | Pegcetacoplan | 1.08 | 0.48 | 0.11 | 0.32 | weak effect in this local assay | | DMSO control | 1.0 | 1.0 | 0.08 | 1.0 | baseline control | ## First Rows | treatment | mean_intensity | std_error | p_val | adj_p_val | interpretation | | --- | --- | --- | --- | --- | --- | | DMSO control | 1.0 | 0.08 | 1.0 | 1.0 | baseline control | | MitoQ | 1.72 | 0.12 | 0.004 | 0.018 | increased RPE survival marker signal | | MCC950 | 1.21 | 0.1 | 0.08 | 0.16 | modest inflammasome-linked signal | | Pegcetacoplan | 1.08 | 0.11 | 0.32 | 0.48 | weak effect in this local assay | | Trehalose | 1.55 | 0.14 | 0.011 | 0.033 | autophagy-linked rescue-like signal | | Fenofibrate | 1.33 | 0.09 | 0.04 | 0.09 | possible lipid-metabolism signal |

[Evidence 3]
Source: [data_analysis_context]
Chunk: [data_analysis_context]::1
# Data Summary: dry_amd_experimental_results.csv - Path: /Users/aurorasxh/codex_test/Robin/deepseek_robin_lite/examples/dry_amd_experimental_results.csv - Shape: 6 rows x 6 columns - Columns: treatment, mean_intensity, std_error, p_val, adj_p_val, interpretation ## Finch-like Local Interpretation - Detected table type: flow cytometry summary table - Highest-signal conditions: | treatment | mean_intensity | adj_p_val | | --- | --- | --- | | MitoQ | 1.72 | 0.018 | | Trehalose | 1.55 | 0.033 | | Fenofibrate | 1.33 | 0.09 | | MCC950 | 1.21 | 0.16 | | Pegcetacoplan | 1.08 | 0.48 | | DMSO control | 1.0 | 1.0 | - Nominal significant flow hits at adj_p_val <= 0.05: 2. - Closed-loop implication: treat high-signal or rescue-like conditions as experimental feedback that should update candidate priority and the next assay design. ## Numeric Column Summary | index | count | mean | std | min | 25% | 50% | 75% | max | | --- | --- | --- | --- | --- | --- | --- | --- | --- | | mean_intensity | 6.0 | 1.315 | 0.2774707191759159 | 1.0 | 1.1125 | 1.27 | 1.495 | 1.72 | | std_error | 6.0 | 0.10666666666666667 | 0.021602468994692873 | 0.08 | 0.0925 | 0.10500000000000001 | 0.1175 | 0.14 | | p_val | 6.0 | 0.24250000000000002 | 0.3892812607871075 | 0.004 | 0.01825 | 0.06 | 0.26 | 1.0 | | adj_p_val | 6.0 | 0.29683333333333334 | 0.38388874256308514 | 0.018 | 0.04725 | 0.125 | 0.4 | 1.0 | ## Detected Key Columns - entity_column: treatment - pvalue_column: adj_p_val - effect_column: mean_intensity ## Potentially Interesting Rows | treatment | mean_intensity | adj_p_val | std_error | p_val | interpretation | | --- | --- | --- | --- | --- | --- | | MitoQ | 1.72 | 0.018 | 0.12 | 0.004 | increased RPE survival marker signal | | Trehalose | 1.55 | 0.033 | 0.14 | 0.011 | autophagy-linked rescue-like signal

Crossref-verified literature source context:
| source_id | title | year | journal | DOI |
|---|---|---|---|---|
| CR-001 | Induced pluripotent stem cell-derived odontoblasts for disease modeling, drug development, and craniofacial applications | 2021 | Current Progress in iPSC-derived Cell Types | 10.1016/b978-0-12-823884-4.00013-4 |
| CR-002 | Induced pluripotent stem cell–derived neural stem cells | 2022 | iPSC Derived Progenitors | 10.1016/b978-0-323-85545-7.00004-1 |
| CR-003 | CircGPM Video - Development of a Patient-Specific p.D85N-KCNE1 Induced Pluripotent Stem Cell-Derived Cardiomyocyte Model for Drug-Induced Long QT Syndrome | 2021 | Video Group | 10.1161/video.20231006.359082 |

Unverified DeepSeek literature synthesis:
[none generated yet]

Local data analysis context:
# Data Summary: dry_amd_experimental_results.csv

- Path: /Users/aurorasxh/codex_test/Robin/deepseek_robin_lite/examples/dry_amd_experimental_results.csv
- Shape: 6 rows x 6 columns
- Columns: treatment, mean_intensity, std_error, p_val, adj_p_val, interpretation

## Finch-like Local Interpretation

- Detected table type: flow cytometry summary table

- Highest-signal conditions:
| treatment | mean_intensity | adj_p_val |
| --- | --- | --- |
| MitoQ | 1.72 | 0.018 |
| Trehalose | 1.55 | 0.033 |
| Fenofibrate | 1.33 | 0.09 |
| MCC950 | 1.21 | 0.16 |
| Pegcetacoplan | 1.08 | 0.48 |
| DMSO control | 1.0 | 1.0 |
- Nominal significant flow hits at adj_p_val <= 0.05: 2.
- Closed-loop implication: treat high-signal or rescue-like conditions as experimental feedback that should update candidate priority and the next assay design.

## Numeric Column Summary

| index | count | mean | std | min | 25% | 50% | 75% | max |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| mean_intensity | 6.0 | 1.315 | 0.2774707191759159 | 1.0 | 1.1125 | 1.27 | 1.495 | 1.72 |
| std_error | 6.0 | 0.10666666666666667 | 0.021602468994692873 | 0.08 | 0.0925 | 0.10500000000000001 | 0.1175 | 0.14 |
| p_val | 6.0 | 0.24250000000000002 | 0.3892812607871075 | 0.004 | 0.01825 | 0.06 | 0.26 | 1.0 |
| adj_p_val | 6.0 | 0.29683333333333334 | 0.38388874256308514 | 0.018 | 0.04725 | 0.125 | 0.4 | 1.0 |

## Detected Key Columns

- entity_column: treatment
- pvalue_column: adj_p_val
- effect_column: mean_intensity

## Potentially Interesting Rows

| treatment | mean_intensity | adj_p_val | std_error | p_val | interpretation |
| --- | --- | --- | --- | --- | --- |
| MitoQ | 1.72 | 0.018 | 0.12 | 0.004 | increased RPE survival marker signal |
| Trehalose | 1.55 | 0.033 | 0.14 | 0.011 | autophagy-linked rescue-like signal |
| Fenofibrate | 1.33 | 0.09 | 0.09 | 0.04 | possible lipid-metabolism signal |
| MCC950 | 1.21 | 0.16 | 0.1 | 0.08 | modest inflammasome-linked signal |
| Pegcetacoplan | 1.08 | 0.48 | 0.11 | 0.32 | weak effect in this local assay |
| DMSO control | 1.0 | 1.0 | 0.08 | 1.0 | baseline control |

## First Rows

| treatment | mean_intensity | std_error | p_val | adj_p_val | interpretation |
| --- | --- | --- | --- | --- | --- |
| DMSO control | 1.0 | 0.08 | 1.0 | 1.0 | baseline control |
| MitoQ | 1.72 | 0.12 | 0.004 | 0.018 | increased RPE survival marker signal |
| MCC950 | 1.21 | 0.1 | 0.08 | 0.16 | modest inflammasome-linked signal |
| Pegcetacoplan | 1.08 | 0.11 | 0.32 | 0.48 | weak effect in this local assay |
| Trehalose | 1.55 | 0.14 | 0.011 | 0.033 | autophagy-linked rescue-like signal |
| Fenofibrate | 1.33 | 0.09 | 0.04 | 0.09 | possible lipid-metabolism signal |


Closed-loop experimental feedback context:
[none generated yet]

Operating constraints:
- Work as a Robin-like scientific discovery agent, but use only DeepSeek plus
  the user-provided context/files and retrieved local evidence snippets.
- Do not claim that external tools, Edison, Crow, PubMed, Google Scholar, or
  web search were called.
- When using local evidence, cite it by the shown Evidence number or source path.
- Treat Crossref-verified source IDs and local evidence snippets as evidence.
  Do not treat unverified DeepSeek synthesis or rejected DOI candidates as real
  publications.
- If you do not know a DOI, omit it instead of guessing.
- Make uncertainty explicit.
- Prefer ranked candidates, falsifiable hypotheses, and decisive experiments.
- Response language: 中文.

Literature-style query:
{'query': 'induced pluripotent stem cell iPSC RPE AMD patient-derived model drug screening high-content imaging', 'why_it_matters': '患者来源iPSC-RPE携带全基因组风险，可在体外模拟疾病，且允许高通量筛选和遗传背景校正。', 'expected_evidence_type': 'iPSC-RPE分化、疾病表型、化合物筛选结果', 'ranking_impact': '若在iPSC模型中仅线粒体保护剂显示跨不同基因型的稳健效果，则其排名将超越背景局限的候选。'}

Crossref-verified literature source table:
| source_id | title | year | journal | DOI |
|---|---|---|---|---|
| CR-001 | Induced pluripotent stem cell-derived odontoblasts for disease modeling, drug development, and craniofacial applications | 2021 | Current Progress in iPSC-derived Cell Types | 10.1016/b978-0-12-823884-4.00013-4 |
| CR-002 | Induced pluripotent stem cell–derived neural stem cells | 2022 | iPSC Derived Progenitors | 10.1016/b978-0-323-85545-7.00004-1 |
| CR-003 | CircGPM Video - Development of a Patient-Specific p.D85N-KCNE1 Induced Pluripotent Stem Cell-Derived Cardiomyocyte Model for Drug-Induced Long QT Syndrome | 2021 | Video Group | 10.1161/video.20231006.359082 |

Task: Write a local-evidence pseudo-literature review for this query.

Important:
- You are not performing web search.
- Use retrieved local evidence snippets when relevant.
- Use the Crossref-verified source table as literature leads. Cite source IDs
  such as CR-001 when making a literature-grounded statement.
- Use scientific background knowledge only as clearly labeled inference.
- Explicitly state when evidence is missing.
- If mentioning a specific paper, include its DOI only when you know it. Do not
  invent DOIs, PMIDs, journal names, years, or author lists.
- Any additional DOI you include will be checked against Crossref after this
  step. A paper should not be treated as confirmed unless its DOI is verified.

Use these sections:
- Query
- Evidence found in local files/context
- Mechanistic implications
- Candidate or assay implications
- Candidate DOI references for validation
- Key uncertainty
- How this should affect ranking
