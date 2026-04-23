import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_DIR = BASE_DIR / "storage"
DEFAULT_DATABASE_FILE = STORAGE_DIR / "development.sqlite3"
DATABASE_PATH = Path(os.environ["DATABASE_PATH"]) if os.environ.get("DATABASE_PATH") else DEFAULT_DATABASE_FILE
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"


class Config:
    SECRET_KEY = "change-me-in-production-use-env"
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 14
    DATABASE_PATH = str(DATABASE_PATH)
