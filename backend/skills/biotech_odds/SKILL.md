---
name: biotech_odds
description: "Score any ClinicalTrials.gov Phase 2/3 trial or public biotech stock using Finch's trained, drug-disjoint calibrated FDA & trial outcome odds model (0.814 ROC-AUC on completed Phase 3 -> FDA Approval; 0.735 AUC on Phase 2/3 completion) and compare directly against live MarketData.app ATM options implied moves and Kalshi binary contract odds."
metadata:
  emoji: "🧬"
  category: biotech_research
  is_system: true
  auto_on: true
  requires:
    env: []
    bins: []
---

# Biotech Clinical Trial & FDA Outcome Odds Model

Use this skill whenever a user asks about **clinical trial odds, PDUFA / FDA approval probabilities, biotech catalyst pricing, options implied moves around trials, or Kalshi FDA markets**.

## Why this beats generic LLM guessing

Trained on **30,041 resolved industry-sponsored Phase 2/3 trials** from ClinicalTrials.gov v2 + **29,491 openFDA applications** with **0% drug-cluster overlap** across Train/Val/Test:
- **Completed Novel US CDER Phase 3 → FDA Approval (3y):** **ROC-AUC `0.8137`** (vs `0.5494` Phase×TA base rate; bottom 2 quintiles had **0/85 (0.0%)** approvals vs **30/85 (35.3%)** top 2!).
- **Phase 2/3 Trial Completion vs Failure:** **ROC-AUC `0.7352`**, Brier Skill Score **`+17.0%`**, ECE `0.049`.

**Treat this model as your calibrated Bayesian prior**, then layer qualitative primary-source reading from the `biotech_pipeline` skill (Phase 1/2 p-values, FDA review PDFs, AdCom briefing docs, FAERS safety signals) on top!

## Imports & Usage

```python
from skills.finch_api.scripts import (
    get_biotech_model_overview,
    search_biotech_trials,
    score_biotech_trial,
)

# 1. Find active Phase 3 (or Phase 2) trials for a biotech ticker, sponsor, or disease
found = search_biotech_trials(ticker="VKTX", phase="PHASE3", limit=6)
for t in found["trials"]:
    print(t["nct_id"], t["status"], t["brief_title"][:80])

# 2. Score a specific trial + live MarketData.app options straddle & optional Kalshi YES price
res = score_biotech_trial(
    nct_id="NCT07104383",
    ticker="VKTX",
    kalshi_yes_price=0.35,   # optional (0.01..0.99)
    completed=False,          # set True if the Phase 3 trial has already completed and is awaiting PDUFA!
)
print("Primary prob:", res["primary_probability"], "| Target:", res["primary_target"])
print("Predictions:", res["predictions"])
print("Market edge:", res.get("market_edge"))
print("Caveats:", res.get("caveats"))
```

## How to present the answer cleanly

1. **Lead with the calibrated prior vs base rate:** e.g. `P(FDA Approval 5y) = 45.6% vs 37.7% Immunology base rate (+7.9pp lift)` and `P(Trial Completion) = 82.8%`.
2. **Show top quantitative feature drivers** (`top_drivers` from the model) AND **explicit caveats** (e.g., if `caveats` flags an already-approved label expansion or CBER/vaccine scope limit, always surface it!).
3. **Compare against market pricing (`market_edge`):**
   - **Options:** ATM straddle %, IV, risk-neutral implied probability, and parametric expected stock return.
   - **Kalshi:** Model probability vs YES contract price, EV per dollar, preferred side (`YES`/`NO`/`NO_TRADE`), and quarter-Kelly sizing.
4. **Never stop at protocol metadata alone for real money:** Explicitly offer (or immediately run `biotech_pipeline`) to read the actual Phase 1/2 efficacy paper (PubMed), FDA review PDF, or AdCom briefing document to adjust the Bayesian prior.
