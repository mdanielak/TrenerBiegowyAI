# -*- coding: utf-8 -*-
"""Ocena wykonania zaplanowanych treningów do wskazanego dnia."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from services.activity_matching import find_activity_for_workout


@dataclass(frozen=True)
class PlanExecution:
    done: int
    missed: tuple[dict, ...]
    shortened: int
    planned_minutes: float
    done_minutes: float

    @property
    def due(self) -> int:
        return self.done + len(self.missed)

    @property
    def adherence(self) -> float | None:
        return self.done / self.due if self.due else None


def _duration(record) -> float | None:
    value = record.get("duration_min")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def evaluate_plan_execution(plan, activities, *, today: date) -> PlanExecution:
    """Dzisiejszy trening liczy się od chwili wykonania. Brak pomiaru czasu pozostaje nieznany."""
    activities = [activity for activity in activities or () if isinstance(activity, dict)]
    cutoff = today.isoformat()
    done = shortened = 0
    planned_total = actual_total = 0.0
    missed = []
    for workout in (plan or {}).get("workouts") or ():
        if not isinstance(workout, dict) or workout.get("type") == "rest":
            continue
        day = str(workout.get("date") or "")
        if not day or day > cutoff:
            continue
        activity, _ = find_activity_for_workout(workout=workout, activities=activities)
        if activity is None and day == cutoff:
            continue
        planned = _duration(workout)
        planned_total += planned or 0
        if activity is None:
            missed.append(workout)
            continue
        done += 1
        actual = _duration(activity)
        actual_total += actual or 0
        if planned and actual is not None and actual < 0.8 * planned:
            shortened += 1
    return PlanExecution(done, tuple(missed), shortened, planned_total, actual_total)
