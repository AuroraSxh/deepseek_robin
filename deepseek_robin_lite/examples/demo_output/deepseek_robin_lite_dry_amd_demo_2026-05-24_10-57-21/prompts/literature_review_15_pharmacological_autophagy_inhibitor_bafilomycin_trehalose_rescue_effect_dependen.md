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
Source: [data_analysis_context]
Chunk: [data_analysis_context]::2
ty | adj_p_val | std_error | p_val | interpretation | | --- | --- | --- | --- | --- | --- | | MitoQ | 1.72 | 0.018 | 0.12 | 0.004 | increased RPE survival marker signal | | Trehalose | 1.55 | 0.033 | 0.14 | 0.011 | autophagy-linked rescue-like signal | | Fenofibrate | 1.33 | 0.09 | 0.09 | 0.04 | possible lipid-metabolism signal | | MCC950 | 1.21 | 0.16 | 0.1 | 0.08 | modest inflammasome-linked signal | | Pegcetacoplan | 1.08 | 0.48 | 0.11 | 0.32 | weak effect in this local assay | | DMSO control | 1.0 | 1.0 | 0.08 | 1.0 | baseline control | ## First Rows | treatment | mean_intensity | std_error | p_val | adj_p_val | interpretation | | --- | --- | --- | --- | --- | --- | | DMSO control | 1.0 | 0.08 | 1.0 | 1.0 | baseline control | | MitoQ | 1.72 | 0.12 | 0.004 | 0.018 | increased RPE survival marker signal | | MCC950 | 1.21 | 0.1 | 0.08 | 0.16 | modest inflammasome-linked signal | | Pegcetacoplan | 1.08 | 0.11 | 0.32 | 0.48 | weak effect in this local assay | | Trehalose | 1.55 | 0.14 | 0.011 | 0.033 | autophagy-linked rescue-like signal | | Fenofibrate | 1.33 | 0.09 | 0.04 | 0.09 | possible lipid-metabolism signal |

[Evidence 2]
Source: [data_analysis_context]
Chunk: [data_analysis_context]::1
# Data Summary: dry_amd_experimental_results.csv - Path: /Users/aurorasxh/codex_test/Robin/deepseek_robin_lite/examples/dry_amd_experimental_results.csv - Shape: 6 rows x 6 columns - Columns: treatment, mean_intensity, std_error, p_val, adj_p_val, interpretation ## Finch-like Local Interpretation - Detected table type: flow cytometry summary table - Highest-signal conditions: | treatment | mean_intensity | adj_p_val | | --- | --- | --- | | MitoQ | 1.72 | 0.018 | | Trehalose | 1.55 | 0.033 | | Fenofibrate | 1.33 | 0.09 | | MCC950 | 1.21 | 0.16 | | Pegcetacoplan | 1.08 | 0.48 | | DMSO control | 1.0 | 1.0 | - Nominal significant flow hits at adj_p_val <= 0.05: 2. - Closed-loop implication: treat high-signal or rescue-like conditions as experimental feedback that should update candidate priority and the next assay design. ## Numeric Column Summary | index | count | mean | std | min | 25% | 50% | 75% | max | | --- | --- | --- | --- | --- | --- | --- | --- | --- | | mean_intensity | 6.0 | 1.315 | 0.2774707191759159 | 1.0 | 1.1125 | 1.27 | 1.495 | 1.72 | | std_error | 6.0 | 0.10666666666666667 | 0.021602468994692873 | 0.08 | 0.0925 | 0.10500000000000001 | 0.1175 | 0.14 | | p_val | 6.0 | 0.24250000000000002 | 0.3892812607871075 | 0.004 | 0.01825 | 0.06 | 0.26 | 1.0 | | adj_p_val | 6.0 | 0.29683333333333334 | 0.38388874256308514 | 0.018 | 0.04725 | 0.125 | 0.4 | 1.0 | ## Detected Key Columns - entity_column: treatment - pvalue_column: adj_p_val - effect_column: mean_intensity ## Potentially Interesting Rows | treatment | mean_intensity | adj_p_val | std_error | p_val | interpretation | | --- | --- | --- | --- | --- | --- | | MitoQ | 1.72 | 0.018 | 0.12 | 0.004 | increased RPE survival marker signal | | Trehalose | 1.55 | 0.033 | 0.14 | 0.011 | autophagy-linked rescue-like signal

Crossref-verified literature source context:
| source_id | title | year | journal | DOI |
|---|---|---|---|---|
| CR-001 | Interpretation of bafilomycin, pH neutralizing or protease inhibitor treatments in autophagic flux experiments | 2012 | Autophagy | 10.4161/auto.21544 |
| CR-002 | Figure 5: The effect of apoptosis inhibitor and autophagy inhibitor on ERS-, apoptosis- and autophagy-related proteins. |  |  | 10.7717/peerj.17212/fig-5 |
| CR-003 | mTOR-Independent autophagy inducer trehalose rescues against insulin resistance-induced myocardial contractile anomalies: Role of p38 MAPK and Foxo1 | 2016 | Pharmacological Research | 10.1016/j.phrs.2016.06.024 |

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
{'query': 'pharmacological autophagy inhibitor bafilomycin trehalose rescue effect dependency', 'why_it_matters': '在本地实验中trehalose有效，但需用溶酶体抑制剂阻断自噬流以证明其保护作用确实通过自噬介导，而非其他机制。', 'expected_evidence_type': '体外/类器官共处理实验、自噬通量检测', 'ranking_impact': '若trehalose的保护作用在自噬阻断后消失，则确证靶点，否则需重新评估其作用机制。'}

Crossref-verified literature source table:
| source_id | title | year | journal | DOI |
|---|---|---|---|---|
| CR-001 | Interpretation of bafilomycin, pH neutralizing or protease inhibitor treatments in autophagic flux experiments | 2012 | Autophagy | 10.4161/auto.21544 |
| CR-002 | Figure 5: The effect of apoptosis inhibitor and autophagy inhibitor on ERS-, apoptosis- and autophagy-related proteins. |  |  | 10.7717/peerj.17212/fig-5 |
| CR-003 | mTOR-Independent autophagy inducer trehalose rescues against insulin resistance-induced myocardial contractile anomalies: Role of p38 MAPK and Foxo1 | 2016 | Pharmacological Research | 10.1016/j.phrs.2016.06.024 |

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
