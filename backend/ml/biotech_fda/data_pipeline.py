"""
Historical ClinicalTrials.gov v2 + openFDA drugsfda data pipeline.

Fetches, caches, normalizes, and cross-matches industry-sponsored Phase 2/3
interventional drug/biologic clinical trials against the complete openFDA
NDA/BLA approval registry and Phase 2 -> Phase 3 progression records.

Strict zero-leakage design:
- Experimental drugs are isolated from active comparators, placebos, and
  background standard-of-care therapies using arm-group linkage.
- All drug approvals are timestamped by earliest ORIG NDA/BLA approval date so
  already-approved drugs (label expansions) are distinguished from novel
  investigational candidates at trial start.
- All sponsor and drug historical features are computed strictly causally
  (only using events strictly prior to each trial's prediction date).
"""

from __future__ import annotations

import gzip
import json
import re
import time
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

from . import CACHE_DIR

CTGOV_BASE = "https://clinicaltrials.gov/api/v2/studies"
OPENFDA_ZIP_URL = "https://download.open.fda.gov/drug/drugsfda/drug-drugsfda-0001-of-0001.json.zip"

# Selective fields from ClinicalTrials.gov v2 (fast bulk pagination, ~1s per 1000 studies)
CTGOV_FIELDS = ",".join([
    "NCTId",
    "BriefTitle",
    "OfficialTitle",
    "OverallStatus",
    "WhyStopped",
    "StartDate",
    "PrimaryCompletionDate",
    "CompletionDate",
    "StudyFirstPostDate",
    "LeadSponsorName",
    "LeadSponsorClass",
    "CollaboratorName",
    "CollaboratorClass",
    "Phase",
    "StudyType",
    "DesignAllocation",
    "DesignInterventionModel",
    "DesignMasking",
    "DesignPrimaryPurpose",
    "EnrollmentCount",
    "EnrollmentType",
    "ArmGroupType",
    "ArmGroupLabel",
    "InterventionType",
    "InterventionName",
    "InterventionOtherName",
    "InterventionArmGroupLabel",
    "InterventionDescription",
    "Condition",
    "PrimaryOutcomeMeasure",
    "PrimaryOutcomeTimeFrame",
    "SecondaryOutcomeMeasure",
    "EligibilityCriteria",
    "MinimumAge",
    "MaximumAge",
    "Sex",
    "HealthyVolunteers",
    "OversightHasDMC",
    "IsFDARegulatedDrug",
    "LocationCountry",
    "LocationFacility",
    "ConditionMeshTerm",
    "ConditionAncestorTerm",
    "InterventionMeshTerm",
    "InterventionAncestorTerm",
])

# Common salt / formulation / route suffixes stripped for canonical drug matching
_SALT_WORDS = {
    "hydrochloride", "hcl", "sodium", "potassium", "calcium", "magnesium",
    "mesylate", "mesilate", "tartrate", "phosphate", "acetate", "sulfate",
    "sulphate", "maleate", "fumarate", "citrate", "succinate", "besylate",
    "besilate", "tosylate", "tosilate", "bromide", "chloride", "disodium",
    "monohydrate", "dihydrate", "trihydrate", "hydrate", "anhydrous",
    "malate", "lactate", "gluconate", "benzoate", "propionate", "valerate",
    "palmitate", "stearate", "oleate", "nitrate", "carbonate", "bicarbonate",
    "tromethamine", "meglumine", "choline", "ethanolamine", "diethanolamine",
    "hemifumarate", "hemisulfate", "diphosphate", "dihydrochloride",
    "triflate", "esylate", "isethionate", "pamoate", "xinafoate", "furoate",
    "dipropionate", "acetonide", "butanoate", "butyrate", "caproate",
    "decanoate", "enanthate", "undecanoate", "cypionate", "hexanoate",
    "injection", "injectable", "intravenous", "iv", "subcutaneous", "sc",
    "oral", "tablet", "tablets", "capsule", "capsules", "solution",
    "suspension", "cream", "ointment", "gel", "patch", "spray", "inhalation",
    "infusion", "ophthalmic", "topical", "nasal", "powder", "lyophilized",
    "extended", "release", "delayed", "er", "xr", "sr", "cr", "dr", "ir",
    "hcl", "na", "k", "mg", "mcg", "ug", "ml", "iu", "units", "unit",
    "formulation", "monotherapy", "therapy", "treatment", "drug", "placebo",
    "matching", "active", "comparator", "control", "background", "standard",
    "care", "soc", "dose", "low", "high", "medium", "fixed", "combination",
    "combo", "kit", "vial", "syringe", "prefilled", "autoinjector",
}

_PLACEBO_PATTERNS = re.compile(
    r"\b(placebo|sham|vehicle|saline|normal saline|0\.9%\s*nacl|dextrose|"
    r"water for injection|no intervention|best supportive care|standard of care|"
    r"observation only|usual care|control group|empty capsule|diluent|sugar pill)\b",
    re.IGNORECASE,
)

# Sponsor legal suffixes stripped for sponsor normalization
_SPONSOR_SUFFIXES = re.compile(
    r"\b(inc\.?|incorporated|corp\.?|corporation|ltd\.?|limited|llc\.?|l\.l\.c\.?|"
    r"plc\.?|p\.l\.c\.?|ag|gmbh|s\.a\.?|sa|s\.a\.s\.?|sas|n\.v\.?|nv|b\.v\.?|bv|"
    r"co\.?|company|holdings?|group|pharmaceuticals?|pharma|therapeutics?|"
    r"biosciences?|biopharmaceuticals?|biopharma|biotech|biotechnology|"
    r"laboratories|labs?|international|usa|us|u\.s\.|global|healthcare|"
    r"medicines?|medical|sciences?|research|development|services|"
    r"a subsidiary of .*|an? .* company)\b",
    re.IGNORECASE,
)

# Canonical big-pharma / sponsor aliases so CT.gov and openFDA align cleanly
_SPONSOR_ALIASES = {
    "glaxosmithkline": "gsk",
    "glaxo smithkline": "gsk",
    "smithkline beecham": "gsk",
    "hoffmann la roche": "roche",
    "f hoffmann la roche": "roche",
    "genentech": "roche",
    "merck sharp dohme": "merck",
    "merck sharp and dohme": "merck",
    "msd": "merck",
    "bristol myers squibb": "bristol myers squibb",
    "celgene": "bristol myers squibb",
    "janssen": "johnson johnson",
    "janssen cilag": "johnson johnson",
    "janssen research": "johnson johnson",
    "janssen biotech": "johnson johnson",
    "johnson and johnson": "johnson johnson",
    "eli lilly and": "eli lilly",
    "lilly": "eli lilly",
    "sanofi aventis": "sanofi",
    "sanofi pasteur": "sanofi",
    "genzyme": "sanofi",
    "boehringer ingelheim": "boehringer ingelheim",
    "novartis": "novartis",
    "sandoz": "novartis",
    "pfizer": "pfizer",
    "wyeth": "pfizer",
    "hospira": "pfizer",
    "seagen": "pfizer",
    "astrazeneca": "astrazeneca",
    "medimmune": "astrazeneca",
    "alexion": "astrazeneca",
    "abbvie": "abbvie",
    "allergan": "abbvie",
    "abbott": "abbott",
    "takeda": "takeda",
    "shire": "takeda",
    "millennium": "takeda",
    "amgen": "amgen",
    "horizon": "amgen",
    "gilead": "gilead",
    "kite": "gilead",
    "biogen": "biogen",
    "biogen idec": "biogen",
    "regeneron": "regeneron",
    "vertex": "vertex",
    "moderna": "moderna",
    "biontech": "biontech",
    "novo nordisk": "novo nordisk",
    "bayer": "bayer",
    "bayer schering": "bayer",
    "astellas": "astellas",
    "daiichi sankyo": "daiichi sankyo",
    "eisai": "eisai",
    "otsuka": "otsuka",
    "chugai": "roche",
    "ucb": "ucb",
    "teva": "teva",
    "lundbeck": "lundbeck",
    "h lundbeck": "lundbeck",
    "servier": "servier",
    "ipsen": "ipsen",
    "incyte": "incyte",
    "alnylam": "alnylam",
    "ionis": "ionis",
    "biomarin": "biomarin",
    "jazz": "jazz",
    "neurocrine": "neurocrine",
    "exelixis": "exelixis",
    "beigene": "beigene",
    "beone": "beigene",
    "csl behring": "csl",
    "grifols": "grifols",
    "ferring": "ferring",
    "galderma": "galderma",
    "alkermes": "alkermes",
    "sarepta": "sarepta",
    "blueprint": "blueprint",
    "argenx": "argenx",
    "ascendis": "ascendis",
    "ultragenyx": "ultragenyx",
}


def parse_ct_date(date_str: str | None) -> pd.Timestamp:
    """Parse YYYY-MM-DD or YYYY-MM date strings from ClinicalTrials.gov / openFDA."""
    if not date_str or not isinstance(date_str, str):
        return pd.NaT
    s = date_str.strip()
    if not s:
        return pd.NaT
    # openFDA format YYYYMMDD
    if len(s) == 8 and s.isdigit():
        try:
            return pd.Timestamp(datetime.strptime(s, "%Y%m%d"))
        except ValueError:
            return pd.NaT
    # CT.gov YYYY-MM-DD or YYYY-MM
    if len(s) == 7 and s[4] == "-":
        s = s + "-15"
    elif len(s) == 4 and s.isdigit():
        s = s + "-07-01"
    try:
        return pd.Timestamp(s)
    except Exception:
        return pd.NaT


def normalize_sponsor(name: str | None) -> str:
    """Normalize sponsor company names across ClinicalTrials.gov and openFDA."""
    if not name or not isinstance(name, str):
        return "unknown"
    s = name.lower().strip()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = _SPONSOR_SUFFIXES.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        # fallback to alphanumeric lowercase if everything got stripped
        s = re.sub(r"[^a-z0-9\s]", " ", name.lower()).strip()
        s = re.sub(r"\s+", " ", s)
    # Check exact alias or prefix match for known pharma conglomerates
    if s in _SPONSOR_ALIASES:
        return _SPONSOR_ALIASES[s]
    for prefix, canonical in _SPONSOR_ALIASES.items():
        if s.startswith(prefix + " ") or s == prefix:
            return canonical
    return s


def normalize_drug_name(name: str | None) -> str:
    """Normalize a drug/biologic name to a canonical token string for cross-matching."""
    if not name or not isinstance(name, str):
        return ""
    s = name.lower().strip()
    # Drop trademark / copyright symbols
    s = s.replace("®", " ").replace("™", " ").replace("©", " ")
    # Remove dosage expressions like "100 mg", "5 mg/kg", "0.5%", "200mg/ml"
    s = re.sub(
        r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|ug|µg|g|kg|ml|l|iu|u|%|mm|mmol|meq|bq|mbq)"
        r"(?:/(?:kg|m2|ml|day|d|wk|week|h|hr))?\b",
        " ",
        s,
    )
    # Remove parentheticals only if there's meaningful text outside them
    without_parens = re.sub(r"\([^)]*\)", " ", s).strip()
    if len(without_parens) >= 3:
        s = without_parens
    # Preserve spaced investigational compound codes: "ALKS 3831" -> "alks-3831", "PF 07321332" -> "pf-07321332"
    s = re.sub(r"\b([a-z]{2,6})\s+(\d{2,8}[a-z]?)\b", r"\1-\2", s)
    # Keep alphanumeric and hyphens for investigational codes
    s = re.sub(r"[^a-z0-9\-\s]", " ", s)
    tokens = []
    for tok in s.split():
        tok_clean = tok.strip("-")
        if not tok_clean:
            continue
        if tok_clean in _SALT_WORDS:
            continue
        # Skip standalone numbers only if not attached to a compound code
        if tok_clean.isdigit():
            continue
        tokens.append(tok_clean)
    norm = " ".join(tokens).strip()
    if len(norm) < 3:
        return ""
    return norm


def extract_drug_aliases(name: str | None) -> set[str]:
    """Extract canonical drug keys from a single name string (handles parens & code names)."""
    if not name or not isinstance(name, str):
        return set()
    if _PLACEBO_PATTERNS.search(name):
        return set()
    aliases = set()
    # Full normalized name
    main = normalize_drug_name(name)
    if main and not _PLACEBO_PATTERNS.search(main):
        aliases.add(main)
        # Compact code-name form without hyphens/spaces if it looks like an alphanumeric code (e.g. MK-3475 -> mk3475)
        if re.match(r"^[a-z]{1,6}[\-\s]?\d{2,8}[a-z]?$", main):
            aliases.add(re.sub(r"[\-\s]", "", main))
        # Also if a string is "alks-3831 lybalvi" (code + brand/generic), extract the code and the word separately
        parts = main.split()
        if len(parts) == 2 and re.match(r"^[a-z]{2,6}\-\d{2,8}[a-z]?$", parts[0]) and len(parts[1]) >= 4:
            aliases.add(parts[0])
            aliases.add(parts[0].replace("-", ""))
            aliases.add(parts[1])
    # Also check parenthetical synonyms e.g. "Keytruda (pembrolizumab)"
    for inner in re.findall(r"\(([^)]+)\)", name):
        n_inner = normalize_drug_name(inner)
        if n_inner and len(n_inner) >= 4 and not _PLACEBO_PATTERNS.search(n_inner):
            aliases.add(n_inner)
            if re.match(r"^[a-z]{1,6}[\-\s]?\d{2,8}[a-z]?$", n_inner):
                aliases.add(re.sub(r"[\-\s]", "", n_inner))
    # Handle slash / comma / semicolon aliases in short strings
    for sep in ("/", ";", ","):
        if sep in name and len(name) < 60:
            for part in name.split(sep):
                n_part = normalize_drug_name(part)
                if n_part and len(n_part) >= 4 and not _PLACEBO_PATTERNS.search(n_part):
                    aliases.add(n_part)
    # Remove overly generic single words or bare company prefixes
    _GENERIC_STOP = {
        "drug", "agent", "compound", "vaccine", "antibody", "insulin",
        "placebo", "steroid", "chemotherapy", "radiation", "surgery",
        "vitamin", "supplement", "oxygen", "glucose", "water", "saline",
        "standard", "control", "experimental", "study", "test", "product",
        "tablet", "capsule", "injection", "infusion", "oral", "topical",
        "biologic", "biological", "small molecule", "monoclonal antibody",
        "recombinant", "human", "investigational", "active", "comparator",
        "alks", "bms", "gsk", "jnj", "amg", "azd", "regn", "sar", "pf", "mk", "ly", "abp", "bay", "tak", "ro",
    }
    return {a for a in aliases if a not in _GENERIC_STOP and len(a) >= 3}


# ---------------------------------------------------------------------------
# 1. openFDA drugsfda registry
# ---------------------------------------------------------------------------

def load_openfda_registry(force_refresh: bool = False) -> dict[str, Any]:
    """
    Download (if needed) and parse the full openFDA drugsfda bulk archive.

    Returns a dict containing:
      - drug_first_orig_ap: dict[normalized_drug_key -> {approval_date, app_num, app_type, sponsor, brand}]
      - drug_all_ap_dates: dict[normalized_drug_key -> sorted list of pd.Timestamp (ORIG + SUPPL AP)]
      - sponsor_orig_ap_dates: dict[normalized_sponsor -> sorted list of pd.Timestamp (ORIG AP)]
      - max_approval_date: pd.Timestamp
      - total_nda_bla_apps: int
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = CACHE_DIR / "drug-drugsfda.json.zip"
    if force_refresh or not zip_path.exists():
        print(f"[openFDA] Downloading bulk drugsfda archive to {zip_path}...")
        r = requests.get(OPENFDA_ZIP_URL, timeout=90)
        r.raise_for_status()
        zip_path.write_bytes(r.content)

    with zipfile.ZipFile(zip_path) as zf:
        raw = json.loads(zf.read(zf.namelist()[0]))

    results = raw.get("results", [])

    drug_first_orig_ap: dict[str, dict[str, Any]] = {}
    drug_all_ap_dates: dict[str, list[pd.Timestamp]] = defaultdict(list)
    sponsor_orig_ap_dates: dict[str, list[pd.Timestamp]] = defaultdict(list)
    max_ap_date = pd.NaT
    nda_bla_count = 0

    for app in results:
        app_num = app.get("application_number", "")
        # ONLY NDA and BLA (exclude ANDA generic copies!)
        if not (app_num.startswith("NDA") or app_num.startswith("BLA")):
            continue
        nda_bla_count += 1
        app_type = app_num[:3]
        sponsor_norm = normalize_sponsor(app.get("sponsor_name"))

        orig_ap_dates = []
        all_ap_dates = []
        for sub in app.get("submissions", []):
            if sub.get("submission_status") != "AP":
                continue
            dt = parse_ct_date(sub.get("submission_status_date"))
            if pd.isna(dt):
                continue
            all_ap_dates.append(dt)
            if sub.get("submission_type") == "ORIG":
                orig_ap_dates.append(dt)
                if pd.isna(max_ap_date) or dt > max_ap_date:
                    max_ap_date = dt

        if not orig_ap_dates and not all_ap_dates:
            continue

        earliest_orig = min(orig_ap_dates) if orig_ap_dates else min(all_ap_dates)
        if orig_ap_dates and sponsor_norm != "unknown":
            sponsor_orig_ap_dates[sponsor_norm].append(earliest_orig)

        # Collect all canonical drug keys for this NDA/BLA
        drug_keys: set[str] = set()
        brand_display = ""
        openfda = app.get("openfda", {}) or {}
        for field in ("substance_name", "generic_name", "brand_name"):
            for val in openfda.get(field, []) or []:
                if field == "brand_name" and not brand_display:
                    brand_display = val
                drug_keys.update(extract_drug_aliases(val))

        for prod in app.get("products", []) or []:
            bname = prod.get("brand_name")
            if bname:
                if not brand_display:
                    brand_display = bname
                drug_keys.update(extract_drug_aliases(bname))
            # Active ingredients: only add individual ingredients if single-ingredient product,
            # AND add full sorted combo key for multi-ingredient products!
            active_ings = [ai.get("name") for ai in (prod.get("active_ingredients") or []) if ai.get("name")]
            if len(active_ings) == 1:
                drug_keys.update(extract_drug_aliases(active_ings[0]))
            elif len(active_ings) > 1:
                # For combination products, index the combined name and brand name, NOT each component alone
                # (so approving DrugA+Metformin doesn't falsely mark Metformin or an unrelated DrugB as approved)
                combo_parts = sorted(filter(None, (normalize_drug_name(x) for x in active_ings)))
                if combo_parts:
                    drug_keys.add(" + ".join(combo_parts))

        # Also extract manufacturers from openfda for sponsor credit
        for mfr in openfda.get("manufacturer_name", []) or []:
            m_norm = normalize_sponsor(mfr)
            if m_norm != "unknown" and m_norm != sponsor_norm and orig_ap_dates:
                sponsor_orig_ap_dates[m_norm].append(earliest_orig)

        for key in drug_keys:
            drug_all_ap_dates[key].extend(all_ap_dates)
            existing = drug_first_orig_ap.get(key)
            if existing is None or earliest_orig < existing["approval_date"]:
                drug_first_orig_ap[key] = {
                    "approval_date": earliest_orig,
                    "app_num": app_num,
                    "app_type": app_type,
                    "sponsor": sponsor_norm,
                    "brand": brand_display,
                }

    # Sort date lists
    for k in list(drug_all_ap_dates.keys()):
        drug_all_ap_dates[k] = sorted(set(drug_all_ap_dates[k]))
    for k in list(sponsor_orig_ap_dates.keys()):
        sponsor_orig_ap_dates[k] = sorted(sponsor_orig_ap_dates[k])

    return {
        "drug_first_orig_ap": drug_first_orig_ap,
        "drug_all_ap_dates": dict(drug_all_ap_dates),
        "sponsor_orig_ap_dates": dict(sponsor_orig_ap_dates),
        "max_approval_date": max_ap_date,
        "total_nda_bla_apps": nda_bla_count,
    }


# ---------------------------------------------------------------------------
# 2. ClinicalTrials.gov v2 bulk fetcher + disk cache
# ---------------------------------------------------------------------------

def _fetch_ctgov_paginated(
    query_term: str,
    overall_status: str | None,
    cache_path: Path,
    max_studies: int = 40000,
    force_refresh: bool = False,
) -> list[dict]:
    """Fetch paginated studies from ClinicalTrials.gov v2 and cache as gzipped JSONL."""
    if not force_refresh and cache_path.exists():
        studies = []
        with gzip.open(cache_path, "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    studies.append(json.loads(line))
        return studies

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    params: dict[str, Any] = {
        "query.term": query_term,
        "pageSize": 1000,
        "fields": CTGOV_FIELDS,
        "format": "json",
    }
    if overall_status:
        params["filter.overallStatus"] = overall_status

    studies: list[dict] = []
    page = 0
    t0 = time.time()
    session = requests.Session()
    while len(studies) < max_studies:
        page += 1
        for attempt in range(4):
            try:
                r = session.get(CTGOV_BASE, params=params, timeout=45)
                r.raise_for_status()
                data = r.json()
                break
            except Exception as e:
                if attempt == 3:
                    raise
                time.sleep(1.5 * (attempt + 1))

        batch = data.get("studies", [])
        if not batch:
            break
        studies.extend(batch)
        if page % 5 == 0:
            print(f"[CT.gov] {cache_path.name}: fetched {len(studies)} studies ({time.time() - t0:.1f}s)...")

        next_token = data.get("nextPageToken")
        if not next_token:
            break
        params["pageToken"] = next_token

    print(f"[CT.gov] {cache_path.name}: total {len(studies)} studies in {time.time() - t0:.1f}s. Saving cache...")
    with gzip.open(cache_path, "wt", encoding="utf-8") as f:
        for s in studies:
            f.write(json.dumps(s) + "\n")

    return studies


def fetch_all_historical_studies(force_refresh: bool = False) -> tuple[list[dict], list[dict]]:
    """
    Fetch and cache:
      1. All industry-sponsored Phase 2/3 resolved (COMPLETED/TERMINATED/WITHDRAWN)
         interventional DRUG/BIOLOGICAL trials with StartDate 2008-01-01 to 2026-12-01.
      2. All industry-sponsored Phase 3 active/ongoing trials (StartDate 2015-01-01 to 2026-12-01)
         so Phase 2 -> Phase 3 progression catches recent/ongoing Phase 3 starts.
    """
    resolved_query = (
        "AREA[LeadSponsorClass]INDUSTRY AND "
        "(AREA[Phase]PHASE2 OR AREA[Phase]PHASE3) AND "
        "(AREA[InterventionType]DRUG OR AREA[InterventionType]BIOLOGICAL) AND "
        "AREA[StudyType]INTERVENTIONAL AND "
        "AREA[StartDate]RANGE[2008-01-01,2026-12-01]"
    )
    active_p3_query = (
        "AREA[LeadSponsorClass]INDUSTRY AND "
        "AREA[Phase]PHASE3 AND "
        "(AREA[InterventionType]DRUG OR AREA[InterventionType]BIOLOGICAL) AND "
        "AREA[StudyType]INTERVENTIONAL AND "
        "AREA[StartDate]RANGE[2015-01-01,2026-12-01]"
    )

    resolved = _fetch_ctgov_paginated(
        resolved_query,
        overall_status="COMPLETED,TERMINATED,WITHDRAWN",
        cache_path=CACHE_DIR / "ctgov_p23_resolved.jsonl.gz",
        max_studies=40000,
        force_refresh=force_refresh,
    )
    active_p3 = _fetch_ctgov_paginated(
        active_p3_query,
        overall_status="RECRUITING,ACTIVE_NOT_RECRUITING,NOT_YET_RECRUITING,ENROLLING_BY_INVITATION",
        cache_path=CACHE_DIR / "ctgov_p3_active.jsonl.gz",
        max_studies=15000,
        force_refresh=force_refresh,
    )
    return resolved, active_p3


# ---------------------------------------------------------------------------
# 3. Study parsing & experimental-drug isolation
# ---------------------------------------------------------------------------

def _extract_experimental_drugs(study: dict) -> tuple[list[str], set[str], list[str]]:
    """
    Isolate the experimental investigational drug(s) from active comparators,
    placebos, and background standard-of-care therapies.

    Returns:
      - raw_exp_names: list of raw experimental drug/biologic names
      - exp_drug_keys: set of canonical normalized keys (including otherNames)
      - exp_types: list of intervention types ('DRUG', 'BIOLOGICAL') for experimental arms
    """
    proto = study.get("protocolSection", {})
    ai = proto.get("armsInterventionsModule", {}) or {}
    arms = ai.get("armGroups", []) or []
    interventions = ai.get("interventions", []) or []

    exp_arm_labels = {
        a.get("label") for a in arms
        if a.get("type") == "EXPERIMENTAL" and a.get("label")
    }
    comp_arm_labels = {
        a.get("label") for a in arms
        if a.get("type") in ("ACTIVE_COMPARATOR", "PLACEBO_COMPARATOR", "SHAM_COMPARATOR", "NO_INTERVENTION")
        and a.get("label")
    }

    exp_interventions = []
    fallback_interventions = []

    for intr in interventions:
        itype = intr.get("type", "")
        if itype not in ("DRUG", "BIOLOGICAL"):
            continue
        iname = intr.get("name", "") or ""
        if not iname or _PLACEBO_PATTERNS.search(iname):
            continue
        fallback_interventions.append(intr)

        labels = set(intr.get("armGroupLabels", []) or [])
        if exp_arm_labels and labels:
            in_exp = bool(labels & exp_arm_labels)
            in_comp = bool(labels & comp_arm_labels)
            # Exclude pure comparator drugs AND background SOC given in both exp & comp arms
            if in_exp and not in_comp:
                exp_interventions.append(intr)
        elif not exp_arm_labels:
            # Single-group or unlabeled arms: keep non-placebo drug/biologic
            exp_interventions.append(intr)

    chosen = exp_interventions if exp_interventions else fallback_interventions

    raw_names: list[str] = []
    keys: set[str] = set()
    types: list[str] = []
    for intr in chosen:
        iname = intr.get("name", "")
        raw_names.append(iname)
        types.append(intr.get("type", ""))
        keys.update(extract_drug_aliases(iname))
        for other in intr.get("otherNames", []) or []:
            keys.update(extract_drug_aliases(other))

    # If the trial only has a single experimental intervention (no active comparator),
    # MeSH intervention terms from derivedSection also improve matching recall.
    if not comp_arm_labels and len(chosen) <= 2:
        derived = study.get("derivedSection", {}) or {}
        ibm = derived.get("interventionBrowseModule", {}) or {}
        for m in ibm.get("meshes", []) or []:
            term = m.get("term")
            if term:
                keys.update(extract_drug_aliases(term))

    return raw_names, keys, types


def parse_study_record(study: dict) -> dict[str, Any]:
    """Flatten a ClinicalTrials.gov v2 study JSON into a clean structured record."""
    proto = study.get("protocolSection", {}) or {}
    derived = study.get("derivedSection", {}) or {}

    ident = proto.get("identificationModule", {}) or {}
    status = proto.get("statusModule", {}) or {}
    spons = proto.get("sponsorCollaboratorsModule", {}) or {}
    oversight = proto.get("oversightModule", {}) or {}
    conds = proto.get("conditionsModule", {}) or {}
    design = proto.get("designModule", {}) or {}
    ai = proto.get("armsInterventionsModule", {}) or {}
    outcomes = proto.get("outcomesModule", {}) or {}
    elig = proto.get("eligibilityModule", {}) or {}
    locs = proto.get("contactsLocationsModule", {}) or {}

    lead = spons.get("leadSponsor", {}) or {}
    collabs = spons.get("collaborators", []) or []
    design_info = design.get("designInfo", {}) or {}
    enroll_info = design.get("enrollmentInfo", {}) or {}
    arms = ai.get("armGroups", []) or []
    interventions = ai.get("interventions", []) or []
    prim_outcomes = outcomes.get("primaryOutcomes", []) or []
    sec_outcomes = outcomes.get("secondaryOutcomes", []) or []
    locations = locs.get("locations", []) or []

    phases = design.get("phases", []) or []
    if "PHASE3" in phases and "PHASE2" in phases:
        phase_clean = "PHASE2_PHASE3"
    elif "PHASE3" in phases:
        phase_clean = "PHASE3"
    elif "PHASE2" in phases:
        phase_clean = "PHASE2"
    else:
        phase_clean = "OTHER"

    raw_exp_names, exp_drug_keys, exp_types = _extract_experimental_drugs(study)

    # Canonical primary drug identifier (deterministic for grouping/dedup)
    canonical_drug = sorted(exp_drug_keys, key=lambda x: (-len(x), x))[0] if exp_drug_keys else ""

    # Countries & site count
    countries = sorted({loc.get("country", "") for loc in locations if loc.get("country")})
    has_us_site = "United States" in countries

    # MeSH condition terms & ancestors
    cbm = derived.get("conditionBrowseModule", {}) or {}
    cond_meshes = [m.get("term", "") for m in (cbm.get("meshes", []) or []) if m.get("term")]
    cond_ancestors = [a.get("term", "") for a in (cbm.get("ancestors", []) or []) if a.get("term")]

    ibm = derived.get("interventionBrowseModule", {}) or {}
    intr_ancestors = [a.get("term", "") for a in (ibm.get("ancestors", []) or []) if a.get("term")]

    arm_types = [a.get("type", "") for a in arms]
    drug_bio_interventions = [i for i in interventions if i.get("type") in ("DRUG", "BIOLOGICAL")]

    return {
        "nct_id": ident.get("nctId", ""),
        "brief_title": ident.get("briefTitle", "") or "",
        "overall_status": status.get("overallStatus", "") or "",
        "why_stopped": status.get("whyStopped", "") or "",
        "start_date": parse_ct_date((status.get("startDateStruct") or {}).get("date")),
        "primary_completion_date": parse_ct_date((status.get("primaryCompletionDateStruct") or {}).get("date")),
        "completion_date": parse_ct_date((status.get("completionDateStruct") or {}).get("date")),
        "first_post_date": parse_ct_date((status.get("studyFirstPostDateStruct") or {}).get("date")),
        "sponsor_raw": lead.get("name", "") or "",
        "sponsor_norm": normalize_sponsor(lead.get("name")),
        "sponsor_class": lead.get("class", "") or "",
        "num_collaborators": len(collabs),
        "has_academic_collab": any(c.get("class") in ("OTHER", "NIH", "FED", "NETWORK") for c in collabs),
        "has_industry_collab": any(c.get("class") == "INDUSTRY" for c in collabs),
        "phase": phase_clean,
        "allocation": design_info.get("allocation", "UNKNOWN") or "UNKNOWN",
        "intervention_model": design_info.get("interventionModel", "UNKNOWN") or "UNKNOWN",
        "masking": (design_info.get("maskingInfo") or {}).get("masking", "UNKNOWN") or "UNKNOWN",
        "primary_purpose": design_info.get("primaryPurpose", "UNKNOWN") or "UNKNOWN",
        "enrollment": enroll_info.get("count"),
        "enrollment_type": enroll_info.get("type", "UNKNOWN") or "UNKNOWN",
        "num_arms": len(arms),
        "num_exp_arms": sum(1 for t in arm_types if t == "EXPERIMENTAL"),
        "has_placebo_arm": any(t == "PLACEBO_COMPARATOR" for t in arm_types),
        "has_active_comparator_arm": any(t == "ACTIVE_COMPARATOR" for t in arm_types),
        "num_drug_bio_interventions": len(drug_bio_interventions),
        "num_exp_drugs": len(raw_exp_names),
        "has_biological": ("BIOLOGICAL" in exp_types) or any(i.get("type") == "BIOLOGICAL" for i in drug_bio_interventions),
        "has_small_mol_drug": ("DRUG" in exp_types) or any(i.get("type") == "DRUG" for i in drug_bio_interventions),
        "exp_drug_names": raw_exp_names,
        "exp_drug_keys": sorted(exp_drug_keys),
        "canonical_drug": canonical_drug,
        "conditions": conds.get("conditions", []) or [],
        "cond_meshes": cond_meshes,
        "cond_ancestors": cond_ancestors,
        "intr_ancestors": intr_ancestors,
        "num_primary_outcomes": len(prim_outcomes),
        "num_secondary_outcomes": len(sec_outcomes),
        "primary_outcome_measures": [o.get("measure", "") or "" for o in prim_outcomes],
        "primary_outcome_timeframes": [o.get("timeFrame", "") or "" for o in prim_outcomes],
        "eligibility_criteria": elig.get("eligibilityCriteria", "") or "",
        "min_age": elig.get("minimumAge", "") or "",
        "max_age": elig.get("maximumAge", "") or "",
        "sex": elig.get("sex", "ALL") or "ALL",
        "healthy_volunteers": bool(elig.get("healthyVolunteers", False)),
        "has_dmc": oversight.get("oversightHasDmc"),
        "is_fda_regulated_drug": oversight.get("isFdaRegulatedDrug"),
        "num_locations": len(locations),
        "num_countries": len(countries),
        "has_us_site": has_us_site,
    }


# ---------------------------------------------------------------------------
# 4. Target construction + Strictly Causal Historical Stats
# ---------------------------------------------------------------------------

_COVID_STOP_RE = re.compile(r"\b(covid|coronavirus|sars-cov-2|pandemic)\b", re.IGNORECASE)
_VACCINE_RE = re.compile(
    r"\b(vaccine|vaccines|vaccination|toxoid|immunization|mrna-\d+|bnt162|"
    r"pneumococcal|meningococcal|influenza|rsvpref|herpes zoster|rotavirus|"
    r"hpv\b|gardasil|prevnar|shingrix|arexvy|abrysvo|spikevax|comirnaty|"
    r"rabies|hepatitis [ab] vaccine|polio|tetanus|diphtheria|pertussis|"
    r"varicella|measles|mumps|rubella|dengue|ebola|malaria|chikungunya|zika)\b",
    re.IGNORECASE,
)
# CBER-regulated biologics (not indexed in CDER openFDA drugsfda.json):
# gene therapies, cell therapies / CAR-T, blood/plasma coagulation factors, allergenics
_CBER_NON_CDER_RE = re.compile(
    r"(\b\w+vec\b|\b\w+cel\b|\b\w+cog\b|\bgene therapy\b|\bcell therapy\b|"
    r"\bcar[- ]?t\b|\bchimeric antigen receptor\b|\bstem cell\b|\baav\d*\b|"
    r"\blentivir|\badeno[- ]?associated|\bcoagulation factor\b|\bfactor viii\b|"
    r"\bfactor ix\b|\bimmunoglobulin\b|\bivig\b|\bscig\b|\bplasma[- ]derived\b|"
    r"\ballergen\b|\bfecal microbiota\b|\bprogenitor cell\b|\bautologous .* cell\b|"
    r"\ballogeneic .* cell\b|\bsipuleucel\b|\bt[- ]?cell therapy\b|\bnk cell\b)",
    re.IGNORECASE,
)
_POSITIVE_STOP_RE = re.compile(
    r"\b(early efficacy|overwhelming efficacy|met primary endpoint|met its primary|"
    r"superior efficacy|positive interim|favorable interim|efficacy demonstrated|"
    r"stopped early for efficacy|early success|benefit reached|primary objective met|"
    r"fda approval|drug approved|marketing authorization)\b",
    re.IGNORECASE,
)


def _is_vaccine_study(row_title: str, exp_drug_names: list[str], primary_purpose: str, conditions: list[str]) -> bool:
    """Detect prophylactic vaccines (regulated by FDA CBER, not in CDER drugsfda.json)."""
    text = " ".join([row_title] + list(exp_drug_names))
    if _VACCINE_RE.search(text):
        return True
    if primary_purpose == "PREVENTION" and any(
        w in text.lower() for w in ("antigen", "adjuvant", "valent", "conjugate", "attenuated", "inactivated")
    ):
        return True
    return False


def _is_cber_biologic(row_title: str, exp_drug_names: list[str], primary_purpose: str, conditions: list[str]) -> bool:
    """Detect CBER-regulated modalities (vaccines, cell/gene therapies, blood factors) outside CDER drugsfda.json."""
    if _is_vaccine_study(row_title, exp_drug_names, primary_purpose, conditions):
        return True
    text = " ".join([row_title] + list(exp_drug_names))
    return bool(_CBER_NON_CDER_RE.search(text))


def _build_same_sponsor_synonym_bridge(all_raw_studies: list[dict]) -> dict[tuple[str, str], set[str]]:
    """
    Build a strictly same-sponsor intervention alias graph from ClinicalTrials.gov
    (name <-> otherNames co-occurring on the SAME intervention record).

    Used ONLY for ground-truth label resolution (mapping a drug's early code name
    like 'ALKS 3831' or 'CPX-351' to its INN/brand name in openFDA or later Phase 3
    trials) and drug-cluster deduplication. NEVER used as a model feature.
    """
    # Union-find per normalized sponsor
    parent: dict[tuple[str, str], tuple[str, str]] = {}

    def find(x: tuple[str, str]) -> tuple[str, str]:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: tuple[str, str], b: tuple[str, str]) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for study in all_raw_studies:
        proto = study.get("protocolSection", {}) or {}
        spons = (proto.get("sponsorCollaboratorsModule", {}) or {}).get("leadSponsor", {}) or {}
        sp = normalize_sponsor(spons.get("name"))
        if sp == "unknown":
            continue
        interventions = (proto.get("armsInterventionsModule", {}) or {}).get("interventions", []) or []
        for intr in interventions:
            if intr.get("type") not in ("DRUG", "BIOLOGICAL"):
                continue
            iname = intr.get("name", "") or ""
            if not iname or _PLACEBO_PATTERNS.search(iname):
                continue
            # Only bridge single-drug entries (skip multi-drug slash/plus regimens to avoid transitive explosion)
            if "+" in iname or " plus " in iname.lower() or " and " in iname.lower():
                continue
            aliases = set(extract_drug_aliases(iname))
            for other in intr.get("otherNames", []) or []:
                if not other or "+" in other or " plus " in other.lower():
                    continue
                aliases.update(extract_drug_aliases(other))
            # Guard against huge noisy alias sets
            if 2 <= len(aliases) <= 10:
                sorted_al = sorted(aliases)
                base = (sp, sorted_al[0])
                parent.setdefault(base, base)
                for al in sorted_al[1:]:
                    node = (sp, al)
                    parent.setdefault(node, node)
                    union(base, node)

    clusters: dict[tuple[str, str], set[str]] = defaultdict(set)
    for node in parent:
        root = find(node)
        clusters[root].add(node[1])

    # Cap cluster size at 15 to prevent any accidental transitive chain merge
    lookup: dict[tuple[str, str], set[str]] = {}
    for node in parent:
        root = find(node)
        members = clusters[root]
        if len(members) <= 15:
            lookup[node] = members
    return lookup


def classify_why_stopped(why: str, status: str) -> str:
    """Categorize whyStopped ONLY for clean target labeling (NEVER used as a feature)."""
    if status == "COMPLETED":
        return "COMPLETED"
    w = (why or "").strip()
    if not w:
        return "TERMINATED_UNSPECIFIED"
    if _POSITIVE_STOP_RE.search(w):
        return "STOPPED_EARLY_POSITIVE"
    if _COVID_STOP_RE.search(w):
        return "STOPPED_COVID"
    wl = w.lower()
    if any(k in wl for k in ("futility", "lack of efficacy", "no efficacy", "ineffective", "failed to meet", "did not meet", "not meet primary")):
        return "FAILED_EFFICACY_FUTILITY"
    if any(k in wl for k in ("safety", "adverse", "toxicity", "toxic", "risk/benefit", "benefit-risk", "benefit/risk", "tolerability", "death", "dsmb", "dmc")):
        return "FAILED_SAFETY"
    if any(k in wl for k in ("enroll", "accrual", "recruit", "slow recruitment", "low enrollment")):
        return "FAILED_RECRUITMENT"
    if any(k in wl for k in ("business", "strategic", "sponsor decision", "funding", "commercial", "portfolio", "financial", "pipeline", "terminated by sponsor", "company decision")):
        return "FAILED_BUSINESS_STRATEGIC"
    return "FAILED_OTHER"


def build_datasets(force_refresh: bool = False) -> dict[str, Any]:
    """
    Build the full parsed clinical trial dataframe + openFDA registry +
    strictly causal historical features + clean target columns for:
      - Target A: Trial Completion vs Failure (Phase 2 & 3)
      - Target B: Phase 3 Novel Drug -> First FDA NDA/BLA Approval
      - Target C: Phase 2 Novel Drug -> Advancement to Phase 3 or FDA Approval

    Returns dict with 'df_all', 'registry', and summary metadata.
    """
    registry = load_openfda_registry(force_refresh=force_refresh)
    resolved_raw, active_p3_raw = fetch_all_historical_studies(force_refresh=force_refresh)

    print(f"[Pipeline] Parsing {len(resolved_raw)} resolved P2/P3 trials and {len(active_p3_raw)} active P3 trials...")
    resolved_records = [parse_study_record(s) for s in resolved_raw]
    active_p3_records = [parse_study_record(s) for s in active_p3_raw]

    df = pd.DataFrame(resolved_records)
    df_active_p3 = pd.DataFrame(active_p3_records)

    # Deduplicate by NCT ID
    df = df.drop_duplicates(subset=["nct_id"]).reset_index(drop=True)
    df_active_p3 = df_active_p3.drop_duplicates(subset=["nct_id"]).reset_index(drop=True)

    # Effective resolution date (prefer primary_completion_date, else completion_date)
    df["effective_end_date"] = df["primary_completion_date"].fillna(df["completion_date"])
    df["stop_category"] = [
        classify_why_stopped(w, st) for w, st in zip(df["why_stopped"], df["overall_status"])
    ]
    df["is_vaccine"] = [
        _is_vaccine_study(t, d, p, c)
        for t, d, p, c in zip(df["brief_title"], df["exp_drug_names"], df["primary_purpose"], df["conditions"])
    ]
    df["is_cber_modality"] = [
        _is_cber_biologic(t, d, p, c)
        for t, d, p, c in zip(df["brief_title"], df["exp_drug_names"], df["primary_purpose"], df["conditions"])
    ]

    # Build same-sponsor synonym bridge ONLY for ground-truth label matching & drug cluster dedup
    syn_bridge = _build_same_sponsor_synonym_bridge(resolved_raw + active_p3_raw)

    def _expand_for_labeling(sponsor_norm: str, keys: list[str]) -> set[str]:
        expanded = set(keys)
        for k in keys:
            extra = syn_bridge.get((sponsor_norm, k))
            if extra:
                expanded.update(extra)
        return expanded

    df["label_drug_keys"] = [
        sorted(_expand_for_labeling(sp, ks))
        for sp, ks in zip(df["sponsor_norm"], df["exp_drug_keys"])
    ]
    df_active_p3["label_drug_keys"] = [
        sorted(_expand_for_labeling(sp, ks))
        for sp, ks in zip(df_active_p3["sponsor_norm"], df_active_p3["exp_drug_keys"])
    ]

    # Deterministic drug cluster ID for strict drug-disjoint train/val/test splitting
    df["drug_cluster_id"] = [
        f"{sp}::{sorted(ks)[0]}" if ks else f"{sp}::nct_{nct}"
        for sp, ks, nct in zip(df["sponsor_norm"], df["label_drug_keys"], df["nct_id"])
    ]

    # ------------------------------------------------------------------
    # Cross-match experimental drugs against openFDA NDA/BLA approvals
    # ------------------------------------------------------------------
    drug_first_ap = registry["drug_first_orig_ap"]
    drug_all_ap = registry["drug_all_ap_dates"]
    max_fda_date = registry["max_approval_date"]

    # Build Phase 3 start-date index per drug key (from BOTH resolved + active P3 trials!)
    # Used for:
    #   (1) checking whether a Phase 2 drug already had a prior Phase 3 before p2_start_date
    #   (2) checking whether a Phase 2 drug later entered a Phase 3 trial after p2_start_date
    drug_p3_start_dates: dict[str, list[pd.Timestamp]] = defaultdict(list)
    for source_df in (df[df["phase"].isin(["PHASE3", "PHASE2_PHASE3"])], df_active_p3):
        for start_dt, keys in zip(source_df["start_date"], source_df["label_drug_keys"]):
            if pd.isna(start_dt):
                continue
            for k in keys:
                drug_p3_start_dates[k].append(start_dt)
    for k in list(drug_p3_start_dates.keys()):
        drug_p3_start_dates[k] = sorted(drug_p3_start_dates[k])

    # Match each trial's experimental drug keys (with synonym bridge) against openFDA & P3 progression
    earliest_fda_orig = []
    matched_fda_app = []
    matched_fda_type = []
    drug_already_approved_at_start = []
    drug_already_approved_at_end = []
    fda_approved_after_start = []
    fda_approved_within_5y_of_start = []
    fda_approved_within_3y_of_end = []
    days_start_to_fda = []
    days_end_to_fda = []
    had_prior_p3_before_start = []
    subsequent_p3_after_start = []
    subsequent_p3_within_4y_of_start = []

    for row in df.itertuples(index=False):
        s_dt = row.start_date
        e_dt = row.effective_end_date
        keys = row.label_drug_keys

        # Find earliest ORIG FDA approval matching any experimental drug key
        best_match = None
        for k in keys:
            m = drug_first_ap.get(k)
            if m is not None:
                if best_match is None or m["approval_date"] < best_match["approval_date"]:
                    best_match = m

        if best_match is not None:
            ap_dt = best_match["approval_date"]
            earliest_fda_orig.append(ap_dt)
            matched_fda_app.append(best_match["app_num"])
            matched_fda_type.append(best_match["app_type"])

            prior_start = (not pd.isna(s_dt)) and (ap_dt <= s_dt)
            prior_end = (not pd.isna(e_dt)) and (ap_dt <= e_dt)
            drug_already_approved_at_start.append(prior_start)
            drug_already_approved_at_end.append(prior_end)

            if not pd.isna(s_dt) and ap_dt > s_dt:
                d_s = (ap_dt - s_dt).days
                days_start_to_fda.append(d_s)
                fda_approved_after_start.append(True)
                fda_approved_within_5y_of_start.append(d_s <= 365 * 5 + 1)
            else:
                days_start_to_fda.append(np.nan)
                fda_approved_after_start.append(False)
                fda_approved_within_5y_of_start.append(False)

            if not pd.isna(e_dt) and ap_dt > e_dt:
                d_e = (ap_dt - e_dt).days
                days_end_to_fda.append(d_e)
                fda_approved_within_3y_of_end.append(d_e <= 365 * 3 + 1)
            else:
                days_end_to_fda.append(np.nan)
                fda_approved_within_3y_of_end.append(False)
        else:
            earliest_fda_orig.append(pd.NaT)
            matched_fda_app.append("")
            matched_fda_type.append("")
            drug_already_approved_at_start.append(False)
            drug_already_approved_at_end.append(False)
            fda_approved_after_start.append(False)
            fda_approved_within_5y_of_start.append(False)
            fda_approved_within_3y_of_end.append(False)
            days_start_to_fda.append(np.nan)
            days_end_to_fda.append(np.nan)

        # Phase 2 -> Phase 3 progression (check prior P3 and subsequent P3 > s_dt + 90 days)
        prior_p3 = False
        subseq_p3 = False
        subseq_p3_4y = False
        if not pd.isna(s_dt):
            for k in keys:
                p3_dates = drug_p3_start_dates.get(k)
                if not p3_dates:
                    continue
                if p3_dates[0] < s_dt:
                    prior_p3 = True
                for d3 in p3_dates:
                    diff_days = (d3 - s_dt).days
                    if diff_days >= 90:
                        subseq_p3 = True
                        if diff_days <= 365 * 4 + 1:
                            subseq_p3_4y = True
                        break
        had_prior_p3_before_start.append(prior_p3)
        subsequent_p3_after_start.append(subseq_p3)
        subsequent_p3_within_4y_of_start.append(subseq_p3_4y)

    df["fda_orig_approval_date"] = earliest_fda_orig
    df["fda_app_num"] = matched_fda_app
    df["fda_app_type"] = matched_fda_type
    df["drug_already_approved_at_start"] = drug_already_approved_at_start
    df["drug_already_approved_at_end"] = drug_already_approved_at_end
    df["fda_approved_after_start"] = fda_approved_after_start
    df["fda_approved_within_5y_of_start"] = fda_approved_within_5y_of_start
    df["fda_approved_within_3y_of_end"] = fda_approved_within_3y_of_end
    df["days_start_to_fda"] = days_start_to_fda
    df["days_end_to_fda"] = days_end_to_fda
    df["had_prior_p3_before_start"] = had_prior_p3_before_start
    df["subsequent_p3_after_start"] = subsequent_p3_after_start
    df["subsequent_p3_within_4y_of_start"] = subsequent_p3_within_4y_of_start

    # ------------------------------------------------------------------
    # Strictly Causal Historical Sponsor & Drug Features
    # Computed using ONLY events with timestamp strictly < prediction_date!
    # ------------------------------------------------------------------
    df = _attach_causal_history_features(df, registry)

    # Clean Target A label: Completed (or early-positive stop) vs Failed termination/withdrawal
    # COVID stops are marked NaN so they can be cleanly excluded from Target A
    y_comp = []
    for st, cat in zip(df["overall_status"], df["stop_category"]):
        if st == "COMPLETED" or cat == "STOPPED_EARLY_POSITIVE":
            y_comp.append(1.0)
        elif cat == "STOPPED_COVID":
            y_comp.append(np.nan)
        else:
            y_comp.append(0.0)
    df["target_trial_completion"] = y_comp

    # Target B: Novel Phase 3 drug -> First FDA NDA/BLA approval
    # (Within 5y of start OR within 3y of completion, evaluated on non-censored cohorts)
    df["target_fda_approval_5y_from_start"] = df["fda_approved_within_5y_of_start"].astype(float)
    df["target_fda_approval_3y_from_end"] = df["fda_approved_within_3y_of_end"].astype(float)
    df["target_fda_approval_ever"] = df["fda_approved_after_start"].astype(float)

    # Target C: Novel Phase 2 drug -> Advancement to Phase 3 or FDA approval within 4y of start
    df["target_p2_advance_4y"] = (
        df["subsequent_p3_within_4y_of_start"] | df["fda_approved_within_5y_of_start"]
    ).astype(float)

    # Persist processed parquet cache for instant re-runs
    parquet_path = CACHE_DIR / "biotech_trials_processed.parquet"
    df.to_parquet(parquet_path, index=False)
    print(f"[Pipeline] Saved {len(df)} processed trials to {parquet_path} (openFDA max date: {max_fda_date.date()})")

    return {
        "df_all": df,
        "registry": registry,
        "max_fda_date": max_fda_date,
    }


def _attach_causal_history_features(df: pd.DataFrame, registry: dict[str, Any]) -> pd.DataFrame:
    """
    Compute strictly causal sponsor & drug history features at `start_date`:
      - sponsor_prior_p23_started: # of P2/P3 trials this sponsor started strictly BEFORE start_date
      - sponsor_prior_p23_resolved: # of P2/P3 trials this sponsor RESOLVED strictly BEFORE start_date
      - sponsor_prior_p23_completed: # of those that completed
      - sponsor_prior_completion_rate: Laplace-smoothed completion rate (prior mean 0.72, weight 5)
      - sponsor_prior_p3_resolved: # of prior resolved Phase 3 trials before start_date
      - sponsor_prior_fda_approvals: # of ORIG NDA/BLA approvals for this sponsor strictly BEFORE start_date
      - drug_prior_p23_started: # of prior P2/P3 trials of the same experimental drug strictly BEFORE start_date
      - drug_prior_p23_completed: # of prior COMPLETED P2/P3 trials of the same drug strictly BEFORE start_date
    """
    import bisect

    sponsor_ap_dates = registry["sponsor_orig_ap_dates"]

    # Index trials by sponsor and by drug key
    sponsor_starts: dict[str, list[pd.Timestamp]] = defaultdict(list)
    sponsor_resolutions: dict[str, list[tuple[pd.Timestamp, int, int]]] = defaultdict(list)
    drug_starts: dict[str, list[pd.Timestamp]] = defaultdict(list)
    drug_completions: dict[str, list[pd.Timestamp]] = defaultdict(list)

    for row in df.itertuples(index=False):
        sp = row.sponsor_norm
        s_dt = row.start_date
        e_dt = row.effective_end_date
        is_comp = 1 if (row.overall_status == "COMPLETED" or row.stop_category == "STOPPED_EARLY_POSITIVE") else 0
        is_p3 = 1 if row.phase in ("PHASE3", "PHASE2_PHASE3") else 0

        if not pd.isna(s_dt):
            sponsor_starts[sp].append(s_dt)
            for k in row.exp_drug_keys:
                drug_starts[k].append(s_dt)
        if not pd.isna(e_dt):
            sponsor_resolutions[sp].append((e_dt, is_comp, is_p3))
            if is_comp:
                for k in row.exp_drug_keys:
                    drug_completions[k].append(e_dt)

    # Sort all lists for O(log N) strictly-causal bisect_left queries
    for sp in sponsor_starts:
        sponsor_starts[sp].sort()
    sponsor_res_dates: dict[str, list[pd.Timestamp]] = {}
    sponsor_res_comp_prefix: dict[str, list[int]] = {}
    sponsor_res_p3_prefix: dict[str, list[int]] = {}
    for sp, items in sponsor_resolutions.items():
        items.sort(key=lambda x: x[0])
        dates = [x[0] for x in items]
        c_pref = [0]
        p3_pref = [0]
        for _, c, p3 in items:
            c_pref.append(c_pref[-1] + c)
            p3_pref.append(p3_pref[-1] + p3)
        sponsor_res_dates[sp] = dates
        sponsor_res_comp_prefix[sp] = c_pref
        sponsor_res_p3_prefix[sp] = p3_pref

    for k in drug_starts:
        drug_starts[k].sort()
    for k in drug_completions:
        drug_completions[k].sort()

    # Query strictly BEFORE start_date for every trial
    n = len(df)
    sp_prior_started = np.zeros(n, dtype=np.int32)
    sp_prior_resolved = np.zeros(n, dtype=np.int32)
    sp_prior_completed = np.zeros(n, dtype=np.int32)
    sp_prior_comp_rate = np.full(n, 0.72, dtype=np.float64)
    sp_prior_p3_resolved = np.zeros(n, dtype=np.int32)
    sp_prior_fda_ap = np.zeros(n, dtype=np.int32)
    dr_prior_started = np.zeros(n, dtype=np.int32)
    dr_prior_completed = np.zeros(n, dtype=np.int32)

    for i, row in enumerate(df.itertuples(index=False)):
        s_dt = row.start_date
        if pd.isna(s_dt):
            continue
        sp = row.sponsor_norm

        st_list = sponsor_starts.get(sp)
        if st_list:
            sp_prior_started[i] = bisect.bisect_left(st_list, s_dt)

        res_dates = sponsor_res_dates.get(sp)
        if res_dates:
            idx = bisect.bisect_left(res_dates, s_dt)
            sp_prior_resolved[i] = idx
            comp_cnt = sponsor_res_comp_prefix[sp][idx]
            sp_prior_completed[i] = comp_cnt
            sp_prior_p3_resolved[i] = sponsor_res_p3_prefix[sp][idx]
            # Empirical Bayes / Laplace shrinkage toward 0.72 prior (weight = 5)
            sp_prior_comp_rate[i] = (comp_cnt + 5.0 * 0.72) / (idx + 5.0)

        ap_list = sponsor_ap_dates.get(sp)
        if ap_list:
            sp_prior_fda_ap[i] = bisect.bisect_left(ap_list, s_dt)

        # Max prior trials across drug aliases (avoid double-counting aliases of same drug)
        max_ds = 0
        max_dc = 0
        for k in row.exp_drug_keys:
            ds_l = drug_starts.get(k)
            if ds_l:
                c = bisect.bisect_left(ds_l, s_dt)
                if c > max_ds:
                    max_ds = c
            dc_l = drug_completions.get(k)
            if dc_l:
                c = bisect.bisect_left(dc_l, s_dt)
                if c > max_dc:
                    max_dc = c
        dr_prior_started[i] = max_ds
        dr_prior_completed[i] = max_dc

    df["sponsor_prior_p23_started"] = sp_prior_started
    df["sponsor_prior_p23_resolved"] = sp_prior_resolved
    df["sponsor_prior_p23_completed"] = sp_prior_completed
    df["sponsor_prior_completion_rate"] = sp_prior_comp_rate
    df["sponsor_prior_p3_resolved"] = sp_prior_p3_resolved
    df["sponsor_prior_fda_approvals"] = sp_prior_fda_ap
    df["drug_prior_p23_started"] = dr_prior_started
    df["drug_prior_p23_completed"] = dr_prior_completed
    return df


if __name__ == "__main__":
    out = build_datasets(force_refresh=False)
    df = out["df_all"]
    print("\n=== Dataset Summary ===")
    print("Total resolved P2/P3 trials (2008-2026):", len(df))
    print("Phases:\n", df["phase"].value_counts())
    print("\nStop categories:\n", df["stop_category"].value_counts())
    p3 = df[(df["phase"] == "PHASE3") & (df["start_date"] >= "2012-01-01") & (df["start_date"] <= "2021-12-31")]
    p3_novel_us = p3[(~p3["drug_already_approved_at_start"]) & (p3["has_us_site"] | (p3["is_fda_regulated_drug"] == True))]
    print(f"\nPhase 3 (2012-2021 start) total: {len(p3)}")
    print(f"  Novel drug & US/FDA-regulated: {len(p3_novel_us)}")
    print(f"  FDA approved ever after start: {p3_novel_us['target_fda_approval_ever'].mean():.3f} (n={int(p3_novel_us['target_fda_approval_ever'].sum())})")
    print(f"  FDA approved within 5y of start: {p3_novel_us['target_fda_approval_5y_from_start'].mean():.3f} (n={int(p3_novel_us['target_fda_approval_5y_from_start'].sum())})")
    p3_comp = df[(df["phase"] == "PHASE3") & (df["overall_status"] == "COMPLETED") & (~df["drug_already_approved_at_start"]) & (df["has_us_site"] | (df["is_fda_regulated_drug"] == True)) & (df["effective_end_date"] >= "2012-01-01") & (df["effective_end_date"] <= "2023-12-31")]
    print(f"\nCompleted Novel US Phase 3 (end 2012-2023): {len(p3_comp)}")
    print(f"  FDA approved within 3y of end: {p3_comp['target_fda_approval_3y_from_end'].mean():.3f} (n={int(p3_comp['target_fda_approval_3y_from_end'].sum())})")
    print(f"  FDA approved ever after start: {p3_comp['target_fda_approval_ever'].mean():.3f} (n={int(p3_comp['target_fda_approval_ever'].sum())})")
    p2_novel = df[(df["phase"] == "PHASE2") & (~df["drug_already_approved_at_start"]) & (~df["had_prior_p3_before_start"]) & (df["has_us_site"] | (df["is_fda_regulated_drug"] == True)) & (df["start_date"] >= "2012-01-01") & (df["start_date"] <= "2022-12-31")]
    print(f"\nNovel US Phase 2 (start 2012-2022): {len(p2_novel)}")
    print(f"  Advanced to P3 or FDA within 4y: {p2_novel['target_p2_advance_4y'].mean():.3f} (n={int(p2_novel['target_p2_advance_4y'].sum())})")
