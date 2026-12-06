# Schiță de prezentare — Finala Top 7 SpiceRush (2–5 min)

Ghid pregătit pentru pitch-ul de finală, cu **5 slide-uri** scurte și concrete.
- **Varianta scurtă (2.5–3 min):** ~30–35s per slide (omite detaliile secundare de formule din note).
- **Varianta completă (4–5 min):** ritmul recomandat mai jos, lăsând ~30–45s pentru întrebările juriului.

---

## Slide 1 — Introducere & Filosofie (0:00 – 0:30)

### Pe slide
- **Obiectiv:** Agent autonom complet pentru *The Spice Rush* (`LOBBY → AUCTION → PLAYING`).
- **Principiu de design:** Decizii exacte bazate pe regulile economice ale serverului + optimizare pe orizont de 500 tick-uri (`SEQUENTIAL`).
- **Prioritatea #1:** Zero **DNQ** (calificarea cu cel puțin un outpost înaintea optimizării de marjă), urmată de maximizarea **Net Worth**.
- **Arhitectură:** Single-threaded event loop + stream SSE asincron, tolerant la latențe și erori de rețea.

### Ce spui (speaker notes)
> „Salut! Botul nostru pentru Spice Rush a fost construit pornind de la o idee simplă: în loc de euristici ad-hoc, am modelat exact matematica serverului — de la sincronizarea ceasului în milisecunde până la calculul marginal al fiecărui punct de rating. Prioritatea zero a fost să nu terminăm niciodată fără magazin, iar apoi să extragem maximul de profit pe întreg meciul de 500 de tick-uri.”

---

## Slide 2 — Fundația inginerească: Simulator offline cu paritate 1:1 (0:30 – 1:15)

### Pe slide
- **`spicesim` — copie 1:1 a regulilor Java:** aceleași rotunjiri (`Math.round` / `jround`), exact același motor de cerere, rating și refund, verificat prin teste automate de paritate (`test_sim_parity.py`).
- **Evaluare științifică (Paired Testing):** orice idee este testată pe **aceleași hărți și seed-uri** împotriva modelului anterior, cu intervale de încredere 95%.
- **Respingem ipotezele care nu trec testele:** ex. renunțarea la protecția rating-ului în ultimele tick-uri a fost implementată, testată și respinsă pe baza rezultatelor paired.

### Ce spui
> „Înainte să optimizăm strategii, ne-am construit un simulator offline cu paritate 1:1 față de serverul Java, validat pe fixture-urile de paritate. Asta ne-a permis să rulăm zeci de meciuri de 20 de boți în câteva secunde și să folosim evaluare paired: fiecare modificare a rămas doar dacă a bătut modelul curent cu 0 DNQ și îmbunătățire clară. De exemplu, am testat ideea de a sacrifica rating-ul spre final pentru prețuri mai mari, dar testele au arătat că pierdem mai mulți clienți decât câștigăm pe marjă — așa că am dezactivat-o.”

---

## Slide 3 — Faza de Licitație: Anti-DNQ, Bid Shading & Sniping (1:15 – 2:15)

### Pe slide
- **Evaluare economică (`store_value`):** profit estimat pe `T - 2` tick-uri împărțit la concurența așteptată din trib + discount `0.4` (`value_haircut`) în zonele disputate.
- **Anti-DNQ progresiv + lichiditate (`reserve_for`):** agresivitatea crește neliniar spre final dacă nu avem magazin (`0.2 → 0.849`), păstrând în același timp rezerva de cash pentru primele contracte de marfă.
- **Cost de oportunitate (`shaded_cap`):** compare magazinul curent cu topul celor rămase (`future_threshold`) și aplică *bid shading* folosind raportul de piață învățat din rundele închise.
- **Deadline-Aware Sniping (`final-sniper`):**
  - deschidere minimă (`1`) doar dacă expiră cooldown-ul înainte de final;
  - `ClockSync` (header HTTP `Date` + deschiderea rundei + RTT);
  - un singur counterbid controlat (`20%` jump) aproape de deadline (`~120ms + 0..60ms jitter deterministic`).

### Ce spui
> „În licitație, cel mai mare pericol e să plătești prea mult pe un magazin slab sau să rămâi fără bani de marfă la tick 1. Botul evaluează profitul fiecărui outpost raportat la populație și la magazinele rămase, face *bid shading* ca să nu supraliciteze față de alternativele viitoare și își păstrează rezervă pentru stoc. În plus, am introdus un sniper sincronizat cu ceasul serverului și RTT-ul măsurat: stă tăcut până în ultimul moment sigur, cu un mic jitter deterministic ca boții noștri să nu se calce pe picioare, și sare doar cât trebuie.”

---

## Slide 4 — Faza de Comerț: Preț optim, Inferența rivalilor & „Cancel Trick” (2:15 – 3:15)

### Pe slide
- **Optimizare preț + valoare viitoare a rating-ului:** maximizează $\text{bani} + V_{\text{rating}} \cdot \Delta r$ (cu `BLOCK_PRICE = 1,000,000` la stoc 0 ca să evite penalizarea de stockout).
- **Calibrare online & Inferență fără prețuri publice:**
  - regresie WLS bayesiană (`DemandCalibrator`) pe tick-urile necenzurate;
  - când prețurile rivalilor sunt ascunse, **deduce prețul mediu al concurenței din reziduul modificării de rating**.
- **„Cancel Trick” pe contracte:** contractele de 20 tick-uri se plătesc integral la semnare dar livrează 19 tick-uri; anularea exact înaintea ultimei livrări recuperează 80% din cele 2 tick-uri rămase (cost efectiv redus de la `1.053×` la `1.022×`), verificând matematic `refund_now > gain`.
- **Managementul cozii la furnizori:** buffer de capacitate cu `EMA pressure` + escaladare rapidă `+5`/unitate la coadă.

### Ce spui
> „În faza de comerț sunt trei detalii care fac diferența. Primul: când nu avem marfă punem blocaj de preț ca să nu luăm penalizare de stockout. Al doilea: chiar și atunci când prețurile adversarilor nu sunt publice, le estimăm din diferența de rating dintre noi și ei. Al treilea e *Cancel Trick*: pentru că serverul taxează D tick-uri în avans pentru D−1 livrări, pentru contractele de 20 de tick-uri comparăm câștigul ultimei livrări cu refund-ul de 80% la anulare — reducând costul de achiziție la aproape +2.2% peste prețul spot.”

---

## Slide 5 — Iterare din date reale & Rezultate (3:15 – 4:00)

### Pe slide
- **Evoluția `final` → `final-sniper`:**
  - **40 meciuri paired (field mixt):** **`+23.36%`** net worth (`+981,039`, CI 95% `[+433k, +1.61M]`), **28 victorii – 12 înfrângeri**, rank mediu **1.825**, **0 DNQ**.
  - **40 meciuri LAN stress:** **`+15.69%`** (`+434,623`), **0 DNQ**.
- **Analiză forensică pe loguri reale 10 vs 10 → `final-sniper-v2`:**
  - am descoperit din logurile de test cu adversari reali că anularea contractelor `QUEUED` după 2 tick-uri arunca 20% penalizare pe contracte care s-ar fi activat la tick-ul 3;
  - creșterea răbdării la `queue_max_wait=3` a adus **`+35,723`** pe setul holdout (`9–3–0`, **0 DNQ**, CI 95% `[+2k, +76.5k]`).

### Ce spui
> „Introducerea sniper-ului a adus un salt de +23.36% pe simulările mixte, cu un loc mediu de 1.82 și zero DNQ. Apoi, după meciurile live 10 vs 10 în rețea, am analizat logurile și am văzut că pierdeam bani anulând prea devreme contractele din coadă; am ajustat așteptarea la 3 tick-uri în `final-sniper-v2` și am validat un nou câștig statistic pozitiv pe setul de holdout. Mulțumim și suntem gata pentru întrebări!”

---

## Întrebări probabile de la juriu (Q&A Cheat Sheet)

- **„De ce nu folosiți Machine Learning / RL pur pentru decizii?”**
  > Meciul este scurt (licitația se termină în minute, jocul are 500 tick-uri) și ecuațiile pieței sunt cunoscute și deterministe. Un optimizator exact + calibrare bayesiană online converge în 2–3 tick-uri fără supraparametrizare pe un singur seed și rămâne explicabil și ușor de auditat din loguri.
- **„Cum evitați să ratați deadline-ul de licitație pe o rețea încărcată?”**
  > `ClockSync` combină header-ul `Date` cu timestamp-ul de deschidere al rundei și RTT-ul măsurat, lăsând o margine de siguranță peste incertitudinea ceasului. Iar `BidCooldown` e protejat înainte de fereastra de snipe, ca ultimul bid să nu fie blocat de `429`.
- **„Ce se întâmplă dacă harta sau setările oficiale se schimbă față de testele voastre?”**
  > Botul nu are nicio hartă hardcodată — citește totul la runtime din `/game/state`, `/game/map`, `/suppliers` și sondează automat limita de contracte (`probe_contract_cap`). Parametrii de joc se pasează direct prin CLI și suprascriu modelul JSON.
- **„Cum gestionează botul lipsa de marfă la furnizori când toți cer simultan?”**
  > Estimează headroom-ul real cu un buffer EMA (`pressure`) și coada observată; dacă un contract nu se activează la tick-ul următor, crește automat oferta cu `premium_step=5` și așteaptă maxim `3` tick-uri (`v2`) înainte să accepte penalizarea de anulare.
