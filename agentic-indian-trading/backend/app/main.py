"""Entry point: `uvicorn app.main:app`. Boots in RESEARCH mode every time, whatever the last mode was."""
import logging
import sys

from .api.app import create_app
from .config import get_settings
from .monitoring.logging_setup import setup_logging

settings = get_settings()
setup_logging(settings.log_level)
logging.getLogger("main").info("starting in RESEARCH mode (live trading disabled by default)")
app = create_app()
