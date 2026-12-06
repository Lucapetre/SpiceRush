# Ghid pentru prezentare: SpiceRush în 4 faze (6 minute)

Prezentarea: [SpiceRush_prezentare.pptx](SpiceRush_prezentare.pptx), 11 slide-uri. În notițele
fiecărui slide e textul de spus. Ghidul acesta e doar pentru tine, nu apare pe ecran: îți dă
contextul din spatele fiecărui slide, ca să poți răspunde la întrebări.

## Pe scurt

- **Mesajul principal:** am pornit de la un bot cu reguli fixe și am ajuns la unul antrenat pe
  mii de meciuri simulate. La final l-am ajustat după meciuri reale cu altă echipă.
- **Modelul final** este `final-sniper-v2`, fără niciun DNQ în validări:
  - față de modelul de bază, versiunea v1 (`final-sniper`) aduce **+23%** net worth;
  - v2 mai adaugă **+35.723 pe joc** pe scenarii noi.
- **Cronometrare:** ~30–35 s pe slide. Titlul și concluziile sunt mai scurte (15–20 s). Totalul
  e de ~5:40, deci ai ~20 s rezervă pentru pauze.
- **Dacă rămâi fără timp:**
  - la slide-ul 6 (parametrii) spune un singur parametru din fiecare coloană;
  - slide-ul 8 (meciurile 10 vs 10) îl poți face în 20 s.

| # | Slide | Timp | Mesajul de transmis |
|---|---|---|---|
| 1 | Titlu | 0:00–0:15 | patru faze, de la un bot simplu la final-sniper-v2 |
| 2 | Patru faze în patru zile | 0:15–0:45 | regulile jocului pe scurt + harta fazelor |
| 3 | Cum joacă botul | 0:45–1:20 | licitația o dată, apoi aceeași buclă la fiecare tick |
| 4 | Faza 1: bot rudimentar | 1:20–1:50 | întâi să meargă; simulator identic cu serverul |
| 5 | Faza 2: antrenare inițială | 1:50–2:20 | botul devine reglabil; antrenare = comparații pe aceleași meciuri |
| 6 | Parametrii | 2:20–2:55 | ce reglăm: licitație, sniping, comerț |
| 7 | Faza 3: 3 calculatoare | 2:55–3:30 | 8.500+ meciuri, final-sniper +23% |
| 8 | Faza 4: meciuri 10 vs 10 | 3:30–4:05 | simulatorul are doar adversari scriși de noi, așa că am jucat cu oameni reali |
| 9 | Faza 4: ce am găsit în loguri | 4:05–4:40 | contractele anulate prea devreme; `queue_max_wait` 2 → 3 |
| 10 | Faza 4: trei candidați | 4:40–5:15 | final, final-sniper, final-sniper-v2; câștigă v2 |
| 11 | Concluzii | 5:15–5:40 | trei concluzii + modelul final |

---

## Jocul în 30 de secunde (dacă te întreabă cineva)

- **Licitația:** 40 de magazine (outposturi) se vând **pe rând**, câte o rundă de 10 secunde
  pentru fiecare magazin (licitație secvențială).
  - Fiecare echipă poate avea cel mult 2 magazine.
  - Toată lumea începe cu 100.000.
- **Faza de comerț, 500 de tickuri:** cumperi marfă de la furnizori prin contracte, plătite
  integral la semnare, și o vinzi în magazinele tale la prețul ales.
- **Clienții unei zone** se împart între magazine după **rating**.
  - Ratingul crește când onorezi cererea și când vinzi **sub prețul mediu al zonei**.
  - Scade în cazurile opuse.
- **Scorul** este net worth-ul: cash + valoarea stocului + ce poți recupera din contracte.
- **DNQ:** o echipă fără magazin se clasează sub toate celelalte. De aceea evitarea DNQ are
  prioritate față de profit.

---

## Faza 1: bot rudimentar (3–4 decembrie), slide-ul 4

**Ce s-a întâmplat (din git):**

| Commit | Ce conține |
|---|---|
| `init` (3 dec) | proiectul de pornire: serverul de joc Java, manualul |
| `Some bots and other stuff` | primii boți, teste pentru licitație, import de hărți |
| `Bot v4` | `playbot/bot_v4.py` + reluarea strategiilor pe meciuri înregistrate |
| `Bots and 20 player arenas` | `playbot/simulation.py`, hărți aleatoare, arene de 20 de boți, **test de paritate Java** (`OfflineSimulationParityTest`) |
| `Continue bot evolution with seven live 20-player matches` | `bot_evo.py`, generații de boți, 7 meciuri live cu 20 de jucători |
| `include store ids…` / `Use game state storeIds…` | corecturi de API: din ce zone face parte fiecare magazin |

**De ce contează:**

- Simulatorul offline aplică exact regulile serverului Java: aceleași rotunjiri și aceleași
  formule de cerere, rating și refund.
- Un test automat compară rezultatele simulatorului cu cele ale serverului.
- Fără el, nicio antrenare ulterioară n-ar fi avut sens: am fi optimizat pentru alt joc.

**Concluzia fazei:** regulile fixe („oferă X la licitație, pune prețul Y”) nu se adaptează la
hărți și adversari diferiți. Aveam nevoie de un bot care calculează, cu parametri reglabili.

---

## Faza 2: antrenare inițială cu parametri (5 decembrie, dimineața), slide-urile 3, 5 și 6

**Ce s-a întâmplat:**

| Commit | Ce conține |
|---|---|
| `Improve bots` (5 dec, 01:06) | botul nou `pybot/spicebot/` (`auction.py`, `trader.py`, `model.py`, `api.py`, `bot.py`) și simulatorul `pybot/spicesim/` |
| `Fix`, `Train` | `spicesim/evolve.py`: prima buclă de antrenare și primele sesiuni salvate (20 de boți, 40 de magazine) |

**Cum gândește botul (spicebot; rezumat pe slide-ul 3):**

- **La licitație:**
  - estimează profitul fiecărui magazin pe tot jocul, împărțit la concurența din zonă;
  - plătește mult pentru primul magazin, ca să nu ia DNQ, și puțin pentru al doilea;
  - păstrează bani pentru primele contracte de marfă.
- **La fiecare tick de comerț:**
  - caută prețul care maximizează *profitul de azi + valoarea ratingului câștigat sau pierdut*;
  - când nu are marfă, pune un preț-blocaj (1.000.000), ca să nu ia penalizarea pentru cerere
    neonorată.
- **Învață cererea din vânzări:**
  - o regresie pe vânzările observate ajustează curba cererii după 2–3 tickuri;
  - când prețurile rivalilor nu sunt publice, le estimează din cum s-a schimbat propriul rating.
- **„Cancel trick” la contracte:**
  - un contract de D tickuri se plătește integral, dar livrează doar D−1 tranșe;
  - anulat chiar înaintea ultimei livrări, recuperează 80% din ce a mai rămas;
  - efectul: costul real al mărfii scade de la ≈1,053× la ≈1,022× prețul furnizorului.

**Cum se antrenează:**

- Se generează variante de parametri.
- Fiecare variantă joacă **exact aceleași meciuri** (aceeași hartă, același seed, aceleași
  poziții) ca modelul curent. Așa numim „jocuri pereche” (paired).
- O variantă rămâne doar dacă are **0 DNQ** și bate clar modelul curent.

---

## Parametrii (slide-ul 6, descriere completă)

Valorile sunt cele din modelul final, [`pybot/models/final-sniper-v2.json`](../pybot/models/final-sniper-v2.json).
Pe slide apar doar cei 12 marcați cu ★. Ceilalți sunt aici pentru întrebări.

### Licitație

| Parametru | Valoare | Ce face, pe înțeles |
|---|---|---|
| `base_aggression` | 0.2 | cât oferim dintr-un magazin cât timp mai sunt multe de vândut (20% din valoare) |
| ★ `first_store_aggression` | 0.849 | până la 84,9% din valoare spre finalul licitației dacă încă n-avem niciun magazin: protecția anti-DNQ |
| ★ `second_store_aggression` | 0.327 | pentru al doilea magazin plătim cel mult 32,7% din valoare |
| ★ `value_haircut` | 0.4 | reducem valoarea estimată în zonele disputate de mulți rivali |
| `shade_bids` / ★ `shade_factor` | da / 0.594 | nu plătim pe un magazin peste cât ne-ar aduce cel mai bun magazin rămas („cost de oportunitate”) |
| `reserve_scale` | 0.3 | cât cash ținem deoparte pentru primele contracte de marfă |
| `min_budget_frac` | 0.3 | cu un magazin deja câștigat, putem pune până la 30% din cash pe un al doilea |

### Sniping (ofertele de la finalul rundei)

| Parametru | Valoare | Ce face |
|---|---|---|
| ★ `auction_sniping` | da | ofertă minimă la început, apoi o singură ofertă decisivă aproape de închiderea rundei |
| ★ `bid_safety_ms` | 40 | marja de siguranță față de închidere, peste latența rețelei și eroarea de ceas |
| ★ `snipe_lead_ms` | 120 | oferta finală pleacă cu ~120 ms (+0–60 ms aleator) înaintea marjei, adică la ≈0,2 s înainte de final |
| ★ `snipe_cap_fraction` | 0.2 | la oferta finală urcăm cu 20% din diferența până la suma maximă pe care am plăti-o |
| `snipe_window_s` | 3.0 | fereastra de la finalul rundei în care botul e atent la sniping |

### Comerț și contracte

| Parametru | Valoare | Ce face |
|---|---|---|
| ★ `rating_discount` | 0.978 | cât valorează azi un punct de rating câștigat pentru tickurile următoare; 0.978 înseamnă un orizont de ~45 de tickuri |
| ★ `premium_step` | 5 | cât în plus pe unitate oferim furnizorului dacă un contract a rămas la coadă |
| ★ `preferred_duration` | 20 | durata contractelor; cu cancel trick, un contract mai lung e mai ieftin pe unitate |
| ★ `queue_max_wait` | 3 | câte tickuri așteptăm un contract de la coadă înainte să-l anulăm; singura schimbare din v2 (în v1 era 2) |
| `cancel_trick` | da | anularea dinaintea ultimei livrări (vezi faza 2) |
| `safety_stock` | 0 | stoc de rezervă peste vânzările estimate |
| `queue_patience` | nu | modul vechi de așteptare la coadă, înlocuit de `queue_max_wait` |
| `playing_ticks` | 500 | durata jocului; fără ea botul ar evalua magazinele ca pentru 50 de tickuri |

### Regulile jocului, copiate în model

Valorile acestea **nu** se antrenează. Sunt setările serverului, ca botul să calculeze exact ca
serverul: `demand_per_customer` 1.5, `elasticity_k` 3.0, `cancel_penalty_percent` 20,
`max_contract_fraction` 0.1 (un contract durează cel mult 50 de tickuri), `rating_delta_scale`
0.05, ratingul între 0.5 și 5. Dacă organizatorii anunță alte valori, se dau în linia de comandă
(ex. `--elasticity-k 3`).

---

## Faza 3: antrenare intensivă pe 3 calculatoare (5 decembrie, toată ziua), slide-ul 7

**Ce s-a întâmplat:**

| Commit | Ce conține |
|---|---|
| `Remote script`, `Remote script 2` | `spicesim/distributed.py` + `spicesim/worker.py`: un PC coordonator; celelalte PC-uri primesc meciuri prin rețea |
| `Remote validate`, `Remote train 6-7` | sesiuni de antrenare și validare pe mai multe PC-uri (sute de meciuri salvate pe sesiune) |
| `fallback` | `first_store_fallback`: ofertă minimă pe un magazin necontestat când riscăm DNQ, plus `compare_fallback.py`, care îl testează pe 500 de tickuri cu 20 de jucători |
| `Sequential-only auctions…, faster simulator` | simulatorul acceptă doar licitații secvențiale, ca în competiție, și rulează mai repede |
| `Remote compare`, `Train again again`, `Validate new new`, `Train new new new`, `Final training` | iterații de antrenare și validare până la `final-sniper` |

**Cum funcționează distribuirea:**

- PC 1 rulează coordonatorul: generează variante și împarte meciurile.
- PC 2 și PC 3 rulează câte un worker (`--workers 8` = 8 meciuri simultan pe acel PC) și trimit
  rezultatele înapoi.
- Coordonatorul compară variantele pe aceleași meciuri și o păstrează pe cea mai bună.

**Cifre:**

- **Volum:** peste **8.500 de meciuri** salvate în istoricul git, în **18 sesiuni** de
  antrenare și validare.
- **`final-sniper` față de modelul de bază**, 40 de jocuri pereche într-un câmp mixt:
  - **+981.039** net worth pe joc (**+23,4%**);
  - 28 de jocuri câștigate, 12 pierdute;
  - loc mediu 1,8;
  - 0 DNQ.
- **Test de stres LAN, 40 de jocuri:** **+15,7%**.

---

## Faza 4: optimizări finale după meciuri cu altă echipă (5–6 decembrie), slide-urile 8–10

**Ce s-a întâmplat (din git):**

| Commit | Ce conține |
|---|---|
| `Final final`, `Final final final` (5 dec, seara) | serverul LAN: `lan-server/lan_server.py` (serverul de joc pe WiFi) și `lan-server/run_team_bots.py` (pornește cei 10 boți ai noștri) |
| `Code cleanup` | curățenie înainte de testele finale |
| `Final testing, 3 final candidates…` (6 dec, 08:35) | modelul `final-sniper-v2`, cei 3 candidați finali, `connect_official.py` pentru serverul oficial, hărți stricate scoase, documentație |

### Slide-ul 8: meciurile 10 vs 10

- **De ce:** în simulator toți adversarii sunt scriși de noi, deci simularea nu arată cum joacă
  alte echipe.
- **Cum:**
  - un calculator rulează serverul de joc pe WiFi (`lan_server.py`), cu hartă de 40 de magazine,
    500 de tickuri și licitații secvențiale, ca în competiție;
  - noi pornim 10 boți (`run_team_bots.py`), cealaltă echipă își conectează 10 boți de pe
    calculatoarele ei;
  - în total 20 de echipe pe hartă, câte 2 magazine fiecare, exact formatul competiției.
- **Logurile** păstrează fiecare ofertă de la licitație, fiecare contract și prețul fiecărui
  magazin la fiecare tick. Le-am analizat după fiecare meci.

### Slide-ul 9: ce am găsit în loguri

- **Cum funcționează coada la furnizori:**
  - un furnizor are capacitate limitată pe tick;
  - un contract nou stă **la coadă** (QUEUED) până se eliberează loc. E deja plătit, dar nu
    livrează nimic;
  - din coadă se activează întâi ofertele cu prețul cel mai mare. De aceea botul oferă +5 pe
    unitate la contractul următor dacă unul a rămas la coadă (`premium_step`).
- **Problema:**
  - v1 anula un contract de la coadă după 2 tickuri și pierdea penalizarea de 20% din valoarea
    lui;
  - în logurile din meciurile 2 și 3 se vede că majoritatea acestor contracte s-ar fi activat
    chiar la tickul următor.
- **Schimbarea:** `queue_max_wait` 2 → 3. Botul mai așteaptă un tick înainte să renunțe.
- **De ce doar atât:**
  - restul strategiei a fost deja antrenat pe mii de meciuri;
  - o schimbare mică, explicată de loguri, e mai sigură cu o zi înainte de competiție decât o
    reantrenare completă.

### Slide-ul 10: trei candidați, un model final

| Candidat | Ce este | Rezultat |
|---|---|---|
| `final` | fără sniping, licitare clasică (`bid_safety_ms` 350) | scor mediu 3,10M pe 300 de jocuri; plasa de siguranță |
| `final-sniper` (v1) | sniping la finalul rundelor | +23% față de bază (28–12 pe 40 de jocuri), 0 DNQ |
| `final-sniper-v2` | v1 + `queue_max_wait=3` | **+35.723 pe joc** față de v1 pe holdout, 9–3, 0 DNQ |

**Validarea v2 (din `final-sniper-v2.json`):**

- **12 scenarii de reglaj:** +6.803 pe joc (6 mai bune, 4 mai slabe, 2 egale). Diferența e
  prea mică pentru o concluzie sigură.
- **12 scenarii noi (holdout), nefolosite la reglaj:** **+35.723** pe joc (+0,74%):
  - interval de încredere 95%: [+2.034, +76.571], deci câștigul e pozitiv;
  - 9 jocuri mai bune, 3 mai slabe, 0 egale;
  - 0 DNQ.
- **Licitația e identică cu v1:** a câștigat aceleași magazine și a plătit aceleași sume. Tot
  câștigul vine din contracte.

---

## Slide-ul 11: concluzii (de reținut)

1. **Simulatorul e fundația.** Fiind identic cu serverul, a permis mii de meciuri de test.
2. **DNQ întâi, apoi profit.** Orice schimbare a fost testată pe aceleași meciuri ca modelul
   anterior. A rămas doar dacă avea 0 DNQ și câștiga clar.
3. **Meciurile reale arată ce simularea nu vede.** Un singur parametru găsit în loguri a adus
   un câștig confirmat pe scenarii noi.

---

## Întrebări probabile

- **„De ce nu machine learning pur?”**
  - Regulile pieței sunt cunoscute și deterministe.
  - Un optimizator exact plus o calibrare online converg în câteva tickuri și se pot explica din
    loguri.
  - Parametrii de strategie i-am antrenat, dar pe un model matematic al jocului.
- **„Cum știți că o schimbare chiar ajută?”**
  - Folosim jocuri pereche: aceeași hartă, același seed, aceleași poziții; singura diferență e
    modelul.
  - Ne uităm întâi la DNQ, apoi la diferența de net worth și la câte jocuri iese mai bine.
  - Confirmăm pe scenarii noi (holdout), nu doar pe cele folosite la reglaj.
- **„+35.723 e puțin față de +981.039, de ce contează?”**
  - E un câștig pe joc, confirmat statistic, fără niciun risc la licitație (licitația e
    identică).
  - Marile câștiguri veniseră deja din fazele 2–3; în faza 4 am corectat un detaliu pe care
    doar meciurile reale l-au arătat.
- **„Ce faceți dacă organizatorii schimbă setările?”**
  - Botul nu are hărți hardcodate: citește tot de la server la pornire.
  - Setările jocului se pot da din linia de comandă și au prioritate față de model (ex.
    `--playing-ticks 500`).
- **„Ce se întâmplă dacă botul pierde licitația?”**
  - `first_store_aggression` ridică oferta spre finalul licitației dacă n-avem încă niciun
    magazin.
  - Din cauza asta toate validările au 0 DNQ.
- **„Cum rulați botul în competiție?”**
  - `python3 connect_official.py --server … --api-key … --name … --model pybot/models/final-sniper-v2.json`.
  - Detalii în [README.md](../README.md).
