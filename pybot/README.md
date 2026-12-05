# spicebot: bot Python pentru The Spice Rush

Bot autonom care joacă o partidă completă: licitația pentru magazine, apoi
faza de comerț (prețuri, contracte cu furnizorii, rating). Toate regulile și
formulele sunt luate din `docs/GAME_MANUAL.md` și verificate în codul
serverului (`SimulationEngine`, `ContractRefundCalculator`, `GameController`).

## Rulare

```bash
cd pybot
pip install -r requirements.txt          # doar `requests`
python3 -m spicebot --model models/final-sniper.json --server http://HOST:8080 --api-key KEY
```

**Competiția: jocuri de 500 de tickuri, licitații exclusiv secvențiale
(`SEQUENTIAL`).** Simulatorul (`spicesim`), antrenarea și validarea acceptă
doar licitații secvențiale și resping `ZONE_PARALLEL`. Vezi și
[AGENTS.md](../AGENTS.md).

Botul se conectează, așteaptă în LOBBY, joacă licitația și faza PLAYING, apoi
afișează clasamentul final și se oprește (`--persist` îl ține pornit pentru
jocurile următoare).

Modelul recomandat este [models/final-sniper.json](models/final-sniper.json),
varianta **spice-lan-sniper** derivată din G19-C15-spice. Launcher-ul celor
10 boți îl folosește implicit. Politica nouă folosește `auction_sniping=true`,
`bid_safety_ms=40`, `snipe_lead_ms=120` și `snipe_cap_fraction=0.2`.

[models/final.json](models/final.json) este reperul **G19-C15-spice** din
iterația 20 a sesiunii `20261205T162754Z`, cel evaluat în ultima validare.
Profilul păstrează parametrii originali și fixează toate celelalte setări
de joc și strategie folosite la antrenare: **500 de tickuri**, fallback
dezactivat, contracte preferate de 20 de tickuri, stoc de siguranță zero și
`queue_patience=false`. Sesiunea, iterația și fingerprint-ul sunt incluse
în profil. Nu depinde de directoarele simulatorului sau ale sesiunilor.

Opțiunile explicite din comandă au prioritate față de profil. De exemplu,
`--queue-patience` reactivează răbdarea pentru coadă, iar `--no-shade-bids`
dezactivează ofertele umbrite; acestea schimbă strategia evaluată. Fără
`--model`, valorile implicite ale botului rămân cele istorice.
Sunt acceptate și snapshot-uri native `best.json` sau `best-settings.json`;
pentru acestea transmite și `--playing-ticks 500`, deoarece parametrii de
strategie dintr-un snapshot nu includ obligatoriu durata jocului.

În [validarea de 300 de hărți](spicesim/training/validations/20261205T165919Z-paired/summary.json),
acest model a avut zero DNQ și o medie de 3.096.109 net worth. Diferența
față de C09 a fost doar +0,22%, cu interval de încredere care include zero.
Este exportul final solicitat, fără o superioritate demonstrată față de C09.

### Snipe și adversari inspirați din logurile LAN

În [analiza logurilor](spicesim/training/evaluations/20261205-lan-sniping/analysis.json),
toate cele șase supralicitări adversare din meciul indicat au depășit
plafoanele inițiale ale boților noștri. Botul 10 a avut 51 de respingeri,
dintre care 12 pentru cooldown. Ajustarea vitezei trebuie evaluată împreună
cu selecția magazinelor și prețul plătit.

După 156 de jocuri de căutare în două generații, varianta selectată a fost
fixată înaintea celor 80 de hărți noi de validare (160 de jocuri pereche).
Toate jocurile au 500 de tickuri. Rezultatele complete sunt în
[raportul sesiunii](spicesim/training/sessions/20261205T185107Z-sniper/summary.json):

| Adversari, 40 de hărți fiecare | Reper: scor mediu | Sniper: scor mediu | Diferență | DNQ sniper |
|---|---:|---:|---:|---:|
| Componență inspirată din LAN | 2.770.645 | 3.205.268 | +15,69% | 0/40 |
| Componență mixtă existentă | 4.198.985 | 5.180.024 | +23,36% | 0/40 |

Intervalul bootstrap de 95% al diferenței este [-21.083, +880.957] pentru
componența LAN și [+433.286, +1.614.801] pentru cea mixtă. Prima comparație
rămâne statistic neconcludentă; a doua oferă dovezi pozitive. Reperul are
de asemenea zero DNQ în ambele componențe.

În componența LAN, ofertele trimise scad de la 2.731 la 519 (-81%), iar
contraofertele acceptate în ultimele 500 ms cresc de la 5 la 99. Numărul
mediu de magazine câștigate crește de la 1,63 la 1,98. Simulatorul nu
reproduce timpii bazei de date sau congestia HTTP reală.

[Măsurarea locală](spicesim/training/evaluations/20261205-lan-sniping/performance.json)
arată un timp median de 99,7 μs pentru procesarea unui eveniment și
recalcularea plafonului în politica veche, față de 22,6 μs în cea nouă
(4,4×). Această măsurare exclude rețeaua și cererile HTTP.

Politica nouă se activează cu `--auction-sniping`. Deschide la prețul minim,
apoi păstrează cooldown-ul pentru o contraofertă aproape de termen. Fereastra
include RTT-ul, întreaga incertitudine a ceasului și `--bid-safety-ms`;
`--snipe-lead-ms` adaugă o marjă înaintea acestei limite. Un decalaj stabil
de 0–60 ms diferențiază boții identici. `--snipe-cap-fraction` controlează
saltul ca fracție din diferența până la plafonul economic. O valoare de 1
înseamnă salt direct la plafon; nu înseamnă cheltuirea întregului sold.
Limita de magazine și rezerva de aprovizionare se aplică în continuare.

Comportamentul rămâne dezactivat implicit, astfel încât modelele și
fingerprint-urile istorice se păstrează. Evaluarea unui magazin este
reutilizată la actualizările care schimbă doar prețul licitației; se
recalculează când se schimbă metadatele sau se închide o rundă.

Antrenarea specifică folosește 20 de echipe, 40 de magazine, 500 de tickuri,
100.000 cash, runde de 3 și 10 secunde și latențe de 20, 50 și 90 ms:

```bash
python3 -m spicesim.train_sniper --generations 2 --games 12 --validation-games 40 --workers 12
```

Fiecare candidat înlocuiește doar botul testat. Harta, seed-ul, poziția și
adversarii rămân identici în pereche; DNQ are prioritate la selecție.
Parametrii finali sunt fixați înaintea validării pe hărți noi, în două
componențe: zece adversari noi plus nouă controale mixte, apoi 19 adversari
existenți. Scenariile, parametrii, toate meciurile și intervalele bootstrap
de 95% sunt scrise automat într-o sesiune nouă cu sufixul `-sniper`.

[opponents.py](spicesim/opponents.py) oferă specificațiile `rival:patient`,
`rival:late`, `rival:penny`, `rival:pressure` și `rival:fast`. Acestea
aproximează comportamente din loguri: salt târziu, supralicitare cu +1,
presiune mai devreme și adjudecarea magazinelor mai slabe la prețul minim.
Varianta `fast` testează un adversar mai rapid. Sunt adversari de stres,
nu reproduceri ale codului privat al celeilalte echipe.

Analiza și măsurarea timpului local de calcul se pot reproduce separat:

```bash
python3 -m spicesim.analyze_auctions --server-log ../game-server.log --bot-logs logs/final-bots-20261205-202812-et0fq6vh --out auction-analysis.json
python3 -m spicesim.benchmark_auction --out auction-performance.json
```

### Pornirea a 10 boți finali

```bash
python3 run_final_bots.py
```

[run_final_bots.py](run_final_bots.py) cere adresa serverului și 10 chei API
diferite înainte de a porni procesele. Poți introduce câte o cheie la fiecare
prompt sau toate cele 10 separate prin virgule/spații, pe aceeași linie.
Introducerea cheilor este ascunsă. Launcher-ul nu le scrie în fișiere și
nu le transmite în argumentele proceselor vizibile în sistem.

Fiecare proces rulează [modelul sniper](models/final-sniper.json), cu **500 de
tickuri**. Logurile sunt separate, în `logs/final-bots-*/bot-01.log` până
la `bot-10.log`. Păstrează terminalul deschis; **Ctrl+C oprește toți boții**.
Un bot care eșuează nu oprește ceilalți; la final launcher-ul întoarce un
cod de eroare dacă a eșuat vreun bot.

Poți furniza serverul direct și păstra boții pentru jocurile următoare:

```bash
python3 run_final_bots.py --server http://HOST:8080 --persist
```

Pentru chei într-un fișier JSON, în loc de introducere interactivă:

```bash
python3 run_final_bots.py --server http://HOST:8080 --keys-file keys.json
```

Fișierul conține un array cu exact 10 stringuri, de exemplu:

```json
["KEY_01", "KEY_02", "KEY_03", "KEY_04", "KEY_05", "KEY_06", "KEY_07", "KEY_08", "KEY_09", "KEY_10"]
```

Este acceptată și forma `{"keys": ["KEY_01", "... celelalte 9 chei ..."]}`.
Cheile trebuie să fie distincte și nenule. Un fișier invalid oprește
launcher-ul înainte să pornească vreun bot.
Sunt acceptate direct și exporturile LAN cu `teams[].apiKey`, precum
`../lan-server/.state/team-a-keys.json`; nu este necesară conversia lor.

`--log-dir` schimbă directorul părinte al logurilor. Numărul de procese
locale nu modifică numărul de echipe presupus de model; botul citește
participanții din joc. Acest launcher este inclus și în ZIP-ul standalone.

**Setările jocului trebuie cerute organizatorilor.** Valorile implicite sunt
cele din manual. Dacă organizatorii le schimbă, transmite-le botului:

| Flag | Implicit | Ce este |
|---|---|---|
| `--playing-ticks` | dedus | numărul de tickuri de joc. Fără el, botul îl deduce din limita duratei contractelor. |
| `--demand-per-customer` | 1.5 | cererea per client |
| `--elasticity-k` | 3 | R = k × prețul mediu al furnizorilor |
| `--fulfillment-target` / `--fulfillment-reward-scale` / `--stockout-penalty-scale` | 0.8 / 0.02 / 0.05 | rating din onorarea cererii |
| `--rating-delta-scale` | 0.05 | rating din comparația de preț |
| `--cancel-penalty-percent` | 20 | penalizarea la anularea unui contract |
| `--max-contract-fraction` | 0.1 | durata maximă a unui contract, ca fracție din joc |

Flagurile de strategie (`--base-aggression`, `--value-haircut`,
`--bid-safety-ms`, `--safety-stock`, `--no-cancel-trick` etc.) au valori
testate și nu trebuie schimbate de obicei. Valorile implicite păstrează
comportamentul modelelor salvate și al rosterelor de antrenare. Lista
completă: `python3 -m spicebot -h`.

Profilul final setează deja `playing_ticks=500`. Fără profil și fără
`--playing-ticks 500`, botul poate evalua magazinele la licitație ca pentru
un joc de 50 de tickuri.

Testele (formulele serverului, exemplele din manual, optimizatorul de preț):

```bash
cd pybot && python3 -m pytest -q tests
```

## Planul de joc

Scorul final este cash + stoc × cel mai ieftin preț de furnizor + valoarea de
rambursare a contractelor active. O echipă fără magazin este DNQ. Prin urmare
botul urmărește trei lucruri, în ordinea asta:

1. să câștige cel puțin un magazin (evită DNQ);
2. să nu plătească la licitație mai mult decât aduce magazinul;
3. să maximizeze profitul din comerț pe fiecare tick.

### 1. Licitația (`auction.py`)

- **Valoarea unui magazin** este profitul pe tick estimat × (T − 2) tickuri.
  Profitul vine din zonele magazinului: populație, numărul estimat de
  magazine concurente, raftul și costul unitar real al mărfii (cu trucul de
  anulare inclus). Când zona e disputată, valoarea primește o reducere
  (`--value-haircut`).
- **Plafonul de ofertă** este agresivitate × valoare. Prima victorie
  contează cel mai mult, de aceea agresivitatea pornește de la
  `--base-aggression` și urcă spre `--first-store-aggression` cât timp
  botul nu are încă un magazin. Pentru al doilea magazin e
  `--second-store-aggression`. Din buget se scad ofertele în care conducem
  deja și o rezervă de capital de lucru pentru primele contracte, înmulțită
  cu `--reserve-scale` (0.3 e mai bun la 500 de tickuri; sub 0.2 botul
  rămâne fără bani de marfă).
- **Selectivitate.** Plafonul unui magazin mai slab decât cel tipic care va
  mai apărea scade cu pătratul raportului dintre ele. Cu `--shade-bids`,
  oferta nu trece de profitul în plus față de acel magazin. Sub
  `--skip-ratio` (implicit 0.9) botul sare complet peste magazin. Cu
  `--skip-ratio 0` nu mai sare: când toți boții sar peste aceleași
  magazine, se bat pe cele bune, iar cei care pierd rămân cu un singur
  magazin sau fără niciunul (DNQ).
- **Evitarea DNQ.** Dacă botul nu are încă magazin și au mai rămas puține
  runde, agresivitatea crește. În ultima șansă oferă până la 90% din buget.
- **Execuție.** Ceasul se sincronizează după headerul `Date` și ora
  evenimentelor. Ofertele respectă pauza de 500 ms dintre încercări și nu
  pleacă dacă nu mai ajung înainte de termen (marjă = siguranță + RTT +
  incertitudinea ceasului). Botul începe jos și urcă în pași care cresc
  spre final (snipe), conform timpului rămas. Erorile `BID_TOO_LOW`,
  `ALREADY_LEADING` și `STORE_LIMIT` sunt tratate.
- Imediat după o victorie, prețul magazinului devine 1.000.000 (blocat), ca
  să nu existe penalizare de stockout cât raftul e gol.

### 2. Comerțul, pe fiecare tick (`trader.py`, `model.py`)

**Prețul.** Pentru fiecare magazin botul caută prețul întreg care maximizează:

> încasări + valoarea stocului rămas + valoarea schimbării de rating

- Cererea se calculează exact ca pe server, cu rotunjirea din Java:
  `clienți = round(P·r/Σr)`, `cerere = round(round(clienți·d)·max(0, 1 − p/R))`.
- **Stocul rămas** valorează cât ar costa să-l cumperi din nou. La final,
  valorează prețul celui mai ieftin furnizor (așa se punctează) sau prețul
  de lichidare.
- **Ratingul** valorează marjă × câți clienți în plus aduce +1 rating ×
  tickurile rămase, actualizat. Optimizatorul include atât termenul de
  onorare a cererii, cât și comparația cu prețul rivalilor.
- Fără stoc, prețul se blochează (1.000.000): zero cerere înseamnă zero
  penalizare.

**Învățare online.** Parametrii cererii (d, R) se recalibrează din vânzările
observate, prin regresie pe tickurile în care raftul nu s-a golit. Panta e
trasă spre valoarea anunțată când datele sunt puține. Prețul se variază
ușor (±2) ca să se poată măsura panta. Prețul rivalilor se deduce din cum
s-a schimbat ratingul nostru, sau se citește direct dacă prețurile sunt
publice.

**Aprovizionarea.**

- La primul tick botul trimite o cerere cu durată imposibilă (respinsă cu
  400, fără cost) și află din mesaj durata maximă permisă a contractelor.
- Cantitatea comandată acoperă cererea optimă, minus ce e deja pe drum, plus
  un stoc de siguranță. E limitată de raft, ca să nu se piardă marfă la
  livrare.
- Furnizorii se aleg după costul unitar real. Capacitatea liberă ține cont
  de presiunea celorlalte echipe și, dacă serverul o publică, de cererea
  aflată în coadă. Contractele în coadă se activează în ordinea prețului
  oferit, deci după o activare ratată botul oferă o primă mică, apoi o
  reduce treptat. Contractele blocate în `QUEUED` se anulează.
- **Trucul de anulare.** Un contract de D tickuri livrează la s+2…s+D și se
  plătește integral la semnare. Dacă îl anulezi chiar înainte de ultima
  livrare, primești înapoi 80% din costul celor 2 tickuri rămase. Costul
  unitar scade de la D/(D−1)·p la (D−1.6)/(D−2)·p. Exemplu pentru D = 12:
  1,04·p în loc de 1,09·p. Botul aplică trucul doar când rambursarea
  valorează mai mult decât marfa pe care ar mai primi-o. Contractele au
  durata maximă permisă, până la `--preferred-duration` (implicit 12). Un D
  mai mare face trucul mai ieftin pe unitate: la 500 de tickuri limita e 50,
  iar `--preferred-duration 50` e mai bun.
- **Finalul jocului.** Contractele care trec de ultimul tick se punctează la
  valoarea de rambursare, ceea ce e echivalent cu trucul. Botul nu mai
  comandă marfă pe care nu o poate vinde și coboară prețul ca să golească
  stocul, cât timp asta valorează mai mult decât punctajul pe care îl
  primește stocul rămas.

## Arhitectură

| Fișier | Rol |
|---|---|
| `bot.py` | bucla principală, fazele jocului, rutarea evenimentelor SSE |
| `auction.py` | evaluarea magazinelor, plafoanele și plasarea ofertelor |
| `trader.py` | pe tick: observare, calibrare, preț, contracte, anulări |
| `model.py` | formulele serverului, optimizatorul de preț, calibrarea cererii |
| `world.py` | harta, magazinele, zonele și furnizorii, descoperite la rulare |
| `api.py` / `sse.py` | client REST cu reîncercări și sincronizarea ceasului; flux SSE cu reconectare |
| `config.py` | setări și flaguri din linia de comandă |

Nimic nu e scris de mână pentru o anumită hartă: zonele, magazinele,
furnizorii și durata maximă a contractelor se descoperă în timpul jocului.

## Rezultate pe serverul local

| Meci | Echipe | Rezultat |
|---|---|---|
| m1 | 1 spicebot + 3 boți simpli | spicebot 377.811. Boții simpli: 91.959, iar doi au fost DNQ (100.000). |
| t2 | 6 spicebot + 14 boți simpli, 50 tickuri | Toate cele 6 instanțe au câștigat câte 2 magazine și au terminat pe primele 6 locuri (198k–296k). Boții simpli: în mare parte DNQ, cel mai bun 60.090. |
| t3 | 2 spicebot + 4 boți simpli, 30 tickuri | 219.578 și 211.222. Boții simpli: toți DNQ. |

Toate echipele pornesc cu 100.000.

## Antrenare evolutivă cu 20 de boți

Simulatorul rulează întreaga populație pe 10–400 de hărți noi pe iterație,
fiecare cu exact 40 de outposturi și licitații exclusiv **secvențiale**.
Implicit sunt 16 strategii competitive și
4 adversari intenționat slabi: unul nu licitează, unul cheltuie tot bugetul
pe un outpost și nu mai tranzacționează, iar doi iau decizii aleatoare.

```bash
cd pybot
python3 -m spicesim.evolve --iterations 3 --games 16 --tick-list 500 --workers 8
```

`--starting-cash 100000` fixează bugetul inițial al fiecărei echipe; aceasta
este valoarea implicită. Pentru antrenare pe mai multe bugete folosește
`--starting-cash 50000,100000,200000`. Valorile sunt repartizate echilibrat
și amestecate reproductibil între meciurile fiecărei iterații. Toate cele
20 de echipe dintr-un meci pornesc cu aceeași sumă. Numărul de meciuri
rămâne `--games`, împărțit între aceste valori, și trebuie să permită cel
puțin un meci pentru fiecare sumă.

Starting cash este o condiție a jocului, nu un parametru al genomului.
Botul citește soldul real din API și își limitează ofertele și contractele
după banii disponibili, politica rezervei pentru marfă și `maxBid` al
serverului. Un buget inițial mai mare nu mărește automat `maxBid`.

Antrenarea pentru competiție folosește exclusiv **500 de tickuri**.
`--weak-bots` admite cel mult 5 adversari intenționat slabi.
Selecția penalizează DNQ în două moduri: un meci fără outpost contribuie cu
**zero fitness**, iar **mai puține DNQ au prioritate față de orice câștig
de net worth**. La același număr de DNQ se maximizează fitness-ul mediu.
`net_worth` păstrează averea reală din joc; `fitness` este valoarea folosită
în selecție, cu zero pentru meciurile DNQ.

Cei mai buni patru și controalele fixe sunt păstrați în toate iterațiile.
Locurile rămase primesc mutații și încrucișări. În roster, `training_control`
păstrează un model fix, iar `training_seed` îi dă prioritate doar la start.

Fiecare sesiune creează un director nou în `spicesim/training/sessions/`.
Acesta conține configurația sesiunii și hash-urile surselor, hărțile,
modelele și componența fiecărei iterații, rezultatul fiecărui meci,
progresul și clasamentele. `best.json` descrie câștigătorul ultimei iterații;
`best-genome.json` sau `best-settings.json` conține parametrii lui, în
funcție de familia strategiei. Sesiunile anterioare nu sunt suprascrise.
`by-starting-cash.json` și `by_starting_cash` din rezumat arată clasamentele
și comparațiile fallback separat pentru fiecare buget.

## Antrenare pe mai multe PC-uri

Toate PC-urile trebuie să aibă același cod și aceeași versiune Python
major.minor (de exemplu 3.14), cu dependențele din `requirements.txt`
instalate. Comenzile următoare se rulează din `pybot`, folosind mediul
virtual al fiecărui PC. Sunt acceptate Linux, macOS și Windows; procesele
de simulare folosesc `spawn`. Diferențele de terminatori LF/CRLF sunt acceptate.

Setup-ul de reluare folosește [roster.json](spicesim/training/roster.json):
20 de boți, 40 de outposturi, 4 boți slabi, 20 de iterații a câte 100 de
meciuri și 500 de tickuri pe meci, cu bugete de 50k, 100k și 200k.
Părinții prioritari sunt acum cei doi finaliști din sesiunea
`20261205T150835Z`, cu parametrii exacți testați în
[validarea pereche](spicesim/training/validations/20261205T155054Z-paired/summary.json):

- `seed-validated-G19-C09-spice`: cel mai mare net worth mediu observat,
  3.245.314, +8,63% față de baseline, zero DNQ în 300 de hărți;
- `seed-validated-G20-C12-spice`: 3.178.447, +6,39%, zero DNQ în 300 de hărți,
  cel mai mare net worth mediu observat la 50k și 100k.

Ambele modele păstrează fallback-ul **dezactivat**. Sunt părinți pentru
căutare, cu `training_seed: true`; supraviețuirea lor ulterioară depinde
de clasament. Avantajul nominal al lui G19-C09 are un interval de 95%
pozitiv față de baseline, fără ajustare pentru comparații multiple;
diferența față de ceilalți finaliști rămâne neconcludentă. Validarea nu
justifică activarea automată a fallback-ului pentru acești doi părinți.

Populația include și cei patru finaliști anteriori din sesiunea
`20261205T141225Z`, cu fallback activat:

- `seed-latest-G10-C10-spice`;
- `seed-latest-G10-C16-spice`;
- `seed-latest-G10-C15-spice`;
- `seed-latest-G08-C11-spice`.

Include și variantele fără fallback `seed-latest-base-G10-C15-spice` și
`seed-latest-base-G10-C16-spice`, cele patru modele anterioare `seed-guard-*`,
plus `seed-tuned500` și `seed-tuned500-guard`.
Ultimele două includ recomandările colegului: `skip_ratio=0`,
`reserve_scale=0.3`, `preferred_duration=50`, cu/fără fallback.
Alături de ele sunt controalele `spice-sniper2` și `evo-G10-06` și cei
patru boți slabi. În total: **16 strategii competitive + 4 boți slabi**.

Prefixul `seed-` identifică modelele importate și evită coliziuni cu numele
copiilor generați în noua sesiune. Intrările cu `training_seed: true` au
prioritate la formarea populației, alături de controalele `spice-sniper2`
și `evo-G10-06`. Sunt patru controale fixe: cele două controale vechi și
perechea `seed-latest-base-G10-C15-spice` / `seed-latest-G10-C15-spice`.
Baseline-ul fără fallback rămâne referința fixă folosită la ultima validare;
perechea sa cu fallback este păstrată pentru monitorizare pe toată durata
trainingului.
Fiecare iterație salvează `fallback-comparison.json`, cu diferențe de net
worth și numărul de DNQ. Aceasta este monitorizare în același meci;
comanda `compare_fallback` de mai jos face verificarea izolată A/B.

Toate licitațiile sunt **secvențiale**, automat, fără un flag suplimentar.
Mai mulți workeri pot rula meciuri diferite simultan.

Pe PC-ul principal pornește coordonatorul cu 12 procese locale. Seed-ul nou
folosește alte hărți decât cele din trainingul și validările salvate:

```bash
python -m spicesim.evolve --listen 0.0.0.0:8765 --token TOKEN_COMUN --workers 12 --iterations 20 --games 100 --tick-list 500 --starting-cash 50000,100000,200000 --seed 20261213
```

Pe fiecare PC suplimentar pornește un lucrător, înlocuind IP-ul cu adresa
LAN a coordonatorului:

```bash
python -m spicesim.worker --coordinator http://192.168.1.10:8765 --token TOKEN_COMUN --workers 8 --name pc-2
```

Actualizează codul și repornește workerii pe toate PC-urile înainte de
reluare. Fiecare pornire a coordonatorului creează o sesiune nouă. La pornire
afișează `auctions SEQUENTIAL` și lista `Starting models`, în care trebuie
să apară noii părinți `seed-validated-G19-C09-spice` și
`seed-validated-G20-C12-spice`, finaliștii `seed-latest-*`, modelele
`seed-guard-*` și cele două variante `seed-tuned500*`. În configurația sesiunii
și a fiecărui meci, `auction_strategy` este `SEQUENTIAL`.

O sesiune deja pornită are populația fixată în memorie și în snapshot-uri.
Pentru includerea finaliștilor oprește coordonatorul și workerii cu Ctrl+C,
actualizează codul pe toate PC-urile, apoi pornește din nou aceleași comenzi.

`--workers` este numărul de meciuri simultane pe PC-ul respectiv. Pe
coordonator, `--workers 0` rezervă tot calculul pentru PC-urile suplimentare.
`--games` admite 10–400 de meciuri pe iterație; valoarea implicită rămâne 16.
Toate PC-urile folosesc aceeași coadă: un proces liber preia imediat
următorul meci disponibil, indiferent câte meciuri au terminat celelalte PC-uri.
Tokenul trebuie să coincidă; poate fi transmis și prin variabila de mediu
`SPICERUSH_TRAINING_TOKEN`, fără argumentul `--token`.

Coordonatorul trimite harta, seed-ul și parametrii întregii populații.
Lucrătorii nu au nevoie de directoare partajate sau de serverul Spring Boot.
Fiecare proces simulează local întregul meci cu 20 de boți și 40 de outposturi.
Coordonatorul colectează rezultatele și trece la generația următoare după
terminarea tuturor meciurilor. Progresul include lucrătorii și reîncercările.

Când coada este goală, un PC liber poate ajuta alt PC cu un meci început
de cel puțin `--assist-after` secunde (implicit 30). Sunt permise cel mult
două copii simultane și o singură copie ajutătoare pe încercare. Primul
rezultat valid este acceptat, iar cealaltă copie este oprită la următoarea
confirmare de activitate (la cel mult 5 secunde, cât timp conexiunea funcționează).
Această copie nu consumă o reîncercare suplimentară. Folosește
`--assist-after 0` pentru ajutor imediat sau `--assist-after -1` pentru
a limita distribuirea la meciuri din coadă și atribuiri expirate.

Lucrătorii confirmă periodic că sunt activi. După expirarea unei atribuiri
(`--lease-seconds`, implicit 90), meciul poate fi preluat de alt PC.
Rezultatele întârziate sau duplicate nu suprascriu rezultatul acceptat.
După `--max-attempts` încercări (implicit 3), un meci eșuat oprește selecția;
o încercare care are două copii eșuează doar dacă ambele copii eșuează.
Rezultatele parțiale sunt păstrate. `--worker-timeout` limitează așteptarea
fără contact de la niciun lucrător; implicit este 0, adică așteptare nelimitată,
astfel încât sesiunea poate continua când PC-urile revin online.

Lucrătorii se reconectează automat, cu pauze între încercări de cel mult
5 secunde. Implicit, `--connect-timeout 0` continuă încercările până când
coordonatorul revine sau lucrătorul este oprit. O valoare pozitivă păstrează
opțiunea de ieșire după acel număr de secunde offline. Rezultatele deja
calculate sunt păstrate în memorie și retrimise dacă atribuirea mai este
valabilă; atribuiri expirate sau câștigate de alt PC sunt abandonate.
Dacă înregistrarea nu mai există, lucrătorul se înregistrează din nou automat.
Tokenurile greșite și versiunile de cod incompatibile rămân erori explicite.

Transportul HTTP este destinat unui LAN de încredere; permite portul TCP
8765 pe coordonator. Pentru acces din afara LAN folosește un tunel SSH.
Coordonatorul trebuie să rămână pornit pe durata sesiunii. La terminare,
lucrătorii conectați se opresc. Un lucrător deconectat continuă implicit
să aștepte reconectarea. Actualizează codul și repornește toate PC-urile
împreună înainte de o sesiune nouă; protocolul și hash-urile surselor trebuie
să coincidă.

## Validare pe hărți noi, cu mai multe PC-uri

Validarea păstrează parametrii fixați pe toată durata evaluării. Implicit,
`spicesim.validate` ia primii 4 finaliști din ultima iterație, păstrează cele
două controale și completează până la 16 strategii cu cei mai bine clasați
adversari din prima iterație. Adaugă cei 4 boți slabi originali: în sesiunea
de mai jos sunt **4 finaliști noi + 12 boți vechi + 4 boți slabi**, pe hărți
cu 40 de outposturi. Parametrii sunt citiți din snapshot-urile sesiunii,
chiar dacă modelele curente sau componența de training s-au schimbat.

Pe coordonator, din `pybot`:

```bash
python -m spicesim.validate --session spicesim/training/sessions/20261205T105651Z --games 200 --seed 20261206 --listen 0.0.0.0:8765 --token TOKEN_COMUN --workers 12
```

Pe fiecare PC suplimentar, comanda este aceeași ca la training:

```bash
python -m spicesim.worker --coordinator http://IP_COORDONATOR:8765 --token TOKEN_COMUN --workers 8 --name pc-2
```

Actualizează codul pe toate PC-urile înainte de pornire. Numărul de workeri,
reconectarea și ajutorul între PC-uri funcționează ca la training. Pentru
calcul exclusiv remote folosește `--workers 0` pe coordonator. Fără
`--listen`, evaluarea rulează local cu numărul de procese din `--workers`.

`--games` admite 10–1000 de meciuri, implicit 200, într-o singură evaluare
cu populația fixă și licitații exclusiv **secvențiale**. Duratele jocurilor
sunt preluate din training (500 de tickuri în exemplu); `--tick-list` le
poate suprascrie. Toate hărțile din
sesiunea de training sunt excluse explicit. Același seed reproduce
scenariile pentru aceeași sesiune și configurație.
Validarea moștenește bugetele inițiale ale sesiunii; le poți suprascrie cu
`--starting-cash`. Raportul separă rezultatele și după `starting_balance`.

Pentru evaluare cu **întreaga populație finală originală**, folosește
`--field final` în locul amestecului implicit `--field mixed`. Rezultatele
celor două componențe se interpretează separat: adversarii schimbă
profitabilitatea. `--finalists N` schimbă numărul de finaliști urmăriți
(implicit 4); în componența mixtă schimbă și numărul de locuri pentru boții vechi.

Rezultatele ajung într-un director nou din `spicesim/training/validations/`:
`summary.json`, progres, configurație, componență fixă, hărți și fiecare
meci. Sesiunea de training nu este modificată. Raportul include:

- net worth mediu, victorii, loc mediu și descalificări pentru fiecare bot;
- comparații pe aceleași meciuri între finaliști și controale, plus între
  câștigătorul trainingului și ceilalți finaliști;
- intervale bootstrap de 95% pentru diferența medie de net worth;
- rezultate separate după vizibilitatea prețurilor; grupa de licitații este `SEQUENTIAL`.

`primary_candidate` este câștigătorul trainingului, fixat înainte de
evaluare. În comparațiile lui, `positive` înseamnă că întregul interval
este peste zero; `inconclusive` înseamnă că mai sunt compatibile cu datele
și un avantaj, și lipsa lui. Verifică și DNQ. Intervalele nu sunt ajustate
pentru comparații multiple;
comparațiile secundare și grupele mici trebuie privite ca exploratorii.
Nu regla parametrii după aceste hărți și apoi să le tratezi ca validare
independentă; pentru următoarea confirmare folosește un seed nou.

Sesiunile generate înainte de această corecție includeau aleator aproximativ
25% licitații `ZONE_PARALLEL`. Aceste meciuri nu corespund configurației
jocului; pentru rapoartele vechi folosește grupa
`groups.auction_strategy.SEQUENTIAL`, care păstrează statisticile și
comparațiile doar pentru meciurile secvențiale.

## Validare izolată a finaliștilor

`python -m spicesim.validate --paired` compară strategii complete în același
loc dintr-un câmp mixt. Păstrează cei 20 de boți din prima iterație, inclusiv
câștigătorii vechi și cei 4 adversari slabi. Pentru fiecare hartă rulează
baseline-ul, apoi înlocuiește doar strategia botului testat cu fiecare
finalist. Numele echipelor, ordinea, locurile, harta, seed-ul și bugetul sunt
identice în meciurile unei perechi. Nu activează automat fallback-ul.

Din `pybot`, pe coordonator:

```bash
python -m spicesim.validate --paired --session spicesim/training/sessions/20261205T162754Z --baseline seed-validated-G19-C09-spice --finalists 1 --games 300 --starting-cash 50000,100000,200000 --seed 20261215 --listen 0.0.0.0:8765 --token TOKEN_COMUN --workers 12
```

Aceasta înseamnă **300 de hărți × 2 = 600 de meciuri**, cu 100 de hărți
pentru fiecare buget, întotdeauna 500 de tickuri și licitații secvențiale.
`--games` admite 10–1000 de hărți; `--finalists` este implicit 4. Fără
`--baseline`, referința este câștigătorul primei iterații. Bugetele sunt
moștenite din sesiune dacă omiți `--starting-cash`. Sunt excluse toate
hărțile din sesiunile de training salvate local. Cu cei 4 finaliști
impliciți, fiecare hartă produce 5 meciuri. Comanda veche
`python -m validate_paired` rămâne un wrapper de compatibilitate pentru
același validator și același parser de argumente.

Pe fiecare PC suplimentar:

```bash
python -m spicesim.worker --coordinator http://IP_COORDONATOR:8765 --token TOKEN_COMUN --workers 8 --name pc-2
```

După consolidarea validatorului și adăugarea încărcării modelelor,
actualizează codul pe toate PC-urile înainte de un nou training sau o nouă
validare: hash-urile surselor au fost schimbate de refactorizare.
Fără `--listen`, rulează local. Rezultatele se salvează într-un
director nou `spicesim/training/validations/*-paired/`, cu modelele înghețate,
fiecare meci și comparații generale și pe buget. În fișierele meciurilor,
botul testat păstrează numele baseline-ului pentru a păstra locul;
`variant` identifică modelul care a jucat efectiv.

Tabelul compară scorurile botului testat în meciurile separate, ordonate
după DNQ și apoi net worth calificat. Intervalele bootstrap sunt pereche,
fără ajustare pentru comparații multiple; candidatul principal este fixat
înaintea evaluării. După inspectarea raportului, folosește un seed nou
pentru orice confirmare ulterioară.

## Varianta cu protecție pentru primul outpost

`first_store_fallback` este o opțiune separată, implicit dezactivată, astfel
încât modelele vechi păstrează comportamentul anterior. Pentru un bot live,
adaugă `--first-store-fallback`; în simulator adaugă
`first_store_fallback=true` la parametrii strategiei `spice:`.

Când nu are încă outpost, sunt multe echipe necalificate față de numărul
outposturilor rămase și strategia normală ar sări peste unul fără oferte,
varianta poate licita prețul minim. Cere valoare estimată pozitivă și bani
suficienți după rezerva pentru marfă. Nu urmărește această ofertă prin
supralicitări și oprește protecția după prima achiziție. Restul strategiei
rămâne identic. Opțiunea se moștenește în descendenți ca variantă de
strategie fixă; căutarea modifică parametrii obișnuiți.

Comparația dintre original și varianta protejată folosește exclusiv **20 de
jucători, 40 de outposturi, 4 boți slabi, 500 de tickuri și licitații
secvențiale**. Include finaliștii, controalele și un câmp mixt, inclusiv
setările recomandate de coleg. Fiecare hartă rulează o dată ca bază, apoi
de patru ori cu fallback-ul activat pentru câte un finalist. **Se schimbă
doar flagul botului testat; numele, locurile, adversarii, harta și seed-ul
rămân identice.** `--games` admite 1–400 de hărți: `--games 20` înseamnă
100 de meciuri, iar `--games 400` înseamnă **400 de runde × 5 = 2.000 de meciuri**.

Pe coordonator:

```bash
python -m spicesim.compare_fallback --games 20 --listen 0.0.0.0:8765 --token TOKEN_COMUN --workers 12
```

`--starting-cash` funcționează și aici, cu o sumă sau o listă. Implicit se
moștenește lista din sesiunea dată prin `--session` (100.000 pentru
sesiunile vechi). Cele cinci meciuri ale aceleiași hărți folosesc întotdeauna
același buget. `by_starting_cash` din raport separă diferențele pe sume.
Flagul se transmite doar coordonatorului; workerii primesc configurația
fiecărui meci automat.

Pe PC-urile suplimentare se folosește aceeași comandă `spicesim.worker` ca
la training. Rulează comparația și trainingul pe rând dacă folosesc același
port; workerii se repornesc pentru noua sesiune. Fără `--listen`, comparația
rulează local. Rezultatele includ net worth, DNQ și intervale de încredere
pentru diferențele pereche. Un singur eșantion nu produce o concluzie de
superioritate. Actualizează codul pe toate PC-urile înainte de pornire.
