# CerberDoc. Dokumentacja techniczna backendu

Dokument jest przeznaczony dla zespołu, który przejmie rozwój backendu CerberDoc. Opisuje, z czego składa się system, jak przebiega analiza dokumentu, jakie dane opuszczają serwer, jak wygląda model danych, API i zabezpieczenia, a także jak pracować z kodem i na co uważać. Opis odpowiada stanowi gałęzi `develop` z 13 grudnia 2026 roku (commit `04423b5`).

Pozostałe dokumenty końcowe projektu:

| Dokument | Gdzie |
|---|---|
| Dokumentacja techniczna frontendu | `docs/dokumentacja-techniczna.md` w repozytorium `proj_inzyn_frontend` |
| Instrukcja użytkownika | `docs/instrukcja-uzytkownika.md` w repozytorium frontendu |
| Raport z testów | `docs/raport-z-testow.md` w tym repozytorium |
| Scenariusze prezentacji MVP i wersji końcowej | `docs/scenariusze-prezentacji.md` w tym repozytorium |
| Polecenia, zmienne środowiskowe, przykłady zapytań | `README.md` w tym repozytorium |

## 1. Cel i zakres systemu

CerberDoc to aplikacja internetowa do sprawdzania dokumentów prawnych i biznesowych. Użytkownik wgrywa plik PDF, JPG albo PNG, a system rozpoznaje tekst, ukrywa dane osobowe, ustala typ dokumentu, sprawdza jego kompletność formalną i opcjonalnie prosi model językowy o analizę prawną. Wynik to lista braków i uwag z zaznaczeniem miejsca na stronie dokumentu oraz raport PDF.

Obsługiwane typy dokumentów to umowa, faktura, patent, pozew, pełnomocnictwo, podanie o pracę lub CV oraz przedsądowe wezwanie do zapłaty. Dokument, którego typu nie udało się ustalić, dostaje typ `unknown`, a użytkownik wybiera właściwy typ ręcznie.

Najważniejsze założenie projektowe dotyczy prywatności. Dane osobowe są wykrywane i zamazywane na serwerze CerberDoc, zanim jakakolwiek strona dokumentu trafi do usług Microsoft Azure. Do chmury trafia obraz z nałożonymi maskami, a do modelu językowego tekst odczytany z tego obrazu po drugim czyszczeniu.

## 2. Architektura

System składa się z dwóch repozytoriów: `proj_inzyn_backend` (Python 3.12, FastAPI) i `proj_inzyn_frontend` (React 19, TypeScript, Vite). Oba są budowane do obrazów Docker i uruchamiane na jednym serwerze zarządzanym przez Coolify, za Cloudflare.

![Architektura systemu CerberDoc](img/architektura.svg)

*Rys. 1. Komponenty systemu i połączenia między nimi. Linie przerywane oznaczają połączenia używane tylko przy niektórych operacjach (szkice reguł, wysyłka e-maili).*

| Komponent | Technologia | Rola |
|---|---|---|
| frontend | React 19, TypeScript, nginx | Osobne repozytorium z własną dokumentacją. Przeglądarka łączy się bezpośrednio z API pod adresem `api.cerberdoc.com`. |
| api | FastAPI, SQLAlchemy 2 (asyncpg), Pydantic 2 | REST API pod `/api/v1`, logowanie, przyjmowanie plików, zapis analiz do kolejki, wyniki, raporty PDF, profile reguł. |
| worker | Celery, Tesseract, RapidOCR, PyMuPDF, ONNX Runtime, spaCy | Wykonuje analizy: lokalny OCR, anonimizację, wywołania Azure, klasyfikację, walidację formalną. Działa z czterema procesami. |
| beat | Celery Beat | Co 3 sekundy uruchamia dyspozytora kolejki, który przydziela analizy do workerów. |
| db | PostgreSQL 16 | Użytkownicy, dokumenty, analizy, raporty, profile reguł, tokeny jednorazowe. |
| redis | Redis 7 | Broker zadań Celery i liczniki limitów zapytań. |
| storage | wolumen Docker | Oryginalne pliki, zamaskowane obrazy TIFF i podglądy stron w formacie WebP. |

Usługi zewnętrzne to Azure Document Intelligence (model `prebuilt-read`), Azure OpenAI (analiza prawna i szkice reguł) oraz serwer SMTP do wiadomości z linkami weryfikacyjnymi, resetem hasła i formularzem kontaktowym.

## 3. Struktura repozytorium

Kod jest podzielony na warstwy. Router w `app/api/v1` przyjmuje zapytanie, sprawdza dane schematem Pydantic z `app/schemas` i woła usługę z `app/services`. Usługa zawiera logikę i korzysta z repozytoriów z `app/repositories`, które jako jedyne piszą zapytania SQLAlchemy do modeli z `app/models`. Kilka prostszych endpointów sięga do repozytorium bezpośrednio. Długie operacje działają jako zadania Celery w `app/tasks`, a połączenia z usługami OCR są schowane za adapterami w `app/adapters`.

| Miejsce | Co tam jest |
|---|---|
| `main.py` | aplikacja FastAPI, CORS, obsługa wyjątków, router `/api/v1` |
| `app/api/v1` | routery: `auth`, `users`, `documents`, `redactions` (analizy), `reports`, `validation_profiles`, `classifications`, `contact`; lista w `router.py` |
| `app/api/dependencies`, `app/api/rate_limit.py`, `app/api/cookies.py` | bieżący użytkownik z tokenu, stronicowanie, limity zapytań w Redis, ustawianie ciasteczek sesji |
| `app/core` | konfiguracja z `.env` (`config.py`), JWT i hasła (`security.py`), wyjątki, logi, opis modeli AI (`ai_models.py`) |
| `app/services/redaction_*.py` | anonimizacja: reguły tekstowe, NER (HerBERT i spaCy), detekcja wizualna (podpisy, twarze, kody), składanie masek |
| `app/services/formal_*.py`, `validation.py` | walidacja formalna: ekstrakcja pól z wyniku Azure, katalog sprawdzeń, reguły języka polskiego, relacje dat, lokalizacja uwag na stronie, wspólny format raportu |
| `app/services/custom_*.py`, `validation_rule_generation.py` | profile użytkownika, wzorce RE2, warunki dla całego dokumentu, generowanie reguł przez AI |
| `app/services/classification.py` | klasyfikator typu dokumentu |
| `app/services/report_export.py`, `page_preview.py` | raport PDF i podglądy stron WebP |
| `app/tasks/legal_analysis.py` | główne zadanie analizy (wszystkie cztery etapy) |
| `app/tasks/queue_dispatcher.py`, `celery_app.py` | dyspozytor kolejki i konfiguracja Celery z harmonogramem Beat |
| `app/tasks/local_ocr.py`, `full_ocr.py`, `azure_ocr.py`, `analysis.py` | osobne potoki OCR i zadanie klasyfikacji z walidacją, dostępne przez osobne endpointy |
| `alembic/versions` | migracje bazy |
| `scripts` | pobieranie modeli, generowanie danych i trening klasyfikatora, nadawanie roli administratora, walidator wiadomości commitów |
| `tests` | testy pytest w podziale na `api`, `services`, `adapters`, `tasks`; nagrane wyniki OCR w `fixtures`; pomiar skuteczności w `effectiveness` |

## 4. Przebieg analizy dokumentu

### 4.1. Etapy

Analiza zaczyna się od zapytania `POST /api/v1/redactions/legal-analysis`. API sprawdza rozmiar i rozszerzenie pliku (do 20 MB, PDF, JPG, JPEG, PNG), zapisuje dokument, zapamiętuje ustawienia analizy i tworzy rekord analizy ze statusem `queued`. Samo API nie uruchamia żadnego zadania, tylko odpowiada kodem 202 z identyfikatorem analizy i pozycją w kolejce.

![Przebieg analizy dokumentu](img/przeplyw_analizy.svg)

*Rys. 2. Etapy analizy. Numery 1 do 4 odpowiadają krokom, które użytkownik widzi na ekranie przetwarzania.*

1. **Lokalny OCR.** Strony są renderowane do obrazów, a tekst odczytują Tesseract (języki polski i angielski) oraz RapidOCR. Jeżeli PDF ma warstwę tekstową, jest ona użyta jako dodatkowe źródło słów.
2. **Anonimizacja.** Na podstawie lokalnie odczytanego tekstu i obrazu system wykrywa dane osobowe: reguły dla numerów (PESEL, NIP, REGON, KRS, dowód, paszport, rachunek bankowy, karta, księga wieczysta, numer rejestracyjny), adresów, telefonów i e-maili, model HerBERT do rozpoznawania osób i miejsc, spaCy jako uzupełnienie, YuNet do twarzy, zxing do kodów QR i kreskowych oraz detekcję podpisów odręcznych. Każde znalezisko jest zamalowane na obrazie strony z czytelną etykietą, na przykład `[UTAJNIONO: PESEL]`. Po zamaskowaniu RapidOCR czyta stronę jeszcze raz i maskuje to, co nadal da się odczytać. Wynikiem jest wielostronicowy plik TIFF.
3. **Azure OCR.** Zamaskowany TIFF trafia do Azure Document Intelligence, po dwie strony na zapytanie. Wynik zawiera tekst, akapity i położenie każdego słowa, dzięki czemu późniejsze uwagi da się zaznaczyć na stronie. Zaraz potem klasyfikator ustala typ dokumentu (rozdział 7).
4. **Analiza prawna.** Jeżeli użytkownik jej nie wyłączył, tekst z Azure przechodzi drugie czyszczenie (funkcja `scrub_text` usuwa identyfikatory i odmiany nazwisk, które przetrwały maskowanie obrazu) i trafia do wybranego modelu Azure OpenAI z poleceniem w języku polskim. Model zwraca streszczenie, listę uwag z poziomem ważności (`critical`, `high`, `medium`) i stroną oraz listę przepisów, które mają zastosowanie. Uwagi są dopasowywane do słów na stronie.

Na końcu działa walidacja formalna według profilu reguł (rozdział 6). Raport zapisuje się w tabeli `analysis_reports`, analiza dostaje status `completed`, a w tle powstają podglądy stron do przeglądarki dokumentu.

Użytkownik może przed startem wyłączyć anonimizację albo ograniczyć ją do wybranych kategorii (osoby, adresy, daty, PESEL, e-maile, telefony) oraz wyłączyć analizę AI i wybrać model. Etykiety bez kategorii do wyboru, na przykład NIP, numer rachunku albo podpis, są maskowane zawsze, gdy anonimizacja jest włączona.

### 4.2. Kolejka i równoległość

Każdy użytkownik ma jedno miejsce na aktywną analizę. Kolejne czekają w kolejce w kolejności zgłoszenia. Pilnuje tego dyspozytor (`app/tasks/queue_dispatcher.py`) uruchamiany przez Celery Beat co 3 sekundy, a dodatkowo unikalny indeks częściowy w bazie (`uq_document_analyses_active_owner`), więc dwie analizy tego samego konta nie wystartują równocześnie nawet przy błędzie w kodzie. Dyspozytor najpierw zapisuje w bazie, które zadanie zamierza wysłać, a dopiero po zatwierdzeniu transakcji publikuje je w Celery, i to tylko z listy dozwolonych nazw, kolejek i argumentów.

Zadanie analizy ma trzy ponowienia co 30 sekund. Między etapami są punkty kontrolne, w których zadanie sprawdza, czy analiza nie została anulowana albo przejęta przez nowsze uruchomienie.

### 4.3. Statusy

![Statusy analizy](img/statusy_analizy.svg)

*Rys. 3. Statusy analizy i przejścia między nimi.*

Analizę w kolejce można anulować od razu. Analiza w trakcie przechodzi w stan `cancelling` i kończy się jako `cancelled` w najbliższym punkcie kontrolnym. Usunąć można tylko analizę zakończoną (`completed`, `failed` albo `cancelled`). Postęp na ekranie wynika z pola `processing_step` (0 do 4) i etapu `processing_stage` (`local_ocr`, `redaction`, `azure_ocr`, `llm_analysis`, `completed`).

## 5. Dane osobowe i usługi zewnętrzne

| Dokąd | Co jest wysyłane | Kiedy |
|---|---|---|
| Azure Document Intelligence | obraz stron z nałożonymi maskami | każda analiza |
| Azure OpenAI | tekst odczytany przez Azure po drugim czyszczeniu, nazwa pliku i liczba stron | gdy analiza AI jest włączona |
| Azure OpenAI | opis reguły, przykładowe wartości, typ dokumentu i nazwa pola | gdy użytkownik generuje regułę przyciskiem „Generate with AI” |
| Serwer SMTP | adres e-mail i treść wiadomości systemowej | weryfikacja konta, reset hasła, formularz kontaktowy |

Na serwerze zostają oryginalne pliki, lokalny OCR, modele do wykrywania danych (HerBERT w formacie ONNX, spaCy, YuNet), klasyfikator, walidacja formalna i podglądy stron. Modele są pobierane przy budowaniu obrazu Docker, więc w czasie działania aplikacja nie łączy się z Hugging Face ani z repozytorium spaCy.

Gdy użytkownik wyłączy anonimizację, do Azure trafiają strony bez masek. Interfejs pokazuje wtedy ostrzeżenie. Nazwa pliku jest przekazywana do modelu bez zmian, dlatego nie powinna zawierać danych osobowych.

## 6. Walidacja formalna i profile reguł

### 6.1. Silnik reguł

Walidacja formalna działa w całości na serwerze (`app/services/validation.py`, wersja silnika `formal-rules-2.8`). Ekstraktor (`app/services/formal_validation.py`) przechodzi po wyniku OCR z Azure i dla każdego pola zapisuje obserwację: wartość obecna, zamaskowana, nieznana albo nieprawidłowa, razem ze stroną, fragmentem tekstu i położeniem na stronie. Reguły oceniają te obserwacje.

| Typ reguły | Co sprawdza |
|---|---|
| `required_field` | czy pole lub sekcja występuje i nie jest puste, z uwzględnieniem zamaskowanych wartości |
| `regex_match` | czy wartość pola pasuje do wzorca (silnik RE2, odporny na złośliwe wzorce) |
| `date_range` | czy data mieści się w zakresie |
| `compare_fields` | relacja dwóch pól, na przykład data końca umowy nie wcześniejsza niż data początku |
| `document_contains` | czy w całym tekście jest dana fraza |
| `document_rule` | od 1 do 6 warunków na frazy lub wzorce, spełnione wszystkie albo którykolwiek, opcjonalnie tylko w liniach z daną etykietą |

Wynik każdej reguły to `pass`, `fail`, `unknown`, `not_applicable` albo `error`, z kodem przyczyny. Kody opisują sytuacje, w których system nie może rozstrzygnąć sam: wartość została zamaskowana, OCR ma niską pewność (poniżej 0,8), strona jest nieczytelna albo podpis wymaga oceny wzrokowej. Taka reguła trafia do ręcznego sprawdzenia zamiast fałszywie wykazać brak. Osobno działają reguły języka polskiego (zwroty typu „brak” czy „nie dotyczy” w miejscu wartości) i wykrywanie pustych pól formularza.

### 6.2. Profile wbudowane

| Typ dokumentu | Profil | Sprawdzane elementy |
|---|---|---|
| Umowa | `MVP - umowa` | data, strony umowy, przedmiot umowy, podpis, załączniki (ostrzeżenie) |
| Pozew | `MVP - pozew` | data, sąd, strony, żądanie, uzasadnienie, podpis, załączniki (ostrzeżenie) |
| Pełnomocnictwo | `MVP - pełnomocnictwo` | data, mocodawca, pełnomocnik, zakres umocowania, podpis |
| Faktura | Kontrola podstawowa | numer, data wystawienia, sprzedawca, nabywca, pozycje, kwota do zapłaty, dane podatkowe (ostrzeżenie) |
| Podanie o pracę lub CV | Kontrola podstawowa | kandydat, dane kontaktowe, doświadczenie, wykształcenie, umiejętności i zgoda na przetwarzanie danych (ostrzeżenia) |
| Patent | Kontrola podstawowa | tytuł wynalazku, zgłaszający, opis, zastrzeżenia, skrót i numer (ostrzeżenia) |
| Wezwanie do zapłaty | Kontrola podstawowa | wierzyciel, dłużnik, kwota, termin zapłaty, data, podpis, podstawa roszczenia (ostrzeżenie) |

Typ, który wybrał użytkownik, ma pierwszeństwo przed typem wykrytym, chyba że użytkownik zostawił wykrywanie automatyczne.

### 6.3. Profile użytkownika i reguły generowane przez AI

Użytkownik może zbudować własny profil (do 40 reguł) z gotowych sprawdzeń z katalogu, reguł dla pól z dodatkowym wzorcem oraz reguł dla całego dokumentu. Profil może dotyczyć jednego typu dokumentu albo wszystkich. Zapis używa numeru rewizji, więc równoczesna edycja w dwóch kartach nie nadpisze zmian po cichu (odpowiedź 409). W momencie startu analizy do rekordu analizy zapisywana jest kopia profilu, dzięki czemu późniejsza zmiana profilu nie zmienia starych wyników.

Przycisk „Generate with AI” wysyła do Azure OpenAI opis reguły w zwykłym języku i prosi o odpowiedź w ściśle określonej strukturze (wzorzec RE2 dla pola albo zestaw warunków dla dokumentu). Odpowiedź jest kompilowana, sprawdzana i od razu testowana na przykładach podanych przez użytkownika. To zawsze tylko szkic: reguła zaczyna działać dopiero po zapisaniu profilu, a użytkownik może ją poprawić ręcznie. Generowanie ma limit 10 zapytań na minutę.

## 7. Klasyfikacja dokumentów

Typ dokumentu ustala klasyfikator TF-IDF z regresją logistyczną (`app/services/classification.py`), trenowany na danych syntetycznych podczas budowania obrazu Docker (200 przykładów treningowych i 60 walidacyjnych na klasę). Wynik z prawdopodobieństwem poniżej 0,45 jest zamieniany na `unknown`, a interfejs prosi wtedy użytkownika o wybór typu. Gdy model nie działa, używane są proste reguły na słowach kluczowych. Klasyfikator czyta tekst już po anonimizacji, więc maski mogą czasem ukryć wskazówki o typie dokumentu.

Klasyfikator jest dostępny także osobno pod `POST /api/v1/classify`. Instrukcja dodania nowego typu dokumentu jest w README backendu.

## 8. Model danych

![Model danych](img/model_danych.svg)

*Rys. 4. Tabele bazy danych i relacje między nimi.*

Wszystkie tabele mają klucz `id` typu UUID oraz kolumny `created_at` i `updated_at`. Pola z wynikami (wynik OCR, ustawienia analizy, wynik analizy prawnej, raport) są zapisane jako JSONB. Usunięcie użytkownika usuwa kaskadowo jego dokumenty, analizy, profile i tokeny. Profile wbudowane mają puste `owner_id`. Między analizą a profilem użytkownika nie ma klucza obcego, bo analiza przechowuje własną kopię profilu. Tokeny resetu hasła i weryfikacji e-mail są zapisane tylko jako skrót SHA-256. Schematem bazy zarządza Alembic (`alembic/versions`).

## 9. Interfejs API

API jest dostępne pod prefiksem `/api/v1`, a dokumentacja interaktywna pod `/docs` i `/redoc`. Endpoint `GET /health` służy do sprawdzania, czy usługa działa. Zasób innego użytkownika zwraca 404, a nie 403, żeby nie zdradzać, że istnieje.

| Grupa | Najważniejsze endpointy | Dostęp |
|---|---|---|
| `/auth` | rejestracja, logowanie, odświeżenie i wylogowanie, przypomnienie i reset hasła, weryfikacja e-mail i ponowne wysłanie linku | publiczne, z limitami na adres IP |
| `/users` | `GET` i `PATCH /me`, zmiana hasła `POST /me/password` | zalogowany użytkownik |
| `/documents` | lista, wgranie pliku, szczegóły, pobranie oryginału, zmiana typu, usunięcie | właściciel, lista wszystkich dla administratora |
| `/redactions` | start analizy (`legal-analysis` oraz osobne potoki `local-ocr`, `full-ocr`, `azure-ocr`), opcje analizy, lista, szczegóły, anulowanie, podglądy stron, usunięcie | właściciel, lista wszystkich dla administratora |
| `/reports` | raport w JSON i w PDF (`/reports/{id}/pdf`, tylko dla zakończonej analizy) | właściciel lub administrator |
| `/validation-profiles` | katalog sprawdzeń, profile użytkownika (CRUD z rewizją), test reguły, generowanie reguły przez AI, profile systemowe | zalogowany użytkownik, profile systemowe tylko administrator |
| `/classify` | klasyfikacja podanego tekstu | zalogowany użytkownik |
| `/contact` | formularz kontaktowy | publiczny, 3 wiadomości dziennie z adresu IP i 20 łącznie |

Pełna lista parametrów i odpowiedzi jest w dokumentacji OpenAPI. Klient API we frontendzie jest generowany z tej samej specyfikacji narzędziem orval.

## 10. Bezpieczeństwo

**Logowanie i sesje.** Hasła są haszowane algorytmem bcrypt i muszą mieć co najmniej 8 znaków. Logowanie wydaje token dostępu JWT ważny 60 minut i token odświeżania ważny 7 dni. Oba są zapisywane w ciasteczkach HttpOnly (dostępowy z `SameSite=Lax`, odświeżający z `SameSite=Strict`, w produkcji z flagą `Secure`). Token zawiera znacznik wersji hasła, więc zmiana albo reset hasła unieważnia wszystkie wcześniejsze sesje.

**Konta.** Na produkcji nowe konto musi potwierdzić adres e-mail linkiem ważnym 24 godziny. Link do resetu hasła jest ważny 30 minut i działa raz. Na jedno konto przypada najwyżej jeden taki e-mail na minutę i pięć na dobę. Odpowiedzi na przypomnienie hasła i ponowne wysłanie linku są zawsze takie same, niezależnie od tego, czy konto istnieje. Każde nowe konto ma rolę `user`, a rolę administratora nadaje się skryptem `scripts/set_user_role.py`.

**Limity zapytań.** Publiczne endpointy mają limity na adres IP liczone w Redis: logowanie 10 na minutę, rejestracja 5 na godzinę, przypomnienie hasła i ponowne wysłanie linku 10 na godzinę, reset hasła i weryfikacja 20 na godzinę. Po przekroczeniu API odpowiada 429 z nagłówkiem `Retry-After`. Adres klienta za Cloudflare jest odczytywany z `CF-Connecting-IP` tylko wtedy, gdy połączenie przychodzi z zakresów Cloudflare.

**Pliki i zadania.** Wgrywane pliki są sprawdzane pod kątem rozszerzenia i rozmiaru, a nazwa pliku jest obcinana do samej nazwy bez ścieżki. Wzorce od użytkownika i od AI działają w silniku RE2 z limitem pamięci, więc nie da się nimi zablokować serwera. Kontenery działają na koncie bez uprawnień administratora, a baza i Redis na produkcji nie mają otwartych portów.

## 11. Uruchomienie i konfiguracja

Lokalnie cały backend startuje poleceniem `docker compose up --build`, a migracje wykonuje `docker compose exec api alembic upgrade head`. API działa wtedy pod `http://localhost:8000`, dokumentacja OpenAPI pod `/docs`. Kontener `api` w trybie deweloperskim przeładowuje się sam po zmianie kodu w `app`, ale `worker` i `beat` trzeba po zmianach zadań zrestartować ręcznie (`docker compose restart worker beat`). Pierwszy build trwa długo, bo obraz pobiera modele spaCy i HerBERT oraz trenuje klasyfikator. Uruchomienie bez Dockera opisuje README.

Najważniejsze zmienne w `.env`:

| Zmienna | Znaczenie |
|---|---|
| `APP_SECRET_KEY` | klucz do podpisywania tokenów JWT |
| `DATABASE_URL`, `REDIS_URL`, `CELERY_BROKER_URL` | połączenia z bazą, Redis i brokerem Celery |
| `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT`, `AZURE_DOCUMENT_INTELLIGENCE_KEY` | OCR w Azure |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_KEY` | modele językowe |
| `AZURE_OPENAI_MODELS`, `AZURE_OPENAI_DEFAULT_MODEL` | lista nazw wdrożeń modeli do wyboru w interfejsie i model domyślny |
| `SMTP_*`, `CONTACT_EMAIL`, `FRONTEND_URL` | wysyłka e-maili, adres odbiorcy formularza kontaktowego i adres frontendu w linkach |
| `EMAIL_VERIFICATION_REQUIRED` | czy nowe konto musi potwierdzić e-mail przed logowaniem |
| `APP_ALLOWED_HOSTS` | lista źródeł dopuszczonych przez CORS |

Bez kluczy Azure działa logowanie, wgrywanie plików i edycja profili, ale analiza zatrzyma się na etapie Azure OCR. Bez SMTP linki weryfikacyjne i resetujące hasło są wypisywane w logach kontenera `api`, co wystarcza do pracy lokalnej.

## 12. Praca z kodem

### 12.1. Testy

Testy potrzebują osobnej bazy PostgreSQL. Domyślny adres to `postgresql+asyncpg://cerberdoc:cerberdoc@localhost:5432/cerber_doc_test`, a inny podaje się w zmiennej `TEST_DATABASE_URL`. Najprościej uruchomić je w kontenerze, w którym są już modele i Tesseract:

```bash
docker compose exec db createdb -U <użytkownik_bazy> cerber_doc_test
docker compose exec -e TEST_DATABASE_URL=postgresql+asyncpg://<użytkownik>:<hasło>@db:5432/cerber_doc_test api python -m pytest
```

Testy wymagające modeli NER, klasyfikatora, Tesseracta albo czcionki DejaVu są pomijane, gdy tych zasobów brakuje. W GitHub Actions modele nie są instalowane, więc część testów anonimizacji przechodzi tylko lokalnie w kontenerze. Testy nie łączą się z Azure: wyniki OCR są nagrane w `tests/fixtures`, a wywołania modeli językowych zastąpione atrapami. Pomiar skuteczności z `tests/effectiveness` korzysta z działającego systemu i prawdziwych usług Azure (opis w README i w raporcie z testów).

### 12.2. Hooki i commity

Po sklonowaniu trzeba raz uruchomić `pre-commit install` oraz `pre-commit install --hook-type commit-msg`. Hooki sprawdzają formatowanie i styl (ruff, black, isort), typy (mypy) oraz wiadomość commita, która musi mieć postać `typ:ID-ZADANIA:Opis`, na przykład `fix:SCRUM-170:Limit report pages`. Dozwolone typy to `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci` i `perf`. Gałęzie zadań nazywa się `feature/SCRUM-<numer>/<opis>`, a pull requesty kieruje do `develop`.

### 12.3. Typowe zmiany

| Zmiana | Co zrobić |
|---|---|
| Nowa kolumna lub tabela | zmienić model w `app/models`, wygenerować migrację `docker compose exec api alembic revision --autogenerate -m "opis"`, przejrzeć ją ręcznie i nadać plikowi opisową nazwę jak pozostałe (`scrum162_password_reset.py`) |
| Nowy endpoint | schemat w `app/schemas`, logika w usłudze, router w `app/api/v1` i test w `tests/api`; potem odświeżyć klienta API we frontendzie (opisane w jego dokumentacji) |
| Nowy typ dokumentu | wartość w `DocumentType`, migracja rozszerzająca ograniczenie `ck_documents_document_type`, profil i katalog sprawdzeń, szablony danych treningowych i ponowny trening klasyfikatora; kolejne kroki są w README w części „Adding new document types” |
| Nowe sprawdzenie formalne | pole w ekstraktorze (`formal_validation.py`), wpis w katalogu (`formal_catalog.py`) i reguła w profilu; test na nagranym wyniku OCR w `tests/services` |
| Nowy model AI | wdrożenie w Azure OpenAI, nazwa w `AZURE_OPENAI_MODELS`, a opis kosztu, szybkości i jakości w `app/core/ai_models.py` (model bez opisu też działa, tylko bez tych informacji w interfejsie) |
| Nowy limit zapytań | stała w `app/api/rate_limit.py` i zależność `rate_limit(...)` w dekoratorze endpointu, tak jak w `app/api/v1/auth.py` |

## 13. Wdrożenie i CI/CD

![Proces wdrożenia](img/cicd.svg)

*Rys. 5. Droga zmiany od gałęzi zadania do produkcji.*

Każda zmiana powstaje na osobnej gałęzi i trafia do `develop` przez pull request. GitHub Actions uruchamia przy tym w backendzie hooki pre-commit (ruff, black, isort, mypy i sprawdzenie formatu wiadomości commita) oraz testy pytest z bazą PostgreSQL i Redis, a we frontendzie ESLint, testy i build. Wydanie to pull request z `develop` do `main`. Push do `main` buduje obrazy Docker, publikuje je w GitHub Container Registry i wywołuje webhook Coolify, który podmienia kontenery na serwerze. Przed startem API produkcyjny `docker-compose.prod.yml` uruchamia jednorazową usługę `migrate` z migracjami Alembic.

## 14. Na co uważać i co poprawić

- Klasyfikator jest trenowany na danych syntetycznych. Na prawdziwych dokumentach trafność może być niższa, dlatego system pozwala zmienić typ i powtórzyć analizę.
- Żadna metoda anonimizacji nie daje pełnej gwarancji, szczególnie przy piśmie odręcznym i słabych skanach. Dlatego do chmury trafia tekst po dwóch etapach czyszczenia, a użytkownik może zawęzić lub wyłączyć anonimizację świadomie.
- Pliki o tej samej nazwie wgrane przez jednego użytkownika zapisują się pod tą samą ścieżką, więc nowszy nadpisuje starszy. Usunięcie analizy kasuje rekordy w bazie i podglądy stron, ale nie oryginalny plik ani zamaskowany TIFF. Warto dodać unikalne nazwy plików i sprzątanie wolumenu.
- Pętla składająca raport PDF w `render_report_pdf` nie ma limitu stron. Dla jednego z dokumentów testowych PyMuPDF przestał posuwać treść i generowanie nie kończyło się wcale (błąd B3 w raporcie z testów). Warto przerywać pętlę, gdy nie ma postępu.
- Produkcyjna konfiguracja CORS dopuszcza dowolne źródło (`APP_ALLOWED_HOSTS='["*"]'`) przy włączonych ciasteczkach. Lepiej ograniczyć ją do domeny frontendu.
- Obraz Docker backendu instaluje także zależności deweloperskie, co zwiększa jego rozmiar.
- Plik `celerybeat-schedule` jest w repozytorium, a Celery Beat zmienia go przy każdym uruchomieniu. Żeby nie trafiał do commitów, można oznaczyć go lokalnie poleceniem `git update-index --skip-worktree celerybeat-schedule` albo usunąć z repozytorium i dodać do `.gitignore`.
- Klasyfikator jest trenowany przy budowie obrazu i zapisywany w `storage/classifier_model.joblib`. Lokalny `docker-compose.yml` montuje jednak katalog `./storage` z dysku na `/app/storage`, więc zasłania model z obrazu i aplikacja używa pliku, który leży w `./storage`, nawet bardzo starego. Podczas testów był to model z listopada zapisany starszą wersją scikit-learn, co pytest zgłaszał ostrzeżeniem. Po zmianie klasyfikatora albo zależności trzeba go wytrenować ponownie w kontenerze (`docker compose exec api python scripts/train_classifier.py`).
- Walidacja formalna szuka wartości obok etykiety w tej samej linii tekstu z Azure. W dokumentach z danymi w osobnej kolumnie bez ramek tabeli daje to fałszywe braki (błąd B2 w raporcie z testów). Rozwiązaniem jest korzystanie z tabel i położenia słów z wyniku Azure.
