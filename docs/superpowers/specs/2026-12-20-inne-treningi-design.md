# Inne treningi z zegarka w planie tygodnia

**Cel:** strona planu pokazuje kardio, siłę, rower itp., a trener zna ten wysiłek przy układaniu tygodnia.

**Rozważone warianty**
- A. Tylko informacja dla trenera — **wybrany na teraz**. Najprostszy, ale model może ją zlekceważyć.
- B. Dodatkowo twarda zasada: po mocnym treningu spokojny dzień — być może później.
- C. Minuty innych sportów zmniejszają limit tygodnia — odrzucony, lekki trening zabierałby kilometry.

**Zachowanie**
- Odczyt z bazy obejmuje treningi bez dystansu (poza biegami z zerowym dystansem).
- Każdy dzień planu pokazuje inne treningi: nazwa, czas, dystans. Bez spacerów i ćwiczeń oddechowych.
- Trener dostaje listę z 14 dni: rodzaj, czas, tętno, efekt treningowy.
- Kilometry, limity, wykres i zaliczanie planu liczą tylko biegi.
- Ocena gotowości uwzględnia te treningi we wczorajszym wysiłku.
- Treningi bez dystansu nie uruchamiają zasady spokojnego poniedziałku (`services/plan.py::_hard_day_before`).
  Wariant B zaczyna się od usunięcia tego wyjątku.
