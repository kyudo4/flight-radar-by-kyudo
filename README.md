# Flight Radar by Kyudo

Zamknięta wersja pustego monitora lotów dla maksymalnie 10 zaproszonych osób.

Projekt jest niezależny od prywatnej aplikacji w `Apki/flight-radar`. Nie kopiuje
jej stanu, tokenów Telegrama ani historii alertów.

## Architektura

- `site/` — statyczny panel GitHub Pages (HTML/CSS/JS);
- `supabase/schema.sql` — prywatna baza użytkowników, monitorów, ofert i alertów;
- `monitor_scan_items` — trwała kolejka każdej konkretnej trasy, daty, klasy i —
  dla podróży tam i z powrotem — pary wylot/powrót;
- `scanner/` — skaner Python uruchamiany przez GitHub Actions;
- `.github/workflows/scan.yml` — wspólny skan 4 razy na dobę (co 6 godzin) oraz
  cogodzinny retry zaległych pozycji po błędach źródła;
- `.github/workflows/telegram-feedback.yml` — cogodzinny health-check i awaryjny odbiór reakcji z Telegrama;
- Google Flights — wspólny kolektor z kontrolowanym limitem zapytań i retry dla przejściowych błędów;
- RSS źródeł promocyjnych — Secret Flying, Fly4Free, LoyaltyLobby, OMAAT, Travel Dealz, View From The Wing i FlyerTalk;
- Telegram Login — jedyne logowanie i jednocześnie kanał alertów. Panel korzysta
  z podpisanego `id_token`, a funkcja `supabase/functions/telegram-auth` weryfikuje
  go po stronie serwera i dopiero wtedy tworzy sesję Supabase.

### Panel radaru

Kalendarz cen obejmuje aktywny monitor i aktualne oferty przed filtrowaniem widoku.
Porównanie innych dat dotyczy tej samej pary lotnisk, klasy i typu podróży.
Ulubione są przypisane do konta i dopasowania, nie zmieniają oceny ani reguł Telegrama.
Nie są archiwum: po usunięciu dopasowania nie zostaje też jego zakładka.
Widok instalowany z menu przeglądarki wymaga internetu. Nie przechowuje offline prywatnych cen.

Serwerowy harmonogram Supabase sprawdza zaległą pracę co 15 minut
(w minutach 11, 26, 41 i 56 każdej godziny), niezależnie od komputera i przeglądarki.
Po 95 minutach bez skanu zleca ograniczone wznowienie przez radar-clock i GitHub Actions.
Po blokadzie Google zachowuje 6 godzin przerwy. Pierwszy kwalifikujący się sygnał po
przerwie zleca skan. To czas zlecenia, a nie gwarantowana godzina startu na GitHubie.
Skan z zegara i skan z harmonogramu GitHub korzystają z tej samej rezerwacji w bazie.
Wymaga wdrożenia funkcji, pg_cron, pg_net i skonfigurowanego GITHUB_ACTIONS_TOKEN.
Skrypt migracji z INSTALL_RADAR_TIMER=true instaluje jedno nazwane zadanie.
W razie potrzeby można je zatrzymać przez Supabase Cron (flight-radar-heartbeat).

### Publiczne czartery i dalszy lot

Przy podróży w jedną stronę do Polski można połączyć lokalny dolot (do 12 godzin)
z czarterem przez wybrany port przesiadkowy. Obowiązuje jedna suma za oba bilety,
4–24 godziny zapasu i limit czasu całej podróży. Taka przesiadka nie jest gwarantowana.

Zakładka **Czartery** oddziela inspiracje („od”, za osobę w obie strony) od konkretnych
biletów w jedną stronę. Niezależny skan cztery razy na dobę czyta publiczny katalog Rainbow
i najwyżej osiem potrzebnych stron kierunków; nie wywołuje API rezerwacji ani nie zakłada kont.
Powtarzające się odczyty są współdzielone między monitorami. Jedynym źródłem czarterowym
w tym wydaniu jest Rainbow. Dla całego katalogu można filtrować kierunki po mieście,
kodzie i kraju. Z dwóch kierunków z najniższymi minimami katalogowymi pobieramy także
konkretne bilety z najbliższych 45 dni. Widać je nawet bez pasującego monitora.
Wybór **Do Polski** pokazuje osobno wycenione bilety z zagranicy: dla każdego
sprawdzonego polskiego lotniska po jednym najtańszym bilecie z każdego lotniska
wylotu w oknie 45 dni. Tablice polskich lotnisk są odczytywane rotacyjnie w tym
samym limicie ośmiu stron; nieprzeczytany ponownie wynik wygasa po 12 godzinach.
Nie odwracamy trasy ani nie bierzemy ceny za odcinek z pakietu powrotnego.

Dla aktywnego monitora w jedną stronę z Economy skaner szuka osobno wycenionego czarteru
dla jednej osoby. Sprawdza trasę, dzień, cenę, czas i wykluczone linie.
Dla wybranych lotnisk (m.in. Bangkok → Phuket) sprawdza dodatkowo do czterech tras/dni
dalszego lotu w Google na przebieg. Wymaga tego samego lotniska i 4–24 h na samodzielną
przesiadkę; budżet, czas od startu do celu i limit przesiadek dotyczą całej propozycji.
Bez potwierdzonego dolotu pokazuje wyłącznie koszt pierwszego biletu i link do szukania drugiego.
Publiczna lista biura nie gwarantuje klasy taryfy ani nie rezerwuje miejsc. Dlatego czartery
są osobnymi propozycjami na stronie i w Telegramie. Wysyłamy tylko wycenione dopasowania
z ostatnich 12 godzin, nigdy same inspiracje. Powtórki wymagają spadku ceny według progu monitora.
ITAKA, TUI i KAYAK to linki do ręcznego porównania, nie źródła automatycznych alertów.
Dla monitora **tam i z powrotem** oba loty czarterowe muszą być wycenione osobno,
łączyć te same dwa lotniska w przeciwnych kierunkach i pasować do obu okien dat.
Budżet dotyczy sumy, a ograniczenie czasu i wykluczenia linii każdego rejsu osobno.
Godziny wylotu są miejscowe; czas przylotu do Polski uwzględnia zmianę dnia i strefę
wylotu. Jeśli czas podany przez biuro różni się od rozkładu, przy limicie przyjmujemy dłuższy.
To dwa osobne bilety, nie jedna rezerwacja; przewoźnik może ograniczać możliwość
zakupu samego przylotu. Kierunki i szczegóły pozostają dostępne do sprawdzenia u biura.
Przechowywany jest ostatni katalog i jeden wynik dla danego monitora; po 12 h bez nowego
potwierdzenia, po zmianie filtrów lub zawieszeniu monitora wynik przestaje być dostępny.

## Uruchomienie

1. Utwórz projekt Supabase i wykonaj `supabase/schema.sql`. Jeśli baza już działała
   na wcześniejszej wersji, wykonaj dodatkowo migracje z katalogu `supabase/migrations/`
   w kolejności dat, w tym `20260728_offer_read_policy.sql`, `20260728_auth_hardening.sql`
   oraz najnowsze migracje `20260802000300_quality_history_mutes.sql` i
   `20260802000400_reliability_retention.sql` i
   `20260802000500_round_trip_retention_telegram.sql` oraz
   `20260802000600_durable_preferences.sql` i
   `20260802000700_preference_integrity.sql` i
   `20260802000800_atomic_scan_queue.sql` oraz najnowsze migracje audytowe.
2. W BotFather > Bot Settings > Web Login dodaj domenę panelu jako Allowed Origin
   i pozostaw Client ID/Secret dla tego samego bota.
3. W Supabase Edge Functions utwórz funkcję `telegram-auth` z pliku
   `supabase/functions/telegram-auth/index.ts`, wyłącz jej legacy JWT verification
   (funkcja sama sprawdza podpisany token Telegrama), a następnie dodaj sekrety
   `TELEGRAM_CLIENT_ID` i `TELEGRAM_CLIENT_SECRET`. Sekret klienta nie trafia do strony.
   Funkcja ogranicza żądania do `https://kyudo4.github.io`; przy zmianie domeny ustaw
   sekret `APP_ORIGIN` na nowy origin bez ścieżki.
   Utwórz również funkcję `admin-scan` z pliku `supabase/functions/admin-scan/index.ts`.
   Ustaw w niej sekrety `GITHUB_ACTIONS_TOKEN` (fine-grained token GitHub tylko dla tego
   repozytorium, uprawnienie Actions: Read and write), `GITHUB_REPOSITORY` oraz
   `GITHUB_WORKFLOW_ID=scan.yml`. Token GitHub zostaje wyłącznie w Supabase i nie trafia
   do strony. Przycisk ręcznego skanu jest dostępny tylko aktywnemu administratorowi.
   Po wdrożeniu nowych plików ponownie opublikuj funkcję `admin-scan`; przed zastosowaniem
   najnowszej migracji funkcja ma kompatybilny tryb przejściowy.
4. Ustaw adres projektu i anon key w `site/config.js` na podstawie `site/config.example.js`.
5. Ustaw sekrety GitHub Actions: `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`,
   `SUPABASE_ANON_KEY`, `TG_BOT_TOKEN`, `SUPABASE_ACCESS_TOKEN` oraz
   `SUPABASE_PROJECT_REF`. Token Supabase musi mieć dostęp Management API
   `database_read` i `database_write`, ponieważ workflow wykonuje zapytania
   migracyjne po stronie serwera. `SUPABASE_DB_PASSWORD` jest opcjonalnym
    sekretem awaryjnym: workflow użyje go tylko wtedy, gdy token Management API
    nie może wykonać zapytania; runner automatycznie doinstaluje klienta PostgreSQL
    i połączy się przez pooler IPv4 Supabase.
6. Zaloguj się pierwszy raz przez Telegram, odczytaj `telegram_user_id` z
   `public.profiles` i wykonaj `supabase/bootstrap-admin.sql` po jego wpisaniu.
7. Włącz GitHub Pages przez workflow `Publish Flight Radar by Kyudo dashboard`.
8. Włącz workflow `Flight Radar by Kyudo scan`.
9. Reakcje z przycisków Telegrama są odbierane natychmiast przez webhook; workflow
   `Flight Radar Telegram feedback` wykonuje cogodzinny health-check i uruchamia polling
   tylko wtedy, gdy webhook nie jest ustawiony. `Flight Radar Telegram smoke test` służy wyłącznie do ręcznego
   sprawdzenia dostarczenia wiadomości administratorowi.
10. Workflow `Flight Radar retention cleanup` uruchamia cotygodniowe sprzątanie historii
    cen, wygasłych monitorów, starych skanów i zaproszeń.
11. Workflow `Deploy Flight Radar Supabase functions` publikuje zmiany funkcji
   `telegram-auth` i `admin-scan`. W GitHub Secrets muszą być ustawione
   `SUPABASE_ACCESS_TOKEN` oraz `SUPABASE_PROJECT_REF`; bez nich zmiana funkcji
   nie powinna być uznana za wdrożoną.
12. Workflow `Apply Flight Radar Supabase migrations` nakłada nowe migracje audytowe
    przez Management API i zapisuje ich wersje w historii Supabase. Nie odtwarza
    starego schematu skonfigurowanego ręcznie. Gdy token API nie ma wymaganych
    uprawnień, używa opcjonalnego `SUPABASE_DB_PASSWORD` jako bezpiecznego fallbacku.

Do działania skanera potrzebny jest Python 3.11. Lekki odczyt Google działa przez
`fast-flights`, a przy przeniesieniu danych do JavaScript automatycznie uruchamiany
jest jeden współdzielony, headless Chrome (Playwright). Awaryjny odczyt ma osobny
limit i nigdy nie zapętla zapytań po CAPTCHA.
Na GitHub Actions ustawiono `GOOGLE_RENDERED_FIRST=true`: odczyt rozpoczyna się
od renderowanej strony, ponieważ lekki odczyt okresowo otrzymuje tam niepełne
dane Google. Poza tym trybem lekki kolektor pozostaje dostępny. Loty w jedną
stronę wykorzystują jedną listę kart bez przeładowywania jej dla opcjonalnych
linków zakupowych. Wejście `source_probe` sprawdza jedno rzeczywiste wyszukiwanie
bez zapisu w bazie ani wysyłania powiadomień.
Wyniki i ustawienia nie są zapisywane w repozytorium.

## Zachowanie ofert

- panel pokazuje tylko dokładne daty z monitoringu;
- monitor może działać w trybie „w jedną stronę” albo „tam i z powrotem”. W drugim
  trybie można podać osobny zakres dat powrotu; Google dostaje oba odcinki w jednym
  zapytaniu, a system odrzuca powrót wcześniejszy lub tego samego dnia. Czas i liczbę
  przesiadek sprawdza osobno dla wylotu oraz powrotu. Wynik round-trip bez
  potwierdzonych szczegółów powrotu nie przechodzi filtra jakości i nie wywołuje alertu;
- maksymalny czas i liczba przesiadek są sprawdzane przed zapisem dopasowania;
- zakres wylotu oraz — przy podróży tam i z powrotem — zakres powrotu może obejmować
  maksymalnie 14 dni kalendarzowych, aby ograniczyć liczbę zapytań;
- inny termin tej samej trasy i linii jest osobnym dopasowaniem;
- panel pokazuje pokrycie z ostatnich 24 godzin i ostatni wynik każdej kombinacji.
  Po zmianie generacji poprzednie statystyki odrzuceń są zerowane;
- po limicie czasu skan planowy może raz wznowić pracę w ramach pozostałego limitu,
  gdy ukończył co najmniej 5 zadań, co najmniej 90% prób się udało i źródło nie zgłasza blokady.
  Osobna kontrola przy dostawie alertów wykrywa zaległości po 95 minutach lub brak skanu
  przez 8 godzin i próbuje zarezerwować skan. Oba harmonogramy zależą od GitHub Actions;
- ponowny alert tej samej oferty wymaga spadku ceny o próg zapisany przez
  użytkownika (domyślnie 10%);
- Telegram wysyła wszystkie oferty spełniające filtry monitora — rating
  gwiazdkowy jest informacyjny i nie blokuje alertu. Reguły antyduplikatów,
  nowych linii i ponownego alertu po spadku ceny nadal obowiązują;
- wynik z lekkiego odczytu Google oraz artykuł RSS mogą być dostępne po wybraniu
  w panelu również cen niepotwierdzonych. Domyślny widok pokazuje tylko aktualne,
  kompletne wyniki Google. Alert nie wymaga przejścia do ekranu płatności ani
  osobnego linku zakupowego, ale musi mieć potwierdzoną cenę i parametry lotu;
  przy podróży tam i z powrotem wymagane są również szczegóły odcinka powrotnego;
- alert o nowej najniższej cenie jest zawsze włączony i nie jest osobnym
  ustawieniem monitora;
- cena jest zapisywana w historii, a oferta bez potwierdzenia przez 24 godziny
  dostaje status „Cena niepotwierdzona”; panel domyślnie pokazuje tylko ceny aktualne;
- historia ceny zapisuje tylko zmiany, panel pobiera ograniczoną liczbę ostatnich punktów,
  a cotygodniowy workflow usuwa obserwacje starsze niż 30 dni i zostawia stan minimum
  ceny oraz ostatniego alertu potrzebny do blokowania duplikatów;
- reakcje z panelu i Telegrama są agregowane w trwały profil preferencji użytkownika:
  osobno dla linii, trasy, celu, klasy, czasu podróży i relacji ceny do budżetu;
  profil działa również w nowych monitorach i po zmianie dat;
- po upływie tygodnia od daty wylotu sprzątane są szczegóły starych dopasowań,
  ofert i źródłowych reakcji, ale ich zagregowany sygnał pozostaje w profilu;
  usunięcie monitora również nie kasuje wyuczonych preferencji;
- preferowane linie są ustawiane osobno przez użytkownika i wpływają na ocenę,
  a wykluczone linie są odrzucane przed zapisem;
- panel ma dodatkowe lokalne filtrowanie wyników po trasie/linii, klasie,
  minimalnej ocenie oraz sortowanie po cenie, ocenie i świeżości;
- wyszukiwarka ofert rozpoznaje nazwę miasta oraz kod IATA lotniska, np. „Tokio”,
  „HND” albo „NRT”; wyszukiwanie działa przed paginacją, więc nie gubi wyników
  znajdujących się na kolejnych stronach;
- panel pobiera oferty stronami po 40 i pozwala wczytać całą historię;
- zapisanie lub wznowienie zmienionego monitora ustawia jego kolejkę do sprawdzenia
  w najbliższym przebiegu, zamiast czekać na poprzedni termin;
- każda osoba ma własne monitory, dopasowania, feedback i połączenie Telegrama.
- nowa osoba zaczyna z pustą kartą; skaner nie wykonuje żadnych wyszukiwań, dopóki
  użytkownik nie zapisze własnych filtrów.
- pojedynczy monitoring przyjmuje maksymalnie 5 lotnisk wylotu i 5 celów; limit jest
  sprawdzany w panelu, bazie oraz skanerze.
- panel i skaner sprawdzają kody względem globalnej listy IATA wygenerowanej z
  publicznego zbioru OurAirports (`site/airports.json`). Aktualizacja listy:
  `python scripts/generate_airports.py airports.csv site/airports.json`.
- jeden monitoring może obejmować kilka klas jednocześnie, np. Business i First;
  każda klasa dostaje osobne zadania skanera.
- kolejka zachowuje rotację między monitorami i klasami, ale zaczyna od pozycji
  niesprawdzonych lub najdłużej nieodświeżanych. Zadania First są przeplatane
  z pozostałymi klasami proporcjonalnie do ich limitów, aby krótki przebieg
  również je obsłużył. Limit czasu nadal może wymagać kilku przebiegów;
- log skanu pokazuje osobno liczbę zaplanowanych i faktycznie wykonanych zapytań
  oraz bieżący postęp. Testy z ustalonymi datami korzystają ze stałej daty
  odniesienia, żeby upływ czasu nie blokował skanera ani publikacji panelu.
- jeden monitor może mieć maksymalnie 200 kombinacji: liczba lotnisk wylotu
  × liczba celów × liczba terminów × liczba klas. Dla podróży w obie strony
  termin to para dat z powrotem po wylocie. Oba zakresy mają do 14 dni.
  Stare monitory powyżej limitu są wstrzymane, również na zawieszonych
  kontach. Aby wznowić, zawęź filtry, zapisz i kliknij „Wznów”.

## Zasady bezpieczeństwa

- `SUPABASE_SERVICE_ROLE_KEY` i token Telegrama są wyłącznie sekretami workflow;
- `site/config.js` może zawierać tylko publiczny anon key Supabase;
- dane użytkowników chronią polityki RLS;
- nie commituj `site/config.js` ani żadnego pliku `.env`;
- po usunięciu użytkownika jego prywatne dane są kasowane, a miejsce wraca do puli.

## Limit skanera

Scheduler deduplikuje identyczne zapytania użytkowników. Cztery główne przebiegi na dobę
startują od maksymalnie 800 zapytań standardowych i 150 First na przebieg. Pozycje kolejki
są wybierane rotacyjnie między monitorami, żeby jeden użytkownik nie zablokował
pozostałych. W puli standardowej Business, Economy i Premium Economy również
rotują między sobą; nie ma sztywnego limitu Economy, więc niewykorzystane miejsca
przechodzą do klas, które mają zadania. Identyczne zadania są wykonywane tylko raz.
Kolejka jest stronicowana,
więc duża liczba monitorów nie ucina jej po pierwszych 20 000 rekordów.

Skan automatyczny (w tym zegar Supabase) wybiera najwyżej 16 standardowych kombinacji
i 3 First, a przez dobę od blokady wszystkie skany mają limit 8 + 2 First lub niższy.
Limity techniczne workflow 800 + 150 First oraz 400 + 30 First nie znoszą tych ograniczeń.
Przycisk administratora „Uruchom zaległe skany” wymusza tylko oczekujące
pozycje, a „Skanuj z większym limitem” poza okresem wznowienia ma limit 1000 + 200 First.
Po pierwszym 403/409/429/503, CAPTCHA albo nieobsługiwanym ekranie zgody odczyt
zatrzymuje się na 6 godzin. Skan monitorów zaczyna ponownie od maksymalnie 4 kombinacji
standardowych i 1 First. To kombinacje tras, dat i klas, nie liczba pobrań stron.
Dwie kolejne pełne partie na tym samym etapie pozwalają zwiększyć limit o jeden etap
(patrz `RECOVERY_LIMITS`). Co najmniej jedna musi być bez błędów Google. W drugiej
dopuszczamy do 20% błędów odczytu pojedynczych kombinacji, łącznie do 10% obu partii.
Blokada, seria błędów źródła, niepełny zapis lub limit czasu nie pozwalają na awans.
Dotyczy to także ręcznych uruchomień. Etap zapisuje się w `scan_runs.sources.recovery_stage`.

Najpierw wybierane są wymuszone sprawdzenia i pierwszy odczyt nowego lub zmienionego
monitora. W cyklu dziesięciu miejsc planujemy siedem nowych kombinacji, odświeżenie
okazji, ponowienie i zwykłe odświeżenie. Wolne miejsca przejmują inne grupy.
Pozycja w cyklu jest zapamiętywana osobno dla First i pozostałych klas.
Oferty co najmniej 10% poniżej budżetu wracają do kolejki po 3 h. Przy braku dopasowania
ponad 60 dni przed wylotem przerwa wynosi 24 h, 31–60 dni przed wylotem 12 h.
Pozostałe poprawne odczyty wracają po 6 h.
Są to najwcześniejsze terminy, nie gwarantowane godziny wykonania. Panel administratora
szacuje czas obsługi bieżących zaległości na podstawie wykonanej pracy z ostatnich
24 godzin, łącznie z przerwami, bez uwzględnienia przyszłych zadań.

Po zmianie filtrów monitor zapisuje moment rozpoczęcia nowego zakresu. Oferty znalezione
po tej zmianie nie są odrzucane tylko dlatego, że na tej samej trasie i linii istniała
wcześniej oferta w innym dniu za tę samą cenę. Deduplikacja między różnymi dniami nadal
działa w obrębie bieżącego zakresu filtrów.
Opóźnienie między zapytaniami pozostaje włączone. Wartości można zmienić przez
`MAX_STANDARD_QUERIES`, `MAX_FIRST_QUERIES` oraz
`GOOGLE_REQUEST_DELAY_SECONDS`.

Odpowiedź Google `409` jest traktowana jak blokada już przy pierwszym żądaniu.
Przejściowy błąd lekkiego parsera pojedynczej trasy dostaje jedną dodatkową próbę.
Po wyczerpaniu prób samej przeglądarki skaner nie uruchamia już drugiej serii, a pozycja
wraca do kolejki po 1, 3, 6 lub 12 h zależnie od liczby kolejnych błędów.
Udany odczyt zeruje licznik. Każdy kanał RSS ma osobną przerwę 1, 2, 4 lub 8 h.
Po HTTP 429/503 czeka co najmniej 6 h oraz respektuje dłuższe Retry-After.
Fly4Free PL i The Flight Deal pomagają jedynie wybrać trasę do sprawdzenia.
Nagłówek nie tworzy zapytania spoza filtrów i nie potwierdza ceny.
Zapisana blokada Google oznacza ostrzeżenie w Actions i przerwę 6 h.
Chrome korzysta ze zwykłego ekranu zgody, wybiera „Odrzuć wszystko” i czeka na
przekierowanie. Strony /sorry i /travel/flights/unsupported są traktowane
jak ograniczenie dostępu nawet wtedy, gdy serwer zwraca HTTP 200.
Po serii błędów odczytu na trzech różnych trasach lub po sześciu kolejnych
błędach nawet na jednej trasie skaner zachowuje pozostałą kolejkę na następny
przebieg. Rozpoznaje także odmowę pobrania danych lotu po załadowaniu strony HTTP 200.
Po awarii zaczyna od jednej pozycji z kolejki: brak kart po pełnym czasie oczekiwania
kończy próbę bez przeładowania. Czytelny wynik pozwala kontynuować tę samą partię.
Blokada i niedostępność wyników Google są jednym incydentem, z jednym ostrzeżeniem
na Telegramie. Incydent zamykają dopiero dwa kolejne niepuste skany, które poprawnie
ukończyły wszystkie zaplanowane zapytania Google. Skan pusty lub pominięty nie
potwierdza powrotu źródła, a nieudana partia zeruje serię. Błąd bazy lub uruchomienia Chrome
nadal oznacza awarię skanu.
Pod „Sprawdź wyniki konkretnej trasy” można ręcznie otworzyć wyszukiwanie dla
konkretnej daty, kierunku, klasy i powrotu. Link nie potwierdza ceny, nie uruchamia
skanera i nie zmienia kolejki. Przy uzgadnianiu ofert po zmianie filtrów skaner
odzyskuje także pierwsze, niewysłane jeszcze powiadomienia z bieżących dopasowań
bez powtórnego dodawania wiadomości już obecnych w kolejce Telegrama.
Jeżeli część tras przejdzie, przebieg kończy się
statusem `partial`, zapisuje pokrycie kolejki, liczbę błędów i liczbę odłożonych pozycji
oraz kończy workflow poprawnie, ponieważ pozostałe pozycje są bezpiecznie zachowane
do cogodzinnej próby naprawczej. Historia zapisuje trasę, datę powrotu i klasę,
której nie udało się odczytać. Twarda blokada Google nadal zatrzymuje
kolektor natychmiast, żeby nie pogłębiać blokady. Skaner nie ocenia ani nie wysyła
ofert, jeżeli nie może odczytać profilu preferencji użytkownika.

## Źródła dodatkowe i 7-dniowy test

Workflow `free-sources.yml` działa niezależnie od skanera Google. Pierwsze
uruchomienie po migracji 20261219000200 otwiera okno 168 h w bazie.
Raport w Panelu Admina oraz jedna wiadomość po zamknięciu okna przy najbliższym
cyklicznym uruchomieniu Telegram delivery. Pomiar nie resetuje się przy kolejnych
wdrożeniach. Skanowanie dodatkowe pozostaje aktywne. Limity w bazie obowiązują
także przy ręcznym uruchomieniu. Podczas blokady pomijamy SerpApi i Google News.
Po dodaniu sekretu można ponownie uruchomić `Free radar sources`. W bieżącym
oknie 6 h uzupełnione zostaną źródła, którym wcześniej brakowało klucza.
Zakończenie zaplanowanego skanu głównego jest też zapasowym wyzwalaczem
tego samego okna. Ręczna diagnostyka go nie uruchamia. Jeżeli w niezależnym
przebiegu dodano alerty do kolejki, krok wysyłki uruchamia się bez czekania
na osobny harmonogram Telegrama. Odczyt samej wskazówki nie zleca wysyłki.
Po błędzie pierwszego zapytania kalendarzowego dozwolona jest jedna powtórka
w ramach tych samych limitów. Pusty kalendarz nie blokuje weryfikacji cen z Aviasales.

Bez kluczy działają dotychczasowe źródła, dodatkowo osobny odczyt kanałów RSS
i panel podpowiedzi. Opcjonalne sekrety GitHub Actions (nigdy w site/config.js):

- `TRAVELPAYOUTS_TOKEN`: Aviasales **Data API**, nie Live Search. Ceny
  orientacyjne dla Economy, lotniska i daty sprawdzane po obu stronach.
- `SERPAPI_KEY`: wyłącznie dedykowany plan Free bez płatnych kredytów.
  Sprawdzamy konto przed każdym wyszukiwaniem. Maksymalnie 8 na 24 h i 240
  na 31 dni, łącznie dla wszystkich monitorów i ponowień. Dwa z czterech
  okien na dobę mogą pominąć kalendarz, aby od razu sprawdzić cenę z Aviasales.
  Jedno okno rotuje po wszystkich grupach, a jedno uwzględnia błędy Google.
  Pełna weryfikacja terminu to dodatkowe zapytania. Brak danych nie jest
  brakiem lotów. Licznik lokalnych prób nie jest rachunkiem od dostawcy.

Od migracji 20261219000300 co 6 h dodatkowy przebieg sprawdza również
brakujące powiązania zapisanych ofert i powiadomienia, także podczas pauzy.
Ta kontrola nie odpytuje Google i nie zwiększa pokrycia. Kolejka główna
może przeznaczyć 2 z 10 miejsc na dokładne wskazówki i monitory bez wyników
od doby. Wspólne trasy, daty i klasy są pobierane raz; filtry, oceny
i deduplikacja powiadomień pozostają osobne. Diagnostyka odrzuceń i minimum
ceny obejmuje ostatnie raporty z 24 h, nie archiwum cen.

Artykuły i wstępne ceny wygasają po 12 h od odczytu. Nie zmieniają pokrycia
kolejki. Potwierdzone odczyty trasy mogą uruchomić zwykłą wysyłkę.
Google „Monitoruj ceny” wymaga aktywacji na własnym koncie. Opcjonalny
przekaźnik Gmail w Moich monitorach wymaga prywatnego projektu Apps Script
z usługą Gmail API i zakresami z nagłówka pobranego pliku. Filtr na własnej
skrzynce powinien oznaczać wyłącznie nowe maile o lotach etykietą FlightRadar.
Używamy tylko powiadomienia o zmianie, bez kopiowania poczty i bez odczytu ceny.

## Testy lokalne

Uruchom `python -m unittest discover -s tests -v`. GitHub Actions wykonuje ten sam
zestaw oraz osobny kontrakt na prawdziwym PostgreSQL, obejmujący reakcje, zmianę
werdyktu, retencję i zachowanie uczenia po usunięciu monitora.
