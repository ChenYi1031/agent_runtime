"""datetime 归一化：SQLite/Postgres 读回的 naive 值统一视为 UTC (lessons #13)。"""
from datetime import datetime, timezone


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
