# Śledzenie zadań w GitHub Issues

Zgłoszenia i specyfikacje dla tego projektu trafiają do GitHub Issues w `mdanielak/TrenerBiegowyAI`. Używaj `gh` i wskazuj repozytorium przez `--repo mdanielak/TrenerBiegowyAI`, gdy polecenie obsługuje tę opcję.

## Operacje na zgłoszeniach

- **Lista:** `gh issue list --repo mdanielak/TrenerBiegowyAI`, z właściwymi filtrami stanu i etykiet.
- **Odczyt:** `gh issue view NUMER --repo mdanielak/TrenerBiegowyAI --json number,title,body,labels,comments`.
- **Publikacja:** `gh issue create --repo mdanielak/TrenerBiegowyAI --title TYTUŁ --body-file PLIK`. Plik zawiera dokładną treść zgłoszenia.
- **Komentarz:** `gh issue comment NUMER --repo mdanielak/TrenerBiegowyAI --body-file PLIK`.
- **Etykiety i zamknięcie:** używaj `gh issue edit` do zmiany etykiet i `gh issue close` do zamknięcia zgłoszenia.

Powiązania z zadaniem nadrzędnym i zależności blokujące zapisuj za pomocą funkcji GitHuba. Przy braku obsługi podzgłoszeń wpisz `Part of #NUMER` w zadaniu podrzędnym. Przy braku obsługi zależności wpisz `Blocked by: #NUMER` w zadaniu blokowanym.

**PRs as a request surface: no.** Żądania funkcji i zgłoszenia problemów są przyjmowane przez GitHub Issues.
