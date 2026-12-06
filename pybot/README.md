# spicebot: bot Python pentru The Spice Rush

Bot autonom care joacă o partidă completă: licitația pentru magazine, apoi
faza de comerț (prețuri, contracte cu furnizorii, rating). Toate regulile și
formulele sunt luate din `docs/GAME_MANUAL.md` și verificate în codul
serverului (`SimulationEngine`, `ContractRefundCalculator`, `GameController`).

## Rulare

```bash
cd pybot
pip install -r requirements.txt
python3 -m spicebot --model models/final-sniper.json --server http://HOST:8080 --api-key KEY
```

**Competiția: jocuri de 500 de tickuri, licitații exclusiv secvențiale
(`SEQUENTIAL`).** Simulatorul (`spicesim`) acceptă doar licitații secvențiale
și respinge `ZONE_PARALLEL`. Vezi și [AGENTS.md](../AGENTS.md).

Botul se conectează, așteaptă în LOBBY, joacă licitația și faza PLAYING, apoi
afișează clasamentul final și se oprește (`--persist` îl ține pornit pentru
jocurile următoare).

## Modele salvate

- [models/final-sniper-v3.json](models/final-sniper-v3.json) — **cea mai nouă versiune**
  (**spice-lan-sniper-v3**): `final-sniper-v2` cu `rating_discount=0.998`,
  `rating_cash_guard=0.5`, `premium_step=1` (licitația rămâne identică cu v2). Meciurile de
  antrenament din `../logs/` arată că echipele țin prețul la ≈0,5 R până pe la tickul 300 și
  termină cu rating 4–5; v2 ține ≈0,6 R tot jocul și ratingul îi scade spre 2. v3 investește
  în rating după ce are capital de lucru (`rating_cash_guard` îl oprește să vândă stocul
  aproape gratis imediat după licitație). Validare paired vs v2, câte 32 de jocuri, 0 DNQ:
  `+493,322` (31–1) contra adversarilor `field:*`, `+433,103` (32–0) într-un câmp mixt
  `field:*`/`model:*`/`rival:*`, `+142,768` (27–5) în câmpul standard fără `field:*` pe hărți tribal.
- [models/final-sniper-v2.json](models/final-sniper-v2.json) — versiunea rafinată pe baza logurilor LAN
  (**spice-lan-sniper-v2**), care adaugă `queue_max_wait=3` peste `final-sniper`
  (`+35,723` holdout, 0 DNQ).
- [models/final-sniper.json](models/final-sniper.json) — modelul recomandat
  (**spice-lan-sniper**), cu `auction_sniping=true`, `bid_safety_ms=40`,
  `snipe_lead_ms=120`, `snipe_cap_fraction=0.2` și `playing_ticks=500`.
- [models/final.json](models/final.json) — reperul **G19-C15-spice**, fără
  auction sniping (`bid_safety_ms=350`, `playing_ticks=500`).

Documentația completă a arhitecturii și strategiilor se află în
[../docs/BOT_DOCUMENTATION.md](../docs/BOT_DOCUMENTATION.md), iar schița de
prezentare pentru finală în
[../docs/PRESENTATION_OUTLINE.md](../docs/PRESENTATION_OUTLINE.md).

Opțiunile explicite din linia de comandă au prioritate față de profil. De exemplu,
`--playing-ticks 250` suprascrie durata din model, `--queue-patience` reactivează
răbdarea pentru coadă, iar `--no-shade-bids` dezactivează ofertele umbrite.
Fără `--model`, valorile implicite ale botului rămân cele istorice.

## Pornirea a 10 boți finali

```bash
cd pybot
python3 run_final_bots.py
```

[run_final_bots.py](run_final_bots.py) cere adresa serverului și 10 chei API
diferite și pornește 10 instanțe cu [models/final-sniper.json](models/final-sniper.json)
(loguri separate în `logs/final-bots-*/bot-01.log` .. `bot-10.log`).

```bash
python3 run_final_bots.py --server http://HOST:8080 --persist
python3 run_final_bots.py --server http://HOST:8080 --keys-file ../lan-server/.state/team-a-keys.json
```

Pentru setup complet pe WiFi (server LAN + 10 vs 10 boți), vezi
[../lan-server/README.md](../lan-server/README.md) și
[../lan-server/run_team_bots.py](../lan-server/run_team_bots.py).

## Simulator offline și teste

Rulează o simulare completă offline (`LOBBY -> AUCTION -> PLAYING -> FINISHED`):

```bash
cd pybot
python3 -m spicesim.match --map tribal:42:40 --ticks 500 \
  S1=model:models/final-sniper-v2.json S2=model:models/final-sniper.json \
  R1=rival:patient R2=rival:late W1=weak:random
```

Adversari calibrați pe meciurile de antrenament înregistrate (`../logs/`), cu
stilurile lor de licitație și traseul lor de preț (≈0,5 R până pe la tickul 300,
apoi urcare spre ≈0,65 R): `field:diana`, `field:stefan`, `field:ladder`,
`field:penny`, `field:fixed` (detalii în [spicesim/fieldbots.py](spicesim/fieldbots.py)).

```bash
python3 -m spicesim.match --map tribal:7:40 --ticks 500 \
  V3=model:models/final-sniper-v3.json V2=model:models/final-sniper-v2.json \
  D1=field:diana D2=field:diana D3=field:diana S1=field:stefan S2=field:stefan \
  L1=field:ladder L2=field:ladder P1=field:penny F1=field:fixed R1=rival:late
```

Rulează suita de teste unitare și de paritate cu serverul Java:

```bash
cd pybot && python3 -m pytest -q tests
```

## Opțiuni și setări ale jocului

**Setările jocului trebuie cerute organizatorilor.** Valorile implicite sunt
cele din manual. Dacă organizatorii le schimbă, transmite-le botului:

| Flag | Implicit | Ce este |
|---|---|---|
| `--playing-ticks` | dedus (`500` în modele) | numărul de tickuri de joc. Fără el, botul îl deduce din limita duratei contractelor. |
| `--demand-per-customer` | 1.5 | cererea per client |
| `--elasticity-k` | 3 | R = k × prețul mediu al furnizorilor |
| `--fulfillment-target` / `--fulfillment-reward-scale` / `--stockout-penalty-scale` | 0.8 / 0.02 / 0.05 | rating din onorarea cererii |
| `--rating-delta-scale` | 0.05 | rating din comparația de preț |
| `--cancel-penalty-percent` | 20 | penalizarea la anularea unui contract |
| `--max-contract-fraction` | 0.1 | durata maximă a unui contract, ca fracție din joc |

Lista completă de opțiuni: `python3 -m spicebot -h`.

## Arhitectură

| Fișier | Rol |
|---|---|
| `spicebot/bot.py` | bucla principală, fazele jocului, rutarea evenimentelor SSE |
| `spicebot/auction.py` | evaluarea magazinelor, plafoanele, sniping-ul și plasarea ofertelor |
| `spicebot/trader.py` | pe tick: observare, calibrare, preț, contracte, anulări |
| `spicebot/model.py` | formulele serverului, optimizatorul de preț, calibrarea cererii |
| `spicebot/world.py` | harta, magazinele, zonele și furnizorii, descoperite la rulare |
| `spicebot/api.py` / `sse.py` | client REST cu reîncercări și sincronizarea ceasului; flux SSE cu reconectare |
| `spicebot/config.py` | setări, încărcare `--model` și flaguri din linia de comandă |
| `spicesim/` | simulatorul offline (`engine.py`, `maps.py`, `runtime.py`, `match.py`, `opponents.py`) |
