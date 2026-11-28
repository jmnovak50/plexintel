"""Account-scoped display preferences; independent of scheduling and scoring."""
from functools import lru_cache
from zoneinfo import available_timezones

from api.db.connection import connect_db


@lru_cache(maxsize=1)
def timezone_names() -> tuple[str, ...]:
    return tuple(sorted(available_timezones() - {"localtime", "posixrules"}))


def validate_timezone(value: str | None) -> str | None:
    if value is None:
        return None  # Follow the device's time zone.
    value = value.strip()
    if value not in timezone_names():
        raise ValueError("Choose a valid IANA time zone, such as America/Chicago.")
    return value


def get_display_preferences(user_id: int) -> dict:
    conn = connect_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT display_timezone FROM public.users WHERE user_id = %s", (user_id,))
            row = cur.fetchone()
        if row is None:
            raise LookupError("User not found.")
        return {"timezone": row[0],
                "timezones": list(timezone_names())}
    finally:
        conn.close()


def update_display_preferences(user_id: int, timezone: str | None) -> dict:
    timezone = validate_timezone(timezone)
    conn = connect_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE public.users SET display_timezone = %s WHERE user_id = %s RETURNING display_timezone",
                (timezone, user_id),
            )
            row = cur.fetchone()
        if row is None:
            raise LookupError("User not found.")
        conn.commit()
        return {"timezone": row[0]}
    finally:
        conn.close()
