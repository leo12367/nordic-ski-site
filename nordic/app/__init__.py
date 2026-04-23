import logging
import os

from flask import Flask

from app.config import Config, STATIC_DIR, STORAGE_DIR, TEMPLATES_DIR
from app.db import init_all_data, set_database_path
from app.routes import register_routes
from app.services.calendar import generate_fallback_events, get_event_type

logger = logging.getLogger(__name__)


def create_app() -> Flask:
    logging.basicConfig(level=logging.INFO)

    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    (STATIC_DIR / "css").mkdir(parents=True, exist_ok=True)
    (STATIC_DIR / "images").mkdir(parents=True, exist_ok=True)
    (STATIC_DIR / "images" / "news").mkdir(parents=True, exist_ok=True)
    (STATIC_DIR / "data").mkdir(parents=True, exist_ok=True)
    (STATIC_DIR / "videos").mkdir(parents=True, exist_ok=True)
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    (TEMPLATES_DIR / "news").mkdir(parents=True, exist_ok=True)

    app = Flask(
        __name__,
        static_folder=str(STATIC_DIR),
        static_url_path="/static",
        template_folder=str(TEMPLATES_DIR),
    )
    app.config.from_object(Config)
    if os.environ.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]

    set_database_path(app.config["DATABASE_PATH"])
    init_all_data(get_event_type, generate_fallback_events)
    register_routes(app)

    return app
