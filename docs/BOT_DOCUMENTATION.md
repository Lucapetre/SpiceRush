# Documentația Boților SpiceRush (`spicebot` & `spicesim`)

Acest document explică arhitectura, mecanica matematică și strategiile boților noștri pentru competiția **The Spice Rush** (`pybot/spicebot/`), simulatorul offline cu paritate 1:1 (`pybot/spicesim/`), modelele salvate (`final.json`, `final-sniper.json`, `final-sniper-v2.json`) și operarea în competiție.

---

## 1. Arhitectura sistemului (`pybot/`)

Botul este scris în Python și proiectat pe o arhitectură **deterministă, reactivă la evenimente SSE și rezilientă la erori de rețea**:

- **Buclă principală single-threaded (`Bot.run` în [`bot.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/bot.py#L288-L329))**: toată logica de decizie rulează pe un singur fir de execuție fără lock-uri complicate. Singurul fir secundar este cititorul SSE (`SseClient` din [`sse.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/sse.py)), care pune evenimentele (`tick`, `auction`, `market`, `contracts`, `zone-stats`, `CONNECTED`, `DISCONNECTED`) într-o coadă thread-safe (`queue.Queue`).
- **Izolarea excepțiilor (`Bot._safely`)**: niciun timeout REST sau payload neașteptat nu oprește botul în timpul meciului; erorile sunt logate și reîncercate controlat.
- **Descoperire dinamică a hărții ([`world.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/world.py))**: nimic nu este hardcodat — zonele, populațiile, outpost-urile, apartenențele multiple (1–4 triburi pe outpost), capacitățile de raft și furnizorii sunt reconstruite la runtime din `/game/state`, `/game/map`, `/suppliers` și evenimentele `auction` / `zone-stats`.
- **Sincronizarea ceasului cu serverul (`ClockSync` în [`api.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/api.py#L28-L80))**: menține un interval strict `[low, high]` pentru diferența `server_time - local_time` folosind:
  1. header-ul HTTP `Date` (rezoluție 1 s) la fiecare răspuns;
  2. limita inferioară din momentul deschiderii rundei de licitație (`endsAtEpochMs - roundDurationSeconds`);
  3. RTT-ul măsurat (`api.rtt`) pentru calculul ferestrei sigure la sniping.
- **Sondarea limitei de contracte (`Trader.probe_contract_cap` în [`trader.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/trader.py#L175-L191))**: la începutul fazei `PLAYING`, trimite un contract sondă respins gratuit (HTTP 400) cu durată `100_001` pentru a citi din mesaj exact `dmax` (`limit of N ticks`) și a deduce automat `T` (`playing_ticks`) dacă nu a fost dat explicit.

### Harta modulelor

| Modul | Responsabilitate principală |
|---|---|
| [`spicebot/bot.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/bot.py) | Bucla principală, tranzițiile `LOBBY → AUCTION → PLAYING → FINISHED`, rutarea evenimentelor SSE |
| [`spicebot/auction.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/auction.py) | Evaluarea magazinelor (`store_value`), anti-DNQ, cost de oportunitate (`shaded_cap`), sniping la deadline |
| [`spicebot/trader.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/trader.py) | Observarea vânzărilor, calibrare, optimizarea prețului, contracte, Cancel Trick, gestionarea cozii |
| [`spicebot/model.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/model.py) | Aritmetica exactă a serverului Java (`jround`), `PriceProblem`, `DemandCalibrator`, `contract_refund` |
| [`spicebot/world.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/world.py) | Reprezentarea dinamică a hărții, echipelor, prețurilor publice și furnizorilor |
| [`spicebot/api.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/api.py) | Sesiuni REST keep-alive per thread, retry-uri idempotente, backoff 429, `ClockSync` |
| [`spicebot/config.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/config.py) | Structura `Settings`, încărcarea modelelor `--model`, suprascriere prin CLI flags |
| [`spicesim/`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicesim/) | Simulator offline 1:1 cu serverul (`engine.py`), hărți (`maps.py`), runtime (`runtime.py`), rivali (`opponents.py`), runner (`match.py`) |

---

## 2. Modelele salvate și evoluția performanței

Toate profilele competitive țintesc jocuri standard de **500 tick-uri**, licitație **exclusiv secvențială (`SEQUENTIAL`)**, `max_contract_fraction=0.1` (`dmax=50` tick-uri), 20 echipe și 40 outpost-uri (maxim 2 outpost-uri per echipă).

### Comparație între modelele păstrate

| Model | Descriere | Validare înregistrată | DNQ | Recomandare |
|---|---|---|---|---|
| [`models/final-sniper-v3.json`](../pybot/models/final-sniper-v3.json) | `final-sniper-v2` + `rating_discount=0.998`, `rating_cash_guard=0.5`, `premium_step=1` (derivat din meciurile de antrenament din `logs/`; licitația identică cu `v2`) | Paired vs `v2`, câte 32 de jocuri: contra `field:*` **`+493,322`** (`+28%`), **31–1**, loc mediu 8.6 → 3.1; câmp mixt **`+433,103`** (32–0); câmp standard fără `field:*` (hărți tribal) **`+142,768`** (27–5) | `0` | **Cel mai nou** |
| [`models/final-sniper-v2.json`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/models/final-sniper-v2.json) | `spice-lan-sniper` + `queue_max_wait=3` (derivat din analiza logurilor LAN) | Holdout (12 scenarii paired vs `final-sniper`): **`+35,723`** (`+0.74%`), CI 95% `[+2,034, +76,571]`, scor **9–3–0** | `0` | Recomandat când furnizorii sunt aglomerați |
| [`models/final-sniper.json`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/models/final-sniper.json) | `spice-lan-sniper` — sniping agresiv lângă deadline (`bid_safety_ms=40`, `snipe_lead_ms=120`, `snipe_cap_fraction=0.2`) | Mixed (40 jocuri paired vs baseline): **`+981,039`** (`+23.36%`), CI 95% `[+433,286, +1,614,801]`, **28–12–0**, rank mediu **1.825**; LAN (40 jocuri): **`+434,623`** (`+15.69%`), **22–18–0** | `0` | Model principal de referință & script oficial |
| [`models/final.json`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/models/final.json) | `G19-C15-spice` — licitare clasică în ferestre fără `auction_sniping` (`bid_safety_ms=350`) | Paired (300 jocuri): scor mediu `3,096,109` | `0` | Fallback conservator fără sniping |

### Parametrii cheie ai configurației `final-sniper` / `final-sniper-v2`

| Parametru | Valoare | Rol strategic |
|---|---:|---|
| `base_aggression` | `0.2` | Plafon inițial conservator (20% din valoare) când mai sunt multe magazine |
| `first_store_aggression` | `0.849` | Până la 84.9% din valoare spre finalul licitației dacă încă nu avem magazin |
| `second_store_aggression` | `0.327` | Pentru al doilea magazin plătim cel mult 32.7% din valoare |
| `value_haircut` | `0.4` | Discount sever aplicat valorii în zone disputate (pentru a nu supralicita în războaie de preț) |
| `shade_bids` / `shade_factor` | `true` / `0.594` | Scade din plafon 59.4% din surplusul așteptat al celei mai bune alternative viitoare |
| `reserve_scale` / `min_budget_frac` | `0.3` / `0.3` | Păstrează lichiditate pentru primele contracte de marfă, permițând totuși 30% din cash pentru un al doilea magazin ieftin |
| `auction_sniping` | `true` | Deschidere la `minBid` urmată de un singur contra-bid aproape de închiderea rundei |
| `bid_safety_ms` / `snipe_lead_ms` | `40` / `120` | Margine totală foarte strânsă față de deadline (`safety_s + 120ms + jitter 0..60ms`) |
| `snipe_cap_fraction` | `0.2` | Sare doar cu 20% din diferența rămasă până la `cap` (minim `+1`) la counterbid |
| `preferred_duration` | `20` | Contracte de 20 tick-uri pentru a amortiza penalizarea Cancel Trick (~2.22% cost extra/unitate) |
| `rating_discount` | `0.978` | Factor de actualizare $\gamma = 0.978$ pentru valoarea viitoare a unui punct de rating |
| `premium_step` | `5` | Suprapreț de `+5`/unitate adăugat rapid furnizorului dacă un contract rămâne `QUEUED` |
| `queue_patience` / `queue_max_wait` | `false` / `3` (`v2`) | În `v2`, anulează un contract `QUEUED` neactivat abia după 3 tick-uri de așteptare (față de 2 în `v1`) |
| `rating_cash_guard` | `0` (`v3`: `0.5`) | Cât timp cash-ul liber acoperă mai puțin de atâtea contracte complete de aprovizionare, valoarea ratingului scade proporțional (întâi capital de lucru, apoi rating) |

---

## 3. Strategia în faza de LICITAȚIE (`auction.py`)

Obiectivul în `AUCTION` este dublu: **(1) zero DNQ** (o echipă fără magazin se clasează sub toate echipele calificate) și **(2) achiziția de outpost-uri la preț mic, păstrând capital de lucru pentru faza `PLAYING`**.

### 3.1 Evaluarea economică a unui outpost (`AuctionManager.store_value`)
Pentru fiecare outpost, botul calculează profitul total estimat pe orizontul `max(0, T - 2)` tick-uri:
1. Calculează numărul așteptat de magazine rivale în fiecare trib (`expected_others`), ținând cont de magazinele deja adjudecate, de `scarcity = other_slots / remaining_stores` (`others_fraction = min(1.0, 0.9 * scarcity)`) și de magazinele încă nedescoperite dacă harta nu e completă.
2. Împarte populația fiecărui trib proporțional (`population / (1 + others)`) și optimizează prețul întreg între `cost + 1` și prețul de rezervă `R = k * avg_supplier_price`, limitat la `shelfCapacity`.
3. Dacă zona este disputată (`others > 0.25`), multiplică profitul estimat cu `value_haircut` (`0.4` în sniper).

### 3.2 Anti-DNQ progresiv și regulă de urgență
- Dacă nu deținem niciun magazin și nu conducem în altă rundă deschisă, coeficientul de agresivitate crește neliniar cu progresul licitației:
  $$\alpha = \text{base\_aggression} + (\text{first\_store\_aggression} - \text{base\_aggression}) \cdot \text{progress}^{1.5}$$
- În zona critică (`remaining_after <= max(2, int(0.12 * total))`), `alpha` urcă imediat la cel puțin `first_store_aggression`.
- **Ultima șansă (`remaining_after == 0`)**: dacă nu avem niciun magazin și nu conducem nicăieri, `cap` crește până la `0.9 * budget`, pentru că orice magazin rentabil bate un DNQ.

### 3.3 Cost de oportunitate (`future_threshold`) și Bid Shading (`shaded_cap`)
Botul nu licitează „în vid” pentru magazinul curent, ci îl compară cu ce urmează să apară:
1. `future_threshold(store_id, free_slots, remaining_after)` estimează valoarea celui de-al `slots`-lea cel mai bun magazin rămas în licitație.
2. Dacă magazinul curent este mai slab decât alternativa (`value < threshold`) și nu suntem în urgență:
   - când `scarcity < 1.0` și `value / threshold < skip_ratio`, îl sare complet;
   - altfel reduce agresivitatea quadratic (`alpha *= (value / threshold)^2`).
3. **Bid Shading**: învață din rundele închise raportul median de piață $\rho = \text{median}(\text{closed\_ratios} \cup [0.15])$ și limitează oferta astfel încât să nu plătească mai mult decât diferența față de surplusul alternativei viitoare:
   $$\text{shaded\_cap} = \max\Big(0,\ \text{value} - \text{shade\_factor} \cdot \min\big(1, \tfrac{1}{\text{scarcity}}\big) \cdot (1 - \rho) \cdot \text{alt\_value}\Big)$$

### 3.4 Rezerva de capital (`reserve_for`)
Din cash-ul disponibil se scade `reserve_for(owned + leading + [candidate])` pentru primele contracte de aprovizionare (`units * 1.15 * cheapest_supplier * d_first * 1.05 + 1500` scalat cu `reserve_scale=0.3`), evitând situația în care un bot câștigă magazinul dar rămâne fără bani de marfă la tick 1.

### 3.5 Auction Sniping (`sniper_amount` & `snipe_target_s`)
Când `auction_sniping=true`:
1. **Deschidere tăcută (`minBid`)**: plasează bidul minim (`1`) doar dacă `r.high == 0` și există timp suficient pentru expirarea cooldown-ului înainte de fereastra de snipe (`time_left > snipe_target_s + cooldown + rtt + 0.05s`). Nu reîncearcă și nu escaladează devreme ca să nu își dezvăluie plafonul și să nu blocheze cooldown-ul.
2. **Timing adaptiv la ceas și rețea**:
   $$\text{safety\_s} = \frac{\text{bid\_safety\_ms}}{1000} + \text{rtt} + \text{clock.uncertainty}$$
   $$\text{snipe\_target\_s} = \text{safety\_s} + \frac{\text{snipe\_lead\_ms} + \text{jitter}}{1000}$$
   unde `jitter` (0–60 ms) este un hash deterministic (`blake2s(team_name:round_id)`) care desincronizează boții proprii identici ca să nu se supraliciteze inutil în aceeași milisecundă.
3. **Contra-bid controlat**: când `time_left <= snipe_target_s`, licitează `r.high + ceil((cap - r.high) * snipe_cap_fraction)` (în `final-sniper`, jump de 20%), păstrând prețul final cât mai jos fără să rateze deadline-ul.

---

## 4. Strategia în faza de COMERȚ (`trader.py` & `model.py`)

În fiecare tick $t$, `Trader.on_tick(t)` parcurge o buclă în 4 pași pentru fiecare magazin (în ordinea descrescătoare a volumului `qu`):

### 4.1 Paritate matematică exactă cu `game-server`
[`model.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/model.py) replică exact aritmetica serverului Java (inclusiv `jround(x) = floor(x + 0.5)` în locul rotunjirii Python):
- Alocarea clienților per zonă: `round(population * rating / sum(ratings))`.
- Cererea dispusă să cumpere la prețul `p`: `round(round(customers * d) * max(0, 1 - p / R))`.
- Evoluția rating-ului din onorarea cererii (`fulfillment_delta`, prag `0.8`, recompensă `0.02`, penalizare stockout `0.05`) + comparația de preț față de media ponderată a rivalilor din zonă (`rating_delta_scale=0.05`).

### 4.2 Observare, calibrare online și inferența rivalilor
1. **Observarea vânzărilor (`observe`)**: din stocul anterior `i_prev`, livrările active și stocul curent `i_now`, calculează exact câte unități s-au vândut (`avail - i_now`) și la ce preț (`store.price_for_tick` corelat cu timestamp-ul tick-ului).
2. **Calibrare bayesiană a cererii (`DemandCalibrator`)**: pe tick-urile necenzurate (`i_now > 0`, deci raftul nu s-a golit), rulează regresie WLS (`sold / customers = a - b * p`) cu regularizare către prior-ul anunțat `(d0, R0)` și mici perturbații de explorare `±2` în prima parte a jocului dacă variația de preț este sub `3`.
3. **Inferența prețului rivalilor (`estimate_rival_price`)**: când `public_prices=false` (cazul implicit al competiției), din variația observată a rating-ului botul scade `fulfillment_delta` și obține reziduul din comparația de preț. Apoi caută prin grid search (`step=0.5`) prețul mediu rival `po` care explică exact acel reziduu, actualizând `b.po_est` cu EMA 0.5!

### 4.3 Optimizarea prețului cu valoarea scontată a rating-ului (`PriceProblem` & `rating_value`)
Botul nu maximizează doar venitul imediat pe tick-ul $t$, ci funcția obiectiv:
$$J(p) = \text{money}(p) + V_{\text{rating}} \cdot \Delta r_{\text{clamped}}(p)$$
unde:
- dacă stocul disponibil pe tick-ul următor este `0`, setează imediat **`BLOCK_PRICE = 1_000_000`** (`willing = 0` → evită complet penalizarea de stockout `-0.04` la rating!);
- unitățile rămase nevândute sunt evaluate la `leftover_value` (costul următorului contract sau valoarea de lichidare/clearing spre finalul jocului);
- valoarea marginală a unui punct de rating (`rating_value`) calculează exact câți clienți suplimentari aduce `+1.0` rating în fiecare zonă disputată ($\sum \frac{\text{pop} \cdot \text{others}}{(r + \text{others})^2}$), multiplicat cu marja unitară și anuitatea geometrică pe tick-urile rămase ($\sum_{k=1}^{\text{rem}} \gamma^k$ cu $\gamma = 0.978$).

### 4.4 Contracte cu furnizorii & „Cancel Trick” (`contract_plan`)
Mecanica serverului percepe plata integrală în avans pentru toate cele $D$ tick-uri ale contractului la momentul `submitContract` (`cost = q * offeredPrice * D`), însă prima activare are loc la tick-ul următor, producând doar $D - 1$ livrări dacă expiră normal.

Botul exploatează calculul de refund al serverului (`ContractRefundCalculator`):
- **Cancel Trick**: la final de tick `t = end_tick - 1` (înaintea ultimei livrări `end_tick`, când au fost livrate deja `D - 2` tranșe și mai rămân 2 tick-uri neconsumate în calculul `remaining = duration - (t - start)`), verifică exact dacă refund-ul obținut prin anulare imediată (`refund_now` = 80% din costul celor 2 tick-uri) depășește valoarea economică a ultimei livrări (`gain = problem(with_it) - problem(stock_next)`).
- Astfel, un contract de `D = 20` tick-uri livrează `18` tranșe la un cost net de `20 - 2 × 0.8 = 18.4` tick-uri → factor de cost efectiv **`18.4 / 18 ≈ 1.0222×`** (doar ~2.22% peste prețul spot al furnizorului!), în loc de `20 / 19 ≈ 1.0526×`.
- **Contracte de final de joc**: dacă `end_tick > T`, contractul continuă livrările până la `T`, iar valoarea sa de anulare la `T` rămâne inclusă în `score` (net worth), fără a plăti penalizare de anulare.

### 4.5 Concurența la furnizori și lecția din `v2` (`queue_max_wait=3`)
- `free_capacity` scade un buffer adaptiv (`margin`) bazat pe capacitatea furnizorului, viteza EMA a cererii (`pressure`) și cererile din coadă.
- Dacă un contract rămâne `QUEUED` la un tick după trimitere, `premium[sup_id]` crește cu `premium_step=5` (și scade treptat cu `-1` la fiecare 5 tick-uri fără eșecuri).
- **Îmbunătățirea din `final-sniper-v2.json`**: analiza logurilor reale LAN a arătat că anularea prea rapidă a contractelor `QUEUED` (la `t - submitted >= 2`) arunca penalizarea de 20% pe contracte care s-ar fi activat un tick mai târziu. Creșterea la `queue_max_wait=3` a adus un câștig validat pe holdout de `+35,723` (`9/3/0`).

---

## 5. Simulatorul offline (`spicesim`), validare și ipoteze respinse

- **Paritate 1:1 cu serverul Java**: [`spicesim/engine.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicesim/engine.py) implementează exact logica de licitație secvențială, shopping, rating, contracte și refund din `game-server/`, verificată automat prin testele [`test_sim_parity.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/tests/test_sim_parity.py) pe fișierul de referință `playbot/tests/fixtures/simulation_parity.json`.
- **Evaluare paired strictă**: toate modificările sunt testate pe exact aceleași hărți, seed-uri și poziții de start, măsurând mai întâi `DNQ`, apoi diferența medie de net worth cu interval de încredere bootstrap 95%.
- **Lecția din meciurile de antrenament (`v3`)**: în `logs/` aproape toate echipele țin prețul la 0,42–0,55 R până pe la tickul 300, apoi urcă spre 0,63 R, și termină cu rating 4–5. Echipele cu preț fix ≈0,65 R (ca `v2`) termină cu rating 1–2 și scoruri de 0,75–0,9M. Ratingul împarte clienții zonei, iar efectul de preț nu depinde de volum, deci o diferență de preț susținută mută clienții pe tot restul jocului. Adversarii [`spicesim/fieldbots.py`](../pybot/spicesim/fieldbots.py) (`field:diana|stefan|ladder|penny|fixed`) copiază stilurile de licitație și traseul de preț. Contra lor, `v2` pierde rating de la 3,0 la ~2,0. Cu `rating_discount=0.998` botul ajunge la ~0,51 R la mijlocul jocului și la rating ~3,8. Singur, însă, un `rating_discount` mare duce la faliment în unele jocuri: imediat după licitație, cu cash ~300, botul vindea stocul la prețul 1 pentru rating și nu mai avea bani de contracte. `rating_cash_guard=0.5` scade valoarea ratingului proporțional cât timp cash-ul nu acoperă jumătate dintr-un contract complet de aprovizionare. Rezultat: 0 falimente.
- **Exemplu de ipoteză testată și respinsă riguros (`endgame_harvest_ticks`)**: am implementat opțiunea de a ignora apărarea rating-ului în ultimele $N$ tick-uri pentru a vinde mai scump (`endgame_harvest_ticks` / `endgame_rating_scale` din [`config.py`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/spicebot/config.py#L67-L68)). Benchmark-ul paired împotriva `final-sniper` pe 500 tick-uri a ieșit negativ/neconcludent (pierderea clienților din cauza scăderii de rating costă mai mult decât câștigul pe unitate în ultimele tick-uri), așa că a fost păstrată dezactivată implicit (`0`).

---

## 6. Ghid rapid de rulare la competiție

### Conectarea unui bot pe serverul oficial (cu nume configurabil)
```bash
python3 connect_official.py --server http://SERVER_OFICIAL:8080 --api-key CHEIA_ECHIPEI --name NumeEchipa
```
*(Implicit folosește [`pybot/models/final-sniper.json`](file:///home/alex/Code/hack-2026/SpiceRush/pybot/models/final-sniper.json) și `playing_ticks=500`; cu `--model pybot/models/final-sniper-v2.json` rulează varianta v2).*

### Rulare directă `spicebot` (suprascriere setări anunțate de organizatori)
```bash
cd pybot
python3 -m spicebot --model models/final-sniper-v2.json --server http://SERVER:8080 --api-key CHEIA --playing-ticks 500
```
Setări de verificat cu organizatorii înainte de start: `--playing-ticks`, `--max-contract-fraction`, `--cancel-penalty-percent`, `--demand-per-customer`, `--elasticity-k`, `--expected-teams`.

### Pornirea a 10 boți simultan / Test LAN
- 10 boți pe un server existent: `cd pybot && python3 run_final_bots.py --server http://HOST:8080 --keys-file keys.json`
- Server LAN local 10v10: `python3 lan-server/lan_server.py --port 8080 --team-a-bots 10 --team-b-bots 10` (vezi [`lan-server/README.md`](file:///home/alex/Code/hack-2026/SpiceRush/lan-server/README.md)).
- Teste unitare și paritate: `cd pybot && python3 -m pytest -q tests`.
