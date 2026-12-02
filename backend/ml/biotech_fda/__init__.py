"""Engine 2: Calibrated Biotech Clinical Trial & FDA Outcome Odds Model."""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
ARTIFACTS_DIR = PACKAGE_DIR / "artifacts"
REPO_ROOT = PACKAGE_DIR.parent.parent.parent
RESEARCH_DIR = REPO_ROOT / "research" / "biotech_fda"
CACHE_DIR = RESEARCH_DIR / "cache"
