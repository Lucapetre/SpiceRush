# SpiceRush: botul nostru (spicebot)

Bot autonom pentru *The Spice Rush*: joacă singur o partidă completă, de la licitația pentru
magazine până la ultimul tick de comerț. Codul botului este în [pybot/](pybot/), modelele
antrenate în [pybot/models/](pybot/models/).

Instrucțiunile serverului de joc (pornire locală, API, hărți, chei de echipă) au fost mutate
în [SERVER_README.md](SERVER_README.md). Regulile jocului sunt în
[docs/GAME_MANUAL.md](docs/GAME_MANUAL.md).

## Pe scurt: cum joacă botul

- **Licitația** are loc o singură dată, la început, cu un magazin pe rundă (`SEQUENTIAL`).
  - Botul estimează profitul fiecărui magazin pe tot jocul.
  - Plătește mult pentru primul magazin, ca să nu rămână fără niciunul (DNQ = ultimul loc).
  - Pe al doilea îl vrea ieftin și își păstrează bani pentru marfă.
  - Deschide cu o ofertă mică și trimite o singură ofertă decisivă cu ~0,2 s înainte de
    închiderea rundei.
- **Comerțul** durează 500 de tickuri. La fiecare tick botul:
  - observă vânzările și ratingul;
  - recalibrează cât cumpără clienții la fiecare preț;
  - alege prețul care aduce cel mai mult profit plus valoarea ratingului;
  - comandă marfă prin contracte cu furnizorii. Folosește „cancel trick”: anulează un contract
    chiar înaintea ultimei livrări, ca să recupereze o parte din bani.
- **Strategia** e controlată de parametri salvați în fișiere JSON (modele). Parametrii au fost
  antrenați pe mii de meciuri simulate. Detalii în
  [docs/BOT_DOCUMENTATION.md](docs/BOT_DOCUMENTATION.md).

| Model | Ce este |
|---|---|
| [`final-sniper-v2.json`](pybot/models/final-sniper-v2.json) | **modelul final, recomandat**: v1 + răbdare mai mare cu contractele aflate la coadă la furnizori (`queue_max_wait`=3) |
| [`final-sniper.json`](pybot/models/final-sniper.json) | v1: sniping la finalul rundelor de licitație; implicit în scripturile de pornire |
| [`final.json`](pybot/models/final.json) | varianta conservatoare, fără sniping |
| [`final-sniper-v3.json`](pybot/models/final-sniper-v3.json) | experimental, nefolosit ca model final: v2 + investiție mai mare în rating |

## Cerințe

- **Pentru bot:** Python 3.10+, apoi o singură dată:

  ```bash
  pip install -r pybot/requirements.txt
  ```

- **Pentru serverul local de test:** Java 25 și Maven 3.9+ (vezi [SERVER_README.md](SERVER_README.md)).

## Rulare în competiție (serverul oficial)

Din rădăcina proiectului:

```bash
python3 connect_official.py --server http://SERVER:8080 --api-key CHEIA_ECHIPEI \
  --name NumeEchipa --model pybot/models/final-sniper-v2.json
```

- **Serverul și cheia:** dacă lipsesc, scriptul le cere la pornire (cheia fără să fie afișată).
  Se pot da și prin variabilele `SPICE_SERVER`, `SPICE_API_KEY` și `SPICE_BOT_NAME`.
- **Modelul:** fără `--model`, scriptul folosește `final-sniper.json` (v1), așa că dă explicit
  `final-sniper-v2.json`, modelul final.
- **Rundele succesive:** botul rămâne conectat între ele (`--persist` e activ implicit; oprește
  cu `--no-persist`).
- **Logurile** se salvează în `pybot/logs/official-*.log`.
- **Setările anunțate de organizatori** se adaugă la final și ajung direct la bot, de exemplu
  `--playing-ticks 500` sau `--elasticity-k 3`. Lista completă:
  `cd pybot && python3 -m spicebot -h`.

> Jocurile din competiție au **500 de tickuri** și licitații **secvențiale**. Modelele din
> `pybot/models/` au deja `playing_ticks=500`. Fără model sau fără `--playing-ticks`, botul
> evaluează magazinele ca pentru un joc de 50 de tickuri.

## Rulare directă a botului

```bash
cd pybot
python3 -m spicebot --model models/final-sniper-v2.json \
  --server http://HOST:8080 --api-key CHEIA --persist
```

Botul se conectează, așteaptă în LOBBY, joacă licitația și faza de comerț, afișează clasamentul
final și se oprește. Cu `--persist` rămâne conectat pentru jocul următor. Opțiunile date
explicit în linia de comandă au prioritate față de model.

## Test local, pe calculatorul tău

1. **Pornește serverul:**

   ```bash
   cd game-server
   mvn spring-boot:run "-Dspring-boot.run.profiles=local"
   ```

2. **Pornește botul** cu una dintre cheile demo din [SERVER_README.md](SERVER_README.md#2-team-api-keys):

   ```bash
   cd pybot
   python3 -m spicebot --model models/final-sniper-v2.json \
     --server http://localhost:8080 --api-key alpha-key-0000000100000000000000
   ```

3. **Pornește jocul** din [Player Console](http://localhost:8080/player/index.html): *Organizer
   controls*, secretul `changeme-local`, apoi *Start default game*.
   - Jocul implicit are doar 50 de tickuri.
   - Pentru un joc ca în competiție (500 de tickuri), creează-l întâi cu `playingTicks: 500`,
     ca în [SERVER_README.md](SERVER_README.md#3-initialize-a-game).

## Mai mulți boți deodată

- **10 boți cu chei diferite** (scriptul cere serverul și cheile):

  ```bash
  cd pybot
  python3 run_final_bots.py --server http://HOST:8080 --model models/final-sniper-v2.json --persist
  ```

  Fiecare bot are logul lui în `pybot/logs/final-bots-*/`.
- **Meciuri 10 vs 10 în rețeaua locală (WiFi/LAN):** vezi [lan-server/README.md](lan-server/README.md).

## Simulator și teste

Simulatorul offline ([pybot/spicesim/](pybot/spicesim/)) aplică exact regulile serverului și
joacă un meci complet în câteva secunde:

```bash
cd pybot
python3 -m spicesim.match --map tribal:7:40 --ticks 500 \
  V2=model:models/final-sniper-v2.json V1=model:models/final-sniper.json \
  J1=field:jump S1=field:lastshot L1=field:ladder P1=field:penny F1=field:fixed R1=rival:late
```

Tipuri de adversari:

- `model:` — un model salvat;
- `rival:` — profiluri de stres pentru licitație;
- `field:` — boți care copiază echipele din meciurile de antrenament;
- `weak:` — boți slabi.

Teste:

```bash
cd pybot && python3 -m pytest -q tests                         # bot + simulator
cd game-server && mvn test -Dtest=OfflineSimulationParityTest  # paritate cu serverul Java
```

## Structura proiectului

| Director / fișier | Ce conține |
|---|---|
| [pybot/spicebot/](pybot/spicebot/) | botul: licitație (`auction.py`), comerț (`trader.py`), modelul pieței (`model.py`), conexiunea cu serverul (`api.py`, `sse.py`) |
| [pybot/spicesim/](pybot/spicesim/) | simulatorul offline și adversarii de test |
| [pybot/models/](pybot/models/) | modelele antrenate (JSON) |
| [connect_official.py](connect_official.py) | pornirea botului pe serverul oficial |
| [lan-server/](lan-server/) | server și boți pentru meciuri în rețeaua locală |
| [game-server/](game-server/) | serverul de joc (Java), sursa regulilor |
| [docs/](docs/) | manualul jocului, documentația botului, prezentarea |
| [AGENTS.md](AGENTS.md) | reguli pentru cine modifică botul sau simulatorul |
