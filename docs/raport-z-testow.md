# CerberDoc. Raport z testów

Raport zbiera wyniki testów systemu CerberDoc w wersji końcowej: testów automatycznych backendu i frontendu, analizy statycznej, testów akceptacyjnych wykonanych ręcznie na działającej aplikacji oraz pomiaru skuteczności wykrywania braków formalnych. Wszystkie testy wykonano 13 grudnia 2026 roku na gałęzi `develop` (backend `04423b5`, frontend `dea5b0c`).

## 1. Podsumowanie

| Obszar | Wynik |
|---|---|
| Testy automatyczne backendu | 879 z 879 zaliczonych, czas 69 s |
| Pokrycie kodu backendu testami | 80% instrukcji (6033 z 7558) |
| Testy automatyczne frontendu | 43 z 43 zaliczonych |
| Analiza statyczna backendu (pre-commit z CI) | wszystkie hooki bez błędów: ruff, ruff-format, black, isort, mypy |
| Analiza statyczna frontendu | ESLint i TypeScript bez błędów, Prettier zgłasza 19 plików do sformatowania |
| Build frontendu | udany |
| Testy akceptacyjne | 19 scenariuszy: 16 zaliczonych, 2 częściowo, 1 niezaliczony |
| Pomiar skuteczności walidacji (50 dokumentów) | precyzja 100%, czułość 74,6%, zgodność raportów 98% |
| Wykryte błędy | 3 błędy i 4 uwagi, opisane w rozdziale 8 |

Najważniejsze funkcje systemu działają zgodnie z wymaganiami. Wykryte błędy dotyczą komunikatu przy zbyt krótkim haśle w formularzu rejestracji, fałszywego braku danych stron w umowie zapisanej w dwóch kolumnach oraz zawieszania się raportu PDF dla jednego z dokumentów testowych. Ostatni z nich jest najpoważniejszy i warto go poprawić przed oddaniem systemu do użytku, ale poprawka jest niewielka i dotyczy jednej funkcji.

## 2. Środowisko testowe

| Element | Wersja |
|---|---|
| System | macOS, Docker Desktop 28.5 |
| Backend | obraz zbudowany z `Dockerfile` repozytorium (Python 3.12, Tesseract z językiem polskim i angielskim, modele spaCy `pl_core_news_lg` i `en_core_web_lg`, HerBERT ONNX, RapidOCR, YuNet) |
| Baza danych | PostgreSQL 16 w kontenerze, osobna baza `cerber_doc_test` dla testów |
| Kolejka | Redis 7, Celery z czterema procesami |
| Frontend | Node 24, Vite 8, przeglądarka Google Chrome |
| Usługi zewnętrzne | Azure Document Intelligence i Azure OpenAI (sześć wdrożeń modeli) dla testów akceptacyjnych i pomiaru skuteczności |

Testy backendu uruchomiono w kontenerze `api`, czyli w tym samym obrazie, który trafia na produkcję. Dzięki temu przeszły także testy wymagające modeli językowych i Tesseracta, które w GitHub Actions są pomijane, bo tamto środowisko nie instaluje modeli.

## 3. Rodzaje testów

| Poziom | Narzędzie | Co obejmuje |
|---|---|---|
| Jednostkowe | pytest | reguły anonimizacji, detektory danych, walidacja formalna, katalog pól, klasyfikator, eksport raportu, generowanie podglądów |
| Integracyjne API | pytest, httpx, PostgreSQL | endpointy z prawdziwą bazą: rejestracja, logowanie, weryfikacja e-mail, reset hasła, limity zapytań, dokumenty, raporty, profile użytkownika, formularz kontaktowy |
| Na nagranych danych | pytest, pliki `tests/fixtures` | prawdziwe wyniki OCR z Tesseracta i Azure zapisane jako JSON, na których sprawdzane są maskowanie i walidacja bez łączenia się z chmurą |
| Frontend | `node --test` | logika niezależna od widoku: formularz kontaktowy, wysyłanie analiz, lokalizacja uwag na stronie, składanie raportu formalnego, model postępu przetwarzania |
| Analiza statyczna | pre-commit, ESLint, TypeScript | styl i formatowanie, typy, importy, format wiadomości commitów |
| Akceptacyjne | ręcznie w przeglądarce | pełne ścieżki użytkownika na działającej aplikacji z prawdziwymi usługami Azure |
| Skuteczność | `tests/effectiveness` | wykrywanie braków w syntetycznych dokumentach PDF przesłanych przez cały system |

## 4. Testy automatyczne backendu

Polecenie użyte do uruchomienia:

```bash
docker compose exec api python -m pytest --cov=app
```

Wynik: **879 testów zaliczonych, 0 niezaliczonych, 0 pominiętych**, czas 69,5 s. Pytest zgłosił 13 ostrzeżeń, żadne nie dotyczy działania aplikacji: przestarzały import `fitz` w PyMuPDF, przestarzała opcja `noload` w SQLAlchemy oraz informacja, że lokalny plik klasyfikatora został zapisany starszą wersją scikit-learn (po przebudowaniu obrazu plik jest trenowany od nowa).

![Liczba testów backendu według obszarów](img/testy_obszary.png)

*Rys. 1. Liczba testów backendu w podziale na obszary funkcjonalne.*

| Obszar | Testy | Przykłady sprawdzanych sytuacji |
|---|---|---|
| Walidacja formalna | 426 | wykrywanie sekcji i pól dla siedmiu typów dokumentów, daty niepoprawne i sprzeczne, puste pola formularza, zwroty „brak” i „nie dotyczy”, role stron w umowie, pola zamaskowane i niepewne, lokalizacja uwag na stronie, regresje profili |
| Anonimizacja | 200 | PESEL, NIP, REGON, KRS, IBAN, dowody, karty, telefony, e-maile, adresy polskie i zagraniczne, osoby po etykietach i przez model NER, podpisy, strona obrócona o 90 stopni, tekst potrzebny do analizy (daty, kwoty, sygnatury) pozostaje widoczny, wyrażenia odporne na długie linie |
| Konta i bezpieczeństwo | 88 | rejestracja, logowanie, odświeżanie tokenów, unieważnienie sesji po zmianie hasła, weryfikacja e-mail, reset hasła z limitami, limity na adres IP, odczyt adresu za Cloudflare, formularz kontaktowy z ochroną przed spamem |
| Analiza i ustawienia | 49 | opcje anonimizacji i AI, wybór modelu, wywołanie modelu z temperaturą i bez, mapowanie uwag AI na strony |
| Dokumenty i raporty | 41 | wgrywanie i usuwanie, dostęp tylko dla właściciela, raport PDF, spójność raportu z wynikami reguł, podglądy stron |
| OCR | 31 | adapter Azure (podział na części, błędy, strony), adapter lokalny |
| Profile użytkownika | 27 | tworzenie i edycja z rewizją, limity reguł, warunki dokumentu, wzorce RE2 |
| Klasyfikacja | 17 | prawdziwy wytrenowany model dla każdego typu, próg pewności, zastępcze reguły słów kluczowych |

## 5. Pokrycie kodu

Pokrycie zmierzono narzędziem `pytest-cov` dla katalogu `app`. Łącznie testy wykonują **80%** instrukcji.

![Pokrycie kodu według warstw](img/pokrycie_warstwy.png)

*Rys. 2. Pokrycie instrukcji testami w poszczególnych warstwach backendu. Linia przerywana to wynik dla całego kodu.*

Logika biznesowa (`services`, 4204 instrukcje) ma 88% pokrycia, a schematy, modele i konfiguracja ponad 95%. Najsłabiej pokryte są zadania Celery w `tasks` (39%). Ich logikę testuje się pośrednio przez usługi, które wywołują, a sam przepływ zadań, kolejka i dyspozytor zostały sprawdzone w testach akceptacyjnych na działającym systemie (rozdział 7). To pierwsze miejsce, w którym warto dopisać testy, na przykład z Celery w trybie synchronicznym.

## 6. Frontend i analiza statyczna

### 6.1. Testy frontendu

Polecenie `npm test` uruchamia testy z katalogu `tests`. Wynik: **43 z 43 zaliczonych**.

| Plik | Testy | Zakres |
|---|---|---|
| `contactForm.test.ts` | 11 | walidacja pól, czyszczenie ukrytych znaków, limit linków, błędy z API |
| `formalReport.test.ts` | 9 | składanie wyników reguł w karty, stare i nowe formaty raportu, sugestie pustych pól |
| `processingModel.test.ts` | 8 | kroki i postęp przetwarzania, pominięte etapy, kolejność analiz na ekranie |
| `analysisModelInfo.test.ts` | 6 | nazwa modelu przy analizie zakończonej, w toku, bez AI i sprzed zapisywania modelu |
| `analysisSubmission.test.ts` | 5 | wgranie pliku przed startem, ponowienie po błędzie, zmiana typu przy ponownej analizie |
| `formalLocation.test.ts` | 4 | poprawne i błędne współrzędne zaznaczeń, brak przejścia na nieistniejącą stronę |

### 6.2. Analiza statyczna i build

| Sprawdzenie | Wynik |
|---|---|
| Backend: `pre-commit run --all-files` (te same hooki co w CI) | wszystkie zaliczone: trailing whitespace, end of file, yaml, toml, duże pliki, konflikty, debug, ruff, ruff-format, black, isort, mypy |
| Frontend: `npm run lint` (ESLint) | bez błędów |
| Frontend: `npm run typecheck` (TypeScript) | bez błędów |
| Frontend: `npm run format:check` (Prettier) | 19 plików z innym formatowaniem niż w konfiguracji, bez wpływu na działanie |
| Frontend: `npm run build` | udany, ostrzeżenie o pakiecie JavaScript większym niż 500 kB (657 kB, 193 kB po kompresji) |

W CI frontendu krok sprawdzania typów jest zakomentowany, a Prettier nie jest uruchamiany. Lokalnie oba narzędzia działają w hooku pre-commit, ale warto włączyć je również w GitHub Actions, żeby rozjazd formatowania nie narastał.

## 7. Testy akceptacyjne

Testy wykonano ręcznie w przeglądarce Chrome na lokalnie uruchomionej wersji końcowej z prawdziwymi usługami Azure, na koncie demonstracyjnym i dokumentach z fikcyjnymi danymi. Każdy przypadek odpowiada fragmentowi instrukcji użytkownika.

Przypadki A3, A4 i A15 do A17 sprawdzono dodatkowo bezpośrednio w API (`curl`), żeby zobaczyć kody odpowiedzi.

| Nr | Scenariusz | Oczekiwany wynik | Wynik |
|---|---|---|---|
| A1 | Rejestracja nowego konta i otwarcie linku z wiadomości | ekran „Check your email”, po otwarciu linku „Email confirmed”, logowanie działa | zaliczony |
| A2 | Rejestracja z hasłem krótszym niż 8 znaków | czytelny komunikat o zbyt krótkim haśle | **niezaliczony**, biała strona (błąd B1) |
| A3 | Logowanie z błędnym hasłem | odmowa (401) i komunikat „Invalid email or password” | zaliczony |
| A4 | Jedenaście prób logowania w ciągu minuty z jednego adresu IP | po dziesięciu próbach odpowiedź 429 z nagłówkiem `Retry-After` | zaliczony |
| A5 | Prośba o reset hasła i otwarcie linku | ten sam komunikat niezależnie od istnienia konta, formularz „Set a new password” | zaliczony |
| A6 | Wysłanie formularza kontaktowego bez logowania | „Message sent” | zaliczony |
| A7 | Własny profil z regułą z katalogu i regułą wygenerowaną przez AI z opisu | reguła wygenerowana w około 17 s, test „Should pass” i „Should fail” zgodny z oczekiwaniem, profil zapisany | zaliczony |
| A8 | Analiza trzech dokumentów naraz (umowa z własnym profilem, faktura, pełnomocnictwo) | analizy wykonują się po kolei, ekran pokazuje kolejkę, wszystkie kończą się statusem „Completed” | zaliczony, trzy analizy w 116 s |
| A9 | Anonimizacja przed wysłaniem do Azure | w wersji „Redacted” i w tekście z Azure w miejscu danych osobowych są etykiety `[UTAJNIONO: ...]`, kwoty i treść paragrafów pozostają czytelne | zaliczony |
| A10 | Umowa wypełniona odręcznie | dane osobowe i podpisy zamaskowane | **częściowo**: dane zamaskowane, ale pociągnięcia obu podpisów częściowo wystają poza maski (uwaga U4) |
| A11 | Walidacja formalna umowy własnym profilem | brakujące elementy jako „Issue found”, elementy niepewne jako „Manual review” | **częściowo**: podpis poprawnie do ręcznego sprawdzenia, ale wypełnione dane stron zgłoszone jako brak (błąd B2) |
| A12 | Uwagi AI i przepisy dla faktury | streszczenie, uwagi z poziomem ważności i stroną, przepisy | zaliczony, model wskazał między innymi brak kwoty VAT i różnicę 0,01 zł w kwocie do zapłaty, które rzeczywiście występują w dokumencie |
| A13 | Nierozpoznany typ dokumentu, wybór typu i ponowna analiza | komunikat o nierozpoznanym typie, po wyborze „Power of Attorney” nowa analiza, stara zostaje w historii | zaliczony |
| A14 | Raport PDF | plik z kompletnością, uwagami, przepisami i podglądem stron z numerami | zaliczony dla dokumentów demonstracyjnych (raport umowy ma 4 strony); w benchmarku 1 z 50 raportów się zawiesza (błąd B3) |
| A15 | Dostęp do cudzej analizy i raportu | odpowiedź 404, bez ujawniania, że zasób istnieje | zaliczony |
| A16 | Plik w nieobsługiwanym formacie i plik większy niż 20 MB | odpowiedzi 415 i 413 z komunikatem | zaliczony |
| A17 | Żądanie bez zalogowania | odpowiedź 401 | zaliczony |
| A18 | Anulowanie trwającej analizy i usunięcie jej z pulpitu | potwierdzenie, status „Processing cancelled”, okno „Delete analysis?”, analiza znika z listy i z bazy | zaliczony |
| A19 | Historia analiz i pulpit | wszystkie analizy z profilem lub typem, licznik dokumentów wymagających uwagi, statystyki | zaliczony |

Klasyfikator rozpoznał typ tylko jednego z pięciu dokumentów demonstracyjnych (fakturę z pewnością 0,47). Pozostałe dostały pewność poniżej progu 0,45 i zostały oznaczone jako nierozpoznane, co jest zachowaniem zamierzonym: system prosi wtedy o wybór typu zamiast zgadywać. Dokumenty te pochodzą jednak z generatora benchmarku anonimizacji i mają nietypowy układ (tabele, nagłówek z informacją o danych testowych), więc nie świadczą o skuteczności klasyfikatora na zwykłych dokumentach.

## 8. Wykryte błędy i uwagi

| Nr | Opis | Wpływ | Propozycja |
|---|---|---|---|
| B1 | Rejestracja z hasłem krótszym niż 8 znaków kończy się pustą, białą stroną. API poprawnie odrzuca hasło (422), ale formularz próbuje wyświetlić listę błędów z odpowiedzi jako tekst (`src/pages/Registration.tsx`, wiersz 67). Po odświeżeniu strony rejestracja działa normalnie. | średni: użytkownik nie wie, co poprawić | sprawdzać długość hasła w formularzu, tak jak robi to ekran zmiany hasła, i zamieniać błąd 422 na czytelny komunikat |
| B2 | W umowie, w której etykiety („Zamawiający”, „PESEL”) i dane stron są w dwóch kolumnach, reguła oznaczenia stron zgłasza „Issue found” mimo wypełnionych danych. Azure OCR zwraca najpierw wszystkie etykiety, a potem wszystkie wartości, więc przy etykiecie nie ma wartości w tej samej linii. W pełnomocnictwie z ramkami tabeli ten sam przypadek jest rozpoznany poprawnie. | średni: fałszywy brak w wyniku | korzystać z układu tabel (`tables` w wyniku Azure) albo z położenia słów na stronie przy szukaniu wartości obok etykiety |
| B3 | Dla jednego z 50 dokumentów benchmarku (pozew) pobranie raportu PDF nigdy się nie kończy, a wątek serwera zużywa 100% procesora aż do restartu API. Gdy treść raportu kończy się nagłówkiem, który wypada dokładnie na granicy strony, `Story.place` z PyMuPDF przestaje posuwać się dalej, a pętla w `render_report_pdf` (`app/services/report_export.py`) nie ma limitu stron. Pozostałe endpointy działają, bo PDF powstaje w osobnym wątku, ale każde kolejne kliknięcie „Download Report” zajmuje następny wątek. | wysoki: raport niedostępny, obciążenie serwera | przerywać pętlę, gdy kolejne wywołanie nie zmienia położenia treści, i ograniczyć liczbę stron, a w razie problemu zwrócić błąd 500 z komunikatem |
| U1 | 19 plików frontendu nie spełnia konfiguracji Prettier, a CI tego nie sprawdza. | niski | jednorazowo uruchomić `npm run format` i dodać `format:check` oraz `typecheck` do CI |
| U2 | Pakiet JavaScript ma 657 kB. | niski | podzielić kod na części ładowane osobno (`import()` dla rzadziej używanych stron) |
| U3 | Zadania Celery mają 39% pokrycia testami. | niski, przepływ sprawdzony ręcznie | testy zadań z Celery w trybie synchronicznym |
| U4 | Na umowie wypełnionej odręcznie maski podpisów są za małe i część pociągnięć pióra pozostaje widoczna. Imię i nazwisko z podpisu nie jest czytelne, ale kształt podpisu trafia do Azure. | niski do średniego | powiększać maskę podpisu o margines albo maskować cały obszar pola podpisu |

## 9. Pomiar skuteczności walidacji

Pomiar wykonano narzędziem z katalogu `tests/effectiveness`. Generator tworzy syntetyczne dokumenty PDF wszystkich siedmiu typów z fikcyjnymi danymi i celowo wprowadzonymi wadami, a potem przesyła je przez cały system tak jak zwykły użytkownik: wgranie pliku, analiza z anonimizacją, Azure OCR i modelem AI, pobranie wyniku i raportu PDF. Wynik walidacji każdego pola porównywany jest z tym, co generator naprawdę usunął.

```bash
docker compose exec api python -m tests.effectiveness.run --count 50 --seed 2026
```

| Parametr | Wartość |
|---|---|
| Dokumenty | 50 (od 7 do 8 każdego typu), w trzech układach: pola jedno pod drugim, w ramkach i w jednej linii |
| Wady | 67 usuniętych pól (pusta wartość przy etykiecie albo brak całego fragmentu), 15 błędów językowych, 2 niepoprawne daty, 7 dokumentów bez wad |
| Ustawienia | profil wybrany automatycznie, anonimizacja włączona, model `gpt-6.1-terra` |
| Czas | 27 minut, mediana 30 s na dokument (od 22 do 153 s) |
| Ziarno losowania | 2026, więc te same dokumenty można wygenerować ponownie |

### 9.1. Wyniki

| Miara | Wynik | Znaczenie |
|---|---|---|
| Precyzja | **100%** (50 z 50) | każdy zgłoszony brak był prawdziwy, nie było ani jednego fałszywego alarmu na polu wypełnionym |
| Czułość | **74,6%** (50 z 67) | tyle usuniętych pól system oznaczył jako brak („Issue found”) |
| Pola wypełnione oznaczone poprawnie | 142 z 145 | pozostałe 3 trafiły do ręcznego sprawdzenia przez słabą jakość odczytu, nie jako fałszywy brak |
| Zgodność raportu z wynikiem analizy | **98%** (49 z 50) | raport JSON zgadzał się w każdym dokumencie, w jednym nie dało się pobrać pliku PDF (błąd B3) |

Z 17 braków, których system nie oznaczył jako „Issue found”, 14 skierował do ręcznego sprawdzenia („Manual review”), najczęściej z powodu niskiej pewności odczytu OCR w danym miejscu. Użytkownik dostaje więc informację, że ten element trzeba obejrzeć. Tylko 3 braki, wszystkie w patentach, zostały uznane za obecne, bo w dokumencie był inny tekst przypominający brakującą sekcję. Pola z celowo wprowadzonymi niepoprawnymi datami, podpisy i elementy wizualne nie wchodzą do tych miar.

![Skuteczność według typu dokumentu](img/skutecznosc_typy.png)

*Rys. 3. Usunięte pola w dokumentach testowych według typu dokumentu i wynik walidacji. Liczby przy słupkach to braki wykryte wprost.*

Najlepiej wypadły umowy i faktury, czyli typy z najbardziej rozbudowanymi regułami. Najsłabiej patenty i pozwy, w których wymagane elementy to długie sekcje opisowe. Gdy generator usuwa całą sekcję razem z nagłówkiem, reguła nie ma się czego „zaczepić” i częściej zostawia decyzję człowiekowi: braki z pustą wartością przy etykiecie zostały wykryte w 32 z 35 przypadków, a braki całych fragmentów w 18 z 32.

### 9.2. Ocena

Wysoka precyzja przy niższej czułości wynika z założenia projektu: walidacja ma nie zgłaszać fałszywych braków, a przypadki niepewne zostawiać do decyzji człowieka. Licząc braki skierowane do ręcznego sprawdzenia jako zauważone, system zwrócił uwagę na 64 z 67 usuniętych pól (95,5%). Dokumenty testowe są syntetyczne i czytelne, więc na prawdziwych skanach wyniki mogą być niższe. Przykładem jest błąd B2 z testów akceptacyjnych, którego generator nie odtwarza, bo nie tworzy umów z danymi stron w osobnej kolumnie bez ramek.

## 10. Wnioski

System w wersji końcowej przechodzi wszystkie testy automatyczne i analizę statyczną z CI. Testy akceptacyjne potwierdzają, że użytkownik może założyć konto, przeanalizować dokument z anonimizacją i analizą AI, przejrzeć braki na podglądzie, pobrać raport PDF i zbudować własny profil reguł. Wszystkie wykryte błędy dają się poprawić bez zmian w architekturze. Przed wdrożeniem warto poprawić przede wszystkim B3. Na tej podstawie system można uznać za gotowy do odbioru i prezentacji.
