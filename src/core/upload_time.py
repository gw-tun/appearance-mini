from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def resolve_start(value, zone):
    """Reject DST gaps/ambiguities instead of choosing an offset silently."""
    try:
        tz = ZoneInfo(zone)
        local = datetime.fromisoformat(value)
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        raise ValueError("Enter a valid recording start and IANA timezone (for example Asia/Bangkok).") from None
    if local.tzinfo is not None:
        instant = local.astimezone(timezone.utc)
        if instant.astimezone(tz).utcoffset() != local.utcoffset():
            raise ValueError("Recording start offset does not match its timezone.")
        return instant
    choices = {local.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc)
               for fold in (0, 1)
               if local.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) == local}
    if len(choices) != 1:
        raise ValueError("Recording start is ambiguous or nonexistent in this timezone; provide an explicit UTC offset.")
    return choices.pop()
