# -*- coding: utf-8 -*-
"""Rozpisanie treningu na kroki dokładnie tak, jak wykona je zegarek.

Źródłem jest ``spec`` z rejestru Garmina (argumenty buildera z
``trainer/garmin_workouts.py``) albo trening z planu AI przełożony przez
``services.workout_structure.plan_workout_to_garmin`` na tę samą postać.
"""
from __future__ import annotations

from services.workout_structure import estimate_interval_seconds, hr_band, plan_workout_to_garmin


def _minutes(value) -> str:
    minutes = float(value or 0)
    return f"{int(minutes)} min" if minutes.is_integer() else f"{minutes:.1f} min".replace(".", ",")


def _seconds(value) -> str:
    seconds = int(value or 0)
    if seconds and seconds % 60 == 0:
        return f"{seconds // 60} min"
    if seconds > 60:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds} s"


def _number(value) -> float:
    """Liczba z pola specyfikacji; brak lub zły format to 0, żeby pasek nie padł na starych wpisach."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _zone_number(value) -> int | None:
    try:
        zone = int(value)
    except (TypeError, ValueError):
        return None
    return zone if 1 <= zone <= 5 else None


def _pace(faster, slower) -> str:
    if faster and slower:
        return f"tempo {faster}–{slower} /km"
    return ""


def _zone(zone, floors) -> str:
    if zone is None:
        return ""
    band = hr_band(zone, floors or {})
    return f"strefa Z{zone}" + (f" · {band.replace('-', '–')}" if band else "")


def spec_from_plan(workout) -> dict | None:
    """Trening z planu AI w postaci ``spec`` z rejestru (te same nazwy pól)."""
    mapped = plan_workout_to_garmin(workout)
    if mapped is None:
        return None
    kind, args = mapped
    phases = {key: args[key] for key in ("warmup_min", "cooldown_min", "phase_paces") if key in args}
    if kind == "hr_zone_run":
        return {"kind": "hr_zone_run", "duration_min": args["minutes"], "zone_number": args["zone_number"],
                **phases}
    if kind == "tempo":
        return {"kind": "tempo_run", "tempo_min": args["minutes"], "pace_faster": args["pace_from"],
                "pace_slower": args["pace_to"], "zone_number": args.get("zone_number"),
                **phases}
    if kind == "intervals":
        return {"kind": "threshold_intervals", "num_intervals": args.get("repeats"), "work_sec": args.get("work_seconds"),
                "work_m": args.get("work_meters"), "rest_sec": args.get("rest_seconds"),
                "pace_faster": args["pace_from"], "pace_slower": args["pace_to"],
                "zone_number": args.get("zone_number"), **phases}
    if kind == "run_walk":
        return {"kind": "run_walk", "repeats": args.get("repeats"), "run_sec": args.get("run_seconds"),
                "walk_sec": args.get("walk_seconds"), "warmup_min": args.get("warmup_min", 5),
                "cooldown_min": args.get("cooldown_min", 2)}
    return None


def workout_steps(spec, floors=None) -> list[dict]:
    """Lista kroków {label, time, target, phase, minutes, zone}; nieznany rodzaj to pusta lista.

    ``minutes`` (przybliżony czas kroku) wyznacza szerokość odcinka na pasku przebiegu,
    ``zone`` jego kolor; ``None`` znaczy, że długości nie da się podać w minutach (np. km).
    """
    spec = spec or {}
    kind = spec.get("kind")
    steps = []

    def add(phase, label, time, target="", minutes=None, zone=None):
        steps.append({"phase": phase, "label": label, "time": time, "target": target,
                      "minutes": _number(minutes), "zone": zone})

    def repeated(count, seconds):
        return _number(count) * _number(seconds) / 60 if _number(count) and _number(seconds) else None

    def running_phase(phase, label, fallback):
        minutes = _number(spec.get(f"{phase}_min"))
        if minutes:
            pace = (spec.get("phase_paces") or {}).get(phase, ())
            target = _pace(*pace) if pace else ""
            add(phase, label, _minutes(minutes), target or fallback, minutes)

    if kind in ("easy_run", "long_run"):
        add("main", "Bieg spokojny" if kind == "easy_run" else "Długi bieg", _minutes(spec.get("duration_min")),
            "swobodnie, rozmowa bez zadyszki", spec.get("duration_min"))
    elif kind == "hr_zone_run":
        warmup = int(spec.get("warmup_min") or 0)
        cooldown = int(spec.get("cooldown_min") or 0)
        warmup_pace = _pace(spec.get("warmup_pace_faster"), spec.get("warmup_pace_slower"))
        running_phase("warmup", "Rozgrzewka", " · ".join(filter(None, [warmup_pace, "bez alarmu tętna"])))
        main = max(0, int(spec.get("duration_min") or 0) - warmup - cooldown)
        add("main", "Bieg w strefie", _minutes(main),
            " · ".join(filter(None, [_zone(spec.get("zone_number"), floors),
                                     "zegarek ostrzeże po przekroczeniu"])), main, _zone_number(spec.get("zone_number")))
        running_phase("cooldown", "Schłodzenie", "spokojny trucht")
    elif kind == "easy_run_zoned":
        if spec.get("warmup_km"):
            add("warmup", "Rozgrzewka", f"{spec['warmup_km']} km",
                _pace(spec.get("warmup_pace_faster"), spec.get("warmup_pace_slower")))
        elif spec.get("warmup_min"):
            add("warmup", "Rozgrzewka", _minutes(spec["warmup_min"]),
                _pace(spec.get("warmup_pace_faster"), spec.get("warmup_pace_slower")), spec["warmup_min"])
        add("main", "Bieg w strefie", _minutes(spec.get("main_min")), _zone(spec.get("zone_number", 2), floors),
            spec.get("main_min"), _zone_number(spec.get("zone_number", 2)))
        if spec.get("strides"):
            add("work", "Przebieżki", f"{spec['strides']} × {_seconds(spec.get('stride_sec', 20))}",
                f"przerwy {_seconds(spec.get('stride_rest_sec', 90))} spokojnie",
                repeated(spec["strides"], _number(spec.get("stride_sec", 20)) + _number(spec.get("stride_rest_sec", 90))))
        if spec.get("cooldown_min"):
            add("cooldown", "Schłodzenie", _minutes(spec["cooldown_min"]), "trucht", spec["cooldown_min"])
    elif kind == "tempo_run":
        running_phase("warmup", "Rozgrzewka", "spokojny trucht")
        add("work", "Tempo", _minutes(spec.get("tempo_min")),
            _pace(spec.get("pace_faster"), spec.get("pace_slower")) or _zone(spec.get("zone_number"), floors),
            spec.get("tempo_min"), _zone_number(spec.get("zone_number")))
        running_phase("cooldown", "Schłodzenie", "spokojny trucht")
    elif kind == "threshold_intervals":
        running_phase("warmup", "Rozgrzewka", "spokojny trucht")
        work_m = spec.get("work_m")
        if work_m:
            dist_label = f"{int(work_m) // 1000} km" if int(work_m) % 1000 == 0 else f"{int(work_m)} m"
            work_label = f"{spec.get('num_intervals')} × {dist_label}"
            work_minutes = repeated(spec.get("num_intervals"), estimate_interval_seconds(_number(work_m), spec.get("pace_slower")))
        else:
            work_label = f"{spec.get('num_intervals')} × {_seconds(spec.get('work_sec'))}"
            work_minutes = repeated(spec.get("num_intervals"), spec.get("work_sec"))
        add("work", "Odcinki", work_label,
            _pace(spec.get("pace_faster"), spec.get("pace_slower")) or _zone(spec.get("zone_number"), floors),
            work_minutes, _zone_number(spec.get("zone_number")))
        if spec.get("rest_sec") and _number(spec.get("num_intervals")) > 1:
            add("rest", "Przerwy między odcinkami", _seconds(spec["rest_sec"]), "trucht",
                repeated(max(_number(spec.get("num_intervals")) - 1, 0), spec["rest_sec"]))
        running_phase("cooldown", "Schłodzenie", "spokojny trucht")
    elif kind == "run_walk":
        warmup = _number(spec.get("warmup_min"))
        if warmup:
            add("warmup", "Rozgrzewka", _minutes(warmup), "żwawy marsz", warmup)
        repeats = int(_number(spec.get("repeats")) or 1)
        add("work", "Marszobieg — trucht", f"{repeats} × {_seconds(spec.get('run_sec'))}",
            "swobodnie, bez alarmu tętna", repeated(repeats, spec.get("run_sec")))
        if spec.get("walk_sec"):
            add("rest", "Przerwy w marszu", _seconds(spec["walk_sec"]), "marsz",
                repeated(max(repeats - 1, 1), spec.get("walk_sec")))
        cooldown = _number(spec.get("cooldown_min"))
        if cooldown:
            add("cooldown", "Schłodzenie", _minutes(cooldown), "spokojny marsz", cooldown)
    elif kind == "strides":
        add("main", "Bieg spokojny", _minutes(spec.get("base_min")), "swobodnie", spec.get("base_min"))
        add("work", "Przebieżki", f"{spec.get('num_strides')} × {_seconds(spec.get('stride_sec', 20))}",
            f"przerwy {_seconds(spec.get('rest_sec', 90))}",
            repeated(spec.get("num_strides"), _number(spec.get("stride_sec", 20)) + _number(spec.get("rest_sec", 90))))
        add("cooldown", "Schłodzenie", "2 min 30 s", "trucht", 2.5)
    return steps
