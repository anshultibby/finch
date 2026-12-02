"""
Domain feature engineering for ClinicalTrials.gov v2 + openFDA outcome modeling.

Every feature in `build_feature_matrix(..., include_post_completion=False)` is
strictly known at protocol registration / trial start (`t_pred = start_date`)
and audited to exclude post-outcome mutations (`enrollment`, `num_locations`,
`whyStopped`, actual duration, `hasResults`) as well as potential openFDA
matching-observability artifacts (`has_inn_suffix`, `is_code_only`).
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Therapeutic Area Classification Rules (MeSH + Condition text)
# ---------------------------------------------------------------------------

_TA_PATTERNS: dict[str, re.Pattern] = {
    "oncology": re.compile(
        r"\b(cancer|carcinoma|neoplasm|tumor|tumour|melanoma|sarcoma|glioma|"
        r"glioblastoma|neuroblastoma|leukemia|leukaemia|lymphoma|myeloma|"
        r"mesothelioma|adenocarcinoma|malignancy|malignant|metastatic|oncolog|"
        r"myelodysplastic|myeloproliferative|solid tumor|nsclc|sclc|hcc|rcc|crc|aml|cll|all|cml|dlbcl)\b",
        re.IGNORECASE,
    ),
    "rare_orphan": re.compile(
        r"\b(orphan|rare disease|congenital|hereditary|genetic disorder|dystrophy|"
        r"duchenne|spinal muscular atrophy|cystic fibrosis|amyloidosis|hemophilia|"
        r"haemophilia|sickle cell|thalassemia|thalassaemia|fabry|gaucher|pompe|"
        r"hunter syndrome|hurler|mucopolysaccharidosis|lysosomal|huntington|"
        r"amyotrophic lateral sclerosis|\bals\b|pulmonary arterial hypertension|\bpah\b|"
        r"myelofibrosis|polycythemia vera|paroxysmal nocturnal|myasthenia gravis|"
        r"acromegaly|cushing|prader-willi|angelman|rett syndrome|dravet|"
        r"lennox-gastaut|friedreich|wilson disease|phenylketonuria|urea cycle|"
        r"alpha-1 antitrypsin|angioedema|epidermolysis bullosa|retinitis pigmentosa|"
        r"achondroplasia|hypophosphatasia|idiopathic pulmonary fibrosis|wilson's|"
        r"neuromyelitis optica|chronic inflammatory demyelinating|cidp|stiff person|"
        r"transthyretin|attr|alport|iga nephropathy|c3 glomerulopathy|biliary cholangitis)\b",
        re.IGNORECASE,
    ),
    "cns_neuro": re.compile(
        r"\b(alzheimer|parkinson|dementia|schizophrenia|bipolar|depression|"
        r"depressive|anxiety|epilepsy|seizure|migraine|headache|multiple sclerosis|"
        r"stroke|neuropathy|neuropathic|pain|autism|adhd|insomnia|narcolepsy|"
        r"sleep|psychiatric|psychosis|nervous system|neurolog|central nervous|"
        r"brain|spinal cord|ataxia|tremor|dyskinesia|tardive|tourette|ptsd|"
        r"substance use|opioid|alcohol use|addiction|cognitive)\b",
        re.IGNORECASE,
    ),
    "immunology": re.compile(
        r"\b(rheumatoid|psoriasis|psoriatic|lupus|sle\b|crohn|ulcerative colitis|"
        r"inflammatory bowel|\bibd\b|atopic dermatitis|eczema|autoimmune|"
        r"ankylosing spondylitis|spondyloarthritis|sjogren|scleroderma|"
        r"systemic sclerosis|vasculitis|transplant|graft-versus-host|gvhd|"
        r"rejection|uveitis|alopecia areata|vitiligo|hidradenitis|urticaria|"
        r"eosinophilic|celiac|myositis|dermatomyositis|polymyalgia|giant cell arteritis)\b",
        re.IGNORECASE,
    ),
    "metabolic_cardio": re.compile(
        r"\b(diabetes|diabetic|obesity|obese|overweight|weight loss|weight management|"
        r"hyperlipidemia|hypercholesterolemia|dyslipidemia|nash\b|mash\b|steatohepatitis|"
        r"fatty liver|metabolic|heart failure|hypertension|cardiovascular|"
        r"coronary|myocardial|angina|atrial fibrillation|arrhythmia|thrombosis|"
        r"thromboembolism|venous|atherosclerosis|cardiomyopathy|chronic kidney|"
        r"\bckd\b|renal|nephropathy|gout|hyperuricemia|osteoporosis|thyroid|"
        r"endocrine|hyperkalemia|hyponatremia|anemia of chronic)\b",
        re.IGNORECASE,
    ),
    "infectious": re.compile(
        r"\b(hiv\b|aids\b|hepatitis|hbv\b|hcv\b|bacterial|viral|fungal|"
        r"infection|infectious|influenza|rsv\b|respiratory syncytial|tuberculosis|"
        r"malaria|sepsis|pneumonia|bacteremia|clostridium|c\. difficile|mrsa|"
        r"staphylococcus|pseudomonas|candida|aspergill|herpes|cytomegalovirus|"
        r"\bcmv\b|epstein-barr|covid|sars-cov|ebola|dengue|zika|gonorrhea|"
        r"chlamydia|urinary tract infection|uti\b|skin and soft tissue)\b",
        re.IGNORECASE,
    ),
    "ophthalmology": re.compile(
        r"\b(macular degeneration|\bamd\b|glaucoma|retinopathy|retinal|"
        r"macular edema|uveitis|dry eye|conjunctivitis|keratitis|cataract|"
        r"ophthalm|ocular|eye disease|myopia|presbyopia|blepharitis|corneal|"
        r"optic neuritis|geographic atrophy)\b",
        re.IGNORECASE,
    ),
    "respiratory": re.compile(
        r"\b(asthma|copd\b|chronic obstructive pulmonary|pulmonary fibrosis|"
        r"bronchitis|bronchiectasis|emphysema|interstitial lung|rhinitis|"
        r"sinusitis|rhinosinusitis|nasal polyps|cough|respiratory|cystic fibrosis|"
        r"acute respiratory distress|ards\b|lung disease)\b",
        re.IGNORECASE,
    ),
    "hematology": re.compile(
        r"\b(anemia|anaemia|thrombocytopenia|hemophilia|haemophilia|sickle cell|"
        r"thalassemia|leukemia|lymphoma|myeloma|myelodysplastic|myelofibrosis|"
        r"coagulation|bleeding|von willebrand|neutropenia|polycythemia|"
        r"hematolog|haematolog|blood disorder|pnh\b|itp\b|ttp\b)\b",
        re.IGNORECASE,
    ),
    "dermatology": re.compile(
        r"\b(psoriasis|atopic dermatitis|eczema|acne|rosacea|alopecia|vitiligo|"
        r"hidradenitis|urticaria|pruritus|prurigo|dermatitis|skin disease|"
        r"lichen planus|pemphigus|pemphigoid|ichthyosis|onychomycosis|keloid)\b",
        re.IGNORECASE,
    ),
}

# Priority order for assigning a single primary therapeutic area label
_TA_PRIORITY = [
    "oncology",
    "rare_orphan",
    "cns_neuro",
    "immunology",
    "metabolic_cardio",
    "infectious",
    "ophthalmology",
    "respiratory",
    "hematology",
    "dermatology",
]

# Endpoint classification regexes (known from protocol primaryOutcomes)
_EP_OS_RE = re.compile(r"\b(overall survival|\bos\b|all-cause mortality|mortality rate|time to death)\b", re.I)
_EP_PFS_RE = re.compile(
    r"\b(progression[- ]free survival|\bpfs\b|disease[- ]free survival|\bdfs\b|"
    r"event[- ]free survival|\befs\b|recurrence[- ]free|relapse[- ]free|metastasis[- ]free)\b",
    re.I,
)
_EP_ORR_RE = re.compile(
    r"\b(objective response|overall response|\borr\b|complete response|complete remission|"
    r"pathologic complete|\bpcr\b|acr\s*20|acr\s*50|pasi\s*75|pasi\s*90|easi\s*75|"
    r"clinical remission|clinical response|responder rate|proportion of (?:patients|subjects|participants) achieving)\b",
    re.I,
)
_EP_BIOMARKER_RE = re.compile(
    r"\b(hba1c|a1c\b|ldl[- ]?c|cholesterol|triglyceride|viral load|hiv[- ]?1 rna|hcv rna|"
    r"svr12|biomarker|titer|antibody|immunogenicity|seroprotection|seroconversion|"
    r"minimal residual disease|\bmrd\b|ctdna|amyloid|fev1|fvc\b|blood pressure|"
    r"egfr|proteinuria|upcr|bone mineral density|bmd\b|liver fat|fibrosis|hemoglobin|"
    r"platelet count|neutrophil|ferritin|uric acid|potassium|bilirubin)\b",
    re.I,
)
_EP_SAFETY_PK_RE = re.compile(
    r"\b(adverse event|treatment[- ]emergent|teae|safety|tolerability|dose[- ]limiting|"
    r"\bdlt\b|toxicity|maximum tolerated|pharmacokinetic|\bpk\b|cmax|auc0|bioequivalence)\b",
    re.I,
)
_EP_SYMPTOM_PRO_RE = re.compile(
    r"\b(score|scale|questionnaire|index|pain|\bvas\b|\bnrs\b|ham[- ]?d|madrs|panss|"
    r"adas[- ]?cog|cdr[- ]?sb|mmse|updrs|edss|quality of life|\bqol\b|diary|symptom|"
    r"pruritus|itch|migraine days|seizure frequency|walk test|6mwt|iga score)\b",
    re.I,
)
_EP_CHANGE_RE = re.compile(r"\b(change from baseline|percent change|mean change|reduction from baseline)\b", re.I)
_EP_TTE_RE = re.compile(r"\b(time to|survival|hazard|relapse|exacerbation|mace|hospitalization)\b", re.I)

# Eligibility & title protocol cues
_BIOMARKER_ELIG_RE = re.compile(
    r"\b(mutation|mutant|biomarker|positive for|overexpression|amplification|"
    r"her2|pd-l1|egfr|alk\b|ros1|brca|kras|braf|flt3|idh1|idh2|ntrk|met exon|"
    r"fgfr|pik3ca|msi-h|dmmr|genetically confirmed|genotype|pathogenic variant|"
    r"deletion|translocation|cd19|cd20|bcma|hla-|karyotype|fish confirmed)\b",
    re.I,
)
_REFRACTORY_RE = re.compile(
    r"\b(refractory|relapsed|recurrent|metastatic|unresectable|stage iv|stage iii|"
    r"prior lines|failed prior|inadequate response|intolerant to|previously treated|advanced)\b",
    re.I,
)
_FIRST_LINE_RE = re.compile(
    r"\b(treatment[- ]naive|previously untreated|first[- ]line|1st[- ]line|\b1l\b|newly diagnosed)\b",
    re.I,
)
_BIOSIMILAR_RE = re.compile(r"\b(biosimilar|bioequivalen|comparative study of .* with|pk/pd similarity)\b", re.I)
_EXTENSION_RE = re.compile(r"\b(extension|rollover|long[- ]term follow[- ]up|open[- ]label extension|\bole\b|continuation study)\b", re.I)
_ADAPTIVE_RE = re.compile(r"\b(adaptive|seamless|basket|umbrella|platform trial|master protocol)\b", re.I)
_DOSE_FINDING_RE = re.compile(r"\b(dose[- ]finding|dose[- ]ranging|dose[- ]escalation|dose selection)\b", re.I)

_MASKING_LEVEL = {
    "NONE": 0,
    "SINGLE": 1,
    "DOUBLE": 2,
    "TRIPLE": 3,
    "QUADRUPLE": 4,
}


def parse_age_years(age_str: str | None) -> float:
    """Parse ClinicalTrials.gov age string like '18 Years' or '6 Months' into years."""
    if not age_str or not isinstance(age_str, str):
        return np.nan
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(year|month|week|day|hour)", age_str.strip(), re.I)
    if not m:
        return np.nan
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("year"):
        return val
    if unit.startswith("month"):
        return val / 12.0
    if unit.startswith("week"):
        return val / 52.0
    if unit.startswith("day"):
        return val / 365.0
    if unit.startswith("hour"):
        return val / 8760.0
    return np.nan


def parse_timeframe_months(timeframes: list[str] | Any) -> float:
    """Parse protocol PrimaryOutcomeTimeFrame list into median/first duration in months."""
    if timeframes is None or len(timeframes) == 0:
        return np.nan
    text = " ".join(str(t) for t in timeframes if t)
    if not text:
        return np.nan
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*(year|yr|month|mo|week|wk|day)s?\b", text, re.I)
    if not matches:
        return np.nan
    months = []
    for num_s, unit in matches:
        val = float(num_s)
        u = unit.lower()
        if u.startswith("y"):
            months.append(val * 12.0)
        elif u.startswith("m"):
            months.append(val)
        elif u.startswith("w"):
            months.append(val / 4.345)
        elif u.startswith("d"):
            months.append(val / 30.44)
    if not months:
        return np.nan
    # Take the max reported timeframe in the primary endpoint (e.g., "baseline to week 52" -> 52 weeks)
    return float(np.clip(max(months), 0.03, 120.0))


def assign_therapeutic_area(conditions: Any, cond_meshes: Any, cond_ancestors: Any) -> tuple[str, dict[str, int]]:
    """Classify a trial's therapeutic area indicators & primary therapeutic area."""
    parts = []
    for seq in (conditions, cond_meshes, cond_ancestors):
        if seq is not None:
            parts.extend(str(x) for x in seq if x)
    blob = " | ".join(parts)

    flags = {ta: int(bool(pat.search(blob))) for ta, pat in _TA_PATTERNS.items()}
    primary = "other"
    for ta in _TA_PRIORITY:
        if flags[ta]:
            primary = ta
            break
    return primary, flags


def _as_list(val: Any) -> list:
    if val is None:
        return []
    if isinstance(val, np.ndarray):
        return val.tolist()
    if isinstance(val, (list, tuple, set)):
        return list(val)
    return []


def extract_features_for_row(row: dict[str, Any], include_post_completion: bool = False) -> dict[str, Any]:
    """Extract all leakage-free protocol + causal history features for a single trial record."""
    conditions = _as_list(row.get("conditions"))
    cond_meshes = _as_list(row.get("cond_meshes"))
    cond_ancestors = _as_list(row.get("cond_ancestors"))
    primary_ta, ta_flags = assign_therapeutic_area(conditions, cond_meshes, cond_ancestors)

    brief_title = str(row.get("brief_title") or "")
    prim_measures = _as_list(row.get("primary_outcome_measures"))
    prim_text = " ".join(str(x) for x in prim_measures if x)
    prim_tfs = _as_list(row.get("primary_outcome_timeframes"))
    tf_months = parse_timeframe_months(prim_tfs)

    elig = str(row.get("eligibility_criteria") or "")
    elig_and_title = brief_title + " " + elig

    min_age = parse_age_years(row.get("min_age"))
    max_age = parse_age_years(row.get("max_age"))

    phase = str(row.get("phase") or "OTHER")
    alloc = str(row.get("allocation") or "UNKNOWN")
    imodel = str(row.get("intervention_model") or "UNKNOWN")
    masking = str(row.get("masking") or "UNKNOWN")
    purpose = str(row.get("primary_purpose") or "UNKNOWN")
    sex = str(row.get("sex") or "ALL")

    has_dmc = row.get("has_dmc")
    is_fda_reg = row.get("is_fda_regulated_drug")

    sp_started = float(row.get("sponsor_prior_p23_started") or 0)
    sp_resolved = float(row.get("sponsor_prior_p23_resolved") or 0)
    sp_p3_res = float(row.get("sponsor_prior_p3_resolved") or 0)
    sp_fda_ap = float(row.get("sponsor_prior_fda_approvals") or 0)
    sp_comp_rate = float(row.get("sponsor_prior_completion_rate") if row.get("sponsor_prior_completion_rate") is not None else 0.72)

    dr_started = float(row.get("drug_prior_p23_started") or 0)
    dr_comp = float(row.get("drug_prior_p23_completed") or 0)

    num_arms = float(row.get("num_arms") or 0)
    num_exp_arms = float(row.get("num_exp_arms") or 0)
    num_db_intr = float(row.get("num_drug_bio_interventions") or 0)
    num_exp_drugs = float(row.get("num_exp_drugs") or 0)
    num_prim = float(row.get("num_primary_outcomes") or 0)
    num_sec = float(row.get("num_secondary_outcomes") or 0)
    num_collabs = float(row.get("num_collaborators") or 0)

    cond_blob = " ".join(str(x) for x in conditions)

    feats: dict[str, Any] = {
        # Categorical metadata (kept for groupby / reporting, encoded cleanly in pipeline)
        "primary_ta": primary_ta,
        # Phase indicators
        "is_phase3": int(phase == "PHASE3"),
        "is_phase2_phase3": int(phase == "PHASE2_PHASE3"),
        # Design & masking
        "is_randomized": int(alloc == "RANDOMIZED"),
        "is_non_randomized": int(alloc == "NON_RANDOMIZED"),
        "model_parallel": int(imodel == "PARALLEL"),
        "model_single_group": int(imodel == "SINGLE_GROUP"),
        "model_crossover": int(imodel == "CROSSOVER"),
        "masking_level": _MASKING_LEVEL.get(masking, -1),
        "is_open_label": int(masking == "NONE"),
        "is_double_plus_blind": int(_MASKING_LEVEL.get(masking, -1) >= 2),
        "purpose_treatment": int(purpose == "TREATMENT"),
        "purpose_prevention": int(purpose == "PREVENTION"),
        # Arms & comparators
        "num_arms": num_arms,
        "num_exp_arms": num_exp_arms,
        "has_placebo_arm": int(bool(row.get("has_placebo_arm"))),
        "has_active_comparator_arm": int(bool(row.get("has_active_comparator_arm"))),
        "is_single_arm": int(num_arms <= 1),
        # Oversight & US regulatory footprint
        "has_dmc_true": int(has_dmc is True),
        "has_dmc_missing": int(has_dmc is None or pd.isna(has_dmc)),
        "is_fda_reg_true": int(is_fda_reg is True),
        "is_fda_reg_missing": int(is_fda_reg is None or pd.isna(is_fda_reg)),
        "has_us_site": int(bool(row.get("has_us_site"))),
        # Intervention modality (no INN-name observability bias)
        "has_biological": int(bool(row.get("has_biological"))),
        "has_small_mol_drug": int(bool(row.get("has_small_mol_drug"))),
        "is_combination_therapy": int(num_db_intr >= 2),
        "num_exp_drugs": num_exp_drugs,
        "num_drug_bio_interventions": num_db_intr,
        "is_vaccine": int(bool(row.get("is_vaccine"))),
        # Title / protocol structural cues
        "title_is_biosimilar": int(bool(_BIOSIMILAR_RE.search(brief_title))),
        "title_is_extension": int(bool(_EXTENSION_RE.search(brief_title))),
        "title_is_adaptive": int(bool(_ADAPTIVE_RE.search(brief_title))),
        "title_is_dose_finding": int(bool(_DOSE_FINDING_RE.search(brief_title))),
        # Therapeutic area multi-label flags
        "num_conditions": float(len(conditions)),
        "ta_oncology": ta_flags["oncology"],
        "ta_rare_orphan": ta_flags["rare_orphan"],
        "ta_cns_neuro": ta_flags["cns_neuro"],
        "ta_immunology": ta_flags["immunology"],
        "ta_metabolic_cardio": ta_flags["metabolic_cardio"],
        "ta_infectious": ta_flags["infectious"],
        "ta_ophthalmology": ta_flags["ophthalmology"],
        "ta_respiratory": ta_flags["respiratory"],
        "ta_hematology": ta_flags["hematology"],
        "ta_dermatology": ta_flags["dermatology"],
        "is_solid_tumor": int(bool(ta_flags["oncology"] and not ta_flags["hematology"])),
        "is_heme_malignancy": int(bool(ta_flags["oncology"] and ta_flags["hematology"])),
        # Primary & secondary endpoints
        "num_primary_outcomes": num_prim,
        "log_num_secondary_outcomes": float(np.log1p(max(0.0, num_sec))),
        "ep_overall_survival": int(bool(_EP_OS_RE.search(prim_text))),
        "ep_pfs_dfs_efs": int(bool(_EP_PFS_RE.search(prim_text))),
        "ep_response_rate": int(bool(_EP_ORR_RE.search(prim_text))),
        "ep_biomarker_surrogate": int(bool(_EP_BIOMARKER_RE.search(prim_text))),
        "ep_safety_pk_pd": int(bool(_EP_SAFETY_PK_RE.search(prim_text))),
        "ep_symptom_pro_scale": int(bool(_EP_SYMPTOM_PRO_RE.search(prim_text))),
        "ep_change_from_baseline": int(bool(_EP_CHANGE_RE.search(prim_text))),
        "ep_time_to_event": int(bool(_EP_TTE_RE.search(prim_text))),
        "log_primary_timeframe_months": float(np.log1p(tf_months)) if not np.isnan(tf_months) else np.nan,
        "has_primary_timeframe": int(not np.isnan(tf_months)),
        # Eligibility & patient selection
        "log_elig_char_len": float(np.log1p(len(elig))),
        "log_elig_num_lines": float(np.log1p(elig.count("\n") + (1 if elig else 0))),
        "elig_biomarker_selected": int(bool(_BIOMARKER_ELIG_RE.search(elig_and_title))),
        "elig_refractory_relapsed": int(bool(_REFRACTORY_RE.search(elig_and_title + " " + cond_blob))),
        "elig_first_line": int(bool(_FIRST_LINE_RE.search(elig_and_title))),
        "min_age_years": min_age,
        "max_age_years": max_age,
        "has_max_age_cap": int(not np.isnan(max_age)),
        "is_pediatric_eligible": int((not np.isnan(min_age)) and (min_age < 18.0)),
        "is_elderly_focused": int((not np.isnan(min_age)) and (min_age >= 50.0)),
        "sex_all": int(sex == "ALL"),
        "sex_female_only": int(sex == "FEMALE"),
        "sex_male_only": int(sex == "MALE"),
        "healthy_volunteers": int(bool(row.get("healthy_volunteers"))),
        # Strictly causal sponsor & collaborator features (< start_date)
        "log_sponsor_prior_p23_started": float(np.log1p(sp_started)),
        "log_sponsor_prior_p23_resolved": float(np.log1p(sp_resolved)),
        "sponsor_prior_completion_rate": sp_comp_rate,
        "log_sponsor_prior_p3_resolved": float(np.log1p(sp_p3_res)),
        "log_sponsor_prior_fda_approvals": float(np.log1p(sp_fda_ap)),
        "sponsor_has_prior_fda_approval": int(sp_fda_ap >= 1),
        "is_big_pharma": int((sp_fda_ap >= 5) or (sp_started >= 25)),
        "num_collaborators": num_collabs,
        "has_academic_collab": int(bool(row.get("has_academic_collab"))),
        "has_industry_collab": int(bool(row.get("has_industry_collab"))),
        # Strictly causal prior drug experience (< start_date)
        "log_drug_prior_p23_started": float(np.log1p(dr_started)),
        "log_drug_prior_p23_completed": float(np.log1p(dr_comp)),
        "drug_has_prior_completed_p23": int(dr_comp >= 1),
        "drug_already_approved_at_start": int(bool(row.get("drug_already_approved_at_start"))),
    }

    if include_post_completion:
        # ONLY valid when predicting AFTER trial completion (e.g. completed Phase 3 -> pending FDA)
        enr = row.get("enrollment")
        enr_val = float(enr) if (enr is not None and not pd.isna(enr) and float(enr) >= 0) else np.nan
        feats["log_completed_enrollment"] = float(np.log1p(enr_val)) if not np.isnan(enr_val) else np.nan
        nloc = row.get("num_locations")
        feats["log_completed_locations"] = float(np.log1p(float(nloc))) if (nloc is not None and not pd.isna(nloc)) else np.nan
        ncnt = row.get("num_countries")
        feats["log_completed_countries"] = float(np.log1p(float(ncnt))) if (ncnt is not None and not pd.isna(ncnt)) else np.nan

    return feats


def build_feature_matrix(
    df: pd.DataFrame,
    *,
    include_post_completion: bool = False,
    drop_cols: list[str] | None = None,
) -> tuple[pd.DataFrame, pd.Series]:
    """
    Build the numeric feature DataFrame X and primary therapeutic area Series
    for a dataframe of parsed clinical trial records.
    """
    rows = df.to_dict(orient="records")
    feat_dicts = [extract_features_for_row(r, include_post_completion=include_post_completion) for r in rows]
    X_full = pd.DataFrame(feat_dicts, index=df.index)
    primary_ta = X_full.pop("primary_ta")
    if drop_cols:
        X_full = X_full.drop(columns=[c for c in drop_cols if c in X_full.columns])
    return X_full, primary_ta
