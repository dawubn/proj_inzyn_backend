# CerberDoc. Scenariusze prezentacji MVP i wersji końcowej

Dokument opisuje, jak pokazać system CerberDoc podczas prezentacji: najpierw w wersji MVP, potem w wersji końcowej. Każdy scenariusz ma listę rzeczy do przygotowania, kolejne kroki z tym, co pokazać i co powiedzieć, oraz plan na wypadek, gdyby coś nie zadziałało. Opisy ekranów i przycisków odpowiadają instrukcji użytkownika (`docs/instrukcja-uzytkownika.md` w repozytorium frontendu), a etykiety podane są w oryginalnym brzmieniu z interfejsu, który jest po angielsku.

## 1. Etapy projektu

![Oś czasu projektu](img/os_czasu.svg)

*Rys. 1. Najważniejsze etapy prac nad CerberDoc w 2026 roku.*

| Wersja | Stan kodu | Zakres |
|---|---|---|
| MVP | `main` z początku lipca 2026 (backend `bc30197`, frontend `659af9d`) | rejestracja i logowanie, wgrywanie dokumentu, lokalna anonimizacja przed wysłaniem do Azure, Azure OCR, klasyfikacja typu z pewnością, wykrywanie braków formalnych, analiza prawna przez model językowy, ekran wyników, tekst rozpoznany przez OCR, historia analiz, kontrola dostępu, CI/CD z wdrożeniem w Coolify |
| Wersja końcowa | `develop` z grudnia 2026 (backend `04423b5`, frontend `dea5b0c`) | wszystko z MVP oraz kolejka wielu dokumentów, wybór modelu i porównanie modeli, wybór kategorii anonimizowanych danych, podgląd dokumentu z zaznaczonymi uwagami i przełącznikiem wersji zamaskowanej, raport PDF, nowa walidacja formalna z ręcznym sprawdzeniem niepewnych pól, zmiana typu i ponowna analiza, profile reguł użytkownika z regułami generowanymi przez AI, weryfikacja e-mail, reset hasła, limity zapytań, formularz kontaktowy, regulamin i polityka prywatności |

## 2. Przygotowanie przed każdą prezentacją

1. Sprawdzić, czy aplikacja działa: strona `cerberdoc.com` się otwiera, a `https://api.cerberdoc.com/health` zwraca `{"status":"ok"}`. Przy pokazie lokalnym uruchomić backend (`docker compose up -d`) i frontend (`npm run dev`) i sprawdzić, że w `.env` są prawdziwe klucze Azure.
2. Zalogować się wcześniej na konto demonstracyjne z fikcyjnym imieniem i nazwiskiem. Konto powinno mieć 3 do 5 zakończonych analiz, żeby pulpit i historia nie były puste.
3. Przygotować w jednym folderze dokumenty z fikcyjnymi danymi: umowę o świadczenie usług, umowę wypełnioną odręcznie, fakturę VAT i pełnomocnictwo. Generator takich dokumentów jest w repozytorium backendu (`tests/effectiveness` i benchmark anonimizacji). Nie pokazywać prawdziwych dokumentów.
4. Otworzyć w osobnych kartach: pulpit, jedną gotową analizę ze szczegółami i pobrany wcześniej raport PDF. Gdyby Azure odpowiadał wolno, można od razu przejść do gotowego wyniku.
5. Ustawić powiększenie przeglądarki na 110 do 125 procent, wyłączyć powiadomienia systemowe, zamknąć karty z prywatnymi danymi.
6. Mieć pod ręką nagranie ekranu całego scenariusza albo zrzuty z instrukcji użytkownika jako zapas.

Pojedyncza analiza jednostronicowego dokumentu trwa zwykle od kilkunastu sekund do minuty. Analizy jednego konta idą po kolei, więc przy kilku dokumentach warto puścić je na początku pokazu i wrócić do nich później.

## 3. Scenariusz prezentacji MVP

Czas: około 10 minut. Cel: pokazać, że podstawowa ścieżka działa od początku do końca, a dane osobowe są ukrywane, zanim dokument trafi do chmury. Scenariusz można przeprowadzić na stanie kodu MVP albo na wersji końcowej, pomijając nowsze funkcje.

| Krok | Co pokazać | Co powiedzieć | Oczekiwany efekt |
|---|---|---|---|
| 1 | Strona logowania i rejestracja nowego konta (imię, nazwisko, e-mail, hasło) | CerberDoc pomaga sprawdzić, czy dokument ma wszystkie wymagane elementy. Konto jest potrzebne, bo dokumenty i wyniki widzi tylko ich właściciel. | Po rejestracji użytkownik trafia na pulpit z pustą listą analiz. |
| 2 | Pulpit („Dashboard”) i przycisk „New Document Analysis” | Pulpit pokazuje ostatnie analizy, dokumenty wymagające uwagi i proste statystyki. | Otwiera się ekran nowej analizy. |
| 3 | Wgranie umowy z danymi osobowymi i start analizy | Obsługujemy PDF, JPG i PNG. Plik najpierw przetwarzamy u siebie, a dopiero potem wysyłamy do Azure. | Analiza dostaje status przetwarzania. |
| 4 | Postęp analizy | Pierwsze dwa kroki działają na naszym serwerze: lokalny OCR i maskowanie danych. Trzeci to OCR w Azure, czwarty to analiza modelem językowym. | Pasek postępu przechodzi przez etapy aż do „Completed”. |
| 5 | Szczegóły analizy: typ dokumentu z pewnością, braki formalne, uwagi AI, streszczenie i przepisy | Klasyfikator rozpoznał typ dokumentu. Walidacja formalna sprawdza elementy wymagane dla tego typu, na przykład datę, strony i podpis. Model językowy dodaje uwagi prawne. | Widoczne są braki, na przykład brak podpisu, oraz uwagi z poziomem ważności. |
| 6 | „View Extracted Text”: tekst rozpoznany przez Azure | W tekście, który dostała chmura, w miejscu danych osobowych są etykiety `[UTAJNIONO: ...]`. To dowód, że Azure nie widzi PESEL-u ani nazwisk. | W tekście nie ma danych osobowych z dokumentu. |
| 7 | Historia analiz („Analysis history”) | Każda analiza zostaje w historii i można do niej wrócić. Inny użytkownik jej nie zobaczy. | Lista zawiera wykonaną analizę. |
| 8 | Krótko o technologii: diagram architektury z dokumentacji technicznej backendu | Backend w FastAPI z kolejką Celery, frontend w React, wdrożenie automatyczne przez GitHub Actions i Coolify. | Pytania od słuchaczy. |

## 4. Scenariusz prezentacji wersji końcowej

Czas: 15 do 20 minut. Cel: pokazać pełny zakres funkcji, szczególnie to, co doszło po MVP, oraz dowody jakości z raportu z testów.

| Krok | Co pokazać | Co powiedzieć | Oczekiwany efekt |
|---|---|---|---|
| 1 | Rejestracja z potwierdzeniem e-mail, ekran „Check your email” | Na produkcji konto trzeba potwierdzić. Link działa 24 godziny i raz. Endpointy logowania mają limity zapytań na adres IP. | Po otwarciu linku pojawia się „Email confirmed”. |
| 2 | Pulpit z kilkoma analizami i oznaczeniami liczby uwag | Kolorowe liczby pokazują uwagi krytyczne, wysokie i średnie. Karta „Documents requiring attention” zbiera dokumenty z problemami. | Pulpit z danymi z wcześniej przygotowanych analiz. |
| 3 | „Custom profiles”, nowy profil: kilka sprawdzeń z katalogu i własna reguła „Kwota wynagrodzenia” wygenerowana przyciskiem „Generate with AI”, potem „Test rule” | Użytkownik może ułożyć własny zestaw reguł. AI zamienia opis w zwykłym języku na warunki, a my od razu sprawdzamy je na przykładach. Reguła zaczyna działać dopiero po zapisaniu. | Test pokazuje „Should pass · Passed” i „Should fail · Failed”, profil zapisuje się na liście. |
| 4 | Nowa analiza kilku dokumentów naraz: umowa z własnym profilem, faktura i pełnomocnictwo z „Auto-detect” | Każdy dokument może mieć inny profil. Analizy jednego konta idą po kolei w kolejce. | Kolejka trzech dokumentów. |
| 5 | Ustawienia analizy: kategorie anonimizacji, model AI, rozwinięte „Compare models” | Użytkownik decyduje, które dane ukryć i którym modelem analizować. Przy modelach podajemy koszt, czas i wynik na tym samym dokumencie testowym. | Wybrany model z opisem. |
| 6 | Ekran przetwarzania z kolejką („Up next”, „Finished”) | Widać etap każdej analizy i pozycję w kolejce. Analizę można anulować. | Analizy kończą się po kolei. |
| 7 | Szczegóły analizy umowy: „Document Completeness”, „Issues Found”, kliknięcie uwagi i zaznaczenie na „Document Preview” | Każda uwaga jest powiązana z miejscem na stronie. Niepewne pola, na przykład podpis, trafiają do ręcznego sprawdzenia zamiast fałszywie wykazać brak. | Zaznaczenie na stronie i okienko z opisem uwagi. |
| 8 | Przełącznik „Redacted” i „Original” w podglądzie | Tak wyglądała strona wysłana do Azure. Maski mają etykiety, więc analiza nadal wie, że w danym miejscu było na przykład nazwisko. | Ta sama strona z maskami i bez. |
| 9 | Umowa wypełniona odręcznie | Najtrudniejszy przypadek: pismo odręczne i podpisy. Pokazujemy, co zostało zamaskowane, i mówimy otwarcie o ograniczeniach. | Maski na odręcznych danych i podpisach. |
| 10 | Zmiana typu dokumentu („Change type”) i ponowna analiza | Jeśli klasyfikator się pomyli albo nie rozpozna typu, użytkownik wybiera typ, a stary wynik zostaje w historii. | Nowa analiza z innym profilem. |
| 11 | „Download Report”: raport PDF | Raport ma podsumowanie, listę braków i podglądy stron z numerowanymi zaznaczeniami. | Plik `raport_...pdf`. |
| 12 | Raport z testów: liczba testów, pokrycie, wyniki benchmarku | 879 testów backendu i 43 frontendu przechodzą, pokrycie kodu 80 procent. Na 50 dokumentach testowych walidacja nie zgłosiła ani jednego fałszywego braku, a 75 procent braków wykryła wprost. | Pytania od słuchaczy. |

## 5. Gdy coś nie działa

| Sytuacja | Co zrobić |
|---|---|
| Azure odpowiada wolno albo zwraca błąd | Przejść do analizy przygotowanej wcześniej. Analiza ma trzy ponowienia, więc często kończy się sama po chwili. |
| Analiza czeka w kolejce dłużej niż zwykle | Na koncie trwa inna analiza. Pokazać pozycję w kolejce i wrócić do niej po kolejnym kroku. |
| Brak internetu | Pokazać nagranie albo zrzuty z instrukcji użytkownika, a resztę opowiedzieć na diagramach z dokumentacji technicznej backendu. |
| E-mail z linkiem nie dochodzi | Zalogować się na przygotowane, już potwierdzone konto. |
| Klasyfikator wskazał zły typ | To dobry moment, żeby pokazać „Change type” i ponowną analizę. |

## 6. Pytania, których można się spodziewać

**Czy dane osobowe trafiają do chmury?** Nie w zwykłym trybie. Wykrywanie i maskowanie działa na naszym serwerze, do Azure trafia obraz z maskami, a do modelu językowego tekst po drugim czyszczeniu. Użytkownik może anonimizację wyłączyć, ale interfejs wtedy ostrzega.

**Skąd wiadomo, że maskowanie działa?** Jest 200 testów anonimizacji na nagranych wynikach OCR, a przed wysłaniem tekstu do modelu językowego system sam sprawdza, czy w tekście odczytanym przez Azure nie zostały niezamaskowane dane, i usuwa je (liczbę takich miejsc zapisuje w logach workera jako `redaction_leak_count`). Najprościej pokazać to na żywo: przełącznik „Redacted” i ekran „View Extracted Text”.

**Co jeśli system się pomyli?** Walidacja formalna nie zgaduje: pola, których nie da się rozstrzygnąć, oznacza do ręcznego sprawdzenia. Typ dokumentu można zmienić. Wynik nie jest poradą prawną, o czym mówi też regulamin.

**Dlaczego Azure, a nie wszystko lokalnie?** Lokalny OCR służy do znalezienia danych do zamaskowania. Azure Document Intelligence lepiej czyta skany i układ strony, a modele językowe w Azure dają analizę prawną bez utrzymywania własnych GPU. Dzięki anonimizacji przed wysyłką da się to pogodzić z ochroną danych.

**Ile kosztuje jedna analiza?** Według pomiarów w `app/core/ai_models.py` analiza dwustronicowej umowy domyślnym modelem kosztuje około 0,016 USD i trwa około 20 sekund. Tańsze modele kosztują ułamek centa, ale znajdują mniej uwag.

**Jak dodać nowy typ dokumentu?** Wartość w `DocumentType`, migracja, profil reguł, szablon danych treningowych i ponowne wytrenowanie klasyfikatora. Kroki są opisane w README backendu.
