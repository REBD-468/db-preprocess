from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("DB_PREP_DATA", ROOT / "data"))
DB_PATH = DATA_DIR / "app.db"
SECRET_PATH = DATA_DIR / "secret.key"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
PREVIEW_LIMIT = 50
FETCH_MAX_ROWS = 100_000
