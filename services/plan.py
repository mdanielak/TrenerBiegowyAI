# -*- coding: utf-8 -*-
"""Deterministyczne reguły tygodniowego planu treningowego.

Moduł przygotowuje kontekst i egzekwuje dostępność dni, przerwy oraz limity
tygodnia. Reguły pojedynczego treningu należą do modułu struktury treningu.
"""
from __future__ import annotations

import json
import re
from datetime import date as _date, datetime, timedelta, timezone

from services import plan_files, workout_structure
from services.other_activities import recent_other_activities
from services.readiness import readiness_for_day
from services.training_specs import is_race_workout
from services.workout_structure import (
    AEROBIC_KINDS as AEROBIC_KINDS,
    PLAN_KINDS as PLAN_KINDS,
    QUALITY_KINDS as QUALITY_KINDS,
    _append_note,
    normalize_quality_structure,
    fit_workout_structure,
    hr_band as hr_band,
    normalize_pace_target as normalize_pace_target,
    zone_number as zone_number,
)
from services.week_decision import prepare_week_decision, run_duration_limits
from trainer.files import write_atomic
from services.plan_files import week_bounds


parse_pace_target = workout_structure.parse_pace_target
plan_workout_to_garmin = workout_structure.plan_workout_to_garmin

LONG_RUN_DAY_MIN = 40  # krótszy bieg nie jest „długim biegiem” na styku tygodni, nawet u początkujących

_DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_NAMES = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")

_NAME_LIMIT = 60
_DESCRIPTION_LIMIT = 300
_NOTES_LIMIT = 200
_TEXT_LIMIT = 300
_SUMMARY_LIMIT = 600


def as_datetime(value):
    """Przyjmij datę jako tekst RRRR-MM-DD albo obiekt datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise ValueError("Nieprawidłowa data tygodnia. Użyj formatu RRRR-MM-DD.") from exc


def _field(source, name, default=None):
    """Odczytaj pole z obiektu Pydantic albo ze słownika."""
    if source is None:
        return default
    if isinstance(source, dict):
        return source.get(name, default)
    return getattr(source, name, default)


def _readiness_for(data, day):
    """Gotowość dnia; może jej nie być, gdy zegarek nie zebrał pomiarów."""
    try:
        return readiness_for_day(data, day)
    except (KeyError, TypeError, ValueError):
        return None


# Trendy dla AI: średnia z 7 dni wobec 12 tygodni, bez surowych serii.
_TREND_METRICS = ("readiness", "rhr", "hrv", "sleep")


def _plan_trends(data, today) -> dict:
    """Zwięzłe trendy ze statystyk i kilometry z czterech ostatnich pełnych tygodni."""
    from services.data_extract import SnapshotReadResult, SnapshotStatus
    from services.stats import build_stats_report, trend_direction

    report = build_stats_report(snapshot=SnapshotReadResult(status=SnapshotStatus.FRESH, data=data),
                                today=today, weeks=12)
    if report.status != "ok":
        return {}
    metrics = {key: {"recent": report.metrics[key].recent_average, "average": report.metrics[key].average,
                     "direction": trend_direction(report.metrics[key])} for key in _TREND_METRICS}
    completed = [week.distance_km for week in report.weekly if not week.is_current]
    return {"metrics": metrics, "weekly_km": completed[-4:]}


def _mark_days_to_race(days, target_date) -> dict:
    try:
        race = _date.fromisoformat(str(target_date or "")[:10])
    except ValueError:
        return {}
    for day in days:
        day["days_to_race"] = (race - _date.fromisoformat(day["date"])).days
    return {}


def _hard_day_before(previous_plan, activities, monday) -> str | None:
    """Data dnia tuż przed planowanym tygodniem, jeśli był mocny (akcent albo długi bieg w planie, albo bieg
    z wyraźnym efektem beztlenowym z zegarka); inaczej None."""
    day_before = (monday - timedelta(days=1)).isoformat()
    for workout in (previous_plan or {}).get("workouts") or []:
        if isinstance(workout, dict) and workout.get("date") == day_before and workout.get("type") in _HARD_KINDS:
            return day_before
    from services.readiness import longest_before, yesterday_load
    # Siła, kardio i joga (bez dystansu) są na razie tylko informacją dla trenera, nie twardą zasadą.
    activities = [a for a in activities or [] if isinstance(a, dict) and a.get("distance_km") != 0]
    # Bez zapisanego planu (np. pierwszy plan w aplikacji) decyduje zegarek: mocny trening (progi oceny gotowości)
    # albo bieg co najmniej w 3/4 tak długi jak najdłuższy z ostatnich tygodni — to był długi bieg.
    if yesterday_load(activities, monday.isoformat()) == "hard":
        return day_before
    longest = longest_before(activities, day_before) or 0
    sunday_runs = [a.get("duration_min") or 0 for a in activities or []
                   if isinstance(a, dict) and str(a.get("date") or "")[:10] == day_before
                   and str(a.get("type") or "").startswith("running")]
    if sunday_runs and longest and max(sunday_runs) >= max(LONG_RUN_DAY_MIN, 0.75 * longest):
        return day_before
    return None


def build_plan_context(*, snapshot_data, profile, preferences, today=None, week_start=None,
                        snapshot_status=None, snapshot_timestamp=None) -> dict:
    """Zbuduj kontekst planu: profil, dostępność, przerwy, obciążenie i gotowość."""
    from ai.context import _compute_weekly_load, _goal_from_profile, _load_runner_profile, training_signals
    from trainer.preferences import get_active_pause, get_weekly_availability

    current = as_datetime(today) or datetime.now()
    anchor = as_datetime(week_start) or current
    monday, sunday = week_bounds(anchor)
    data = snapshot_data or {}
    preferences = preferences or {}

    availability = get_weekly_availability()
    days = []
    for index in range(7):
        day_date = monday + timedelta(days=index)
        day_key = _DAY_KEYS[index]
        slot = availability.get(day_key) or {}
        day_text = day_date.date().isoformat()
        pause = get_active_pause(day_text)
        readiness = _readiness_for(data, day_text)
        # Minionych dni nie da się już przebiec: AI ich nie planuje, a wysyłka nie trafi wstecz na zegarek.
        past = day_date.date() < current.date()
        days.append({
            "date": day_text,
            "day": day_key,
            "weekday": _WEEKDAY_NAMES[index],
            "available": bool(slot.get("available")) and not past,
            "past": past,
            "min_minutes": int(slot.get("min_minutes") or 0),
            "max_minutes": int(slot.get("max_minutes") or 0),
            "pause_reason": (pause or {}).get("reason") if pause else None,
            "readiness_score": (readiness or {}).get("score"),
            "readiness_level": (readiness or {}).get("level"),
        })

    history = []
    for offset in range(7, -1, -1):
        day_text = (current - timedelta(days=offset)).date().isoformat()
        readiness = _readiness_for(data, day_text)
        history.append({
            "date": day_text,
            "score": (readiness or {}).get("score"),
            "level": (readiness or {}).get("level"),
        })

    training = training_signals(data, current)
    previous_week = _compute_weekly_load(data, current - timedelta(days=7))
    trends = _plan_trends(data, current.date())
    try:
        previous_plan = load_week_plan(monday - timedelta(days=7))  # tydzień przed planowanym, nie przed dzisiejszym
    except (OSError, ValueError):
        previous_plan = None
    runner, user_note, strategy_text = prepare_week_decision(
        data=data, profile=profile, today=current.date(), monday=monday.date(),
        previous_plan=previous_plan, journal=training.get("journal"), trends=trends,
    )
    # Dni, w których biegacz ma czas: ich okna to naturalny sufit tygodnia, który model widzi od razu.
    window_total = sum(day["max_minutes"] for day in days if day["available"] and not day["pause_reason"])
    runner["window_cap_min"] = window_total or None

    return {
        "week_start": monday.date().isoformat(),
        "week_end": sunday.date().isoformat(),
        "week_days": days,
        "max_quality_sessions": int(preferences.get("max_quality_sessions_per_week", 1) or 0),
        "hr_zone_floors": (profile or {}).get("hr_zone_floors"),
        "profile": profile or {},
        # Cel z tego samego profilu, z którego liczony jest profil biegacza (a nie drugi odczyt z dysku).
        "goal": _goal_from_profile(profile or _load_runner_profile()),
        "recent_activities": training.get("recent_activities") or [],
        "other_activities": recent_other_activities(data.get("activities"), current.date()),
        "weekly_load": training.get("weekly_load") or {},
        "previous_weekly_load": previous_week,
        "readiness_history": history,
        "health_metrics": training.get("health_metrics") or {},
        "hrv_alert": training.get("hrv_alert"),
        "trends": trends,
        "runner": runner,
        "journal": training.get("journal"),
        "user_note": user_note,
        "strategy_text": strategy_text,
        "hard_day_before": _hard_day_before(previous_plan, data.get("activities"), monday.date()),
        # Każdy dzień zna odległość do startu: model nie liczy tego sam (zdarzały mu się pomyłki o tydzień).
        **_mark_days_to_race(days, (profile or {}).get("target_date")),
        "race_date": str((profile or {}).get("target_date") or "")[:10] or None,
        "race_name": (profile or {}).get("target_race"),
        "snapshot_status": snapshot_status,
        "snapshot_timestamp": snapshot_timestamp or (data.get("timestamp") if isinstance(data, dict) else None),
    }


def _clip_duration(duration, min_minutes, max_minutes):
    """Skróć sesję do górnej granicy okna dostępności.

    Dolna granica okna to czas, jakim biegacz dysponuje, a nie wymagana długość treningu:
    krótszej sesji nie wydłużamy.
    """
    if duration is None:
        return None, False
    high = int(max_minutes or 0)
    if high <= 0 or duration <= high:
        return duration, False
    return high, True


def _limit_training_days(workouts, runner) -> None:
    """Najwyżej tyle treningów, ile biegacz wybrał w kreatorze; odpadają najkrótsze biegi łatwe."""
    frequency = (runner or {}).get("frequency")
    training = [w for w in workouts if w["type"] != "rest"]
    if not frequency or len(training) <= frequency:
        return
    extra = sorted((w for w in training if w["type"] in ("easy", "recovery")), key=lambda w: w["duration_min"] or 0)
    for workout in extra[:len(training) - frequency]:
        workout.update(type="rest", name="Odpoczynek", duration_min=None, distance_km=None, hr_zone=None,
                       hr_target=None, pace_target=None)
        word = "trening" if frequency == 1 else "treningi" if frequency <= 4 else "treningów"
        workout["notes"] = _append_note(workout["notes"], f"Zmieniono na odpoczynek: wybrano {frequency} {word} w tygodniu.")


_HARD_KINDS = QUALITY_KINDS + ("long",)


def _make_easy(workout, note) -> None:
    """Mocny trening staje się spokojnym biegiem w Z2, bez odcinków."""
    workout.update(type="easy", pace_target=None, hr_zone="Z2")
    for key in ("repetitions", "work_seconds", "work_meters", "rest_seconds"):
        workout.pop(key, None)
    workout["notes"] = _append_note(workout.get("notes"), note)


def _second_hard_day(workouts, hard_day_before=None):
    """Pierwszy mocny dzień (akcent albo długi bieg), który stoi tuż po innym mocnym dniu, albo None."""
    previous_hard = hard_day_before
    for workout in workouts:
        try:
            day = _date.fromisoformat(str(workout.get("date") or ""))
        except ValueError:
            continue
        if workout["type"] not in _HARD_KINDS:
            continue
        if previous_hard is not None and (day - previous_hard).days == 1:
            return workout
        previous_hard = day
    return None


def _space_hard_days(workouts, hard_day_before=None) -> None:
    """Dwa mocne dni z rzędu (akcent albo długi bieg): drugi z nich staje się spokojnym biegiem.

    Po akcencie i po długim biegu organizm potrzebuje dnia na regenerację — prompt to zaleca,
    a ta funkcja pilnuje, gdy model się nie posłucha. ``hard_day_before``: data mocnego dnia tuż przed
    planowanym tygodniem (np. niedzielny długi bieg), żeby poniedziałek nie był akcentem.
    """
    while (workout := _second_hard_day(workouts, hard_day_before)) is not None:
        _make_easy(workout, "Zmieniono na spokojny bieg: dzień po akcencie albo długim biegu "
                            "organizm potrzebuje regeneracji.")


def _week_minutes(workouts) -> int:
    return sum(w.get("duration_min") or 0 for w in workouts if w["type"] != "rest")


def week_rule_problem(workouts, *, week_cap_min=None) -> str | None:
    """Czy tydzień łamie bezpieczniki planu: komunikat dla biegacza albo None.

    Te same reguły, które ``normalize_plan`` naprawia w planie od AI; ręczna zmiana treningu ich nie łamie.
    """
    if _second_hard_day(workouts) is not None:
        return ("Dwa mocne treningi (akcent albo długi bieg) stanęłyby dzień po dniu. "
                "Między nimi potrzebny jest dzień spokojniejszy.")
    share = _long_run_over_share(workouts)
    if share:
        return f"Długi bieg może trwać najwyżej {share[1]} min: nie dłużej niż pozostałe biegi tygodnia razem."
    if week_cap_min and _week_minutes(workouts) > week_cap_min:
        return f"Tydzień przekroczyłby limit {week_cap_min} min biegania ustalony przy układaniu planu."
    return None


_DAY_REFERENCE = re.compile(r"\b([Dd])zień (przed|po) (długim biegiem|długim biegu|akcentem|akcencie|startem|starcie)")
_REFERENCE_KINDS = {"długim biegiem": ("long",), "długim biegu": ("long",), "akcentem": QUALITY_KINDS,
                    "akcencie": QUALITY_KINDS, "startem": ("race",), "starcie": ("race",)}


def _fix_day_references(workouts) -> None:
    """„Dzień przed długim biegiem” tylko wtedy, gdy następny dzień naprawdę jest długim biegiem.

    Model myli dni mimo reguły w prompcie; przy niezgodności zostaje ogólne „przed długim biegiem”.
    """
    kinds = ["race" if is_race_workout(w) else w["type"] for w in workouts]
    for index, workout in enumerate(workouts):
        def check(match, index=index):
            neighbour = index + (1 if match.group(2) == "przed" else -1)
            wanted = _REFERENCE_KINDS[match.group(3)]
            if 0 <= neighbour < len(kinds) and kinds[neighbour] in wanted:
                return match.group(0)
            lead = "P" if match.group(1) == "D" else "p"
            if not any(kind in wanted for kind in kinds):  # np. długi bieg zamieniony przy bólu: odwołanie neutralne
                return f"{lead}{match.group(2)[1:]} " + ("kolejnym treningiem" if match.group(2) == "przed"
                                                         else "poprzednim treningu")
            return f"{lead}{match.group(2)[1:]} {match.group(3)}"
        for key in ("description", "notes", "name"):
            if workout.get(key):
                workout[key] = _DAY_REFERENCE.sub(check, workout[key])


def _long_run_over_share(workouts):
    """(długi bieg, limit), gdy długi bieg jest dłuższy niż pozostałe biegi tygodnia razem; inaczej None.

    Przy 3–4 biegach w tygodniu długi bieg naturalnie zbiera 35–45% czasu; ponad połowę uznaje się za za dużo.
    Przy dwóch biegach reguła nie działa (wtedy byłyby równe), więc obowiązuje od trzech biegów.
    """
    runs = [w for w in workouts if w["type"] != "rest" and w.get("duration_min")]
    long_runs = [w for w in runs if w["type"] == "long"]
    if len(runs) < 3 or not long_runs:
        return None
    long_run = long_runs[0]
    others = [w["duration_min"] for w in runs if w is not long_run]
    limit = max(sum(others), max(others))
    return (long_run, limit) if long_run["duration_min"] > limit else None


def _limit_long_run_share(workouts) -> None:
    """Długi bieg nie dłuższy niż wszystkie pozostałe biegi tygodnia razem (najwyżej połowa tygodnia)."""
    share = _long_run_over_share(workouts)
    if not share:
        return
    long_run, limit = share
    before = long_run["duration_min"]
    if long_run["distance_km"]:
        long_run["distance_km"] = round(long_run["distance_km"] * limit / before, 1)
    long_run["duration_min"] = limit
    long_run["notes"] = _append_note(long_run["notes"], (
        f"Skrócono do {limit} min: długi bieg nie powinien zajmować więcej niż połowę czasu tygodnia."))


def _limit_week_minutes(workouts, runner) -> None:
    """Przytnij tydzień do limitu z profilu biegacza (zwykły tydzień razy mnożnik decyzji tygodnia).

    Biegi spokojne i długi skracają się proporcjonalnie (długi zostaje najdłuższy), żaden poniżej 20 minut
    (15 przy bardzo małym limicie); potem akcenty i długi bieg, a na końcu najkrótsze biegi stają się odpoczynkiem.
    Przy krótkiej historii z zegarka limitu nie ma — nie wiemy jeszcze, ile ktoś biega.
    """
    cap = (runner or {}).get("week_cap_min")  # ta sama liczba, którą model dostał w LIMITACH APLIKACJI
    if not cap:
        return
    aerobic = [w for w in workouts if w["type"] in AEROBIC_KINDS and w["duration_min"]]
    fixed = sum(w["duration_min"] or 0 for w in workouts if w["type"] != "rest" and w not in aerobic)
    adjustable = sum(w["duration_min"] for w in aerobic)
    if fixed + adjustable <= cap:
        return
    # Najkrótszy sensowny bieg: 20 min, a przy bardzo małym limicie (np. tydzień regeneracji) 15 min,
    # żeby zmieściły się wszystkie biegi, zamiast od razu je zabierać.
    runs = [w for w in workouts if w["type"] != "rest" and w["duration_min"]]
    floor = 20 if cap >= 20 * len(runs) else 15
    factor = max(cap - fixed, 0) / adjustable if adjustable else 0
    for workout in aerobic:
        before = workout["duration_min"]
        after = max(floor, int(before * factor))
        if after >= before:
            continue
        _shorten(workout, after, cap)
    total = lambda: _week_minutes(workouts)  # noqa: E731
    # Najpierw krócej: akcenty (do 30 min) i długi bieg (do najdłuższego biegu łatwego) — liczba biegów zostaje,
    # jak obiecuje taper. Dopiero gdy to nie wystarczy, najkrótsze biegi spokojne stają się odpoczynkiem.
    for workout in [w for w in workouts if w["type"] in QUALITY_KINDS]:
        excess = total() - cap
        if excess > 0 and workout["duration_min"] > 30:
            _shorten(workout, max(30, workout["duration_min"] - excess), cap)
    easy_top = max((w["duration_min"] for w in workouts if w["type"] in ("easy", "recovery") and w["duration_min"]),
                   default=floor)
    for workout in [w for w in workouts if w["type"] == "long"]:
        excess = total() - cap
        if excess > 0 and workout["duration_min"] > easy_top:
            _shorten(workout, max(easy_top, workout["duration_min"] - excess), cap)
    while total() > cap:
        candidates = (w for w in workouts if w["type"] != "rest" and w["duration_min"])
        shortest = min(candidates, key=lambda w: (w["type"] not in ("easy", "recovery"), w["duration_min"]))
        _make_rest(shortest, f"Zmieniono na odpoczynek: limit czasu tygodnia ({cap} min).")


def _shorten(workout, after, cap) -> None:
    before = workout["duration_min"]
    if workout.get("distance_km"):
        workout["distance_km"] = round(workout["distance_km"] * after / before, 1)
    workout["duration_min"] = after
    workout["notes"] = _append_note(workout["notes"], f"Skrócono do {after} min: limit czasu tygodnia ({cap} min).")


def _make_rest(workout, note) -> None:
    workout.update(type="rest", name="Odpoczynek", duration_min=None, distance_km=None, hr_zone=None,
                   hr_target=None, pace_target=None)
    for key in ("repetitions", "work_seconds", "work_meters", "rest_seconds"):
        workout.pop(key, None)
    workout["notes"] = _append_note(workout["notes"], note)


def _trim(text, limit):
    """Skróć tekst do limitu znaków na granicy słowa, z wielokropkiem na końcu."""
    if text is None:
        return ""
    value = str(text).strip()
    if len(value) <= limit:
        return value
    cut = value[:limit - 1]
    if " " in cut:
        cut = cut[:cut.rindex(" ")]
    return cut.rstrip(" ,;:—-") + "…"


def _default_week_days(context):
    """Zbuduj tygodń bez informacji o dostępności, gdy kontekst ich nie zawiera."""
    start = context.get("week_start")
    if not start:
        return []
    monday, _ = week_bounds(datetime.fromisoformat(str(start)[:10]))
    return [{
        "date": (monday + timedelta(days=index)).isoformat(),
        "day": _DAY_KEYS[index],
        "weekday": _WEEKDAY_NAMES[index],
        "available": True,
        "min_minutes": 0,
        "max_minutes": 0,
        "pause_reason": None,
        "readiness_score": None,
        "readiness_level": None,
    } for index in range(7)]


def _empty_workout():
    """Pusty zapis treningu przed wypełnieniem regułami."""
    return {
        "kind": "rest",
        "name": "Odpoczynek",
        "description": "",
        "duration_min": None,
        "distance_km": None,
        "hr_zone": None,
        "pace_target": None,
        "repetitions": None,
        "work_seconds": None,
        "work_meters": None,
        "rest_seconds": None,
        "notes": "",
    }


def _clip_to_window(entry, notes, max_minutes) -> None:
    """Skróć trening do okna dostępności dnia i dopisz o tym uwagę."""
    clipped, changed = _clip_duration(entry["duration_min"], 0, max_minutes)
    if changed:
        entry["duration_min"] = clipped
        notes.append(f"Skrócono do {clipped} min (limit dostępności w tym dniu).")


def _settle_aerobic(entry, notes, max_minutes, default_zone=2) -> None:
    """Bieg spokojny: uzupełnij brakującą strefę i przytnij czas do okna dnia."""
    zone = zone_number(entry["hr_zone"])
    if zone is None:
        zone = default_zone
        notes.append(f"Uzupełniono brakującą strefę tętna: Z{zone}.")
    entry["hr_zone"] = zone
    _clip_to_window(entry, notes, max_minutes)


def _normalize_day(day, workout, floors):
    """Zastosuj reguły dnia i zwróć finalny zapis treningu."""
    available = bool(day.get("available"))
    pause_reason = day.get("pause_reason")
    min_minutes = int(day.get("min_minutes") or 0)
    max_minutes = int(day.get("max_minutes") or 0)
    notes = []

    entry = _empty_workout()
    forced_rest = (not available) or bool(pause_reason)

    if forced_rest:
        entry["kind"] = "rest"
        entry["name"] = "Odpoczynek"
        entry["description"] = pause_reason or ("Ten dzień już minął." if day.get("past")
                                                else "Dzień bez zadeklarowanej dostępności.")
        # Dzień wolny z ćwiczeniami siłowymi od modelu (moduł prewencji): opis zostaje, rodzaj zawsze „rest”.
        if not day.get("past") and workout is not None and _field(workout, "kind") == "rest":
            described = _trim(_field(workout, "description"), _DESCRIPTION_LIMIT)
            if described:
                entry["name"] = _trim(_field(workout, "name"), _NAME_LIMIT) or "Odpoczynek"
                entry["description"] = f"{pause_reason}. {described}" if pause_reason else described
    elif workout is None:
        entry["kind"] = "rest"
        entry["name"] = "Odpoczynek"
    else:
        kind = _field(workout, "kind") or ""
        entry["kind"] = kind if kind in PLAN_KINDS else "easy"
        if kind not in PLAN_KINDS:
            notes.append("Zmieniono na bieg łatwy (nieznany rodzaj treningu).")
        entry["name"] = _trim(_field(workout, "name"), _NAME_LIMIT) or "Trening"
        entry["description"] = _trim(_field(workout, "description"), _DESCRIPTION_LIMIT)
        entry["duration_min"] = _field(workout, "duration_min")
        entry["distance_km"] = _field(workout, "distance_km")
        entry["hr_zone"] = _field(workout, "hr_zone")
        entry["pace_target"] = _field(workout, "pace_target")
        entry["repetitions"] = _field(workout, "repetitions")
        entry["work_seconds"] = _field(workout, "work_seconds")
        entry["work_meters"] = _field(workout, "work_meters")
        entry["rest_seconds"] = _field(workout, "rest_seconds")
        entry["notes"] = _trim(_field(workout, "notes"), _NOTES_LIMIT)

    kind = entry["kind"]

    if kind == "rest":
        entry["duration_min"] = None
        entry["distance_km"] = None
        entry["hr_zone"] = None
        entry["pace_target"] = None
        entry["repetitions"] = None
        entry["work_seconds"] = None
        entry["work_meters"] = None
        entry["rest_seconds"] = None
        entry["name"] = entry["name"] or "Odpoczynek"
        return _finish_day(day, entry, notes, floors)

    if kind in AEROBIC_KINDS:
        _settle_aerobic(entry, notes, max_minutes, default_zone=2 if kind in ("easy", "long") else 1)

    kind = normalize_quality_structure(entry, notes)

    if kind == "long" and entry["duration_min"] is None:
        notes.append("Zmieniono na bieg łatwy (brak czasu treningu).")
        entry["kind"] = "easy"

    if entry["kind"] != kind and entry["kind"] in AEROBIC_KINDS:
        _settle_aerobic(entry, notes, max_minutes)

    if entry["kind"] != "rest" and entry["duration_min"] is None:
        entry["duration_min"] = min_minutes
        if entry["kind"] in AEROBIC_KINDS:
            _clip_to_window(entry, notes, max_minutes)

    return _finish_day(day, entry, notes, floors)


def _finish_day(day, entry, notes, floors):
    """Domknij zapis dnia: tempo, zakres tętna, uwagi i klucze zgodne ze schematem."""
    kind = entry["kind"]
    if kind == "rest":
        pace_target = None
        hr_zone = None
        hr_target = None
    else:
        pace_target = normalize_pace_target(entry["pace_target"])
        hr_zone = zone_number(entry["hr_zone"])
        hr_target = hr_band(hr_zone, floors)

    combined = entry["notes"]
    for note in notes:
        combined = f"{combined}; {note}" if combined else note

    workout = {
        "day": day.get("day"),
        "date": day.get("date"),
        "type": kind,
        "name": entry["name"] or "Trening",
        "description": entry["description"],
        "distance_km": entry["distance_km"],
        "duration_min": entry["duration_min"],
        "pace_target": pace_target,
        "hr_target": hr_target,
        "hr_zone": f"Z{hr_zone}" if hr_zone else None,
        "garmin_upload": False,
        "garmin_workout_id": None,
        "notes": _trim(combined, _NOTES_LIMIT),
    }
    if kind == "intervals":
        workout["repetitions"] = entry["repetitions"]
        workout["work_seconds"] = entry["work_seconds"]
        if entry.get("work_meters"):
            workout["work_meters"] = entry["work_meters"]
        workout["rest_seconds"] = entry["rest_seconds"]
    return workout


def _quality_limit_text(limit: int) -> str:
    """Limit treningów jakościowych po polsku, z poprawną liczbą mnogą."""
    if limit <= 0:
        return "bez treningów jakościowych w tygodniu"
    if limit == 1:
        return "limit 1 treningu jakościowego w tygodniu"
    word = "treningi" if limit <= 4 else "treningów"
    return f"limit {limit} {word} jakościowych w tygodniu"


def _decision_reason(runner) -> str:
    from services.week_decision import decision_reason
    return decision_reason(runner)


def normalize_plan(response, *, context) -> dict:
    """Zamień odpowiedź AI na plan tygodniowy zgodny z regułami i schematem pliku."""
    context = context or {}
    floors = context.get("hr_zone_floors") or {}
    runner = context.get("runner") or {}
    from services.runner_profile import quality_sessions_limit
    # Ta sama liczba, którą model dostał w regułach tygodnia i w LIMITY TYGODNIA.
    max_quality = quality_sessions_limit(runner, context.get("max_quality_sessions"))

    week_days = list(context.get("week_days") or []) or _default_week_days(context)
    dates = [day.get("date") for day in week_days]

    by_date = {}
    for workout in _field(response, "workouts", []) or []:
        date = _field(workout, "date")
        if date in dates and date not in by_date:
            by_date[date] = workout

    workouts = [_normalize_day(day, by_date.get(day.get("date")), floors) for day in week_days]

    race_date = context.get("race_date")
    if runner.get("decision_cause") == "after_short_race" and race_date:
        recovery_days = {str(_date.fromisoformat(race_date) + timedelta(days=n)) for n in (1, 2)}
        for workout in workouts:
            if workout["type"] in QUALITY_KINDS and workout.get("date") in recovery_days:
                _make_easy(workout, "Zmieniono na spokojny bieg: 1–2 dni po starcie "
                                    "tylko spokojnie, akcent najwcześniej trzeciego dnia.")
    # Początkujący (także po powrocie z przerwy): bez mocnych akcentów; przebieżki w opisie biegu łatwego są w porządku.
    beginner = runner.get("level") == "poczatkujacy"
    quality = [index for index, workout in enumerate(workouts) if workout["type"] in QUALITY_KINDS]
    for index in quality[max_quality:]:
        _make_easy(workouts[index], (
            "Zmieniono na spokojny bieg: na tym etapie bez mocnych akcentów (przebieżki są w porządku)." if beginner
            else f"Zmieniono na bieg łatwy ({_quality_limit_text(max_quality)})."))

    race_date = context.get("race_date")
    for workout in workouts:
        if race_date and workout.get("date") == race_date:
            # Dzień startu: zawody nie są treningiem planu i nie liczą się do limitów tygodnia.
            _make_rest(workout, "Dzień startu — powodzenia. Zawody nie liczą się do limitów tygodnia.")
            workout["name"] = f"Start: {context.get('race_name') or 'zawody'}"
    if runner.get("decision_cause") == "pain":
        for workout in workouts:
            if workout["type"] == "long":
                workout["type"] = "easy"
                workout["notes"] = _append_note(workout["notes"], "Zmieniono na spokojny bieg: ból w dzienniku, "
                                                                  "w tym tygodniu bez długiego biegu.")

    long_runs = [index for index, workout in enumerate(workouts) if workout["type"] == "long"]
    for index in long_runs[1:]:
        workouts[index]["type"] = "easy"
        workouts[index]["notes"] = _append_note(
            workouts[index]["notes"], "Zmieniono na bieg łatwy (limit 1 długiego biegu w tygodniu).")

    hard_before = context.get("hard_day_before")
    _space_hard_days(workouts, _date.fromisoformat(hard_before) if hard_before else None)

    for index, workout in enumerate(workouts):
        if workout["type"] == "rest":
            continue
        day = week_days[index]
        if workout["type"] in AEROBIC_KINDS:
            zone = zone_number(workout["hr_zone"])
            if zone is None:
                zone = 2
                workout["hr_zone"] = "Z2"
                workout["notes"] = _append_note(workout["notes"], "Uzupełniono brakującą strefę tętna: Z2.")
            workout["hr_target"] = hr_band(zone, floors)
        clipped, changed = _clip_duration(workout["duration_min"], day.get("min_minutes"), day.get("max_minutes"))
        if changed:
            workout["duration_min"] = clipped
            workout["notes"] = _append_note(
                workout["notes"], f"Skrócono do {clipped} min (limit dostępności w tym dniu).")

    # Bez historii biegów długość zostaje w gestii AI (reguła w prompcie). Z profilem biegacza:
    # ta sama liczba, którą model dostał w LIMITACH APLIKACJI.
    duration_limits = run_duration_limits(runner, context.get("recent_activities"))
    if duration_limits:
        # Akcent (z rozgrzewką i schłodzeniem) też nie dłuższy niż najdłuższy niedawny bieg.
        easy = duration_limits.easy
        limits = {"long": duration_limits.long, "easy": easy, "recovery": easy,
                  **{kind: easy for kind in QUALITY_KINDS}}
        for workout in workouts:
            limit, minutes = limits.get(workout["type"]), workout["duration_min"]
            if limit and minutes and minutes > limit:
                if workout["distance_km"]:
                    workout["distance_km"] = round(workout["distance_km"] * limit / minutes, 1)
                workout["duration_min"] = limit
                workout["notes"] = _append_note(
                    workout["notes"], f"Skrócono do {limit} min: najdłuższy z ostatnich biegów trwał "
                                      f"{duration_limits.longest} min, a długość rośnie stopniowo.")

    _limit_training_days(workouts, runner)
    _limit_long_run_share(workouts)
    _limit_week_minutes(workouts, runner)
    for workout in workouts:
        fit_workout_structure(workout, runner=runner, floors=floors)
    _limit_long_run_share(workouts)
    _fix_day_references(workouts)

    # Tydzień liczy aplikacja: data od modelu (np. pomylony rok) zapisałaby plan pod złą ścieżką.
    start_date = context.get("week_start") or _field(response, "start_date")
    end_date = context.get("week_end") or _field(response, "end_date")

    return {
        "start_date": start_date,
        "end_date": end_date,
        "priority": "normal",
        "focus": _trim(_field(response, "focus"), _TEXT_LIMIT),
        "summary": _trim(_field(response, "summary"), _SUMMARY_LIMIT),
        "week_decision": runner.get("decision"),
        "week_decision_reason": _decision_reason(runner) if runner.get("decision") else None,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        # Limity, którymi plan był sprawdzany: widok i ręczna edycja korzystają z tych samych liczb.
        "quality_limit": max_quality,
        "week_cap_min": runner.get("week_cap_min"),
        "workouts": workouts,
    }


def save_plan(plan, *, plans_dir=None):
    """Zapisz plan atomowo jako JSON i zapisz jego bliźniaczy CSV."""
    monday = datetime.strptime(plan["start_date"], "%Y-%m-%d")
    path = plan_files.plan_path(monday, plans_dir)
    write_atomic(path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    plan_files.write_plan_csv(plan, path.with_suffix(".csv"))
    return path


def load_week_plan(day, *, plans_dir=None):
    """Wczytaj plan obejmujący wskazany dzień albo None."""
    return plan_files.load_plan(day, plans_dir)


def previous_week_load(data, monday):
    """Obciążenie tygodnia poprzedzającego podany poniedziałek (km, min, sesje)."""
    from ai.context import _compute_weekly_load
    return _compute_weekly_load(data, monday - timedelta(days=7))
