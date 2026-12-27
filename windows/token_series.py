"""Read-only token curves from the collector's already loaded local ledger."""

import re
from datetime import date, datetime, timedelta


# Only public card IDs may cross the UI boundary. Never pass through ledger keys.
_CARDS = (
    "codex", "gemini", "claude", "cursor", "zed", "sub2api", "zai", "grok",
    "grok-bot", "doubaowork", "qoder", "qoderwork", "qodercli", "qodercli_cn",
    "hermes", "zcode", "mimocode", "deveco", "openclaw", "pi", "prime_agent",
    "workbuddy", "workbuddy-ai", "codebuddy", "deepseek_harness", "opencode",
    "qwencode", "qwenwork", "devin", "minimax", "kimicode", "musecode", "cmdcode",
    "copilot",
)
_LEDGER_KEYS = {
    "codex": ("codex", "codex_reserve"),
    "qoder": ("qoder_ide",),
    "grok-bot": ("grok_bot",),
    "workbuddy-ai": ("workbuddy_ai",),
}
_PERIODS = ("today", "yesterday", "week", "last_week", "month", "year")
_MODEL = re.compile(
    r"(?:(?:openai|anthropic|google|openrouter|deepseek|x-ai|qwen|mistralai|"
    r"moonshotai|meta-llama|z-ai|models)/)?[\w][\w .+()\-]*(?::[\w.+-]+)?", re.I
)
_PRIVATE = re.compile(
    r"^[a-z]:|(?:^|/)(?:sk-|aiza|ghp_|eyjh)|[0-9a-f]{24}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
    re.I,
)


def _model_name(name):
    if (isinstance(name, str) and len(name) <= 120 and _MODEL.fullmatch(name)
            and not _PRIVATE.search(name)):
        return name
    return "unknown"


def model_id(core, name):
    """Use the same canonical model ID as the card, never a pricing fallback."""
    key = _model_name(name)
    resolve = getattr(core, "_model_identity_id", None)
    if key == "unknown" or not callable(resolve):
        return key
    return _model_name(resolve(key) or key)


def _bounds(core, period, today):
    # The collector uses the wall clock. During replay or across midnight, keep
    # all six ranges anchored to the same supplied timestamp instead.
    bounds = core.range_boundaries() if hasattr(core, "range_boundaries") else {}
    if bounds.get("today", {}).get("start") == today.isoformat():
        window = bounds[period]
        return date.fromisoformat(window["start"]), date.fromisoformat(window["end"])
    if period in ("today", "yesterday"):
        start = today - timedelta(days=int(period == "yesterday"))
        return start, start + timedelta(days=1)
    if period in ("week", "last_week"):
        start = today - timedelta(days=today.weekday() + (7 if period == "last_week" else 0))
        return start, start + timedelta(days=7)
    if period == "month":
        start = today.replace(day=1)
        return start, (start + timedelta(days=31)).replace(day=1)
    return date(today.year, 1, 1), date(today.year + 1, 1, 1)


def _axis(core, period, local):
    start, end = _bounds(core, period, local.date())
    if period in ("today", "yesterday"):
        labels = [f"{start}T{hour:02d}" for hour in range(24)]
        empty = [0 if start < local.date() or hour <= local.hour else None for hour in range(24)]
        return "hour", labels, empty, [(start.isoformat(), None)]
    monthly = period == "year"
    labels, empty, days = [], [], []
    day = start
    while day < end:
        key = day.isoformat()
        if not monthly or day.day == 1:
            labels.append(key[:7] if monthly else key)
            empty.append(0 if day <= local.date() else None)
        if day <= local.date():
            days.append((key, len(labels) - 1))
        day += timedelta(days=1)
    return "month" if monthly else "day", labels, empty, days


def _count(core, tool, row):
    try:
        # These helpers understand cached input, cache reads/writes, thoughts
        # and the tools whose output already includes reasoning.
        if tool == "gemini":
            return max(0, core._gemini_token_total(row))
        return max(0, core._ledger_token_sum(row, tool))
    except (TypeError, ValueError, OverflowError):
        return 0


def _models(core, tool, day, total):
    rows = day.get("models")
    if not isinstance(rows, dict):
        return {}
    counts = {}
    for name, row in rows.items():
        if isinstance(row, dict):
            amount = _count(core, tool, row)
            if amount:
                counts[name] = amount
    # Older rows can have stale model splits. Never inflate the tool total.
    return counts if sum(counts.values()) <= total else {}


def _valid_hours(values, total):
    return (isinstance(values, list) and len(values) == 24
            and all(type(n) is int and n >= 0 for n in values) and sum(values) == total)


def _hours(day, total, models):
    hours = day.get("hours")
    if not _valid_hours(hours, total):
        hours = None
    separate = day.get("model_hours")
    known = {}
    for name, amount in models.items():
        values = separate.get(name) if isinstance(separate, dict) else None
        if not _valid_hours(values, amount):
            values = day["models"][name].get("hours")
        if _valid_hours(values, amount):
            known[name] = values
    if hours is not None and len(models) == 1 and next(iter(models.values())) == total:
        return hours, {next(iter(models)): hours}
    if known:
        combined = [sum(column) for column in zip(*known.values())]
        if hours is None and sum(combined) == total:
            hours = combined
        elif hours is not None and any(n > h for n, h in zip(combined, hours)):
            known = {}
    return hours, known


def _add(series, index, amount, hours):
    series["total"] += amount
    points = series["points"]
    if index is not None:
        points[index] += amount
        return
    # Merging main and reserve is exact only if both contributions are known.
    for hour, value in enumerate(points):
        if value is not None:
            points[hour] = value + hours[hour] if hours is not None else None


def collect(core, period, now):
    """Project one period. Never start scans, read sync snapshots or repair a ledger."""
    if period not in _PERIODS:
        raise ValueError("invalid period")
    granularity, labels, empty, dates = _axis(core, period, datetime.fromtimestamp(now))
    result = {"period": period, "now": now, "granularity": granularity, "labels": labels, "tools": []}
    # _load_ledger() may restore a sync backup and write it when the file is
    # missing. Only the caller can populate this cache. Don't traverse _sources.
    ledger = core._LEDGER_CACHE.get("data")
    tools = ledger.get("tools") if isinstance(ledger, dict) else None
    if not isinstance(tools, dict):
        return result
    names = {}
    for card in _CARDS:
        series = {"id": card, "total": 0, "points": empty.copy()}
        models = {}
        for tool in _LEDGER_KEYS.get(card, (card,)):
            days = tools.get(tool)
            if not isinstance(days, dict):
                continue
            for key, index in dates:
                day = days.get(key)
                if not isinstance(day, dict):
                    continue
                total = _count(core, tool, day)
                if not total:
                    continue
                counts = _models(core, tool, day, total)
                hours, splits = _hours(day, total, counts) if index is None else (None, {})
                _add(series, index, total, hours)
                for raw_name, amount in counts.items():
                    if raw_name not in names:
                        names[raw_name] = model_id(core, raw_name)
                    name = names[raw_name]
                    if name not in models:
                        models[name] = {"name": name, "total": 0, "points": empty.copy()}
                    _add(models[name], index, amount, splits.get(raw_name))
        if series["total"]:
            series["models"] = sorted(models.values(), key=lambda row: (-row["total"], row["name"]))
            result["tools"].append(series)
    return result
