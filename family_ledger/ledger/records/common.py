"""登錄作業和審核作業共用的小工具。"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from ..rules.validate_fields import valid_date

TAIPEI = timezone(timedelta(hours=8))


class AppError(Exception):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status, self.message, self.details = status, message, details


def now():
    return datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M:%S")


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def check_range(start, end):
    for label, day in (("開始日期", start), ("結束日期", end)):
        if day and not valid_date(day):
            raise AppError(400, f"{label}不正確")
    if start and end and start > end:
        raise AppError(400, "開始日期不能晚於結束日期")
