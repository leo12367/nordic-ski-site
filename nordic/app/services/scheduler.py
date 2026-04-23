import atexit
import logging

from apscheduler.schedulers.background import BackgroundScheduler

from app.services.external import auto_update_all
from app.services.calendar import update_events_status

logger = logging.getLogger(__name__)


def init_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(func=auto_update_all, trigger="interval", hours=6)
    scheduler.add_job(func=update_events_status, trigger="interval", hours=1)
    scheduler.start()
    atexit.register(lambda: scheduler.shutdown())
    logger.info("Планировщик автоматического обновления запущен")
