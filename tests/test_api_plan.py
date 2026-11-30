# -*- coding: utf-8 -*-
"""Testy strony /plan i akcji planu w dashboardzie."""
from __future__ import annotations

import re
from datetime import datetime

from fastapi.testclient import TestClient
import pytest

from api.main import create_app
from services.data_extract import SnapshotReadResult, SnapshotStatus
from services.jobs import JobStore
from services.today import TodayReport


# Pozycja treningu (z rejestru albo z planu AI) ma ikonę rodzaju treningu.
_PLAN_ITEM_MARKER = '<span class="item-icon kind-icon"><img class="asset" src="/assets/03_activity/kind_'


pytestmark = pytest.mark.usefixtures("testclient_sockets")


def _readiness():
    return {
        "score": 8.0, "max_score": 10.0, "raw_score": 8.0, "available_max_score": 10.0,
        "insufficient_data": False, "missing_metrics": [], "available_metrics": ["sleep"],
        "data_coverage": 0.25, "confidence": "high", "level": "ready", "rhr": 48.0,
        "hrv_status": "BALANCED", "hrv_last": 52.0, "hrv_baseline": "40-60",
        "sleep_score_val": 85.0, "sleep_total": 7.5, "stress": 22.0, "details": [],
    }


def _report(**overrides):
    values = {
        "status": "ok",
        "date": "2026-10-02",
        "weekday_index": 4,
        "snapshot_status": SnapshotStatus.FRESH,
        "planned": None,
        "yesterday_date": "2026-10-01",
        "yesterday_activities": [],
        "readiness": _readiness(),
        "signals": {"sleep_score": 85, "hrv_status": "BALANCED", "rhr": 48, "stress_avg": 22},
        "availability": {"available": True, "min_minutes": 30, "max_minutes": 60},
        "suggestion": "follow_plan",
        "snapshot_timestamp": None,
    }
    values.update(overrides)
    return TodayReport(**values)


def _plan_workout():
    return {
        "day": "fri", "date": "2026-10-02", "type": "easy", "name": "Bieg łatwy 45 min",
        "description": "Spokojne tempo.", "distance_km": 7.5, "duration_min": 45,
        "pace_target": None, "hr_target": "122-136 bpm", "hr_zone": "Z2",
        "garmin_upload": False, "garmin_workout_id": None, "notes": "",
    }


def _rest_workout(day, date, description=""):
    return {
        "day": day, "date": date, "type": "rest", "name": "Odpoczynek",
        "description": description, "distance_km": None, "duration_min": None,
        "pace_target": None, "hr_target": None, "hr_zone": None,
        "garmin_upload": False, "garmin_workout_id": None, "notes": "",
    }


def _plan():
    """Pełny tydzień planu: dwa treningi z uwagami, przerwa z powodem i cztery dni odpoczynku."""
    workouts = [
        {
            "day": "mon", "date": "2026-09-28", "type": "easy", "name": "Bieg łatwy 45 min",
            "description": "Spokojne tempo, czuj rozmiar.", "distance_km": 7.5, "duration_min": 45,
            "pace_target": None, "hr_target": "122-136 bpm", "hr_zone": "Z2",
            "garmin_upload": False, "garmin_workout_id": None,
            "notes": "Zostaw siły na weekend.",
        },
        {
            "day": "tue", "date": "2026-09-29", "type": "tempo", "name": "Tempo 3×8 min",
            "description": "Trzy powtórzenia w zadanym tempie.", "distance_km": 10.0,
            "duration_min": 60, "pace_target": "4:20-4:25", "hr_target": "152-166 bpm",
            "hr_zone": "Z3", "garmin_upload": True, "garmin_workout_id": 42,
            "notes": "Wycisnij na trzecim powtórzeniu.",
        },
        _rest_workout("wed", "2026-09-30", "Przerwa z powodu bólu kolana."),
        _rest_workout("thu", "2026-10-01"),
        _rest_workout("fri", "2026-10-02"),
        _rest_workout("sat", "2026-10-03"),
        _rest_workout("sun", "2026-10-04"),
    ]
    return {
        "start_date": "2026-09-28", "end_date": "2026-10-04", "priority": "normal",
        "focus": "Baza tygodnia", "summary": "Jeden akcent i dwa biegi regeneracyjne.",
        "generated_at": "2026-09-27T20:00:00+00:00",
        "workouts": workouts,
    }


def _registry_workout(name="Bieg z zegarka"):
    """Wpis rejestru Garmina: to, co faktycznie jest w kalendarzu zegarka."""
    return {
        "workout_id": 7,
        "name": name,
        "date": "2026-10-02",
        "spec": {"kind": "hr_zone_run", "duration_min": 45, "zone_number": 2},
    }


def test_plan_warns_about_upcoming_workouts_during_a_pause(monkeypatch):
    from api.routers.plans import plan_page_context
    monkeypatch.setattr('trainer.preferences.get_active_pause',
                        lambda day: {'reason': 'Przerwa'} if day == '2026-09-29' else None)
    context = plan_page_context(today=datetime(2026, 9, 28), plan_data=_plan())
    assert [day['date'] for day in context['pause_conflicts']] == ['2026-09-29']
    past = plan_page_context(today=datetime(2026, 10, 2), plan_data=_plan())
    assert past['pause_conflicts'] == []


def test_next_workout_skips_paused_days(monkeypatch):
    from api.routers.plans import plan_page_context

    monkeypatch.setattr("trainer.preferences.get_active_pause",
                        lambda day: {"reason": "Przerwa"} if day == "2026-10-02" else None)
    plan = _plan()
    plan["workouts"][4] = _plan_workout()
    plan["workouts"][5] = dict(_plan_workout(), date="2026-10-03", day="sat")

    page = plan_page_context(today=datetime(2026, 10, 2), plan_data=plan)
    assert page["next_workout"]["date"] == "2026-10-03"


def _execution():
    return {
        "happened": False,
        "match_method": "none",
        "certain": True,
        "activity_id": None,
        "distance_km": None,
        "duration_min": None,
        "avg_hr": None,
        "max_hr": None,
        "pace": None,
        "review_key": "2026-10-02:7",
    }


def _app(tmp_path, *, plan=None, report=None, ai_ready=True, plan_operation=None,
         snapshot_provider=None, recommendation_loader=None, **kwargs):
    if snapshot_provider is None:
        snapshot_provider = lambda: SnapshotReadResult(status=SnapshotStatus.FRESH, data={})
    # Profil można podmienić z zewnątrz — inaczej przekazanie go w kwargs kolidowałoby
    # z profilem domyślnym poniżej.
    kwargs.setdefault("review_loader", lambda **review_kwargs: None)
    kwargs.setdefault("profile_provider",
                      lambda: {"name": "Ala", "hr_zone_floors": {"z1": 96, "z2": 122},
                               "target_race": "półmaraton", "target_date": "2027-10-17"})
    return create_app(
        report_provider=lambda: report or _report(),
        plan_provider=lambda monday: plan,
        ai_settings_provider=lambda: {"key_present": ai_ready, "export_enabled": ai_ready},
        availability_provider=lambda: {"mon": {"available": True, "min_minutes": 35, "max_minutes": 45}},
        recommendation_loader=recommendation_loader or (lambda **loader_kwargs: None),
        job_store=JobStore(tmp_path / "jobs"),
        lock_directory=tmp_path / "locks",
        now_provider=lambda: datetime(2026, 10, 2, 12, 0),
        plan_operation=plan_operation,
        snapshot_provider=snapshot_provider,
        **kwargs,
    )


def _csrf(client, path="/plan"):
    page = client.get(path)
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    if match is None:
        raise RuntimeError("Brak tokenu CSRF na stronie testowej.")
    return match.group(1)


def test_plan_page_renders_with_the_plan_navigation_active(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        response = client.get("/plan")

    assert response.status_code == 200
    assert "Plan treningowy" in response.text
    assert 'href="/plan" aria-current="page"' in response.text


def test_plan_page_shows_empty_state_without_a_plan(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        response = client.get("/plan")

    assert response.status_code == 200
    assert "Nie ma jeszcze planu na ten tydzień." in response.text


def test_plan_page_shows_the_week_and_its_days(tmp_path):
    with TestClient(_app(tmp_path, plan=_plan())) as client:
        response = client.get("/plan")

    assert response.status_code == 200
    assert "Baza tygodnia" in response.text
    assert "Bieg łatwy 45 min" in response.text
    assert "122-136 bpm" in response.text


def test_plan_page_shows_kind_icon_zone_chip_and_shape_of_the_week(tmp_path):
    with TestClient(_app(tmp_path, plan=_plan())) as client:
        response = client.get("/plan")

    assert response.status_code == 200
    assert 'src="/assets/03_activity/kind_easy.png"' in response.text
    assert 'class="zone-chip z2"' in response.text
    assert response.text.count('<rect class="chart-bar"') == 2


def test_plan_page_shows_readiness_pill_only_for_measured_days(tmp_path):
    snapshot = SnapshotReadResult(
        status=SnapshotStatus.FRESH,
        data={"daily_health": [{"date": "2026-09-28", "rhr": 48, "stress_avg": 20}]},
    )

    with TestClient(_app(tmp_path, plan=_plan(), snapshot_provider=lambda: snapshot)) as client:
        response = client.get("/plan")

    assert response.status_code == 200
    pills = re.findall(r'class="day-readiness \w+">Gotowość ([\d.]+)/([\d.]+)</span>', response.text)
    assert len(pills) == 1
    assert "Gotowość zmierzona w 1 z 7 dni." in response.text


def test_plan_page_warns_when_the_snapshot_is_stale(tmp_path):
    snapshot = SnapshotReadResult(status=SnapshotStatus.STALE, data={})

    with TestClient(_app(tmp_path, plan=_plan(), snapshot_provider=lambda: snapshot)) as client:
        response = client.get("/plan")

    assert response.status_code == 200
    assert "Dane o aktywnościach mogą być nieaktualne." in response.text


def test_plan_page_lists_notes_only_for_days_that_have_them(tmp_path):
    with TestClient(_app(tmp_path, plan=_plan())) as client:
        response = client.get("/plan")

    assert response.status_code == 200
    assert response.text.count('class="secondary day-details"') == 3
    assert "Spokojne tempo, czuj rozmiar." in response.text
    assert "Zostaw siły na weekend." in response.text
    assert "Przerwa z powodu bólu kolana." in response.text
    assert "Uwagi do planu" not in response.text


def test_upcoming_unsent_workout_shows_the_steps_that_will_go_to_garmin(tmp_path):
    plan = _plan()
    plan["workouts"][4] = _plan_workout()
    with TestClient(_app(tmp_path, plan=plan)) as client:
        response = client.get("/plan")

    dialog = response.text.split('id="szczegoly-2026-10-02"', 1)[1].split("</dialog>", 1)[0]
    assert "Rozgrzewka" in dialog and "6:45–7:45" in dialog
    assert "Schłodzenie" in dialog and "6:15–7:45" in dialog


def test_plan_page_navigates_between_weeks_relative_to_the_displayed_one(tmp_path):
    with TestClient(_app(tmp_path, plan=_plan())) as client:
        current = client.get("/plan")
        previous = client.get("/plan?week=2026-09-21")

    assert "28 września 2026 – 4 października 2026" in current.text
    assert "Ten tydzień" not in current.text
    assert 'href="/plan?week=2026-09-21"' in current.text
    assert 'href="/plan?week=2026-10-05"' in current.text

    assert "21 września 2026 – 27 września 2026" in previous.text
    assert 'href="/plan?week=2026-09-14"' in previous.text
    assert 'href="/plan?week=2026-09-28"' in previous.text


def test_plan_action_rejects_request_without_csrf(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        response = client.post("/actions/plan", data={"week_start": "2026-09-28"},
                               headers={"Origin": "http://testserver"})

    assert response.status_code == 403
    assert "Nie można potwierdzić, że żądanie pochodzi z tej strony." in response.text
    assert JobStore(tmp_path / "jobs").list_jobs().jobs == []


def test_plan_action_queues_a_background_job(tmp_path):
    calls = []

    with TestClient(_app(tmp_path, plan_operation=lambda **kwargs: calls.append(kwargs))) as client:
        token = _csrf(client)
        response = client.post("/actions/plan", data={"csrf_token": token, "week_start": "2026-09-28"},
                               headers={"Origin": "http://testserver"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/plan?week=2026-09-28"
    jobs = JobStore(tmp_path / "jobs").list_jobs().jobs
    assert [job.operation for job in jobs] == ["plan"]
    assert jobs[0].week_start == "2026-09-28"
    assert calls == [{"week_start": "2026-09-28"}]


def test_plan_action_is_blocked_without_ai_consent(tmp_path):
    with TestClient(_app(tmp_path, ai_ready=False)) as client:
        token = _csrf(client)
        response = client.post("/actions/plan", data={"csrf_token": token, "week_start": "2026-09-28"},
                               headers={"Origin": "http://testserver"}, follow_redirects=False)

    assert response.status_code == 400
    assert "Generowanie planu wymaga włączenia wysyłania danych do AI." in response.text
    assert JobStore(tmp_path / "jobs").list_jobs().jobs == []


def test_dashboard_shows_the_ai_plan_workout_for_today(tmp_path):
    report = _report(plan_workout=_plan_workout())

    with TestClient(_app(tmp_path, report=report)) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Bieg łatwy 45 min" in response.text
    assert "To trening z planu AI." in response.text
    assert "Zapytaj trenera, co dziś zrobić" in response.text


def test_dashboard_shows_the_plan_workout_beside_the_registry_workout(tmp_path):
    report = _report(planned=_registry_workout(), execution=_execution(),
                     plan_workout=_plan_workout())

    with TestClient(_app(tmp_path, report=report)) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Bieg z zegarka" in response.text
    assert "Bieg łatwy 45 min" in response.text
    assert response.text.count(_PLAN_ITEM_MARKER) == 2
    assert "To trening z planu AI." in response.text


def test_dashboard_hides_the_plan_item_when_the_watch_already_has_it(tmp_path):
    report = _report(planned=_registry_workout(name="Bieg łatwy 45 min"), execution=_execution(),
                     plan_workout=_plan_workout())

    with TestClient(_app(tmp_path, report=report)) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.text.count(_PLAN_ITEM_MARKER) == 1


def test_dashboard_shows_the_recommendation_in_its_own_card(tmp_path):
    recommendation = {
        "readiness": "ready_with_reserves",
        "recommendation": "Zrób lekki bieg 30 minut.",
        "planned_workout": None,
        "adjustment_needed": False,
        "reasoning_summary": "Zmęczenie jest niewielkie, więc tempo może być równe.",
        "warnings": ["Uwaga: ból kolana."],
    }

    with TestClient(_app(tmp_path, recommendation_loader=lambda **kwargs: recommendation)) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Co dziś zrobić" in response.text
    assert "Zrób lekki bieg 30 minut." in response.text
    assert "Zmęczenie jest niewielkie, więc tempo może być równe." in response.text
    assert "Uwaga: ból kolana." in response.text
    assert response.text.index("Trening na dziś") < response.text.index("Co dziś zrobić")
    assert response.text.index("Co dziś zrobić") < response.text.index("Twoja dostępność")


def test_plan_charts_use_running_activities_and_preserve_missing_data():
    from api.views.plan import _plan_load_chart
    days = [{"date": "2026-09-28", "weekday_short": "pon", "duration_min": 45},
            {"date": "2026-09-29", "weekday_short": "wt", "duration_min": 0}]
    activities = [{"date": "2026-09-28 09:00", "type": "running", "duration_min": 42, "distance_km": 7.5},
                  {"date": "2026-09-28 12:00", "type": "walking", "duration_min": 30, "distance_km": 2}]
    chart = _plan_load_chart(days, activities)
    assert chart["bars"][0]["planned"] == 45
    assert chart["bars"][0]["actual"] == 42
    assert chart["bars"][0]["km"] == 7.5
    assert chart["bars"][1]["actual"] is None
    assert chart["bars"][1]["km"] is None
    # Osie: minuty do 60 (działka 15), kilometry do 8 (działka 2); słupek 42 min sięga 70% wysokości.
    assert [t["minutes"] for t in chart["ticks"]] == [0, 15, 30, 45, 60]
    assert [t["km"] for t in chart["ticks"]] == [0, 2, 4, 6, 8]
    assert chart["bars"][0]["actual_height"] == 70


def test_plan_page_accepts_chart_from_older_server(tmp_path, monkeypatch):
    import api.routers.plans as plans

    legacy_chart = {"width": 638, "height": 146, "baseline": 120, "label_y": 138,
                    "bars": [{"x": 0, "y": 50, "width": 74, "height": 70,
                              "label": "pon", "minutes": 45}]}
    monkeypatch.setattr(plans, "_plan_load_chart", lambda *args: legacy_chart)
    with TestClient(_app(tmp_path, plan=_plan())) as client:
        response = client.get("/plan")
    assert response.status_code == 200
    assert "uruchom ponownie aplikację" in response.text
    assert "Zaplanowany czas" in response.text
    assert "45 min" in response.text


def test_finished_plan_reloads_asks_to_send_and_marks_watch_days(tmp_path):
    store = JobStore(tmp_path / "jobs")
    plan = _plan()
    plan["workouts"][4] = _plan_workout()
    with TestClient(_app(tmp_path, plan=plan)) as client:
        job = store.submit("plan", {"week": "2026-09-28"})  # po starcie, jak zadanie z tej sesji
        store.mark_running(job.id)
        running = client.get("/plan?week=2026-09-28").text
        store.mark_succeeded(job.id)
        done = client.get("/plan?week=2026-09-28").text
        later = client.get("/plan?week=2026-09-28&push=later").text
    assert "data-reload-when-done" in running and "data-reload-when-done" not in done
    assert "Wysłać treningi na zegarek? 1 trening jeszcze nie jest w Garmin Connect." in done
    assert "Tak, wyślij do Garmina" in done and "Tak, wyślij do Garmina" not in later
    assert done.count('class="day-garmin"') == 1  # tylko wtorkowe tempo jest już na zegarku
    assert "Wysłano na zegarek" not in done


def test_day_cards_show_the_run_from_the_watch_and_a_missed_past_workout(tmp_path):
    """Pon: bieg z zegarka na karcie; wt: minął bez biegu; dni z treningiem mają pasek strefy."""
    snapshot = SnapshotReadResult(status=SnapshotStatus.FRESH, data={"activities": [
        {"date": "2026-09-28 18:00", "type": "running/generic", "duration_min": 41, "distance_km": 6.8}]})
    with TestClient(_app(tmp_path, plan=_plan(), snapshot_provider=lambda: snapshot)) as client:
        page = client.get("/plan").text
    assert "Bieg z zegarka</span> 41 min, 6,8 km" in page
    assert page.count("Brak biegu z zegarka") == 1  # wtorkowe tempo; dni odpoczynku się nie liczą
    assert 'zone-band z2"' in page and 'zone-band z3"' in page
    assert 'zone-band z2 long"' not in page  # w tym planie nie ma długiego biegu


def test_plan_cannot_be_started_while_sync_runs(tmp_path):
    """Plan ma powstać na świeżych danych: w trakcie synchronizacji przycisk i akcja są zablokowane."""
    store = JobStore(tmp_path / "jobs")
    calls = []

    with TestClient(_app(tmp_path, plan_operation=lambda **kwargs: calls.append(kwargs))) as client:
        # Po starcie aplikacji: start oznacza osierocone zadania jako „nieznane”.
        store.mark_running(store.submit("sync", {"fresh": False}).id)
        page = client.get("/plan").text
        token = _csrf(client)
        response = client.post("/actions/plan", data={"csrf_token": token, "week_start": "2026-09-28"},
                               headers={"Origin": "http://testserver"}, follow_redirects=False)

    plan_form = page.split('action="/actions/plan"', 1)[1].split("</form>", 1)[0]
    assert re.search(r'<button\b[^>]*\bdisabled>', plan_form)
    assert "Plan ułożysz po synchronizacji." in page
    assert response.status_code == 303
    assert [job.operation for job in store.list_jobs().jobs] == ["sync"] and calls == []


def test_workout_details_open_in_a_dialog(tmp_path):
    with TestClient(_app(tmp_path, plan=_plan())) as client:
        page = client.get("/plan").text

    assert 'data-dialog="szczegoly-' in page and '<dialog class="workout-dialog"' in page
    assert "Jak to zrobić" in page and 'aria-label="Zamknij"' in page


def test_running_plan_job_shows_a_progress_bar(tmp_path):
    store = JobStore(tmp_path / "jobs")
    with TestClient(_app(tmp_path)) as client:
        store.mark_running(store.submit("plan", {"week_start": "2026-09-28"}).id)
        page = client.get("/plan").text

    assert 'aria-label="Postęp układania planu"' in page and "zwykle około 40 s" in page
    assert re.search(r'<progress aria-label="Postęp układania planu"></progress>', page)


def test_sending_the_plan_shows_progress_without_a_percentage(tmp_path):
    store = JobStore(tmp_path / "jobs")
    plan = _plan()
    plan["workouts"][4] = _plan_workout()
    with TestClient(_app(tmp_path, plan=plan)) as client:
        store.mark_running(store.submit("plan_push", {"week_start": "2026-09-28"}).id)
        page = client.get("/plan").text

    assert '<progress aria-label="Wysyłanie treningów do Garmina"></progress>' in page
    assert "Ułóż ponownie" in page
    assert page.index("Dzień po dniu") < page.index("Cel tygodnia")


def test_home_puts_one_health_recommendation_above_the_workout(tmp_path):
    report = _report(hrv_alert={"days": 6})
    with TestClient(_app(tmp_path, report=report)) as client:
        page = client.get("/").text

    assert page.count("Uważaj dziś na intensywność") == 1
    assert page.index("Trening na dziś") < page.index("Uważaj dziś na intensywność") < page.index("Na dziś nie ma")
    assert "Realizuj zaplanowany trening spokojnie" not in page


def _turn(date, created, message, answer, warnings=()):
    return {"date": date, "created_at": created, "recommendation": {
        "readiness": "not_ready", "recommendation": answer, "reasoning_summary": "Bo tak.",
        "warnings": list(warnings), "message": message}}


def test_home_shows_todays_conversation_in_order_and_earlier_days(tmp_path):
    today = _report().date
    history = [
        _turn("2026-09-25", "2026-09-25T08:00:00+00:00", "stare pytanie", "Stara odpowiedź."),
        _turn(today, "2026-10-02T07:00:00+00:00", "nogi ciężkie", "Zrób spokojne 30 minut.", ["Nie przyspieszaj."]),
        _turn(today, "2026-10-02T09:30:00+00:00", "a jeśli mam tylko 20 minut?", "Wystarczy 20 minut truchtu."),
    ]
    with TestClient(_app(tmp_path, recommendation_history=lambda **kwargs: history)) as client:
        page = client.get("/").text

    # Najpierw Twoje pytanie, pod nim odpowiedź; obie wymiany z dziś, w kolejności czasu.
    first_q, first_a = page.index("nogi ciężkie"), page.index("Zrób spokojne 30 minut.")
    second_q, second_a = page.index("a jeśli mam tylko 20 minut?"), page.index("Wystarczy 20 minut truchtu.")
    assert first_q < first_a < second_q < second_a
    assert "Na co uważać" in page and "<li>Nie przyspieszaj.</li>" in page and "banner warn" not in page.split('id="rozmowa"')[1].split("</section>")[0]
    assert "Wcześniejsze dni (1)" in page and "Stara odpowiedź." in page
    assert "Dopytaj trenera" in page and 'data-draft-key="coach-draft"' in page


def test_asking_while_the_coach_answers_stays_on_home(tmp_path):
    with TestClient(_app(tmp_path, plan_operation=lambda **kwargs: None)) as client:
        store = JobStore(tmp_path / "jobs")
        store.mark_running(store.submit("recommendation", {"date": "2026-10-02", "message": "pierwsze"}).id)
        token = _csrf(client, "/")
        response = client.post("/actions/recommendation", data={"csrf_token": token, "message": "drugie"},
                               headers={"Origin": "http://testserver"}, follow_redirects=False)
        page = client.get("/").text

    assert response.status_code == 303 and response.headers["location"] == "/?rec=busy#rozmowa"
    assert "Odpowiada na Twoją wiadomość" in page and "data-reload-when-done" in page


def test_failed_answer_is_reported_and_the_question_is_not_lost(tmp_path):
    from services.jobs import AI_PAYMENT_MESSAGE

    with TestClient(_app(tmp_path)) as client:
        store = JobStore(tmp_path / "jobs")
        job = store.submit("recommendation", {"date": "2026-10-02", "message": "x"})
        store.mark_running(job.id)
        store.mark_failed(job.id, message=AI_PAYMENT_MESSAGE)
        page = client.get("/").text

    assert "Trener nie odpowiedział: " + AI_PAYMENT_MESSAGE in page and "coach-failed" in page
    assert "wróciło do pola" in page and "Odpowiada na Twoją wiadomość" not in page


def test_follow_ups_hide_repeated_verdict_and_older_turns_fold(tmp_path):
    today = _report().date
    history = [_turn(today, f"2026-10-02T0{i}:00:00+00:00", f"pytanie {i}", f"odpowiedź {i}") for i in range(1, 5)]
    with TestClient(_app(tmp_path, recommendation_history=lambda **kwargs: history)) as client:
        page = client.get("/").text

    assert "Pokaż wcześniejsze z dziś (2)" in page
    visible = page.split("Pokaż wcześniejsze z dziś (2)")[1]
    # Ten sam werdykt i uzasadnienie co w poprzedniej odpowiedzi nie są powtarzane.
    assert page.count('class="coach-verdict"') == 1 and page.count('class="coach-why"') == 1
    assert visible.index("pytanie 3") < visible.index("pytanie 4") and "Ctrl+Enter" in page


def test_plan_page_remembers_the_week_opened_last(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        client.get("/plan?week=2026-09-14")
        assert "14 września 2026" in client.get("/plan").text  # z menu, bez ?week
        client.get("/plan?week=2026-09-28")  # bieżący tydzień zdejmuje zapamiętanie
        assert "14 września 2026" not in client.get("/plan").text


def test_plan_page_shows_the_week_stage_with_icon_and_reason(tmp_path):
    from tests.test_plan_remove import _future_plan
    plan = {**_future_plan(), "week_decision": "doloz", "week_decision_reason": "Plan wykonany, a pomiary nie pokazują zmęczenia."}
    with TestClient(_app(tmp_path, plan=plan)) as client:
        page = client.get("/plan?week=2026-09-28").text
    assert 'aria-label="Decyzja tygodnia"' in page and 'data-stage="doloz"' in page and "Dołóż" in page
    assert "Plan wykonany, a pomiary nie pokazują zmęczenia." in page
    assert "Ten tydzień to:" not in _app_page_without_stage(tmp_path)


def _app_page_without_stage(tmp_path):
    from tests.test_plan_remove import _future_plan
    with TestClient(_app(tmp_path, plan=_future_plan())) as client:
        return client.get("/plan?week=2026-09-28").text
