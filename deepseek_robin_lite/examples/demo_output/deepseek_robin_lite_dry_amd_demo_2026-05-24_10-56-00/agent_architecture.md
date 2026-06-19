# DeepSeek Robin-lite Three-Agent Closed Loop

This run approximates Robin's multi-agent experimental loop with three local roles.

| Robin role | Original capability | DeepSeek Robin-lite approximation | Evidence boundary |
|---|---|---|---|
| Crow/Falcon-like literature and candidate agent | Literature search, candidate generation, detailed reports | DeepSeek generates search plans and hypotheses using local evidence plus Crossref source tables | Crossref proves records/DOIs exist; claims still need user review |
| Finch-like experimental data agent | Edison-backed analysis of flow cytometry, RNA-seq, and other experimental data | Local tabular summaries detect RNA-seq/flow/screen-like results and identify high-signal rows, effect directions, and statistical columns | Raw FCS/count-matrix reanalysis is not claimed unless the user provides processed tables |
| Closed-loop hypothesis update agent | Use experimental results to update the next round of hypotheses | DeepSeek receives candidate rankings, assay plans, and local experimental summaries, then promotes/demotes/retire hypotheses and proposes next experiments | Updates are constrained by the provided data summaries and local evidence |

The point is not to pretend Edison exists locally. The point is to preserve the scientific loop:

1. Search and synthesize literature leads.
2. Generate and rank hypotheses.
3. Analyze real experimental result tables.
4. Feed those results back into the next round of hypotheses and assays.
