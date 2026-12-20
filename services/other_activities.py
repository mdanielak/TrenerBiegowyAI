# -*- coding: utf-8 -*-
"""Treningi z zegarka inne niż bieg: polskie nazwy i lista do planu tygodnia."""
from __future__ import annotations

from datetime import date, timedelta

RECENT_DAYS = 14

# Klucz to dyscyplina albo jej odmiana z Garmina (``type`` to „sport/sub_sport”).
_LABELS = {
    "cardio_training": "Kardio", "hiit": "Interwały HIIT", "strength_training": "Siła",
    "yoga": "Joga", "pilates": "Pilates", "cycling": "Rower", "indoor_cycling": "Rower stacjonarny",
    "swimming": "Pływanie", "rowing": "Wioślarstwo", "indoor_rowing": "Ergometr wioślarski",
    "elliptical": "Orbitrek", "stair_climbing": "Schody", "hiking": "Wędrówka",
    "cross_country_skiing": "Narty biegowe", "alpine_skiing": "Narty zjazdowe",
}
# Spacer zegarek dopisuje niemal codziennie, a ćwiczenia oddechowe nie są treningiem.
_SKIPPED = {"running", "walking", "breathing"}


def sport_label(activity_type, name=None) -> str | None:
    """Polska nazwa dyscypliny; None dla biegu, spaceru i ćwiczeń oddechowych."""
    sport, _, sub_sport = str(activity_type or "").partition("/")
    if sport in _SKIPPED or sub_sport in _SKIPPED:
        return None
    return _LABELS.get(sub_sport) or _LABELS.get(sport) or name or "Inny trening"


def other_activities(activities, start: date, end: date) -> list[dict]:
    """Inne treningi od ``start`` do ``end`` włącznie, od najstarszego."""
    rows = []
    for activity in activities or []:
        if not isinstance(activity, dict):
            continue
        day = str(activity.get("date") or "")
        label = sport_label(activity.get("type"), activity.get("name"))
        # Wpis bez dyscypliny mógłby być biegiem: nie zgadujemy.
        if not activity.get("type") or label is None or not start.isoformat() <= day[:10] <= end.isoformat():
            continue
        rows.append({"date": day[:10], "time": day[11:16], "label": label,
                     "duration_min": activity.get("duration_min"),
                     "distance_km": activity.get("distance_km") or None,
                     "avg_hr": activity.get("avg_hr"), "te": activity.get("te")})
    return sorted(rows, key=lambda row: (row["date"], row["time"]))


def recent_other_activities(activities, today: date) -> list[dict]:
    return other_activities(activities, today - timedelta(days=RECENT_DAYS - 1), today)
