# AGENTS.md

Guidance for anyone (people or coding agents) changing the bots, the simulators or the training code.

## Competition facts: hard constraints

- **Auctions are SEQUENTIAL only.** One outpost per round. Never generate, simulate, train or
  evaluate `ZONE_PARALLEL` games. Both simulators reject it: `GameConfig` in
  `pybot/spicesim/engine.py` and `Scenario` in `playbot/random_scenarios.py`.
  The game server still implements `ZONE_PARALLEL`, but our games never use it.
- **Every game has 500 playing ticks.** Start spicebot with `--playing-ticks 500`. Without it,
  the bot values outposts during the auction as if the game lasted 50 ticks. The contract cap
  is then 50 ticks (`max_contract_fraction` 0.1).
- **A DNQ (no outpost) ranks below every qualified team** in the standings over the rounds
  (`GameService.java`, worst classification first). Avoiding DNQ matters more than a
  higher mean score.
- Training runs 20 teams on maps with 40 outposts and 2 outposts per team. Starting cash defaults
  to 100,000; user-requested robustness sweeps can set `--starting-cash` to one amount or a
  comma-separated list. Every team in a match gets the same cash, and paired games share it.

Training sessions created before 2026-12-05 contain about 25% `ZONE_PARALLEL` games. For those
reports, use only the `groups.auction_strategy.SEQUENTIAL` statistics.

## Repository map

| Path | What it is |
|---|---|
| `game-server/` | The game server (Java, Spring Boot): the source of truth for the rules. Not changed for strategy work. |
| `docs/GAME_MANUAL.md` | Game rules. |
| `pybot/spicebot/` | The main Python bot, used for the competition. |
| `pybot/spicesim/` | Offline simulator, evolutionary training (`evolve.py`, distributed `worker.py`), validation (`validate.py`). |
| `playbot/` | The other bot family (V1–V4, evo) and its own simulator. |

Settings recommended for 500-tick games and the training commands are in `pybot/README.md`.

## Commands

```bash
cd pybot && python3 -m pytest -q tests      # spicebot + spicesim
cd playbot && python3 -m pytest -q tests    # playbot bots + simulator
```

## Conventions

- **Defaults in `pybot/spicebot/config.py` keep the behaviour of saved models.** Training rosters
  store `spice:` specs that list only some keys; every unlisted key takes the code default.
  Changing a default therefore changes every saved model and breaks the fingerprint tests.
  Add a new strategy option with a neutral default (old behaviour), as with
  `first_store_fallback`, `skip_ratio` and `reserve_scale`, and enable it with a flag or in a spec.
- **The training search space (`SPICE_SPACE` in `spicesim/improve.py`) determines model
  fingerprints.** Adding a key to it changes the fingerprints of imported models. An option that
  is not in the space is still inherited unchanged by descendants, as a fixed variant.
- **Distributed training needs identical code on every PC.** The coordinator compares source hashes.
- **Simulations are deterministic for a given seed.** `spicesim/runtime.py` caches playbot
  zone and demand lookups within one `trade()` call; results must stay identical. After touching
  it, compare one match with and without the cache.
- **Evaluate a change with paired games:** same maps, seeds and seats, only the tested bot
  changes, 500 ticks, SEQUENTIAL, against a mixed field. Results against clones of the same bot
  mislead: a rule can look good only because every rival follows it too.
- **Session and validation outputs** (`pybot/spicesim/training/sessions`, `.../validations`) are
  data: never edit them by hand.
