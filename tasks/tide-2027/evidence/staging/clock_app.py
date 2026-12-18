"""年越し試験専用: 実物の app_public を、潮位 module の datetime.now だけを固定して起動する（製品 code は変更しない）。"""
import os, sys
from datetime import datetime
sys.path.insert(0, "/app")
os.umask(0o007)
NOW = datetime.fromisoformat(os.environ["STAGING_NOW"])

class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

import uvicorn  # noqa: E402
import app_public  # noqa: E402
from app.api import live_tide, tide  # noqa: E402
from app.services import tide_service  # noqa: E402
for m in (tide, live_tide, tide_service):
    m.datetime = FixedDatetime
uvicorn.run(app_public.app, host="0.0.0.0", port=8000, log_level="warning")
