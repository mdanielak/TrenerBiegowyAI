# -*- coding: utf-8 -*-
"""Podsumowanie tygodnia: plan a wykonanie do dziś i propozycja na kolejny tydzień.

Czysta logika na przekazanych danych, bez AI. Propozycja „odpuść / utrzymaj / dołóż” to ta sama
decyzja, którą dostanie trener przy układaniu następnego planu (services.runner_profile).
"""
from __future__ import annotations

from datetime import date, timedelta

from services.plan_execution import evaluate_plan_execution
from services.week_decision import decision_reason, prepare_week_decision

_WEEKDAYS = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")
_PROPOSALS = {
    "regeneracja": "Regeneracja — kolejny tydzień bardzo lekki",
    "odpusc": "Odpuść — kolejny tydzień wyraźnie lżejszy",
    "utrzymaj": "Utrzymaj — podobnie jak w tym tygodniu",
    "doloz": "Dołóż — kolejny tydzień może być o 5–10% większy",
    "odbuduj": "Odbuduj — powrót do znanej objętości, tydzień może być dłuższy",
}
# Propozycja ma sens, gdy większość tygodnia jest już za biegaczem: od piątku.
_PROPOSAL_FROM_WEEKDAY = 4


def _minutes(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def build_week_summary(plan, activities, *, today: date, runner=None) -> dict | None:
    """Zwróć podsumowanie tygodnia albo None, gdy żaden zaplanowany trening jeszcze nie minął."""
    try:
        monday = date.fromisoformat(str((plan or {}).get("start_date"))[:10])
    except ValueError:
        return None
    activities = [a for a in activities or [] if isinstance(a, dict)]
    execution = evaluate_plan_execution(plan, activities, today=today)
    if not execution.due:
        return None

    missed = [
        f"{_WEEKDAYS[date.fromisoformat(workout['date']).weekday()]} — {workout.get('name') or 'trening'}"
        for workout in execution.missed
    ]

    sunday = monday + timedelta(days=6)
    week_runs = [a for a in activities if str(a.get("type") or "").startswith("running")
                 and monday.isoformat() <= str(a.get("date") or "")[:10] <= sunday.isoformat()]
    over = today > sunday
    proposal = None
    if runner and not over and today.weekday() >= _PROPOSAL_FROM_WEEKDAY and runner.get("decision") in _PROPOSALS:
        proposal = {"key": runner["decision"], "label": _PROPOSALS[runner["decision"]],
                    "reason": decision_reason(runner)}
    return {
        "over": over,
        "due": execution.due,
        "done": execution.done,
        "shortened": execution.shortened,
        "missed": missed,
        "planned_min": round(execution.planned_minutes),
        "done_min": round(execution.done_minutes),
        "km": round(sum(_minutes(a.get("distance_km")) for a in week_runs), 1),
        "runs": len(week_runs),
        "proposal": proposal,
    }


def summarize_week(stored, data, today, profile_provider) -> tuple[dict | None, dict | None]:
    """Podsumowanie tygodnia i profil biegacza, z którego liczy się propozycja na kolejny tydzień.

    Ten sam profil dostaje trener przy układaniu planu, więc strona Plan i ocena tygodnia mówią to samo.
    Bez profilu (błąd odczytu danych) podsumowanie zostaje bez propozycji, same liczby nadal są.
    """
    import logging

    if not stored or not isinstance(data, dict):
        return None, None
    runner = None
    try:
        from services.journal import summary_for_ai
        from services.plan import _plan_trends

        day = today.date()
        next_monday = day + timedelta(days=7 - day.weekday())
        runner, _, _ = prepare_week_decision(
            data=data, profile=profile_provider(), today=day, monday=next_monday, previous_plan=stored,
            journal=summary_for_ai(today=day), trends=_plan_trends(data, day),
        )
    except Exception:  # noqa: BLE001 - bez propozycji strona planu nadal pokazuje liczby
        logging.getLogger(__name__).warning("Could not build the weekly proposal")
    try:
        return build_week_summary(stored, data.get("activities"), today=today.date(), runner=runner), runner
    except (KeyError, TypeError, ValueError):
        return None, runner
