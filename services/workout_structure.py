# -*- coding: utf-8 -*-
"""Struktura treningu z planu: cel, dawka, powtórzenia i kroki zegarka."""
from __future__ import annotations

import re
from math import ceil

PLAN_KINDS = ("easy", "recovery", "long", "tempo", "threshold", "intervals", "rest")
QUALITY_KINDS = ("tempo", "threshold", "intervals")
AEROBIC_KINDS = ("easy", "recovery", "long")


# Akcent bez tempa celuje w strefę tętna; poniżej Z3 to nie jest akcent.
QUALITY_MIN_ZONE = 3


_PACE_RE = re.compile(r"^(\d{1,2}):([0-5]\d)$")
_PACE_SPLIT_RE = re.compile(r"[-–]")
_PACE_UNIT_RE = re.compile(r"\s*(?:min\s*)?/\s*km\s*$", re.IGNORECASE)


def _pace_seconds(value) -> int | None:
    """Zamień 'M:SS' na liczbę sekund; format niepoprawny zwraca None."""
    if not isinstance(value, str):
        return None
    match = _PACE_RE.match(value.strip())
    if match is None:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def _format_pace(seconds: int) -> str:
    """Zamień liczbę sekund na 'M:SS'."""
    return f"{seconds // 60}:{seconds % 60:02d}"


def parse_pace_target(value) -> tuple[int, int] | None:
    """Rozłóż tempo docelowe na parę (szybsze, wolniejsze) w sekundach."""
    if not isinstance(value, str):
        return None
    text = _PACE_UNIT_RE.sub("", value)
    parts = [part.strip() for part in _PACE_SPLIT_RE.split(text) if part.strip()]
    if not parts or len(parts) > 2:
        return None
    seconds = []
    for part in parts:
        parsed = _pace_seconds(part)
        if parsed is None:
            return None
        seconds.append(parsed)
    if len(seconds) == 1:
        return seconds[0], seconds[0]
    return min(seconds), max(seconds)


def normalize_pace_target(value) -> str | None:
    """Ujednolic tempo docelowe do 'M:SS' albo 'M:SS-M:SS' (szybsza granica first)."""
    parsed = parse_pace_target(value)
    if parsed is None:
        return None
    faster, slower = parsed
    if faster == slower:
        return _format_pace(faster)
    return f"{_format_pace(faster)}-{_format_pace(slower)}"


def zone_number(value) -> int | None:
    """Odczytaj numer strefy z tekstu 'Z2' albo z liczby."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 5 else None
    if isinstance(value, str):
        text = value.strip().upper()
        if text.startswith("Z"):
            text = text[1:]
        try:
            number = int(text)
        except ValueError:
            return None
        return number if 1 <= number <= 5 else None
    return None


def hr_band(zone_number_value, floors) -> str | None:
    """Zbuduj tekst zakresu tętna ze progów stref ('122-136 bpm', '173+ bpm')."""
    if not isinstance(floors, dict):
        return None
    zone = zone_number(zone_number_value)
    if zone is None:
        return None
    low = floors.get(f"z{zone}")
    if low is None:
        return None
    try:
        low_value = int(low)
    except (TypeError, ValueError):
        return None
    if zone == 5:
        return f"{low_value}+ bpm"
    high = floors.get(f"z{zone + 1}")
    if high is None:
        return f"od {low_value} bpm"
    try:
        high_value = int(high)
    except (TypeError, ValueError):
        return None
    return f"{low_value}-{high_value - 1} bpm"


# Dawka części głównej ciągłego akcentu (core/04): bieg progowy do ok. 30 min, tempo (maratonu) do ok. 40 min
# (u zaawansowanego maratończyka do 60 min).
CONTINUOUS_DOSE_MAX = {"threshold": 30, "tempo": 40}
_MAIN_PART = re.compile(r"(\d{1,2})\s*min\w*\s+(?:\w+\s+){0,2}?(?:biegu\s+progow\w*|progow\w*|w\s+tempie|tempem|"
                        r"„?komfortowo\s+trudno)", re.IGNORECASE)
_EMERGENCY_SPLIT = re.compile(r"przy\s+zmęczeni|w\s+razie\s+zmęczeni|wariant\s+awaryjn|gdy\s+brakuje\s+czasu|jeśli\s+brakuje",
                              re.IGNORECASE)
RUN_PHASE_MIN = 5
WARMUP_PACE = ("6:45", "7:45")
COOLDOWN_PACE = ("6:15", "7:45")
WARMUP_COOLDOWN_MIN = 2 * RUN_PHASE_MIN


def _running_phases(minutes):
    # Zostaw przynajmniej minutę części głównej nawet w bardzo krótkim treningu.
    phase_min = min(RUN_PHASE_MIN, max(0, (int(minutes) - 1) // 2))
    return {"warmup_min": phase_min, "cooldown_min": phase_min,
            "phase_paces": {"warmup": WARMUP_PACE, "cooldown": COOLDOWN_PACE}}


def _described_main_minutes(workout) -> int | None:
    text = _EMERGENCY_SPLIT.split(str(workout.get("description") or ""), maxsplit=1)[0]
    match = _MAIN_PART.search(text)
    return int(match.group(1)) if match and int(match.group(1)) >= 10 else None


def _fit_continuous_quality(workout, runner, *, apply_dose) -> None:
    """Skróć część główną do wartości z opisu lub do limitu dawki."""
    if workout["type"] not in CONTINUOUS_DOSE_MAX or not workout.get("duration_min"):
        return
    before = workout["duration_min"]
    main = before - WARMUP_COOLDOWN_MIN
    wanted = min(main, _described_main_minutes(workout) or main)
    max_dose = (60 if workout["type"] == "tempo"
                and (runner or {}).get("level") == "zaawansowany"
                and (runner or {}).get("goal_distance") == "marathon"
                else CONTINUOUS_DOSE_MAX[workout["type"]])
    if apply_dose:
        wanted = min(wanted, max_dose)
    if wanted < main and wanted >= 10:
        workout["duration_min"] = wanted + WARMUP_COOLDOWN_MIN
        if workout.get("distance_km"):
            workout["distance_km"] = round(workout["distance_km"] * workout["duration_min"] / before, 1)
        workout["name"] = str(workout.get("name") or "").replace(
            f"{before} min", f"{workout['duration_min']} min",
        )
        workout["notes"] = _append_note(workout.get("notes"), (
            f"Część główna {wanted} min (zegarek: {RUN_PHASE_MIN} min rozgrzewki, {wanted} min, "
            f"{RUN_PHASE_MIN} min schłodzenia)."))


def estimate_interval_seconds(work_m, pace_target) -> int:
    pace = parse_pace_target(pace_target)
    seconds_per_km = pace[1] if pace else 300
    return round(work_m * seconds_per_km / 1000)


def _fit_intervals_to_duration(workout) -> None:
    """Dopasuj powtórzenia i czas do kroków zegarka oraz limitu dnia."""
    target = workout.get("duration_min")
    if workout.get("type") != "intervals" or not target:
        return
    reps = workout.get("repetitions")
    rest_s = workout.get("rest_seconds") or 0
    if not reps:
        return
    work_s = workout.get("work_seconds")
    if workout.get("work_meters"):
        work_s = estimate_interval_seconds(workout["work_meters"], workout.get("pace_target"))
    if not work_s:
        return

    def total_seconds(count):
        return WARMUP_COOLDOWN_MIN * 60 + count * work_s + (count - 1) * rest_s

    fitted = next((count for count in range(reps, min(reps, 2) - 1, -1) if total_seconds(count) <= target * 60), None)
    if fitted is not None:
        minutes = ceil(total_seconds(fitted) / 60)
        if minutes < target:
            workout["duration_min"] = minutes
            if workout.get("distance_km"):
                workout["distance_km"] = round(workout["distance_km"] * minutes / target, 1)
            if workout.get("name"):
                workout["name"] = workout["name"].replace(f"{target} min", f"{minutes} min")
        if fitted < reps:
            workout["repetitions"] = fitted
            name = workout.get("name") or ""
            match = _REPEATS.search(name)
            if match and int(match.group(1)) == reps:
                workout["name"] = name[:match.start(1)] + str(fitted) + name[match.end(1):]
            workout["notes"] = _append_note(
                workout.get("notes"),
                f"Zmniejszono liczbę powtórzeń do {fitted}, żeby trening zmieścił się w limicie czasu.")
        return
    workout["type"] = "easy"
    workout["pace_target"] = None
    workout["hr_zone"] = "Z2"
    for key in ("repetitions", "work_seconds", "work_meters", "rest_seconds"):
        workout.pop(key, None)
    workout["notes"] = _append_note(
        workout.get("notes"),
        "Zmieniono na spokojny bieg: za mało czasu na bezpieczne interwały z rozgrzewką.")


_REPEATS = re.compile(r"(\d{1,2})\s*[×x]\s*(\d+(?:[.,]\d+)?)\s*(min|s|sek|km|m)\b", re.IGNORECASE)
# Przerwa: „2 min truchtu”, „90 s marszu”, „2-minutową przerwą”, „przerwa 90 s”.
_REST = re.compile(r"(?:(\d{1,3}(?:[.,]5)?)\s*(s|sek\w*|min\w*|-minutow\w*|-sekundow\w*)\s*(?:\w+\s+){0,2}?"
                   r"(?:truchtu|marszu|przerw\w*|truchtem|w\s+truchcie))"
                   r"|(?:przerw\w*\s+(?:\w+\s+)?(\d{1,3}(?:[.,]5)?)\s*(s|sek\w*|min\w*))", re.IGNORECASE)


def _seconds_of(value, unit) -> int:
    number = float(value.replace(",", "."))
    return round(number if unit.lower().lstrip("-").startswith("s") else number * 60)


def _repeats_in_text(entry):
    """(powtórzenia, sekundy pracy, sekundy przerwy, metry pracy), gdy NAZWA akcentu mówi „N × ...”; inaczej None.

    Tylko nazwa: opis zawiera też wariant awaryjny („przy zmęczeniu 2 × 12 min”), którego nie wolno brać
    za trening główny. Przerwę szukamy w opisie tuż po odcinkach, przed schłodzeniem; bez niej 2 minuty.
    """
    match = _REPEATS.search(str(entry.get("name") or ""))
    if not match or int(match.group(1)) < 2:
        return None
    raw_value, unit = match.group(2), match.group(3).lower()
    if unit in ("m", "km"):
        num = float(raw_value.replace(",", "."))
        work_m = round(num * 1000 if unit == "km" else num)
        work_sec = None
    else:
        work_sec = _seconds_of(raw_value, unit)
        work_m = None
    description = str(entry.get("description") or "")
    # Okno zaczyna się po całym zapisie „N × ...” w opisie — nie od pierwszej cyfry (ta bywa w rozgrzewce „15 min”).
    in_text = _REPEATS.search(description)
    window = description[in_text.end():] if in_text else ""
    window = re.split(r"schłodz|na koniec|cool", window, maxsplit=1, flags=re.IGNORECASE)[0][:160]
    rest = _REST.search(window)
    if rest:
        value, rest_unit = (rest.group(1), rest.group(2)) if rest.group(1) else (rest.group(3), rest.group(4))
        return int(match.group(1)), work_sec, _seconds_of(value, rest_unit), work_m
    return int(match.group(1)), work_sec, 120, work_m


def _append_note(notes, note):
    """Dopisz uwagę do istniejących uwag."""
    return f"{notes}; {note}" if notes else note


def _quality_target(workout) -> dict | None:
    """Cel części głównej akcentu: tempo, a bez tempa strefa tętna Z3–Z5 (np. przy braku wyniku z zawodów)."""
    pace = parse_pace_target(workout.get("pace_target"))
    if pace is not None:
        return {"pace_from": _format_pace(pace[0]), "pace_to": _format_pace(pace[1])}
    zone = zone_number(workout.get("hr_zone"))
    if zone is not None and zone >= QUALITY_MIN_ZONE:
        return {"pace_from": None, "pace_to": None, "zone_number": zone}
    return None


def normalize_quality_structure(entry, notes) -> str:
    """Rozpoznaj odcinki i sprawdź, czy akcent da się zapisać na zegarku."""
    kind = entry["kind"]
    if kind in ("tempo", "threshold"):
        reps = _repeats_in_text(entry)
        if reps is not None:
            # „3 × 8 min z przerwami” albo „6 × 400 m” to odcinki: na zegarku mają być powtórzenia z przerwami.
            entry["kind"] = kind = "intervals"
            entry["repetitions"], entry["work_seconds"], entry["rest_seconds"], entry["work_meters"] = reps
            notes.append("Zapisano jako odcinki z przerwami, tak jak w opisie.")
    if kind in ("tempo", "threshold"):
        if _quality_target(entry) is None:
            notes.append("Zmieniono na bieg łatwy (brak tempa i strefy tętna dla części głównej).")
            entry["kind"] = "easy"

    if kind == "intervals":
        def _pos_int(val):
            return isinstance(val, int) and not isinstance(val, bool) and val > 0
        has_work = _pos_int(entry["work_seconds"]) or _pos_int(entry["work_meters"])
        if not _pos_int(entry["repetitions"]) or not _pos_int(entry["rest_seconds"]) or not has_work:
            notes.append("Zmieniono na bieg łatwy (brak kompletnych parametrów interwałów).")
            entry["kind"] = "easy"
        elif _quality_target(entry) is None:
            notes.append("Zmieniono na bieg łatwy (brak tempa i strefy tętna dla odcinków).")
            entry["kind"] = "easy"
    return kind


_RUN_WALK_PATTERN = re.compile(
    r"(\d{1,2})\s*[×x]\s*\(\s*(\d+(?:[.,]\d+)?)\s*(min|s|sek)\w*\s+(?:[\w,]+\s+){0,3}?(?:trucht\w*|bieg\w*)\s*\+"
    r"\s*(\d+(?:[.,]\d+)?)\s*(min|s|sek)\w*\s+(?:[\w,]+\s+){0,2}?(?:marsz\w*|chod\w*|spacer\w*)",
    re.IGNORECASE,
)
_WARMUP_WALK = re.compile(r"(\d{1,2})\s*min\w*\s+(?:[\w,]+\s+){0,2}?(?:marsz\w*|rozgrzew\w*)", re.IGNORECASE)
_COOLDOWN_WALK = re.compile(r"(?:na\s+koniec|schłodzeni\w*)\s+(\d{1,2})\s*min|(\d{1,2})\s*min\w*\s+(?:spacer\w*|marsz\w*)",
                            re.IGNORECASE)


def _run_walk_args(workout) -> dict | None:
    """Wykryj marszobieg z opisu (np. „6 × (3 min spokojnego truchtu + 1 min marszu)”) dla zegarka."""
    name = str(workout.get("name") or "")
    description = str(workout.get("description") or "")
    if "marszobieg" not in f"{name} {description}".lower():
        return None
    match = _RUN_WALK_PATTERN.search(description)
    if not match:
        return None
    repeats = int(match.group(1))
    run_seconds = _seconds_of(match.group(2), match.group(3))
    walk_seconds = _seconds_of(match.group(4), match.group(5))
    before = description[:match.start()]
    after = description[match.end():]
    warmup = _WARMUP_WALK.search(before)
    cooldown = _COOLDOWN_WALK.search(after)
    warmup_min = int(warmup.group(1)) if warmup else 5
    cooldown_min = int(cooldown.group(1) or cooldown.group(2)) if cooldown else (1 if "minuta spacer" in after.lower() else 2)
    return {
        "repeats": repeats,
        "run_seconds": run_seconds,
        "walk_seconds": walk_seconds,
        "warmup_min": min(warmup_min, RUN_PHASE_MIN),
        "cooldown_min": min(cooldown_min, RUN_PHASE_MIN),
        "date": workout.get("date"),
    }


def plan_workout_to_garmin(workout):
    """Zamień trening z planu na parę (rodzaj, argumenty) dla Garmin Connect."""
    if not isinstance(workout, dict):
        return None
    kind = workout.get("type")
    date = workout.get("date")

    if kind in AEROBIC_KINDS:
        if kind in ("easy", "long"):
            run_walk = _run_walk_args(workout)
            if run_walk is not None:
                return ("run_walk", run_walk)
        minutes = workout.get("duration_min")
        zone = zone_number(workout.get("hr_zone"))
        if not minutes or zone is None:
            return None
        return ("hr_zone_run", {
            "minutes": int(minutes),
            "zone_number": zone,
            "date": date,
            **_running_phases(minutes),
        })

    if kind in QUALITY_KINDS:
        target = _quality_target(workout)
        if target is None:
            return None
        minutes = workout.get("duration_min")
        if kind == "intervals":
            args = {
                "repeats": workout.get("repetitions"),
                "work_seconds": workout.get("work_seconds"),
                "rest_seconds": workout.get("rest_seconds"),
                **target,
                **_running_phases(minutes or (WARMUP_COOLDOWN_MIN + 1)),
                "date": date,
            }
            if workout.get("work_meters"):
                args["work_meters"] = workout.get("work_meters")
            return ("intervals", args)
        if not minutes:
            return None
        phases = _running_phases(minutes)
        main_minutes = int(minutes) - phases["warmup_min"] - phases["cooldown_min"]
        main_minutes = min(main_minutes, _described_main_minutes(workout) or main_minutes)
        return ("tempo", {"minutes": main_minutes, **target, **phases, "date": date})

    return None

def fit_workout_structure(workout, *, runner=None, floors=None, apply_dose=True) -> None:
    """Dopasuj kroki akcentu do końcowego czasu treningu."""
    original_kind = workout.get("type")
    _fit_intervals_to_duration(workout)
    _fit_continuous_quality(workout, runner, apply_dose=apply_dose)
    if original_kind != workout.get("type"):
        workout["hr_target"] = hr_band(2, floors)
