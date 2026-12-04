"""Wykonawcy mutujących operacji uruchamianych jako zadania w tle."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from services.jobs import (
    AI_CONNECTION_MESSAGE,
    AI_FORMAT_DAILY_MESSAGE,
    AI_FORMAT_MESSAGE,
    AI_FORMAT_REVIEW_MESSAGE,
    AI_FORMAT_WEEK_REVIEW_MESSAGE,
    AI_MODEL_MESSAGE,
    AI_RATE_MESSAGE,
    AI_REQUEST_MESSAGE,
    AI_TIMEOUT_MESSAGE,
    AI_UNAVAILABLE_MESSAGE,
    GARMIN_CONFLICT_MESSAGE,
    PLAN_CONFLICT_MESSAGE,
    REVIEW_BUSY_MESSAGE,
    REVIEW_DISABLED_MESSAGE,
    REVIEW_NO_WORKOUT_MESSAGE,
    REVIEW_STALE_MESSAGE,
    SNAPSHOT_MISSING_MESSAGE,
    WEEK_REVIEW_NO_DATA_MESSAGE,
    AI_PAYMENT_MESSAGE,
    AI_REJECTED_MESSAGE,
    GARMIN_LOGIN_REQUIRED_MESSAGE,
    JobStore,
    PLAN_AI_DISABLED_MESSAGE,
    PLAN_NO_PLAN_MESSAGE,
    UserMessageError,
)
from services.locking import LockBusyError, acquire_lock
from services.plan import as_datetime
from services.sync_progress import SyncProgress

logger = logging.getLogger(__name__)


SYNC_BUSY_MESSAGE = "Operacja już trwa. Spróbuj ponownie za chwilę."
PLAN_BUSY_MESSAGE = "Operacja już trwa. Spróbuj ponownie za chwilę."


def synchronize_data(*, fresh=False, progress=None):
    """Wykonaj synchronizację i zapisz nowy lokalny snapshot.

    Argument ``fresh`` rozróżnia pełną synchronizację od zwykłej bez
    wywoływania komendy CLI, która ma własną blokadę; ``progress`` dostaje
    nazwę każdego rozpoczętego etapu.
    """
    from services.data_extract import synchronize_and_save

    return synchronize_and_save(fresh=fresh, progress=progress)


def run_sync_job(*, store: JobStore, job_id: str, operation=synchronize_data,
                 fresh=False, lock_directory=None):
    """Oznacz zadanie, wykonaj synchronizację pod blokadą i zapisz rezultat."""
    store.mark_running(job_id)
    progress = SyncProgress(store.directory, job_id, fresh=fresh)
    try:
        with acquire_lock(name="sync", directory=lock_directory):
            if operation is synchronize_data:
                operation(fresh=fresh, progress=progress.stage)
            else:
                operation()
    except LockBusyError:
        progress.finish(succeeded=False)
        return store.mark_failed(job_id, message=SYNC_BUSY_MESSAGE)
    except Exception:
        progress.finish(succeeded=False)
        return store.mark_failed(job_id)
    progress.finish(succeeded=True)
    return store.mark_succeeded(job_id)


def _ai_failure_message(exc, *, operation: str = "plan") -> str | None:
    """Powód dla błędów dostawcy AI; inne błędy zostają z ogólnym komunikatem.

    ``operation`` mówi, o czym mowa: plan tygodnia, komentarz do treningu czy
    rekomendacja na dziś. Bez tego biegacz dostawał informację o planie, którego
    wcale nie układał.

    Przyczyna trafia do logu (tylko lokalnie), bo w aplikacji widać jedynie zmapowany komunikat.
    """
    from ai.openai_compatible import AIResponseError

    logger.error("Background job failed: %s", type(exc).__name__, exc_info=exc)
    if isinstance(exc, AIResponseError):
        return {"review": AI_FORMAT_REVIEW_MESSAGE, "week_review": AI_FORMAT_WEEK_REVIEW_MESSAGE,
                "recommendation": AI_FORMAT_DAILY_MESSAGE}.get(operation, AI_FORMAT_MESSAGE)
    kind = getattr(exc, "kind", None)
    if kind == "timeout":
        return AI_TIMEOUT_MESSAGE
    if kind == "connection":
        return AI_CONNECTION_MESSAGE
    status = getattr(exc, "status_code", None)
    if status == 402:
        return AI_PAYMENT_MESSAGE
    if status in (401, 403):
        return AI_REJECTED_MESSAGE
    if status == 400:
        return AI_REQUEST_MESSAGE
    if status == 404:
        return AI_MODEL_MESSAGE
    if status == 429:
        return AI_RATE_MESSAGE
    if isinstance(status, int) and status >= 500:
        return AI_UNAVAILABLE_MESSAGE
    return None




def review_workout(*, review_key, report_provider, profile_loader=None, provider_factory=None,
                   save=None) -> dict:
    """Policz lokalną ocenę treningu, pobierz komentarz AI i zapisz recenzję."""
    from services.workout_scoring import score_execution

    report = report_provider()
    execution = report.execution
    if execution is None:
        raise ValueError(REVIEW_NO_WORKOUT_MESSAGE)
    if execution.get("review_key") != review_key:
        raise ValueError(REVIEW_STALE_MESSAGE)

    if profile_loader is None:
        from trainer.profile_store import load_profile
        profile_loader = load_profile
    if save is None:
        from services.workout_reviews import save_review
        save = save_review

    profile = profile_loader()
    score = score_execution(
        planned=report.planned,
        execution=execution,
        readiness_score=(report.readiness or {}).get("score"),
        hr_zone_floors=profile.get("hr_zone_floors") or {},
        hr_max=profile.get("hr_max"),
    )

    from trainer import config
    if not config.AI_DATA_EXPORT_ENABLED or not config.AI_API_KEY:
        raise ValueError(REVIEW_DISABLED_MESSAGE)

    from ai.workout_review import get_workout_comment, runner_text
    from services.runner_profile import address_form, build_runner_profile
    runner_profile = None
    try:
        from datetime import datetime
        from services.data_extract import SnapshotStatus, read_snapshot_status
        snap = read_snapshot_status()
        activities = (snap.data or {}).get("activities") if snap.status is not SnapshotStatus.MISSING else []
        runner_profile = build_runner_profile(activities=activities, profile=profile, today=datetime.now().date())
    except Exception:  # noqa: BLE001 - bez snapshotu komentarz nadal działa na samym profilu
        runner_profile = build_runner_profile(activities=[], profile=profile, today=datetime.now().date())
    if provider_factory is None:
        from ai.openai_compatible import OpenAICompatibleProvider
        provider = OpenAICompatibleProvider(config.AI_BASE_URL, config.AI_API_KEY, config.AI_MODEL)
    else:
        provider = provider_factory()

    comment = get_workout_comment(
        provider,
        planned=report.planned,
        execution=execution,
        score=score,
        readiness=report.readiness or {},
        hr_zones_text=profile.get("hr_zones"),
        runner=runner_text(profile),
        address_form=address_form(profile),
        runner_profile=runner_profile,
    )
    save(review_key=review_key, score=score, comment=comment.komentarz)
    return {"score": score, "comment": comment.komentarz}


def run_review_job(*, store, job_id, review_key, operation, lock_directory=None):
    """Wykonaj ocenę treningu pod blokadą i zapisz stan zadania."""
    store.mark_running(job_id)
    try:
        with acquire_lock(name="review", directory=lock_directory):
            operation(review_key=review_key)
    except LockBusyError:
        return store.mark_failed(job_id, message=REVIEW_BUSY_MESSAGE)
    except UserMessageError as exc:
        return store.mark_failed(job_id, message=str(exc), safe=True)
    except ValueError as exc:
        return store.mark_failed(job_id, message=str(exc))
    except Exception as exc:
        message = _ai_failure_message(exc, operation="review")
        return store.mark_failed(job_id, message=message) if message else store.mark_failed(job_id)
    return store.mark_succeeded(job_id)


def week_review_key(week_start) -> str:
    """Klucz zapisanej oceny tygodnia w tym samym magazynie, co oceny treningów."""
    from services.plan_files import week_bounds
    return "week:" + week_bounds(as_datetime(week_start) or datetime.now())[0].date().isoformat()


def review_week(*, week_start, today=None, snapshot_reader=None, profile_loader=None, provider_factory=None,
                save=None) -> dict:
    """Policz podsumowanie tygodnia lokalnie, pobierz komentarz AI i zapisz go razem z oceną treningów."""
    from ai.week_review import build_week_message, get_week_comment
    from ai.workout_review import runner_text
    from services import plan as plan_service
    from services.ai_notes import note_for_week
    from services.plan_files import week_bounds
    from services.runner_profile import address_form
    from services.week_summary import summarize_week

    current = as_datetime(today) or datetime.now()
    monday = week_bounds(as_datetime(week_start) or current)[0]
    stored = plan_service.load_week_plan(monday)
    if stored is None:
        raise ValueError(PLAN_NO_PLAN_MESSAGE)
    if snapshot_reader is None:
        from services.data_extract import SnapshotStatus, read_snapshot_status
        snapshot = read_snapshot_status()
        if snapshot.status is SnapshotStatus.MISSING:
            raise ValueError(SNAPSHOT_MISSING_MESSAGE)
        data = snapshot.data
    else:
        data = snapshot_reader()
    if profile_loader is None:
        from trainer.profile_store import load_profile
        profile_loader = load_profile
    if save is None:
        from services.workout_reviews import save_review
        save = save_review

    profile = profile_loader()
    summary, runner = summarize_week(stored, data, current, lambda: profile)
    if not summary:
        raise UserMessageError(WEEK_REVIEW_NO_DATA_MESSAGE)

    from trainer import config
    if not config.AI_DATA_EXPORT_ENABLED or not config.AI_API_KEY:
        raise ValueError(REVIEW_DISABLED_MESSAGE)

    sunday = monday + timedelta(days=6)
    week_runs = [a for a in (data or {}).get("activities") or []
                 if isinstance(a, dict) and str(a.get("type") or "").startswith("running")
                 and monday.date().isoformat() <= str(a.get("date") or "")[:10] <= sunday.date().isoformat()]
    try:
        note = note_for_week(monday)
    except OSError:
        note = ""
    message = build_week_message(plan=stored, summary=summary, week_runs=week_runs, runner=runner, note=note,
                                 profile_text=runner_text(profile))
    if provider_factory is None:
        from ai.openai_compatible import OpenAICompatibleProvider
        provider = OpenAICompatibleProvider(config.AI_BASE_URL, config.AI_API_KEY, config.AI_MODEL)
    else:
        provider = provider_factory()
    comment = get_week_comment(provider, message=message, address_form=address_form(profile), runner=runner)
    save(review_key=week_review_key(monday), score={}, comment=comment.komentarz)
    return {"comment": comment.komentarz}


def run_week_review_job(*, store, job_id, week_start, operation, lock_directory=None):
    """Wykonaj ocenę tygodnia pod blokadą i zapisz stan zadania."""
    store.mark_running(job_id)
    try:
        with acquire_lock(name="review", directory=lock_directory):
            operation(week_start=week_start)
    except LockBusyError:
        return store.mark_failed(job_id, message=REVIEW_BUSY_MESSAGE)
    except UserMessageError as exc:
        return store.mark_failed(job_id, message=str(exc), safe=True)
    except ValueError as exc:
        return store.mark_failed(job_id, message=str(exc))
    except Exception as exc:
        message = _ai_failure_message(exc, operation="week_review")
        return store.mark_failed(job_id, message=message) if message else store.mark_failed(job_id)
    return store.mark_succeeded(job_id)


# --- Plan tygodniowy ---------------------------------------------------------


def _remember_ai_success():
    """Udane wywołanie AI z aplikacji potwierdza połączenie tak samo jak test."""
    from services.ai_status import record_test
    from trainer import config

    try:
        record_test(ok=True, base_url=config.AI_BASE_URL, model=config.AI_MODEL, source="use")
    except OSError:
        pass


def _require_ai_consent():
    """Sprawdź bramkę zgody na wysyłanie danych do AI."""
    from trainer import config

    if not config.AI_DATA_EXPORT_ENABLED or not config.AI_API_KEY:
        raise ValueError(PLAN_AI_DISABLED_MESSAGE)


def _check_policy(on_conflict):
    from services.plan_conflicts import ON_CONFLICT

    if on_conflict is not None and on_conflict not in ON_CONFLICT:
        raise ValueError("Nieznana decyzja w sprawie konfliktu.")


def generate_week_plan(*, week_start=None, provider_factory=None, save=None, today=None,
                       on_conflict=None) -> dict | None:
    """Ułóż tydzień treningowy przez AI, popraw go regułami i zapisz.

    Gdy na tydzień jest już plan, `on_conflict` decyduje: 'overwrite' odkłada obecne pliki
    do archiwum, 'add' zapisuje nowy plan jako drugą wersję, 'cancel' nic nie robi.
    Bez decyzji konflikt kończy się PlanConflictError, zanim dane trafią do AI.
    Jawne `save` (np. podgląd) pomija sprawdzanie konfliktu.
    """
    from services import plan as plan_service
    from services import plan_conflicts
    from services.data_extract import SnapshotStatus, read_snapshot_status
    from trainer.preferences import load_preferences
    from trainer.profile_store import load_profile

    snapshot = read_snapshot_status()
    if snapshot.status is SnapshotStatus.MISSING:
        raise ValueError(SNAPSHOT_MISSING_MESSAGE)

    _require_ai_consent()

    current = as_datetime(today) or datetime.now()
    anchor = as_datetime(week_start) or current
    _check_policy(on_conflict)
    existing = plan_service.load_week_plan(anchor) if save is None else None
    if existing is not None:
        if on_conflict is None:
            raise plan_conflicts.PlanConflictError(PLAN_CONFLICT_MESSAGE)
        if on_conflict == "cancel":
            return None
    profile = load_profile()
    preferences = load_preferences()
    context = plan_service.build_plan_context(
        snapshot_data=snapshot.data,
        profile=profile,
        preferences=preferences,
        today=current,
        week_start=anchor,
        snapshot_status=snapshot.status.value,
        snapshot_timestamp=(snapshot.data or {}).get("timestamp"),
    )

    if provider_factory is None:
        from ai.openai_compatible import OpenAICompatibleProvider
        from trainer import config
        provider = OpenAICompatibleProvider(config.AI_BASE_URL, config.AI_API_KEY, config.AI_MODEL)
    else:
        provider = provider_factory()

    from ai.plan_generation import generate_week_plan as generate_response
    response = generate_response(provider, context)
    if provider_factory is None:
        _remember_ai_success()

    normalized = plan_service.normalize_plan(response, context=context)
    if save is not None:
        save(normalized)
    elif existing is not None and on_conflict == "add":
        plan_conflicts.save_variant(normalized)
    else:
        if existing is not None:
            plan_conflicts.archive_week(datetime.strptime(normalized["start_date"], "%Y-%m-%d"))
        plan_service.save_plan(normalized)
    return normalized


def run_plan_job(*, store, job_id, operation=generate_week_plan, week_start=None, lock_directory=None,
                 on_conflict=None):
    """Wykonaj układanie planu pod blokadą i zapisz stan zadania."""
    store.mark_running(job_id)
    try:
        with acquire_lock(name="plan", directory=lock_directory):
            if on_conflict is None:
                operation(week_start=week_start)
            else:
                operation(week_start=week_start, on_conflict=on_conflict)
    except LockBusyError:
        return store.mark_failed(job_id, message=PLAN_BUSY_MESSAGE)
    except UserMessageError as exc:
        return store.mark_failed(job_id, message=str(exc), safe=True)
    except ValueError as exc:
        return store.mark_failed(job_id, message=str(exc))
    except Exception as exc:
        message = _ai_failure_message(exc, operation="plan")
        return store.mark_failed(job_id, message=message) if message else store.mark_failed(job_id)
    return store.mark_succeeded(job_id)


def _garmin_session():
    """Zwróć (utwórz, usuń) działające na jednej, leniwie otwieranej sesji Garmina."""
    from trainer.garmin_workouts import GarminWorkout, build_workout

    state = {"session": None}

    def session():
        if state["session"] is None:
            state["session"] = GarminWorkout().login()
        return state["session"]

    def create(kind, name, **kwargs):
        return build_workout(session(), kind, name, **kwargs)

    def delete(workout_id, schedule_id=None, reason=None):
        return session().delete(workout_id, schedule_id=schedule_id, reason=reason)

    return create, delete


def push_plan_to_garmin(*, week_start=None, workout_factory=None, workout_deleter=None,
                        on_conflict=None, registry_entries=None) -> dict:
    """Wyślij zapisany plan na zegarek; każdy udany trening zapisujesz od razu.

    Dni, na które rejestr ma już aktywny trening spoza tego planu, wymagają decyzji:
    'overwrite' usuwa tamte treningi z Garmina (rejestr pozwala je odtworzyć),
    'add' wysyła obok, 'cancel' nic nie robi.
    """
    from services import plan as plan_service
    from services.plan_conflicts import PlanConflictError, garmin_conflict_days
    from services.workout_registry import library

    _check_policy(on_conflict)
    anchor = as_datetime(week_start) or datetime.now()
    plan = plan_service.load_week_plan(anchor)
    if plan is None:
        raise ValueError(PLAN_NO_PLAN_MESSAGE)

    entries = library("active") if registry_entries is None else registry_entries
    conflicts = garmin_conflict_days(plan, entries)
    if conflicts and on_conflict is None:
        raise PlanConflictError(GARMIN_CONFLICT_MESSAGE)
    if conflicts and on_conflict == "cancel":
        return {"created": [], "skipped": 0, "replaced": []}

    replace = bool(conflicts) and on_conflict == "overwrite"
    if workout_factory is None or (replace and workout_deleter is None):
        session_create, session_delete = _garmin_session()
        workout_factory = workout_factory or session_create
        workout_deleter = workout_deleter or session_delete
    create = workout_factory

    created = []
    skipped = 0
    for workout in plan.get("workouts", []):
        if workout.get("garmin_upload"):
            skipped += 1
            continue
        mapped = plan_service.plan_workout_to_garmin(workout)
        if mapped is None:
            skipped += 1
            continue
        kind, kwargs = mapped
        workout_id = create(kind, workout.get("name") or "Trening", **kwargs)
        workout["garmin_upload"] = True
        workout["garmin_workout_id"] = workout_id
        created.append(workout_id)
        plan_service.save_plan(plan)

    # Stare treningi znikają dopiero, gdy nowe już są na zegarku: przerwana wysyłka
    # zostawia najwyżej dwa treningi na dzień, nigdy żadnego.
    replaced = []
    if replace:
        for conflict in conflicts:
            for existing in conflict["existing"]:
                workout_deleter(existing["workout_id"], schedule_id=existing["schedule_id"],
                                reason="zastąpiony planem")
                replaced.append(existing["workout_id"])
    return {"created": created, "skipped": skipped, "replaced": replaced}


def remove_plan_workout(*, week_start, day, from_garmin=False, workout_deleter=None, today=None) -> dict:
    """Zamień trening dnia na odpoczynek; z zegarka usuń go przed zapisem planu."""
    from services import plan as plan_service

    plan = plan_service.load_week_plan(as_datetime(week_start) or datetime.now())
    if plan is None:
        raise ValueError(PLAN_NO_PLAN_MESSAGE)
    current = (as_datetime(today) or datetime.now()).date().isoformat()
    workouts = plan.get("workouts", [])
    index = next((i for i, w in enumerate(workouts) if w.get("date") == day), None)
    if index is None or workouts[index].get("type") == "rest":
        raise UserMessageError("Tego dnia nie ma treningu do usunięcia.")
    if day < current:
        raise UserMessageError("Treningów z minionych dni nie usuwamy: to historia porównywana w Statystykach.")
    workout = workouts[index]
    if from_garmin and workout.get("garmin_workout_id"):
        if workout_deleter is None:
            workout_deleter = _garmin_session()[1]
        # Najpierw zegarek: błąd Garmina zostawia plan zgodny z tym, co jest na zegarku.
        workout_deleter(workout["garmin_workout_id"], reason="usunięty z planu")
    workouts[index] = {
        "day": workout.get("day"), "date": day, "type": "rest", "name": "Odpoczynek",
        "description": "Trening usunięty z planu.", "distance_km": None, "duration_min": None,
        "pace_target": None, "hr_target": None, "hr_zone": None,
        "garmin_upload": False, "garmin_workout_id": None, "notes": "",
    }
    plan_service.save_plan(plan)
    return workouts[index]


EDIT_ACTIONS = ("move", "resize", "easier")
_SHORTEST_RUN_MIN = 20


def _fit_day_window(workout, availability) -> None:
    """Po przeniesieniu: okno dostępności nowego dnia tylko skraca trening, nigdy go nie wydłuża."""
    from services.workout_structure import _append_note, fit_workout_structure

    limit = int((availability.get(workout.get("day")) or {}).get("max_minutes") or 0)
    minutes = workout.get("duration_min")
    if workout.get("type") == "rest" or not limit or not minutes or minutes <= limit:
        return
    if workout.get("distance_km"):
        workout["distance_km"] = round(workout["distance_km"] * limit / minutes, 1)
    workout["name"] = str(workout.get("name") or "").replace(f"{minutes} min", f"{limit} min")
    workout["duration_min"] = limit
    workout["notes"] = _append_note(workout.get("notes"), f"Skrócono do {limit} min (limit dostępności w tym dniu).")
    fit_workout_structure(workout, apply_dose=False)


def edit_plan_workout(*, week_start, day, action, target=None, minutes_new=None, workout_deleter=None,
                      today=None, profile_loader=None) -> dict:
    """Zmień jeden trening planu: przenieś na inny dzień, ustaw długość albo zamień na spokojny bieg.

    Bezpieczniki jak przy planie AI: minione dni zostają nietknięte, na dzień przerwy nic nie trafia,
    a okno dostępności dnia tylko skraca. Trening wysłany na zegarek znika z niego przed zapisem planu,
    więc błąd Garmina zostawia plan zgodny z zegarkiem.
    """
    from services import plan as plan_service
    from services.week_decision import LONG_RUN_MAX_MIN
    from trainer.preferences import get_active_pause, get_weekly_availability

    if action not in EDIT_ACTIONS:
        raise UserMessageError("Nieznana zmiana treningu.")
    plan = plan_service.load_week_plan(as_datetime(week_start) or datetime.now())
    if plan is None:
        raise ValueError(PLAN_NO_PLAN_MESSAGE)
    current = (as_datetime(today) or datetime.now()).date().isoformat()
    workouts = plan.get("workouts", [])
    index = next((i for i, w in enumerate(workouts) if w.get("date") == day), None)
    if index is None or workouts[index].get("type") == "rest":
        raise UserMessageError("Tego dnia nie ma treningu do zmiany.")
    if day < current:
        raise UserMessageError("Treningów z minionych dni nie zmieniamy: to historia porównywana w Statystykach.")
    workout = workouts[index]
    kind, minutes = workout.get("type"), workout.get("duration_min")
    affected = [workout]

    other_index = None
    if action == "move":
        other_index = next((i for i, w in enumerate(workouts) if w.get("date") == target), None)
        if other_index is None or other_index == index:
            raise UserMessageError("Wybierz inny dzień z tego tygodnia.")
        if target < current:
            raise UserMessageError("Nie można przenieść treningu na dzień, który już minął.")
        if get_active_pause(target):
            raise UserMessageError("W tym dniu trwa przerwa treningowa.")
        affected.append(workouts[other_index])
    elif action == "resize":
        if kind not in plan_service.AEROBIC_KINDS or not minutes:
            raise UserMessageError("Długość można zmienić tylko w biegu spokojnym albo długim. Mocny trening zamień na spokojny bieg.")
        try:
            new_minutes = int(str(minutes_new).strip())
        except (TypeError, ValueError):
            raise UserMessageError("Wpisz długość treningu w minutach, np. 40.") from None
        if not _SHORTEST_RUN_MIN <= new_minutes <= LONG_RUN_MAX_MIN:
            raise UserMessageError(f"Długość treningu to od {_SHORTEST_RUN_MIN} do {LONG_RUN_MAX_MIN} minut.")
        if new_minutes == minutes:
            raise UserMessageError(f"Ten trening już trwa {minutes} min.")
    elif kind in ("easy", "recovery"):
        raise UserMessageError("To już jest spokojny bieg.")

    watch_ids = [item["garmin_workout_id"] for item in affected if item.get("garmin_workout_id")]
    # shortcut: mocny dzień z końca poprzedniego tygodnia nie jest sprawdzany; dodać, gdy edycja poniedziałku zacznie to psuć.
    problem_before = plan_service.week_rule_problem(workouts, week_cap_min=plan.get("week_cap_min"))

    if action == "move":
        other = workouts[other_index]
        place = lambda item: {"day": item.get("day"), "date": item.get("date")}  # noqa: E731
        workouts[index], workouts[other_index] = {**other, **place(workout)}, {**workout, **place(other)}
        availability = get_weekly_availability()
        _fit_day_window(workouts[index], availability)
        _fit_day_window(workouts[other_index], availability)
        changed = workouts[other_index]
    elif action == "resize":
        if workout.get("distance_km"):
            workout["distance_km"] = round(workout["distance_km"] * new_minutes / minutes, 1)
        workout["name"] = str(workout.get("name") or "").replace(f"{minutes} min", f"{new_minutes} min")
        workout["duration_min"] = new_minutes
        workout["notes"] = plan_service._append_note(
            workout.get("notes"), f"Zmieniono długość z {minutes} na {new_minutes} min na Twoją prośbę.")
        changed = workout
    else:
        if profile_loader is None:
            from trainer.profile_store import load_profile as profile_loader
        try:
            floors = (profile_loader() or {}).get("hr_zone_floors")
        except (OSError, ValueError):
            floors = None
        minutes = minutes or 30
        before = workout.get("name") or "mocny trening"
        plan_service._make_easy(workout, f"Zamieniono na spokojny bieg na Twoją prośbę (było: {before}).")
        workout.update(
            name=f"Bieg łatwy {minutes} min", duration_min=minutes, distance_km=None,
            hr_target=plan_service.hr_band(2, floors),
            description="Spokojny bieg w tempie rozmowy, bez przyspieszeń.",
        )
        changed = workout

    # Te same bezpieczniki co przy planie od AI; sprawdzane przed zegarkiem, więc odmowa niczego nie zdejmuje.
    problem = plan_service.week_rule_problem(workouts, week_cap_min=plan.get("week_cap_min"))
    if problem and problem != problem_before:
        raise UserMessageError(problem)

    # Najpierw zegarek: dopiero gdy stare treningi z niego znikną, plan się zmienia.
    for workout_id in watch_ids:
        if workout_deleter is None:
            workout_deleter = _garmin_session()[1]
        workout_deleter(workout_id, reason="zmieniony w planie")
    for item in (workouts[index], workouts[other_index] if other_index is not None else None):
        if item is not None:
            item["garmin_upload"], item["garmin_workout_id"] = False, None
    plan_service.save_plan(plan)
    return changed


def run_plan_push_job(*, store, job_id, operation=push_plan_to_garmin, week_start=None,
                      lock_directory=None, on_conflict=None):
    """Wykonaj wysyłkę planu do Garmina pod blokadą i zapisz stan zadania."""
    store.mark_running(job_id)
    try:
        # Ta sama blokada co układanie planu: oba zadania zapisują ten sam plik tygodnia.
        with acquire_lock(name="plan", directory=lock_directory):
            if on_conflict is None:
                operation(week_start=week_start)
            else:
                operation(week_start=week_start, on_conflict=on_conflict)
    except LockBusyError:
        return store.mark_failed(job_id, message=PLAN_BUSY_MESSAGE)
    except UserMessageError as exc:
        return store.mark_failed(job_id, message=str(exc), safe=True)
    except ValueError as exc:
        return store.mark_failed(job_id, message=str(exc))
    except Exception as exc:
        if type(exc).__name__ == "GarminAuthError":
            return store.mark_failed(job_id, message=GARMIN_LOGIN_REQUIRED_MESSAGE)
        return store.mark_failed(job_id)
    return store.mark_succeeded(job_id)


# Ile wcześniejszych pytań z dzisiaj trafia do AI i jak długie mogą być odpowiedzi w tym skrócie.
CONVERSATION_TURNS = 5
CONVERSATION_ANSWER_LIMIT = 400


def generate_daily_recommendation(*, provider_factory=None, save=None, today=None, message=None,
                                  history=None, scope=None) -> dict:
    """Policz rekomendację AI na dziś i zapisz ją lokalnie."""
    from ai.context import build_training_context
    from services import plan as plan_service
    from services.data_extract import SnapshotStatus, read_snapshot_status
    from services.recommendations import save_recommendation

    snapshot = read_snapshot_status()
    if snapshot.status is SnapshotStatus.MISSING:
        raise ValueError(SNAPSHOT_MISSING_MESSAGE)

    _require_ai_consent()

    current = as_datetime(today) or datetime.now()
    plan = plan_service.load_week_plan(current)
    context = build_training_context(snapshot.data, plan=plan, today=current)
    from services.ai_notes import MESSAGE_LIMIT, clean, note_for_day
    context["week_note"] = note_for_day(current.date())
    context["message"] = clean(message, MESSAGE_LIMIT)
    context["message_scope"] = scope
    # Dopytanie („a jeśli mam tylko 20 minut?”) ma sens tylko z wcześniejszymi pytaniami z tego dnia.
    if history is None:
        from services.recommendations import load_history as history
    day = current.date().isoformat()
    earlier = [entry["recommendation"] for entry in history(since=day) if entry.get("date") == day]
    context["conversation"] = [
        {"message": item.get("message"), "answer": clean(item.get("recommendation"), CONVERSATION_ANSWER_LIMIT)}
        for item in earlier[-CONVERSATION_TURNS:]
    ]

    if provider_factory is None:
        from ai.openai_compatible import OpenAICompatibleProvider
        from trainer import config
        provider = OpenAICompatibleProvider(config.AI_BASE_URL, config.AI_API_KEY, config.AI_MODEL)
    else:
        provider = provider_factory()

    from ai.recommendation import get_daily_recommendation
    recommendation = get_daily_recommendation(provider, context)
    if provider_factory is None:
        _remember_ai_success()

    result = {
        "readiness": recommendation.readiness,
        "recommendation": recommendation.recommendation,
        "planned_workout": recommendation.planned_workout,
        "adjustment_needed": recommendation.adjustment_needed,
        "reasoning_summary": recommendation.reasoning_summary,
        "warnings": list(recommendation.warnings or []),
        "message": context["message"] or None,
        "scope": scope or None,
    }
    if save is None:
        save = save_recommendation
    save(date=current.date().isoformat(), recommendation=result)
    return result


def run_recommendation_job(*, store, job_id, operation=generate_daily_recommendation,
                           lock_directory=None, message=None, scope=None):
    """Wykonaj rekomendację dzienną pod blokadą i zapisz stan zadania."""
    store.mark_running(job_id)
    try:
        with acquire_lock(name="recommendation", directory=lock_directory):
            extra = {"scope": scope} if scope else {}
            if message:
                operation(message=message, **extra)
            else:
                operation(**extra)
    except LockBusyError:
        return store.mark_failed(job_id, message=PLAN_BUSY_MESSAGE)
    except UserMessageError as exc:
        return store.mark_failed(job_id, message=str(exc), safe=True)
    except ValueError as exc:
        return store.mark_failed(job_id, message=str(exc))
    except Exception as exc:
        message = _ai_failure_message(exc, operation="recommendation")
        return store.mark_failed(job_id, message=message) if message else store.mark_failed(job_id)
    return store.mark_succeeded(job_id)
