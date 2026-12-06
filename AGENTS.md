# AGENTS.md

Guidance for anyone (people or coding agents) changing the bot, simulator, or LAN tooling.

## Competition facts: hard constraints

- **Auctions are SEQUENTIAL only.** One outpost per round. Never generate, simulate, or
  evaluate `ZONE_PARALLEL` games. `GameConfig` in `pybot/spicesim/engine.py` rejects it.
  The game server still implements `ZONE_PARALLEL`, but our games never use it.
- **Every competition game has 500 playing ticks.** Start `spicebot` with
  `--model models/final-sniper.json` or `--playing-ticks 500`. Without it, the bot values
  outposts during the auction as if the game lasted 50 ticks. The contract cap is then 50 ticks
  (`max_contract_fraction` 0.1).
- **A DNQ (no outpost) ranks below every qualified team** in the standings over the rounds
  (`GameService.java`, worst classification first). Avoiding DNQ matters more than a
  higher mean score.
- Standard matches run 20 teams on maps with 40 outposts and 2 outposts per team, with
  starting cash defaulting to 100,000.

## Repository map

| Path | What it is |
|---|---|
| `game-server/` | The game server (Java, Spring Boot): the source of truth for the rules. Not changed for strategy work. |
| `docs/GAME_MANUAL.md` | Game rules. |
| `pybot/spicebot/` | The main Python bot (`final-sniper.json` and `final.json` under `pybot/models/`). |
| `pybot/spicesim/` | Offline simulator (`engine.py`, `maps.py`, `runtime.py`, `match.py`, `opponents.py`, `fieldbots.py`). |
| `lan-server/` | LAN server launcher (`lan_server.py`), team bot launcher (`run_team_bots.py`), and Romanian setup guide. |
| `playbot/tests/fixtures/simulation_parity.json` | Golden parity fixtures shared between `game-server/` and `pybot/tests/test_sim_parity.py`. |

## Commands

```bash
cd pybot && python3 -m pytest -q tests                        # spicebot + spicesim
cd game-server && mvn test -Dtest=OfflineSimulationParityTest # Java simulation parity
```

## Conventions

- **Defaults in `pybot/spicebot/config.py` keep the behaviour of saved models.** Saved profiles
  in `pybot/models/` only override some keys; unlisted keys use the code defaults. Add any new
  strategy option with a neutral default (old behaviour) and enable it via a flag or model JSON.
- **Simulations are deterministic for a given seed.** Keep `spicesim` runs reproducible.
- **Evaluate a change with paired games** against a mixed field (`rival:*`, `model:*`, `field:*`,
  `weak:*`), SEQUENTIAL auctions, and check DNQ first before net worth.
- **Include `field:*` opponents** (`jump`, `lastshot`, `ladder`, `penny`, `fixed`). They copy the
  teams in the recorded practice games: their auction styles, and prices near 0.5 R that rise
  only after tick ~300 to build rating. A field of our own models prices a flat ~0.6 R, so a
  change that only wins there can still lose against the real teams.
