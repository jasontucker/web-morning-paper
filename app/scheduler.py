import threading
from datetime import date, datetime

from apscheduler.schedulers.background import BackgroundScheduler

from . import db, edition

HOUR, MINUTE = 5, 15


def rebuild_async():
    threading.Thread(target=edition.build, daemon=True).start()


def start():
    s = BackgroundScheduler()
    s.add_job(edition.build, "cron", hour=HOUR, minute=MINUTE, misfire_grace_time=3600, coalesce=True, max_instances=1)
    s.start()
    db.run("UPDATE runs SET status='interrupted' WHERE status='running'")
    # Catch up if the container was down at build time.
    late = datetime.now() >= datetime.now().replace(hour=HOUR, minute=MINUTE, second=0)
    if late and db.one("SELECT 1 FROM feeds") and not db.one("SELECT 1 FROM editions WHERE date=?", date.today().isoformat()):
        rebuild_async()
    return s
