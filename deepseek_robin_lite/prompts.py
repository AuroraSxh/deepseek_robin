"""Prompt templates for the DeepSeek Robin-lite workflow."""

from __future__ import annotations

from deepseek_robin_lite.configuration import RobinLiteConfiguration


SYSTEM_PROMPT = (
    "You are a rigorous scientific discovery agent inspired by Robin. "
    "Generate hypothesis-driven, evidence-aware, experimentally actionable "
    "analysis. Separate strong evidence from mechanistic inference and "
    "speculation. Do not pretend to have performed live literature search. "
    "Do not fabricate citations or DOIs."
)


def build_base_context(config: RobinLiteConfiguration) -> str:
    supplemental_files = "\n".join(f"- {path}" for path in config.supplemental_file_paths) or "[none]"
    evidence_files = "\n".join(f"- {path}" for path in config.evidence_file_paths) or "[using supplemental_file_paths]"
    return f"""
Research goal:
{config.question_goal}

Disease / biological context name:
{config.disease_name or "[not separately specified]"}

Candidate generation goal:
{config.candidate_generation_goal or config.question_goal}

User-provided supplemental context:
{config.supplemental_context or "[none]"}

Project notes:
{config.project_notes or "[none]"}

Supplemental file paths:
{supplemental_files}

Evidence file paths:
{evidence_files}

Retrieved local evidence snippets:
{config.evidence_context or "[none retrieved for this stage]"}

Crossref-verified literature source context:
{config.literature_source_context or "[none generated yet]"}

Unverified DeepSeek literature synthesis:
{config.literature_review_context or "[none generated yet]"}

Local data analysis context:
{config.data_analysis_context or "[none provided]"}

Closed-loop experimental feedback context:
{config.experimental_feedback_context or "[none generated yet]"}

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
- Response language: {config.language}.
""".strip()


def literature_strategy_prompt(config: RobinLiteConfiguration) -> str:
    return f"""{build_base_context(config)}

Task: Generate a Robin/Crow-style literature search strategy without performing
external search. Return {config.literature_query_count} precise queries.

Return STRICT JSON only, with this schema:
{{
  "queries": [
    {{
      "query": "precise literature-style query",
      "why_it_matters": "why it matters",
      "expected_evidence_type": "mechanistic/clinical/omics/assay/etc",
      "ranking_impact": "what result would change downstream rankings"
    }}
  ]
}}
"""


def grounded_literature_review_prompt(
    config: RobinLiteConfiguration,
    query_item: dict[str, str],
    evidence_block: str,
) -> str:
    """Force the LLM to cite ONLY the real abstracts we just retrieved."""

    return f"""{build_base_context(config)}

Literature query under review:
{query_item}

You are given the actual abstracts (and possibly open-access full-text excerpts)
retrieved live from PubMed / Crossref / Semantic Scholar. They are the ONLY
acceptable evidence for this review.

=== Retrieved papers ===
{evidence_block}
=== End of retrieved papers ===

Task: Write a Robin/Crow-style grounded literature review for this query.

Strict rules:
- Cite papers using their tag in the form [P1], [P2], ... matching the labels above.
- When you reference a PMID or DOI, it MUST appear verbatim in the retrieved
  paper list. Any PMID/DOI not in the list will be removed automatically.
- Use the full-text excerpt only when it is provided; otherwise stay at the
  abstract level and say so.
- Do not invent journals, authors, years, or quantitative claims that are not
  visible in the retrieved text.
- Flag missing evidence explicitly.

Use these sections:
- Query
- What the retrieved papers actually show
- Mechanistic implications grounded in the abstracts
- Candidate or assay implications
- Conflicting or under-powered evidence
- Open questions and missing evidence
- How this should affect ranking
"""


def pseudo_literature_review_prompt(
    config: RobinLiteConfiguration,
    query_item: dict[str, str],
) -> str:
    return f"""{build_base_context(config)}

Literature-style query:
{query_item}

Crossref-verified literature source table:
{config.literature_source_context or "[no verified Crossref records retrieved]"}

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
"""


def research_framing_prompt(config: RobinLiteConfiguration) -> str:
    return f"""{build_base_context(config)}

Task: Restate the scientific problem as a discovery brief.

Include:
- biological premise
- central unknowns
- key assumptions
- likely confounders
- data gaps
- what would count as convincing evidence
- recommended analysis strategy
"""


def mechanistic_map_prompt(config: RobinLiteConfiguration) -> str:
    return f"""{build_base_context(config)}

Task: Build a mechanistic map of plausible causal paths.

Distinguish:
- direct mechanisms
- indirect downstream effects
- compensatory effects
- measurement artifacts
- competing explanations
- missing data that would discriminate between models
"""


def candidate_generation_prompt(config: RobinLiteConfiguration) -> str:
    return f"""{build_base_context(config)}

Task: Generate {config.candidate_count} high-priority discovery candidates.
Candidates may be genes, proteins, pathways, perturbations, biomarkers, model
systems, or therapeutic concepts, depending on the research goal.

If a Candidate generation goal is provided, optimize candidates for that goal.
For Robin-like therapeutic discovery, prioritize actionable therapeutic or
perturbational candidates and avoid candidates already described as tested or
failed in local data/evidence.

OUTPUT PROTOCOL — emit STRICT JSONL: one JSON object per line, nothing else,
no enclosing array, no markdown fences, no commentary between lines. Each line
must be a complete, self-contained JSON object that ``json.loads`` can parse.
If you run out of tokens mid-list, that is fine — emit as many complete lines
as you can; the parser tolerates a truncated final line. Each object schema:

{{"candidate": "short name", "candidate_type": "gene/protein/pathway/compound/model/biomarker/etc", "hypothesis": "one falsifiable hypothesis", "reasoning": "why this candidate is plausible", "evidence_basis": "known evidence or inference; label uncertainty", "main_risk": "main confounder or failure mode", "decisive_validation": "experiment or analysis that would decide it"}}

Emit exactly {config.candidate_count} such lines.
"""


CANDIDATE_REPORT_SECTIONS: list[tuple[str, str]] = [
    (
        "Overview of Therapeutic Candidate",
        "Describe what this candidate is (compound class, modality, developer, "
        "regulatory status), the basic biology it engages, and why it has been "
        "considered for the disease in scope. 2-3 paragraphs of prose.",
    ),
    (
        "Therapeutic History",
        "Describe the historical clinical and preclinical development trajectory, "
        "approved indications, key trials (with citations), and prior failures. "
        "2-3 paragraphs of prose.",
    ),
    (
        "Mechanism of Action",
        "Walk through the molecular and cellular mechanism that links the candidate "
        "to the disease target. Cover targets, pathways, dose-response, and "
        "isoform/subtype selectivity if relevant. 3-4 paragraphs of dense prose.",
    ),
    (
        "Expected Effect",
        "State the expected cellular, tissue, and clinical effect if the hypothesis "
        "holds, and explicitly contrast with the local experimental data signal. "
        "2-3 paragraphs of prose.",
    ),
    (
        "Overall Evaluation",
        "Weigh strengths and weaknesses, contradictions in the literature, "
        "translational risk, and the decisive next experiment. End with a clear "
        "rank/priority recommendation. 3-4 paragraphs of prose.",
    ),
]

ASSAY_REPORT_SECTIONS: list[tuple[str, str]] = [
    (
        "Assay Overview",
        "Describe the assay: which disease aspect it models, the measurements "
        "taken, the cell/animal model used, and the workflow at high level. 2-3 "
        "paragraphs of prose.",
    ),
    (
        "Biomedical Evidence",
        "Argue for why the disease aspect captured by this assay is central to "
        "pathogenesis. Cite the retrieved papers extensively. 3-4 paragraphs of "
        "dense prose.",
    ),
    (
        "Previous Use",
        "Describe how this assay (or close relatives) has been used in prior "
        "drug-discovery or mechanism work, with citations. 2-3 paragraphs.",
    ),
    (
        "Overall Evaluation",
        "Strengths and weaknesses of this assay for the disease in scope; what "
        "decision rule would be applied to the data; technical risks. 2-3 "
        "paragraphs ending with a clear go/no-go recommendation.",
    ),
]


def falcon_section_prompt(
    config: RobinLiteConfiguration,
    parent_item: dict[str, str],
    evidence_block: str,
    section_title: str,
    section_brief: str,
    prior_sections: list[tuple[str, str]],
    opener: str,
    target_word_band: tuple[int, int] = (300, 700),
) -> str:
    """Section-by-section Falcon report prompt. Returns the markdown for one section only.

    ``opener`` is the very first line of the report (e.g. ``Proposal for X``
    or ``Hypothesis: X``); only included when generating the FIRST section so
    the header line lands at the top of the assembled report.
    ``prior_sections`` is a list of ``(title, text)`` already-written sections
    that maintain narrative continuity without bloating the prompt.
    """

    prior_block = ""
    if prior_sections:
        joined = "\n\n".join(f"## {t}\n{b}" for t, b in prior_sections)
        prior_block = f"\n\nAlready-written prior sections (for continuity, do NOT repeat):\n{joined}"

    opener_block = f"\nThe report opens with this header line (already written, do not repeat):\n{opener}\n" if opener else ""

    return f"""{build_base_context(config)}

Falcon-style scientific report under construction.
Parent topic: {parent_item.get('candidate') or parent_item.get('strategy_name') or parent_item.get('hypothesis', '')}

=== Retrieved evidence (the ONLY citable source) ===
{evidence_block}
=== End of retrieved evidence ==={opener_block}{prior_block}

Task: Write ONLY the section titled "{section_title}". {section_brief}

Strict rules:
- Output exactly one section. Begin with the heading ``## {section_title}`` on
  the first line. Do not include any other heading.
- {target_word_band[0]}-{target_word_band[1]} words of multi-paragraph prose
  (NO bullet lists, NO outlines).
- Cite the retrieved papers inline using either ``[Pn]`` tags or PaperQA-style
  ``(firstauthor_year_firsttitleword pages X-Y)``.
- Never cite a PMID/DOI that is not in the retrieved evidence above.
- Do NOT add a References section; one will be appended automatically.
- Do NOT add commentary outside the section.
"""


def falcon_subquery_review_prompt(
    config: RobinLiteConfiguration,
    parent_item: dict[str, str],
    subquery: dict[str, str],
    evidence_block: str,
    target_words: int = 1000,
) -> str:
    """Per-subquery narrative literature review prompt (~1000 words, PaperQA-style)."""

    parent_name = (
        parent_item.get("candidate")
        or parent_item.get("strategy_name")
        or parent_item.get("hypothesis", "topic")
    )
    return f"""{build_base_context(config)}

Parent candidate / assay under deep review:
{parent_name}

Literature sub-query:
{subquery.get('query', '')}

Sub-query facet: {subquery.get('facet', '')}
Why this sub-query matters: {subquery.get('why_it_matters', '')}

=== Retrieved papers (abstracts, plus full-text excerpts when open-access) ===
{evidence_block}
=== End of retrieved papers ===

Task: Write a ~{target_words}-word narrative literature review focused on this
sub-query, in the style of a PaperQA / Falcon literature synthesis. Robin-style
reviews are multi-paragraph prose essays — NOT bullet lists, NOT outlines.

Strict rules:
- Open with one sentence stating the query.
- Write 5-8 substantive paragraphs of synthesis prose.
- Use inline citations that name the paper, e.g.
  ``(westenskow2012usingflowcytometry pages 3-5)`` where the prefix is
  ``<firstauthorlowercase><year><firsttitlewordlowercase>`` and the page range
  is the section discussed. Treat the [P1] tags above as a fallback only.
- ONLY cite papers in the retrieved-papers block above; any unverified PMID or
  DOI will be stripped downstream.
- Conclude with a paragraph titled "In summary" that names the 3-4 most
  load-bearing papers for the parent candidate / assay.
- After the prose, emit a "References:" block as a numbered list, one entry per
  cited paper, formatted: ``N. (<tag>): <authors>. <title>. <journal>, <year>.
  URL: https://doi.org/<doi>, doi:<doi>. This article has <citation count if
  known> citations.`` If a field is unknown, write "Unknown <field>".
- Do NOT add commentary outside the review and References sections.
"""


def falcon_subquery_prompt(
    config: RobinLiteConfiguration,
    candidate: dict[str, str],
    n_subqueries: int,
) -> str:
    """Ask DeepSeek to propose deep mechanism sub-queries for one candidate."""

    return f"""{build_base_context(config)}

Candidate hypothesis under deep review:
{candidate}

Task: Propose {n_subqueries} mechanistic literature sub-queries that, taken
together, would let a careful reviewer write a Falcon-style deep report on this
candidate. Sub-queries should target distinct mechanistic facets (e.g. molecular
mechanism, cellular phenotype, in-vivo validation, prior therapeutic attempts,
biomarkers).

Return STRICT JSON only:
{{
  "subqueries": [
    {{
      "query": "precise PubMed-ready query",
      "facet": "what this sub-query covers",
      "why_it_matters": "what a positive or negative result would change"
    }}
  ]
}}
"""


def falcon_detailed_report_prompt(
    config: RobinLiteConfiguration,
    candidate: dict[str, str],
    evidence_block: str,
) -> str:
    """Falcon-style per-candidate report grounded only in real retrieved papers.

    Mirrors the section structure of Robin's reference output.
    """

    return f"""{build_base_context(config)}

Candidate hypothesis under deep review:
{candidate}

=== Retrieved evidence for this candidate ===
{evidence_block}
=== End of retrieved evidence ===

Task: Write a Robin/Falcon-style detailed therapeutic-candidate report.

Strict rules:
- Open the report with the line: ``Proposal for <candidate name>``.
- Cite papers inline using their [P1], [P2], ... tags as labeled above.
- For PMIDs and DOIs you mention, they MUST appear in the retrieved papers
  list. Any unverified identifier will be removed downstream.
- If a section has no grounded evidence, write "[no retrieved evidence]"
  rather than speculating.
- Write multi-paragraph prose in each section (NOT bullet lists), matching the
  density of a Robin-style Falcon report.

Section structure (use these exact headers):
- Proposal for <candidate name>
- Overview of Therapeutic Candidate
- Therapeutic History
- Mechanism of Action
- Expected Effect
- Overall Evaluation

A "References" section will be appended automatically downstream; do NOT write
one yourself.
"""


def candidate_detail_prompt(config: RobinLiteConfiguration, candidate: dict[str, str]) -> str:
    return f"""{build_base_context(config)}

Candidate:
{candidate}

Task: Write a detailed Robin-style scientific hypothesis report for this candidate.

Use these sections:
- Proposal for [candidate]
- Overview
- Mechanistic hypothesis
- Evidence basis
- Key uncertainty
- Expected effect
- Decisive validation experiment
- Failure interpretation
- Practical next steps
"""


def candidate_pairwise_prompt(
    config: RobinLiteConfiguration,
    candidate_a: dict[str, str],
    candidate_b: dict[str, str],
) -> str:
    return f"""{build_base_context(config)}

Task: Compare two candidate hypotheses and choose the stronger scientific
discovery candidate.

Criteria:
- mechanistic plausibility
- biological relevance to the research goal
- novelty
- experimental tractability
- ability to generate decisive validation data
- lower risk of being a trivial or secondary explanation

Candidate A:
{candidate_a}

Candidate B:
{candidate_b}

Return STRICT JSON only:
{{
  "winner": "A or B",
  "analysis": "balanced comparison",
  "reasoning": "why the winner is stronger",
  "winner_name": "candidate name",
  "loser_name": "candidate name"
}}
"""


def assay_generation_prompt(config: RobinLiteConfiguration, candidate_text: str) -> str:
    return f"""{build_base_context(config)}

Candidate context:
{candidate_text}

Task: Propose {config.assay_count} validation experiments.

OUTPUT PROTOCOL — emit STRICT JSONL: one JSON object per line, no enclosing
array, no markdown fences, no commentary. Each line must be a complete,
self-contained JSON object that ``json.loads`` can parse. Schema:

{{"strategy_name": "short assay name", "hypothesis_tested": "hypothesis", "system_model": "system/model", "perturbation_readout": "perturbation and readout", "positive_controls": "positive controls", "negative_controls": "negative controls", "expected_result_if_true": "expected result", "alternative_interpretation": "if false or mixed", "priority": "high/medium/low", "replicate_logic": "minimum replicate or sample logic", "reasoning": "why this assay is decisive"}}

Emit exactly {config.assay_count} such lines.
"""


def falcon_assay_detailed_prompt(
    config: RobinLiteConfiguration,
    assay: dict[str, str],
    evidence_block: str,
) -> str:
    """Falcon-style assay deep report grounded in retrieved literature.

    Mirrors Robin's reference output section structure exactly.
    """

    return f"""{build_base_context(config)}

Assay strategy under deep review:
{assay}

=== Retrieved evidence for this assay strategy ===
{evidence_block}
=== End of retrieved evidence ===

Task: Write a Robin/Falcon-style validation-assay deep report.

Strict rules:
- Open the report with the line: ``Hypothesis: <strategy name>``.
- Cite papers inline using their [P1], [P2], ... tags above.
- PMIDs and DOIs you mention MUST come from the retrieved evidence verbatim.
- If a section has no grounded evidence, write "[no retrieved evidence]".
- Write multi-paragraph prose in each section (NOT bullet lists), matching
  Robin's reference density.

Section structure (use these exact headers):
- Hypothesis: <strategy name>
- Assay Overview
- Biomedical Evidence
- Previous Use
- Overall Evaluation

A "References" section will be appended automatically downstream; do NOT
write one yourself.
"""


def assay_detail_prompt(config: RobinLiteConfiguration, assay: dict[str, str]) -> str:
    return f"""{build_base_context(config)}

Assay:
{assay}

Task: Write a detailed Robin-style assay hypothesis report.

Use these sections:
- Assay strategy
- Hypothesis tested
- Experimental system
- Perturbation and readout
- Controls
- Expected result
- Alternative interpretations
- Technical risks
- Decision rule
"""


def assay_pairwise_prompt(
    config: RobinLiteConfiguration,
    assay_a: dict[str, str],
    assay_b: dict[str, str],
) -> str:
    return f"""{build_base_context(config)}

Task: Compare two validation assay strategies and choose the stronger one.

Criteria:
- directness for testing the research goal
- ability to distinguish competing mechanisms
- feasibility
- interpretability
- appropriate controls
- risk of misleading artifacts

Assay A:
{assay_a}

Assay B:
{assay_b}

Return STRICT JSON only:
{{
  "winner": "A or B",
  "analysis": "balanced comparison",
  "reasoning": "why the winner is stronger",
  "winner_name": "assay name",
  "loser_name": "assay name"
}}
"""


def closed_loop_candidate_prompt(
    config: RobinLiteConfiguration,
    feedback: str,
    round_1_candidate_summary: str,
) -> str:
    """Round-2 candidate regeneration prompt that ingests round-1 feedback."""

    return f"""{build_base_context(config)}

Round-1 candidate summary:
{round_1_candidate_summary}

Closed-loop feedback (must drive this round):
{feedback}

Task: Generate {config.candidate_count} REVISED discovery candidates that
incorporate the closed-loop feedback. Candidates may be promoted, demoted,
merged, retired, or wholly new. Each candidate must reference at least one
mechanistic insight or question raised by the feedback. Avoid candidates that
the feedback explicitly contradicts.

OUTPUT PROTOCOL — emit STRICT JSONL: one JSON object per line, no enclosing
array, no markdown fences. Each line must be a complete, self-contained JSON
object. Schema:

{{"candidate": "short name", "candidate_type": "gene/protein/pathway/compound/model/biomarker/etc", "hypothesis": "one falsifiable hypothesis", "reasoning": "why this candidate is plausible after the feedback", "evidence_basis": "known evidence or inference; label uncertainty", "main_risk": "main confounder or failure mode", "decisive_validation": "experiment or analysis that would decide it", "feedback_link": "which feedback insight or question this addresses"}}

Emit exactly {config.candidate_count} such lines.
"""


def closed_loop_assay_prompt(
    config: RobinLiteConfiguration,
    feedback: str,
    candidate_text: str,
    round_1_assay_summary: str,
) -> str:
    """Round-2 assay regeneration prompt that ingests round-1 feedback."""

    return f"""{build_base_context(config)}

Round-1 assay summary:
{round_1_assay_summary}

Round-2 candidate context:
{candidate_text}

Closed-loop feedback (must drive this round):
{feedback}

Task: Propose {config.assay_count} REVISED validation experiments. Drop assays
that the feedback shows would not be informative; add assays that the feedback
explicitly requests; tighten controls where the data exposed a confounder.

OUTPUT PROTOCOL — emit STRICT JSONL: one JSON object per line, no enclosing
array, no markdown fences. Schema:

{{"strategy_name": "short assay name", "hypothesis_tested": "hypothesis", "system_model": "system/model", "perturbation_readout": "perturbation and readout", "positive_controls": "positive controls", "negative_controls": "negative controls", "expected_result_if_true": "expected result", "alternative_interpretation": "if false or mixed", "priority": "high/medium/low", "replicate_logic": "minimum replicate or sample logic", "reasoning": "why this assay is decisive after the feedback", "feedback_link": "which feedback insight or question this addresses"}}

Emit exactly {config.assay_count} such lines.
"""


def experimental_feedback_prompt(
    config: RobinLiteConfiguration,
    framing: str,
    mechanistic_map: str,
    candidates: str,
    candidate_rankings: str,
    assays: str,
    assay_rankings: str,
) -> str:
    return f"""{build_base_context(config)}

Prior model outputs:

## Research framing
{framing}

## Mechanistic map
{mechanistic_map}

## Candidate hypotheses and details
{candidates}

## Candidate pairwise ranking
{candidate_rankings}

## Proposed assays
{assays}

## Assay pairwise ranking
{assay_rankings}

Task: Act as the Finch-like closed-loop experimental feedback agent.

Use the local data analysis context as real experimental feedback. Update the
next round of hypotheses without pretending that Edison, Finch, Crow, Falcon,
or any external agent was called.

Experimental result goal:
{config.experimental_result_goal or "Infer how the provided experimental data should update the next round of hypotheses."}

Include:
- what the experimental data supports
- what the experimental data argues against
- which candidate hypotheses should be promoted, demoted, merged, or retired
- which mechanisms remain viable after the data
- alternative interpretations and technical caveats
- next-round hypotheses, each with a decisive experiment or analysis
- how the next literature/candidate search should change
- a concise decision table

Be strict: if the provided data are only summaries, do not overclaim. If raw
flow cytometry FCS files or raw RNA-seq count matrices are not present, say that
the update is based on user-provided or tabular summaries rather than full raw
reananalysis.
"""


def cross_cycle_reflection_prompt(
    config: RobinLiteConfiguration,
    previous_cycles_summary: str,
    new_data_summary: str,
    cycle_index: int,
) -> str:
    """Wet-experiment cycle reflection: 拿 previous cycles 的闭环反馈+顶级候选 +新数据 → 综合反思。"""

    return f"""{build_base_context(config)}

Cycle {cycle_index} 启动 —— 跨实验周期反思阶段。

研究员刚做完一批湿实验，结果在「新湿实验数据」里。
本 cycle 的任务先做跨 cycle 综合反思，把之前 cycle 的方向跟新数据对齐。

=== Previous cycles 的所有闭环反馈 + 顶级候选名单 ===
{previous_cycles_summary}

=== 新湿实验数据 ===
{new_data_summary}

任务：写一份 1500-2000 词的跨 cycle 综合反思。结构必须包含：

## 已被新数据印证的假设
列出 previous cycles 里 promoted 或 top-ranked 的候选，哪些在新数据里得到了支持。
要具体到「Cycle N 提出 X 候选 → Y 实验设计 → 新数据 Z 印证或部分印证」。

## 已被新数据证伪/弱化的假设
哪些 previous cycles promoted 的候选被新数据否定。要解释 *为什么* 旧推理失败。

## 新数据暴露的、previous cycles 没考虑到的机理
新数据是否提示一些之前候选生成阶段忽略的通路/受体/调控？

## 跨 cycle 候选更新决策表
用 markdown 表格，列：候选名 | previous status | 当前应升级/降级/淘汰/合并/保留 | 理由

## 下一轮 Round 1 应该聚焦的方向
具体到 3-5 条调整建议（不要太抽象），新 Round 1 应该如何与 previous cycles 区别。

严格规则：
- 所有引用 previous cycles 的内容时，标注 "(Cycle N)"
- 新数据的引用用 "(D_{cycle_index})"
- 不要复述 previous cycles 已有的内容；只做交叉对比
"""


def experimental_recommendations_prompt(
    config: RobinLiteConfiguration,
    cycle_index: int,
    ranked_candidates_summary: str,
    ranked_assays_summary: str,
    closed_loop_feedback: str,
) -> str:
    """每个 cycle 结尾产出的「请做这些湿实验」单子，供研究员决定下一批实验。"""

    return f"""{build_base_context(config)}

Cycle {cycle_index} 已经跑完了 Round 1+2 + 闭环反思。
本任务：写一份给研究员的「下一步该做的湿实验清单」。

=== 本 cycle 最终顶级候选（Round 2 后） ===
{ranked_candidates_summary}

=== 本 cycle 最终顶级实验设计（Round 2 后） ===
{ranked_assays_summary}

=== 本 cycle 闭环反思核心结论 ===
{closed_loop_feedback}

任务：写一份 800-1200 词的 "Experimental Recommendations for Cycle {cycle_index + 1} input data" 文档，供研究员据此安排下一波湿实验。结构必须包含：

## 推荐的 3-5 个最具决定性的湿实验
每个实验：
- 实验名（和实验设计 ranking 顶部对齐）
- 测试哪个 candidate / 哪个机理假设
- 期望读出（具体到 readout，例如 "MFI on CD11c"、"log2FC of TFEB targets"）
- 阳性结果意味着什么 / 阴性结果意味着什么
- 建议样本数 + 时间窗
- 关键阴/阳性对照

## 数据格式约定
要让 Cycle {cycle_index + 1} 能直接消费实验结果，建议数据 CSV 列名包含：
（具体推荐 entity / effect_size / p_val / p_adj / group / replicate 等列名）

## 提示研究员的决策点
做完这些实验后，重点看哪些指标。哪些结果会让 Cycle {cycle_index + 1} 走向 A vs B vs C 三个不同分支。

## 估计资源
粗略估算总样本数、试剂、时间窗。

风格：实操、可执行；不写背景介绍；直接告诉研究员"做这个、看那个、然后回来上传"。
"""


def integrated_report_prompt(
    config: RobinLiteConfiguration,
    framing: str,
    literature_strategy: str,
    mechanistic_map: str,
    candidates: str,
    rankings: str,
    assays: str,
    candidate_rankings: str = "",
    assay_rankings: str = "",
    experimental_feedback: str = "",
) -> str:
    return f"""{build_base_context(config)}

Prior section outputs:

## Research framing
{framing}

## Literature strategy
{literature_strategy}

## Mechanistic map
{mechanistic_map}

## Candidates
{candidates}

## Rankings
{rankings}

## Assays
{assays}

## Pairwise candidate rankings
{candidate_rankings or "[not available]"}

## Pairwise assay rankings
{assay_rankings or "[not available]"}

## Closed-loop experimental feedback
{experimental_feedback or "[not available]"}

Task: Write the final integrated scientific discovery report.

Include:
- executive summary
- top ranked hypotheses/candidates
- mechanistic model
- how real experimental data changed the next-round hypotheses
- validation assay plan
- decision tree for follow-up
- near-term execution plan
- limitations and uncertainty
"""
