# -*- coding: utf-8 -*-
"""Inne treningi z zegarka: odczyt z bazy, lista dla trenera i strona planu."""
import sqlite3
from datetime import date, datetime

from ai.plan_generation import build_plan_message
from api.routers.plans import plan_page_context
from services import data_extract
from services.other_activities import recent_other_activities, sport_label
from services.plan import _hard_day_before

CARDIO = {"date": "2026-09-29 18:00", "name": "Kardio", "type": "fitness_equipment/cardio_training",
          "distance_km": 0, "duration_min": 45.0, "avg_hr": 138, "te": 4.5}
BIKE = {"date": "2026-09-30 17:00", "name": "Kraków", "type": "cycling/road",
        "distance_km": 22.0, "duration_min": 60.0, "avg_hr": 125, "te": 2.4}


def test_sport_labels():
    assert sport_label("fitness_equipment/strength_training") == "Siła"
    assert sport_label("cycling/road", "Kraków") == "Rower"
    assert sport_label("generic/generic", "Squash") == "Squash"
    assert sport_label("generic/generic") == "Inny trening"
    assert [sport_label(t) for t in ("running/treadmill", "walking/generic", "training/breathing")] == [None] * 3


def test_recent_list_covers_14_days_without_runs():
    run = {**BIKE, "type": "running/generic"}
    old = {**BIKE, "date": "2026-09-16 10:00"}
    edge = {**BIKE, "date": "2026-09-17 10:00"}
    rows = recent_other_activities([BIKE, run, CARDIO, old, edge], date(2026, 9, 30))
    assert [(r["date"], r["label"]) for r in rows] == [
        ("2026-09-17", "Rower"), ("2026-09-29", "Kardio"), ("2026-09-30", "Rower")]


def test_extract_keeps_trainings_without_distance(tmp_path, monkeypatch):
    path = tmp_path / "activities.db"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE activities (activity_id INTEGER, start_time TEXT, name TEXT, distance REAL,
        moving_time TEXT, avg_hr INTEGER, max_hr INTEGER, avg_speed REAL, ascent REAL, training_effect REAL,
        anaerobic_training_effect REAL, sport TEXT, sub_sport TEXT)""")
    row = "INSERT INTO activities VALUES (?, ?, ?, ?, '0:45:00', 130, 150, NULL, NULL, 2.5, 0, ?, ?)"
    conn.executemany(row, [
        (1, "2026-09-29 18:00:00", "Kardio", 0.0, "fitness_equipment", "cardio_training"),
        (2, "2026-09-28 18:00:00", None, None, "training", "yoga"),
        (3, "2026-09-27 18:00:00", "Bieg", 0.0, "running", "treadmill"),
    ])
    conn.commit()
    conn.close()
    monkeypatch.setattr(data_extract, "ACT_DB", str(path))
    monkeypatch.setattr(data_extract, "MAIN_DB", str(tmp_path / "missing.db"))
    data = data_extract.extract()
    assert [(a["name"], a["distance_km"], a["duration_min"]) for a in data["activities"]] == [
        ("Kardio", 0, 45.0), ("Joga", 0, 45.0)]
    data_extract.print_summary(data)


def test_plan_message_lists_other_trainings():
    message = build_plan_message({"other_activities": recent_other_activities([CARDIO, BIKE], date(2026, 9, 30))})
    assert "INNE TRENINGI (ostatnie 14 dni)" in message
    assert "- 2026-09-29: Kardio, 45 min, HR śr. 138 bpm, efekt treningowy 4,5 z 5" in message
    assert "- 2026-09-30: Rower, 60 min, 22 km, HR śr. 125 bpm" in message


def test_plan_page_puts_other_trainings_on_their_day_and_keeps_the_chart_for_runs():
    plan = {"start_date": "2026-09-28", "end_date": "2026-10-04", "workouts": [
        {"day": "tue", "date": "2026-09-29", "type": "rest", "name": "Odpoczynek"},
        {"day": "wed", "date": "2026-09-30", "type": "easy", "name": "Łatwy", "duration_min": 40}]}
    context = plan_page_context(today=datetime(2026, 10, 1), plan_data=plan, activities=[CARDIO, BIKE])
    tuesday, wednesday = context["plan"]["days"]
    assert [(a["label"], a["duration_min"], a["distance_km"]) for a in tuesday["other_activities"]] == [
        ("Kardio", 45.0, None)]
    assert [a["label"] for a in wednesday["other_activities"]] == ["Rower"]
    assert all(bar["actual"] is None for bar in context["load_chart"]["bars"])


def test_training_without_distance_only_informs_the_coach():
    """Wariant „tylko informacja”: mocne kardio nie uruchamia zasady spokojnego poniedziałku."""
    sunday = {**CARDIO, "date": "2026-10-04 18:00"}
    assert _hard_day_before(None, [sunday], date(2026, 10, 5)) is None
