# -*- coding: utf-8 -*-
"""Generowanie tygodniowego planu treningowego przez AI.

Moduł odpowiada tylko za zbudowanie promptu i wywołanie providera. Wszystkie
twarde reguły tygodnia egzekwuje warstwa deterministyczna w `services/plan.py`.
"""
from __future__ import annotations

import logging

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from ai.context import journal_lines
from services.strategy import load_strategy_document

logger = logging.getLogger(__name__)
# Plan z opisami siedmiu dni potrafi przekroczyć domyślny limit odpowiedzi; ucięty JSON jest nieczytelny.
# Modele „rozumujące” (np. deepseek-flash) liczą myślenie do tego limitu: przy 8000 zdarzało się, że całe
# myślenie zjadało limit i z odpowiedzi zostawało kilkadziesiąt znaków. Ponowienie dostaje dwa razy więcej.
PLAN_MAX_TOKENS = 12000
# Plan z modelem rozumującym trwa dłużej niż zwykłe pytanie (limit 60 s): 12000 tokenów potrzebuje kilku minut.
PLAN_TIMEOUT_SECONDS = 240


# Prompt każe wpisywać null, gdy czegoś nie ma; model robi tak też z tekstami. null w tekście = pusty tekst.
Text = Annotated[str, BeforeValidator(lambda value: "" if value is None else value)]


class PlanWorkout(BaseModel):
    """Pojedynczy dzień planu. Brakujące wartości uzupełnia warstwa reguł."""

    date: str
    kind: str
    name: str
    description: Text = ""
    duration_min: int | None = None
    distance_km: float | None = None
    hr_zone: int | None = None
    pace_target: str | None = None
    repetitions: int | None = None
    work_seconds: int | None = None
    work_meters: int | None = None
    rest_seconds: int | None = None
    notes: Text = ""


class WeekPlanResponse(BaseModel):
    """Odpowiedź modelu: tydzień pon–niedz wraz z listą treningów."""

    start_date: Text = ""
    end_date: Text = ""
    focus: Text = ""
    summary: Text = ""
    workouts: list[PlanWorkout] = Field(default_factory=list)


_WEEKDAY_NAMES = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")




def _value(value) -> str:
    """Zamień wartość na tekst; brak informacji zapisz jawnie jako `brak`."""
    if value is None:
        return "brak"
    if isinstance(value, bool):
        return "tak" if value else "nie"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.1f}".replace(".", ",")
    if isinstance(value, (list, tuple)):
        return ", ".join(_value(item) for item in value) or "brak"
    if isinstance(value, dict):
        return ", ".join(f"{key}: {_value(item)}" for key, item in value.items()) or "brak"
    text = str(value).strip()
    return text or "brak"


def _minutes(value) -> str:
    minutes = _value(value)
    return "brak" if minutes == "brak" else f"{minutes} min"


def _zone_text(floors) -> str:
    """Opisz progi stref w formie czytelnej dla modelu."""
    if not isinstance(floors, dict):
        return "brak"
    parts = []
    for index in range(1, 6):
        low = floors.get(f"z{index}")
        if low is None:
            continue
        high = floors.get(f"z{index + 1}")
        if high is None:
            parts.append(f"Z{index} od {_value(low)} bpm")
        else:
            parts.append(f"Z{index} {_value(low)}-{int(high) - 1} bpm")
    return ", ".join(parts) or "brak"


_PLAN_RULES = """ZASADY UKŁADANIA TYGODNIA
1. Plan obejmuje dokładnie 7 dat, od poniedziałku do niedzieli, po jednym wpisie na dzień.
   Dzień odpoczynku to wpis z kind="rest" — nie pomijaj dnia.
2. `duration_min` to CAŁKOWITY czas sesji. Bieg zaczyna 5 min rozgrzewki w tempie 6:45–7:45 min/km
   i kończy 5 min schłodzenia w tempie 6:15–7:45 min/km. W bardzo krótkim treningu oba kroki mogą być krótsze.
   Dla kind="tempo" i "threshold" część główna to `duration_min` − 10 (np. 40 min = 5 + 30 + 5).
   W interwałach licz przerwy tylko pomiędzy odcinkami. W marszobiegu rozgrzewka i schłodzenie to marsz
   do 5 min bez docelowego tempa.
3. `hr_zone` to numer strefy 1-5 i jest wymagany dla kind="easy", "recovery" i "long".
4. Akcent (kind="tempo", "threshold", "intervals") ma cel części głównej: `pace_target` albo `hr_zone`.
   `pace_target` podajesz tylko z podstawą w danych (wynik z zawodów, tempo niedawnych akcentów w OSTATNICH
   BIEGACH) jako "M:SS" albo "M:SS-M:SS" (szybsza granica jako pierwsza). Bez takiej podstawy wpisz null,
   a w `hr_zone` strefę części głównej: 3 dla tempa startowego maratonu i półmaratonu, 4 dla biegu progowego
   i odcinków od 3 minut. Tętno nie nadąża za odcinkami krótszymi niż ok. 3 minuty: bez tempa z danych planuj
   odcinki od 3 minut w strefie 4, a krótkie szybkie fragmenty opisz jako przebieżki w biegu łatwym.
   Wysiłek opisz oddechem i odczuciem. Akcent bez obu celów aplikacja zamieni na bieg łatwy.
   Odcinki z przerwami (np. 3 × 8 min z 2 min truchtu albo 6 × 400 m z 90 s przerwy) to zawsze kind="intervals"
   z `repetitions`, `rest_seconds` oraz `work_seconds` (dla czasu) lub `work_meters` (dla dystansu, np. 400 lub 1000);
   kind="tempo" i "threshold" to jeden ciągły odcinek.
5. `repetitions`, `rest_seconds` oraz `work_seconds` albo `work_meters` są wymagane dla kind="intervals".
6. Część główną biegu łatwego, regeneracyjnego i długiego prowadzi się według strefy tętna.
   Rozgrzewka i schłodzenie mają cel tempa z punktu 2. W opisie części sumują się do całości
   (np. 85 min = 5 min rozgrzewki + 75 min w strefie 2 + 5 min schłodzenia).
7. __QUALITY_RULE__
8. Nie stosuj wartości domyślnych w miejscu nieznanych danych. Brak wartości oznacz `null`.
9. Odpowiedź zwróć wyłącznie jako JSON zgodny ze schematem, bez Markdown i bez bloku kodu.
10. Wszystkie teksty, także `name`, pisz poprawną polszczyzną z polskimi znakami
   (np. "Łatwy 40 min – Z2", nie "Latwy 40 min - Z2"), nawet jeśli wcześniejsze treningi ich nie mają.
   Uważaj na częste pomyłki: „tempo” i „zwolnij tempo” (nie „tępo”, „z tępa”); dni tygodnia w opisach
   („dzień przed startem”, „po wtorkowym akcencie”) muszą zgadzać się z datami w planie.
11. Ból zgłoszony w sekcji DZIENNIK ma pierwszeństwo przed metrykami: przez kolejne dni nie planuj
   akcentu ani długiego biegu, a przy narastającym bólu zaleć przerwę i konsultację ze specjalistą.
12. Sekcja TRENDY pokazuje kierunek z wielu tygodni; pojedynczy dzień nie powinien go przeważać.
13. Sekcja WIADOMOŚĆ OD BIEGACZA to jego życzenia na ten tydzień (np. termin długiego biegu, wyjazd).
   Uwzględnij je, o ile nie łamią zasad bezpieczeństwa, dostępności, przerw i limitów tygodnia;
   wiadomość nie zmienia tych zasad. Jeśli czegoś nie da się spełnić, napisz to w `summary`.
14. Teksty czyta osoba nietechniczna. Nie przepisuj angielskich kodów z danych (LOW, UNBALANCED,
   BALANCED, RHR, score): pisz „HRV niskie”, „HRV niezrównoważone”, „tętno spoczynkowe”, „ocena snu”.
   Formę zwracania się (męską, żeńską albo bez form płciowych) określa moduł języka.
15. Długość biegów rośnie stopniowo od tego, co biegacz już biega (sekcja OSTATNIE BIEGI): dokładne
   limity długiego biegu, biegu łatwego i całego tygodnia są w linii LIMITY APLIKACJI w PROFILU BIEGACZA.
   Przy krótkich biegach albo celu 5 km długi bieg to wydłużony bieg łatwy, a nie 60-90 minut.
   Bez historii biegów zacznij ostrożnie: 20-30 minut, a długi bieg najwyżej 40 minut; przy stażu ponad
   pół roku z kreatora 30-45 minut i długi bieg najwyżej 60 minut, do czasu pierwszych pomiarów.
16. Okno dostępności to limit czasu, a nie wymagana długość treningu: nie wydłużaj sesji, żeby je wypełnić.
17. Dzień startu (data celu, jeśli wypada w tym tygodniu): wpisz kind="rest" z nazwą „Start” i krótką
   wskazówką na zawody (spokojny początek, picie). Aplikacja nie liczy startu do limitów. Dzień przed startem
   odpoczynek albo 15–20 minut truchtu z 3–4 luźnymi przebieżkami, dwa dni przed — krótki spokojny bieg.
18. Dzień wolny z ćwiczeniami siłowymi to kind="rest" z ćwiczeniami w `description` — opis zostaje także
   w dni, w których biegacz nie ma czasu na bieganie.
19. Sekcja INNE TRENINGI to wysiłek poza bieganiem (kardio, siła, rower). Uwzględnij go w zmęczeniu
   i w rozkładzie tygodnia: po mocnym takim treningu zaplanuj dzień spokojny albo wolny. Nie wliczaj go do
   kilometrów ani minut biegu. Jeśli biegacz regularnie robi siłę, nie dokładaj kolejnych sesji siłowych."""

_PLAN_SCHEMA = """SCHEMAT ODPOWIEDZI
Zwróć obiekt JSON o dokładnie takich kluczach:
{
  "start_date": "RRRR-MM-DD",
  "end_date": "RRRR-MM-DD",
  "focus": "krótki cel tygodnia",
  "summary": "2-3 zdania o tym tygodniu, najwyżej 500 znaków",
  "workouts": [
    {
      "date": "RRRR-MM-DD",
      "kind": "easy | recovery | long | tempo | threshold | intervals | rest",
      "name": "nazwa treningu",
      "description": "krótki opis treningu",
      "duration_min": 0,
      "distance_km": 0.0,
      "hr_zone": 2,
      "pace_target": "M:SS-M:SS albo null (akcent bez podstawy w danych: null i hr_zone 3-5)",
      "repetitions": 5,
      "work_seconds": 180,
      "work_meters": null,
      "rest_seconds": 90,
      "notes": ""
    }
  ]
}
- Lista dni nazywa się `workouts`. Nie używaj `days`, `plan` ani `week`.
- Umieść w `workouts` wszystkie 7 dni tygodnia, po jednym wpisie na datę.
- Gdy czegoś nie ma, wpisz null (null, nie 0 i nie pusty tekst)."""


def _quality_rule(limit: int) -> str:
    """Reguła o liczbie treningów jakościowych — ta sama liczba, którą egzekwuje normalize_plan."""
    if limit <= 0:
        return ('W tym tygodniu nie planuj żadnego treningu jakościowego '
                '(kind="tempo", "threshold" albo "intervals"); '
                'najwyżej jeden długi bieg (kind="long").')
    if limit == 1:
        return ('W tygodniu jest najwyżej jeden trening jakościowy '
                '(kind="tempo", "threshold" albo "intervals") '
                'i najwyżej jeden długi bieg (kind="long").')
    word = "treningi" if limit <= 4 else "treningów"
    return (f'W tygodniu jest najwyżej {limit} {word} jakościowe '
            '(kind="tempo", "threshold" albo "intervals") '
            'i najwyżej jeden długi bieg (kind="long").')


def _plan_rules(quality_limit: int) -> str:
    """Reguły układania tygodnia z limitem treningów jakościowym z preferencji biegacza."""
    return _PLAN_RULES.replace("__QUALITY_RULE__", _quality_rule(quality_limit))


def build_system_prompt(*, runner=None, strategy_path=None, quality_limit=None, strategy_text=None) -> str:
    """Zbuduj prompt systemowy: trener z modułami profilu, strategia (jeśli jest) i reguły tygodnia."""
    from ai.prompts import coach_prompt
    from services.runner_profile import quality_sessions_limit

    limit = quality_sessions_limit(runner, quality_limit)
    sections = [coach_prompt(runner, mode="plan")]

    strategy = (load_strategy_document(strategy_path).text if strategy_text is None else strategy_text).strip()
    if strategy:
        sections.append(strategy)
    else:
        sections.append("Strategia długoterminowa nie jest dostępna — zaplanuj tydzień "
                        "wyłącznie na podstawie profilu, dostępności i reguł treningu.")

    sections.append(_plan_rules(limit))
    sections.append(_PLAN_SCHEMA)
    return "\n\n".join(sections)


def _availability_rows(week_days) -> list[str]:
    rows = []
    for day in week_days or []:
        weekday = day.get("weekday")
        if weekday is None:
            index = day.get("weekday_index")
            weekday = _WEEKDAY_NAMES[index] if isinstance(index, int) and 0 <= index < 7 else "?"
        available = day.get("available")
        state = "dostępny" if available else ("już minął" if day.get("past") else "niedostępny")
        window = (f"{_minutes(day.get('min_minutes'))}-{_minutes(day.get('max_minutes'))}"
                  if available else "—")
        row = f"- {weekday}, {_value(day.get('date'))}: {state}, {window}"
        if day.get("days_to_race") is not None and 0 <= day["days_to_race"] <= 21:
            left = day["days_to_race"]
            row += " — dzień startu" if left == 0 else f" — {left} {'dzień' if left == 1 else 'dni'} do startu"
        reason = day.get("pause_reason")
        if reason:
            row += f", powód przerwy: {reason}"
        rows.append(row)
    return rows


def _recent_rows(recent_activities) -> list[str]:
    rows = []
    for activity in recent_activities or []:
        rows.append(
            f"- {_value(activity.get('date'))}: {_value(activity.get('name'))}, "
            f"{_value(activity.get('distance_km'))} km, {_minutes(activity.get('duration_min'))}, "
            f"tempo {_value(activity.get('pace'))}, HR śr. {_value(activity.get('avg_hr'))} "
            f"/ maks. {_value(activity.get('max_hr'))} bpm"
        )
    return rows


def _readiness_rows(readiness_history) -> list[str]:
    rows = []
    for entry in readiness_history or []:
        score = entry.get("score")
        points = "brak" if score is None else f"{_value(score)} z 10"
        rows.append(f"- {_value(entry.get('date'))}: {points}, poziom {_value(entry.get('level'))}")
    return rows


def _other_rows(other_activities) -> list[str]:
    rows = []
    for activity in other_activities or []:
        row = f"- {activity['date']}: {activity['label']}, {_minutes(activity.get('duration_min'))}"
        if activity.get("distance_km"):
            row += f", {_value(activity['distance_km'])} km"
        if activity.get("avg_hr"):
            row += f", HR śr. {_value(activity['avg_hr'])} bpm"
        if activity.get("te"):
            row += f", efekt treningowy {_value(activity['te'])} z 5"
        rows.append(row)
    return rows


_TREND_LABELS = {"readiness": ("gotowość", "/10"), "rhr": ("tętno spoczynkowe", " bpm"),
                 "hrv": ("HRV ostatniej nocy", " ms"), "sleep": ("ocena snu", "/100")}
_DIRECTIONS = {"up": "wyżej", "down": "niżej", "flat": "bez zmian"}


def _trend_rows(trends) -> list[str]:
    metrics = (trends or {}).get("metrics") or {}
    rows = []
    for key, (label, unit) in _TREND_LABELS.items():
        metric = metrics.get(key) or {}
        if metric.get("recent") is None or metric.get("average") is None:
            rows.append(f"- {label}: brak pomiarów")
            continue
        rows.append(f"- {label}: {_value(metric['recent'])}{unit} wobec {_value(metric['average'])}{unit} "
                    f"({_DIRECTIONS.get(metric.get('direction'), 'brak')})")
    weekly = (trends or {}).get("weekly_km") or []
    # Średnik, bo liczby mają przecinek dziesiętny.
    rows.append("- km w ostatnich pełnych tygodniach (od najstarszego): "
                + ("; ".join(_value(km) for km in weekly) or "brak"))
    return rows


def build_plan_message(context: dict) -> str:
    """Zbuduj wiadomość użytkownika: profil, dostępność, obciążenie i gotowość."""
    context = context or {}
    profile = context.get("profile") or {}
    goal = context.get("goal") or {}
    health = context.get("health_metrics") or {}
    load = context.get("weekly_load") or {}
    previous_load = context.get("previous_weekly_load") or {}

    lines = ["PROFIL"]
    lines.append(f"- wiek: {_value(profile.get('age'))}")
    lines.append(f"- waga: {_value(profile.get('weight_kg'))} kg")
    lines.append(f"- wzrost: {_value(profile.get('height_cm'))} cm")
    lines.append(f"- tętno maksymalne: {_value(profile.get('hr_max'))} bpm")
    lines.append(f"- tętno spoczynkowe: {_value(profile.get('hr_rest'))} bpm")
    lines.append(f"- tętno progowe: {_value(profile.get('lactate_threshold_hr'))} bpm")
    lines.append(f"- strefy tętna: {_value(profile.get('hr_zones'))}")
    lines.append(f"- progi stref: {_zone_text(context.get('hr_zone_floors'))}")
    lines.append("")

    lines.append("CEL")
    lines.append(f"- cel: {_value(goal.get('target'))}")
    lines.append(f"- termin: {_value(goal.get('deadline'))}")
    lines.append(f"- obecny rekord: {_value(goal.get('current_record'))}")
    lines.append("")

    from services.week_decision import run_duration_limits

    runner = context.get("runner")
    duration_limits = run_duration_limits(runner, context.get("recent_activities"))
    if runner:
        from services.runner_profile import profile_lines
        lines.append("PROFIL BIEGACZA (policzony z danych z zegarka i odpowiedzi biegacza)")
        lines.extend(profile_lines(runner, duration_limits=duration_limits))
        lines.append("")

    lines.append("DOSTĘPNOŚĆ W TYGODNIU")
    lines.extend(_availability_rows(context.get("week_days")))
    lines.append("")

    lines.append("LIMITY TYGODNIA")
    if not runner and duration_limits:
        lines.append(f"- LIMITY APLIKACJI: {duration_limits.describe()}")
    frequency = (context.get("runner") or {}).get("frequency")
    if frequency:
        lines.append(f"- liczba treningów w tygodniu (wybór biegacza): najwyżej {frequency}; pozostałe dni to odpoczynek")
    from services.runner_profile import quality_sessions_limit
    quality_limit = quality_sessions_limit(context.get("runner"), context.get("max_quality_sessions"))
    lines.append(f"- maksymalna liczba treningów jakościowych w tygodniu: {quality_limit}")
    lines.append("- maksymalnie jeden długi bieg w tygodniu")
    lines.append("- bez dwóch mocnych dni z rzędu (akcent, długi bieg): dzień po nich to odpoczynek albo spokojny bieg")
    lines.append("")

    lines.append("OSTATNIE BIEGI")
    recent_rows = _recent_rows(context.get("recent_activities"))
    lines.extend(recent_rows or ["- brak"])
    if duration_limits:
        lines.append(f"- najdłuższy z nich: {duration_limits.longest} min")
    lines.append("")

    lines.append("INNE TRENINGI (ostatnie 14 dni)")
    lines.extend(_other_rows(context.get("other_activities")) or ["- brak"])
    lines.append("")

    lines.append("OBCIĄŻENIE")
    lines.append(f"- poprzedni tydzień: {_value(previous_load.get('total_km'))} km, "
                 f"{_minutes(previous_load.get('total_min'))}, "
                 f"{_value(previous_load.get('sessions'))} sesje")
    lines.append(f"- bieżący tydzień: {_value(load.get('total_km'))} km, "
                 f"{_minutes(load.get('total_min'))}, "
                 f"{_value(load.get('sessions'))} sesje")
    lines.append("")

    lines.append("GOTOWOŚĆ")
    readiness_rows = _readiness_rows(context.get("readiness_history"))
    lines.extend(readiness_rows or ["- brak"])
    lines.append("")

    lines.append("STAN ZDROWIA")
    lines.append(f"- tętno spoczynkowe: {_value(health.get('rhr'))} bpm")
    lines.append(f"- HRV ostatniej nocy: {_value(health.get('hrv_last_night'))} "
                 f"(status: {_value(health.get('hrv_status'))}, "
                 f"zakres bazowy: {_value(health.get('hrv_baseline'))})")
    lines.append(f"- sen: {_value(health.get('sleep_score'))}/100, "
                 f"{_value(health.get('sleep_total_h'))} h, głęboki {_value(health.get('sleep_deep_h'))} h")
    lines.append(f"- stres (średnia dobowa): {_value(health.get('stress_avg'))}")
    alert = context.get("hrv_alert")
    if alert:
        lines.append(f"- ALERT HRV: HRV niskie od {_value(alert.get('days'))} dni, "
                     f"statusy {_value(alert.get('statuses'))}")
    lines.append("")

    lines.append("TRENDY (średnia z 7 dni wobec 12 tygodni)")
    lines.extend(_trend_rows(context.get("trends")))
    lines.append("")

    lines.append("DZIENNIK (ostatnie 7 dni)")
    lines.extend(journal_lines(context.get("journal")))
    lines.append("")

    lines.append("WIADOMOŚĆ OD BIEGACZA (ten tydzień)")
    lines.append(f"- {context.get('user_note')}" if context.get("user_note") else "- brak")
    lines.append("")

    lines.append("ZAKRES DAT")
    for day in context.get("week_days") or []:
        lines.append(f"- {_value(day.get('date'))}")
    lines.append("")

    return "\n".join(lines)


def _timeout_for(provider, seconds) -> dict:
    """Limit czasu tylko dla dostawcy, który go obsługuje (testy podstawiają proste atrapy)."""
    import inspect
    try:
        accepts = "timeout" in inspect.signature(provider.chat).parameters
    except (TypeError, ValueError):
        accepts = False
    return {"timeout": seconds} if accepts else {}


def generate_week_plan(provider, context: dict) -> WeekPlanResponse:
    """Poproś model o plan tygodnia i zwróć jego odpowiedź w ustalonym schemacie.

    Model czasem odda nieczytelny JSON albo pominie pole; wtedy pytamy jeszcze raz (inny seed).
    """
    from ai.openai_compatible import AIResponseError

    system, message = build_system_prompt(
        runner=(context or {}).get("runner"),
        quality_limit=(context or {}).get("max_quality_sessions"),
        strategy_text=(context or {}).get("strategy_text"),
    ), build_plan_message(context)
    for seed in (7, 8):
        # Druga próba z dwa razy większym limitem: ucięcie bierze się zwykle z długiego myślenia modelu,
        # a nie z długiego planu (tryb JSON zostaje — bez niego model potrafi myśleć do końca limitu).
        try:
            return provider.chat(system, message, response_model=WeekPlanResponse, temperature=0.0, seed=seed,
                                 max_tokens=PLAN_MAX_TOKENS if seed == 7 else PLAN_MAX_TOKENS * 2,
                                 **_timeout_for(provider, PLAN_TIMEOUT_SECONDS if seed == 7 else PLAN_TIMEOUT_SECONDS * 2))
        except AIResponseError:
            if seed == 8:
                raise
            logger.warning("Plan answer from AI was unreadable; asking once more")
