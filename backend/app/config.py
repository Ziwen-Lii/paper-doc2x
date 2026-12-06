import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST = ROOT / "frontend" / "dist"
MAX_PAGES = 100


def data_path() -> Path:
    return Path(os.environ.get("PAPER_DOC2X_DATA", ROOT / "data")).expanduser().resolve()
