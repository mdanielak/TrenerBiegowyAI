# -*- coding: utf-8 -*-
"""Podsumowanie tygodnia: plan a wykonanie i propozycja na kolejny tydzień."""
from datetime import date

from services.week_decision import decision_reason
from services.week_summary import build_week_summary

PLAN = {"start_date": "2026-09-28", "workouts": [
    {"date": "2026-09-28", "type": "easy", "name": "Bieg łatwy 40 min", "duration_min": 40},
    {"date": "2026-09-29", "type": "rest", "name": "Odpoczynek"},
    {"date": "2026-09-30", "type": "tempo", "name": "Tempo 3×8 min", "duration_min": 50},
    {"date": "2026-10-02", "type": "easy", "name": "Bieg łatwy 30 min", "duration_min": 30},
    {"date": "2026-10-04", "type": "long", "name": "Długi bieg 90 min", "duration_min": 90},
]}
RUNS = [
    {"date": "2026-09-28T07:00:00", "type": "running", "duration_min": 41, "distance_km": 6.8},
    {"date": "2026-10-02T07:00:00", "type": "running", "duration_min": 20, "distance_km": 3.0},
]


def test_nothing_to_summarise_before_the_first_workout_passes():
    assert build_week_summary(PLAN, [], today=date(2026, 9, 28)) is None  # dzisiejszy, jeszcze niezrobiony
    assert build_week_summary(None, RUNS, today=date(2026, 10, 1)) is None


def test_counts_done_missed_and_shortened_only_for_days_already_past():
    summary = build_week_summary(PLAN, RUNS, today=date(2026, 10, 3), runner={"decision": "utrzymaj", "adherence": 0.67})
    assert (summary["due"], summary["done"], summary["shortened"]) == (3, 2, 1)
    assert summary["missed"] == ["środa — Tempo 3×8 min"]
    assert (summary["planned_min"], summary["done_min"], summary["km"], summary["runs"]) == (120, 61, 9.8, 2)
    assert summary["over"] is False
    assert summary["proposal"]["key"] == "utrzymaj" and "Nie wszystkie" in summary["proposal"]["reason"]


def test_proposal_waits_for_friday_and_disappears_after_the_week():
    runner = {"decision": "doloz", "adherence": 1.0}
    assert build_week_summary(PLAN, RUNS, today=date(2026, 10, 1), runner=runner)["proposal"] is None
    finished = build_week_summary(PLAN, RUNS, today=date(2026, 10, 7), runner=runner)
    assert finished["over"] is True and finished["proposal"] is None and finished["due"] == 4


def test_reason_follows_the_decision_rules():
    assert "ból" in decision_reason({"decision": "odpusc", "pain": True})
    assert "7 bpm" in decision_reason({"decision": "odpusc", "rhr_up": 7})
    assert "60%" in decision_reason({"decision": "odpusc", "adherence": 0.5})
    assert "przerwie" in decision_reason({"decision": "utrzymaj", "adherence": 1.0, "returning": True})
    assert "Plan wykonany" in decision_reason({"decision": "doloz", "adherence": 1.0})


def test_a_workout_done_today_is_counted_but_one_not_done_yet_is_not_missed():
    runs = [*RUNS, {"date": "2026-10-04T08:00:00", "type": "running", "duration_min": 92, "distance_km": 12.0}]
    done_today = build_week_summary(PLAN, runs, today=date(2026, 10, 4))
    assert (done_today["due"], done_today["done"]) == (4, 3) and done_today["missed"] == ["środa — Tempo 3×8 min"]
    not_yet = build_week_summary(PLAN, RUNS, today=date(2026, 10, 4))
    assert not_yet["due"] == 3 and "niedziela — Długi bieg 90 min" not in not_yet["missed"]


def test_missing_duration_counts_as_done_without_counting_as_shortened():
    from services.runner_profile import build_runner_profile

    day = date(2026, 10, 2)
    runs = [dict(RUNS[0], duration_min=32), dict(RUNS[1], duration_min=None)]
    summary = build_week_summary(PLAN, runs, today=day)
    runner = build_runner_profile(activities=runs, profile={}, previous_plan=PLAN, today=day)

    assert (summary["due"], summary["done"], summary["done_min"]) == (3, 2, 32)
    assert summary["shortened"] == runner["shortened"] == 0
    assert runner["adherence"] == summary["done"] / summary["due"]


def test_every_step_has_a_proposal_label_and_a_reason():
    from services.week_summary import _PROPOSALS
    assert set(_PROPOSALS) == {"regeneracja", "odpusc", "utrzymaj", "doloz", "odbuduj"}
    for key in _PROPOSALS:
        assert decision_reason({"decision": key, "adherence": 1.0})
    assert "Trzy tygodnie" in decision_reason({"decision": "odpusc", "decision_cause": "step_back"})
    assert "start" in decision_reason({"decision": "utrzymaj", "decision_cause": "taper"})


def test_summarize_week_uses_next_monday_for_taper_proposal():
    from datetime import datetime
    from services.week_summary import summarize_week
    friday = datetime(2026, 10, 2, 18, 0)  # piątek bieżącego tygodnia (28.09–4.10); kolejny poniedziałek 5.10
    race = "2026-10-18"  # za 13 dni od 5.10 -> drugi tydzień tapera maratońskiego (70%)
    runs = [{"date": "2026-09-28T07:00:00", "type": "running", "duration_min": 40, "distance_km": 6.5,
             "pace": "6:09", "avg_hr": 135, "max_hr": 150},
            {"date": "2026-09-30T07:00:00", "type": "running", "duration_min": 50, "distance_km": 8.0,
             "pace": "6:15", "avg_hr": 138, "max_hr": 152},
            {"date": "2026-10-02T07:00:00", "type": "running", "duration_min": 30, "distance_km": 5.0,
             "pace": "6:00", "avg_hr": 132, "max_hr": 148}]
    summary, runner = summarize_week(PLAN, {"activities": runs}, friday,
                                     lambda: {"running_since": "over24", "target_distance": "marathon", "target_date": race})
    assert runner["decision_cause"] == "taper" and runner["taper_percent"] == 70
    assert summary["proposal"]["key"] == "odpusc"


def test_proposal_and_plan_use_the_same_strategy_phase_and_week_note(monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace

    from services.plan import build_plan_context
    from services.week_summary import summarize_week

    friday = datetime(2026, 10, 2, 18)
    monday = datetime(2026, 10, 5)
    monkeypatch.setattr("services.plan.load_week_plan", lambda day: PLAN)
    monkeypatch.setattr("services.ai_notes.note_for_week", lambda day: "Dłuższy bieg")
    phase = SimpleNamespace(km=(18, 22), name="Budowa")
    monkeypatch.setattr("services.strategy.load_strategy_document",
                        lambda: SimpleNamespace(strategy=SimpleNamespace(phase_for=lambda day: phase), text="Strategia"))
    profile = {"running_since": "over24"}
    data = {"activities": [dict(run, pace="6:00", avg_hr=135, max_hr=150) for run in RUNS]}

    context = build_plan_context(snapshot_data=data, profile=profile, preferences={}, today=friday, week_start=monday)
    summary, runner = summarize_week(PLAN, data, friday, lambda: profile)

    assert runner["user_request"] is True
    assert runner["week_cap_min"] == context["runner"]["week_cap_min"]
    assert summary["proposal"]["key"] == context["runner"]["decision"]
