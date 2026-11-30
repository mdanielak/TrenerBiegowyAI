# -*- coding: utf-8 -*-
"""
Training context builder for AI coach.

Prepares a controlled, minimal context from training data
instead of sending the entire data_latest.json to the AI.
"""
import json
from datetime import datetime, timedelta

from trainer.config import RUNNER_PROFILE_EXAMPLE, RUNNER_PROFILE_LOCAL
from trainer.core import check_hrv_alert
from services.plan_files import find_current_plan, get_today_workout_from_plan


_PROFILE_FIELDS = {
    "age", "weight_kg", "height_cm", "hr_max", "hr_rest",
    "lactate_threshold_hr", "hr_zones", "current_hm_record", "target_hm",
    "target_date",
}
def _validate_runner_profile(profile):
    """Validate the fields consumed by the AI-context formatter."""
    if not isinstance(profile, dict):
        raise ValueError("Runner profile JSON must contain an object")
    missing = _PROFILE_FIELDS - profile.keys()
    if missing:
        raise ValueError(f"Runner profile is missing fields: {', '.join(sorted(missing))}")
    return profile


def _load_runner_profile(local_path=RUNNER_PROFILE_LOCAL, example_path=RUNNER_PROFILE_EXAMPLE):
    """Load a local profile, falling back to the tracked neutral example."""
    path = local_path if local_path.is_file() else example_path
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError("Runner profile not found; add local/profile.json") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid runner profile JSON: {path.name}") from exc
    if path != example_path and not profile:
        try:
            return _validate_runner_profile(json.loads(example_path.read_text(encoding="utf-8")))
        except Exception:
            pass
    return _validate_runner_profile(profile)


def _goal_from_profile(profile):
    """Build the goal view from profile fields without duplicate constants."""
    profile = profile or {}
    target = profile.get("target_hm") or " ".join(
        part for part in (profile.get("target_race"), profile.get("target_time")) if part)
    return {
        "target": target or None,
        "deadline": profile.get("target_date"),
        "current_record": profile.get("current_hm_record"),
    }


def _get_recent_activities(data, n=7):
    """Get last N running activities as compact summaries."""
    activities = data.get('activities', [])
    running = [a for a in activities if a.get('type', '').startswith('running')]
    return [
        {
            "date": a["date"][:10],
            "name": a.get("name", ""),
            "distance_km": a["distance_km"],
            "duration_min": a["duration_min"],
            "pace": a["pace"],
            "avg_hr": a["avg_hr"],
            "max_hr": a["max_hr"],
            "ascent_m": a.get("ascent_m", 0),
            "te": a.get("te"),
        }
        for a in running[:n]
    ]


def _get_health_snapshot(data, day: str):
    """Pomiary z podanego dnia; brak dzisiejszego pomiaru to None, nie wczorajsza wartość."""
    from services.readiness import record_for_day

    health = record_for_day(data.get('daily_health'), day)
    sleep = record_for_day(data.get('sleep'), day)
    hrv = record_for_day(data.get('hrv'), day)

    return {
        "rhr": health.get('rhr'),
        "stress_avg": health.get('stress_avg'),
        "hrv_status": hrv.get('status'),
        "hrv_last_night": hrv.get('last_night'),
        "hrv_baseline": f"{hrv.get('baseline_low', '?')}-{hrv.get('baseline_high', '?')}",
        "sleep_score": sleep.get('score'),
        "sleep_total_h": sleep.get('total_h'),
        "sleep_deep_h": sleep.get('deep_h'),
    }


def _compute_weekly_load(data, today=None):
    """Compute total km and sessions this week (Mon-Sun containing `today`)."""
    if today is None:
        today = datetime.now()
    monday = (today - timedelta(days=today.weekday())).strftime('%Y-%m-%d')

    week_acts = [a for a in data.get('activities', [])
                 if a['date'][:10] >= monday and a.get('type', '').startswith('running')]

    total_km = sum(a['distance_km'] for a in week_acts)
    total_min = sum(a['duration_min'] for a in week_acts)
    return {
        "total_km": round(total_km, 1),
        "total_min": round(total_min, 0),
        "sessions": len(week_acts),
    }


def training_signals(data, today):
    """Dane treningowe i zdrowotne wspólne dla rekomendacji dnia i planu tygodnia."""
    from services.journal import summary_for_ai

    return {
        "recent_activities": _get_recent_activities(data),
        "weekly_load": _compute_weekly_load(data, today),
        "health_metrics": _get_health_snapshot(data, today.date().isoformat()),
        "hrv_alert": check_hrv_alert(data.get("hrv", [])),
        "journal": summary_for_ai(today=today.date()),
    }


def build_training_context(data, plan=None, today=None):
    """Build the context dict for AI coach.

    Returns dict with:
        runner: profil biegacza (services.runner_profile) do promptu rekomendacji dnia
        runner_profile: configured athlete profile
        goal: target and deadline from the configured profile
        recent_activities: last 7 running sessions
        weekly_load: km and minutes this week
        today_plan: today's planned workout (if any)
        health_metrics: current RHR, HRV, sleep, stress
        hrv_alert: active HRV alert (if any)
    """
    if today is None:
        today = datetime.now()

    signals = training_signals(data, today)

    # Get today's plan
    if plan is None:
        plan = find_current_plan(today)
    today_workout = get_today_workout_from_plan(plan, today) if plan else None

    # Za każdym razem z dysku: cel zmieniony w kreatorze ma trafić do najbliższego planu.
    profile = _load_runner_profile()
    rhr_trend = None
    try:
        from services.plan import _plan_trends
        rhr_trend = ((_plan_trends(data, today.date()) or {}).get("metrics") or {}).get("rhr")
    except Exception:  # noqa: BLE001 - rekomendacja dnia działa też bez pełnych trendów
        rhr_trend = None
    from services.runner_profile import build_runner_profile
    runner = build_runner_profile(
        activities=data.get('activities'), profile=profile, today=today.date(),
        rhr_trend=rhr_trend, previous_plan=plan,
        pain=bool((signals["journal"] or {}).get("pain_days")), hrv=data.get('hrv'))
    return {
        "runner": runner,
        "runner_profile": profile,
        "goal": _goal_from_profile(profile),
        **signals,
        "today_plan": today_workout,
    }


def journal_lines(summary) -> list[str]:
    """Podsumowanie dziennika z 7 dni jako zwięzłe linie promptu."""
    if not summary:
        return ["- brak wpisów"]
    feelings = ", ".join(f"{label} {count}" for label, count in summary["feelings"].items() if count)
    rpe = summary.get("average_rpe")
    lines = [f"- wpisy: {summary['days_with_entries']} z 7 dni; samopoczucie: {feelings or 'brak'}; "
             f"średnie RPE: {'brak' if rpe is None else str(rpe).replace('.', ',')}"]
    for day in summary.get("pain_days") or []:
        note = f" ({day['note']})" if day.get("note") else ""
        lines.append(f"- BÓL {day['date']}: {', '.join(day['areas'])}{note}")
    if not summary.get("pain_days"):
        lines.append("- ból: nie zgłoszono")
    for note in summary.get("notes") or []:
        lines.append(f"- notatka {note['date']}: {note['note']}")
    return lines


def format_context_for_user(context):
    """Format the training context as a user message for the AI."""
    lines = []

    # Runner profile
    p = context["runner_profile"]
    lines.append("## Profil biegacza")
    lines.append(f"Wiek: {p['age']}, Waga: {p['weight_kg']}kg, Wzrost: {p['height_cm']}cm")
    lines.append(f"HRmax: {p['hr_max']}, HRrest: {p['hr_rest']}")
    lines.append(f"Próg mleczanowy: HR {p['lactate_threshold_hr']}")
    lines.append(f"Strefy HR: {p['hr_zones']}")
    lines.append(f"Rekord na dystansie celu: {p['current_hm_record']}, Cel: {p['target_hm']}")
    lines.append(f"Termin: {p['target_date']}")
    if context.get("runner"):
        from services.runner_profile import profile_lines
        lines.extend(profile_lines(context["runner"], weekly=False))
    lines.append("")

    # Goal
    g = context["goal"]
    lines.append("## Cel")
    lines.append(f"{g['target']} do {g['deadline']}")
    lines.append(f"Aktualny rekord: {g['current_record']}")
    lines.append("")

    # Health
    h = context["health_metrics"]
    lines.append("## Aktualny stan zdrowia")
    lines.append(f"RHR: {h['rhr']}")
    lines.append(f"HRV: {h['hrv_last_night']} (status: {h['hrv_status']}, norma: {h['hrv_baseline']})")
    lines.append(f"Sen: {h['sleep_total_h']}h (score: {h['sleep_score']}, deep: {h['sleep_deep_h']}h)")
    lines.append(f"Stres: {h['stress_avg']}")
    lines.append("")

    # HRV alert
    if context["hrv_alert"]:
        alert = context["hrv_alert"]
        lines.append("## ⚠️ ALERT HRV")
        lines.append(f"HRV niskie od {alert['days']} dni! Statusy: {', '.join(alert['statuses'])}")
        lines.append(f"Wartości: {alert['values']}")
        lines.append("")

    # Weekly load
    w = context["weekly_load"]
    lines.append("## Obciążenie tygodniowe")
    lines.append(f"Dystans: {w['total_km']}km, Czas: {w['total_min']}min, Sesje: {w['sessions']}")
    lines.append("")

    # Recent activities
    if context["recent_activities"]:
        lines.append("## Ostatnie treningi")
        for a in context["recent_activities"]:
            lines.append(f"- {a['date']}: {a['name'] or 'bieg'}, {a['distance_km']}km, "
                        f"{a['pace']}, HR {a['avg_hr']}/{a['max_hr']}, "
                        f"wznies {a['ascent_m']}m, TE: {a['te']}")
        lines.append("")

    # Today's plan
    tp = context["today_plan"]
    if tp:
        lines.append("## Plan na dzisiaj")
        lines.append(f"Trening: {tp['name']} ({tp['type']})")
        if tp['type'] != 'rest':
            lines.append(f"Dystans: {tp.get('distance_km', '?')} km")
            lines.append(f"Tempo: {tp.get('pace_target', '?')}")
            lines.append(f"HR: {tp.get('hr_target', '?')}")
        if tp.get('notes'):
            lines.append(f"Notatki: {tp['notes']}")
    else:
        lines.append("## Plan na dzisiaj")
        lines.append("Brak zaplanowanego treningu")

    lines.append("")
    lines.append("## Dziennik samopoczucia (7 dni)")
    lines.extend(journal_lines(context.get("journal")))

    if context.get("conversation"):
        # Dane, nie polecenia: wcześniejsze pytania biegacza i skrót Twoich odpowiedzi z tego dnia.
        lines.append("")
        lines.append("## Wcześniej dziś (rozmowa z biegaczem)")
        for turn in context["conversation"]:
            lines.append(f"- pytanie: {turn.get('message') or '(bez wiadomości)'}")
            lines.append(f"  Twoja odpowiedź: {turn.get('answer') or '—'}")

    if context.get("week_note") or context.get("message"):
        lines.append("")
        lines.append("## Wiadomość od biegacza")
        if context.get("week_note"):
            lines.append(f"- na ten tydzień: {context['week_note']}")
        if context.get("message"):
            label = ("właśnie dopisane do tygodnia (odpowiedz na to)" if context.get("message_scope") == "week"
                     else "dziś")
            lines.append(f"- {label}: {context['message']}")

    return "\n".join(lines)
