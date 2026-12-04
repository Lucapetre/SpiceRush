# Playbot

The Python reference bot bids in auctions, signs supplier contracts and sets prices automatically. Requires **Python 3.10+**, with no third-party packages. The original Go implementation is also available.

1. Start the server in the `local` profile. For a custom game, initialize/publish it in **LOBBY** first; the Player Console's **Start default game** shortcut handles setup for local practice.
2. From the repository root, run:

   ```sh
   cd playbot
   python3 bot.py --api-key beta-key-00000000200000000000000
   ```

3. Wait for **SSE stream connected**, then open [Player Console](http://localhost:8080/player/index.html). Connect as Team Alpha (`alpha-key-0000000100000000000000`) to play, or Spectator (`spectator00000000000000000000000`) to watch.
4. Open **Organizer controls**, enter `changeme-local`, then select **Start default game**. You can also verify the bot's readiness in the [admin lobby](http://localhost:8080/admin/lobby.html).

The example uses the seeded local Team Beta key and `http://localhost:8080`. For another server/team, use `--server https://YOUR_SERVER --api-key YOUR_TEAM_KEY`. Use a separate key in the browser so it does not replace the bot's SSE connection. On Windows, use `py` or `python` instead of `python3` if needed.

The bot reconnects after stream interruptions and polls the game phase every five seconds so it can exit even if it misses the final event. It exits when the game finishes or is cancelled. Press **Ctrl+C** to stop it early. Restart it before the next match. To run several instances, use a separate terminal and team key for each.

Add `--log-level debug` for detailed logs. Adjust bidding with `--bid-multiplier` (default `0.3`) and pricing with `--price-margin` (default `1.2`). Show all options with:

```sh
python3 bot.py --help
```

| Option | Default | Meaning |
|---|---|---|
| `--server` | `http://localhost:8080` | Game server base URL |
| `--api-key` | Required | Team key |
| `--bid-multiplier` | `0.3` | Fraction of balance used for a bid |
| `--price-margin` | `1.2` | Retail markup over supplier cost |
| `--contract-qty` | `10` | Units delivered per tick |
| `--contract-dur` | `5` | Contract lifetime in ticks |
| `--max-contracts` | `3` | Maximum ACTIVE/QUEUED contracts |
| `--log-level` | `info` | `debug`, `info` or `error` |

The Python port keeps the Go bot's naive bidding and coverage rules: it normally stops bidding after its first accepted bid and signs one contract per product/quality pair, delivering to its first store. It sets pricing before ordering stock to avoid selling the first delivery for free. Its default contract duration is **5**, matching the local 50-tick preset; the Go default is 20. For custom games, set `--contract-dur` within the organizer's configured limit.

The Python implementation is in [bot.py](bot.py). Change `NaiveStrategy` to experiment with another strategy. Run its unit and HTTP/SSE integration tests from this directory:

```sh
python3 -m unittest discover -s tests -v
```

## Strategy variants: V1, V2, V3, V4

The reference [bot.py](bot.py) remains independent. Four additional executables implement the supplied progression, using Python 3.10+ and the standard library:

| Executable | Strategy |
|---|---|
| [bot_v1.py](bot_v1.py) | **Survival:** dynamic map valuation, bids capped at 35% of estimated profit with working capital reserved, defensive pricing when a store is awarded, fixed theoretical profit price, one cheap available supplier per store per tick. |
| [bot_v2.py](bot_v2.py) | **Competitive:** V1 plus 45% valuation cap, auction sniping, empty-shelf defense, emergency/economic cancellation of queued contracts, split supply, net endgame contract cost and final inventory liquidation. |
| [bot_v3.py](bot_v3.py) | **Optimal:** V2 plus integer price optimization with exact multi-zone stock allocation, rating feedback and public rival prices, adaptive supplier offers, auction opportunity cost and parallel-batch prioritization, and cancellation of uneconomic final ACTIVE deliveries. |
| [bot_v4.py](bot_v4.py) | **Portfolio:** sustainable profit adjusted for game length and competition, monopoly shelf-clearing prices, net-surplus bidding, pair valuation and coordinated duopoly pricing, finite shared supplier capacity, and automatic discovery of the contract duration limit. |

From this directory, choose a variant and use the organizer's actual game length:

```sh
python3 bot_v1.py --api-key YOUR_TEAM_KEY --playing-ticks 50
python3 bot_v2.py --api-key YOUR_TEAM_KEY --playing-ticks 50
python3 bot_v3.py --api-key YOUR_TEAM_KEY --playing-ticks 50
python3 bot_v4.py --api-key YOUR_TEAM_KEY
```

Use a different team key for every concurrently running bot. All variants also accept `--server https://YOUR_SERVER`, `--log-level debug` and `--help`. From the repository root, module execution works as well: `python3 -m playbot.bot_v3 --api-key YOUR_TEAM_KEY --playing-ticks 50`.

### Launch six bots together

Start the server manually, then run [run_six_bots.py](run_six_bots.py) from the repository root:

```sh
python3 playbot/run_six_bots.py
```

The launcher starts only bots, using the documented local-profile keys in this order:

| Team | Version |
|---|---|
| Alpha | V3 |
| Beta | V3 |
| Gamma | V4 |
| Delta | V4 |
| Epsilon | V3 |
| Zeta | V4 |

The default server is `http://localhost:8080` and the game length is 50 ticks. For a different configuration, use `python3 playbot/run_six_bots.py --server http://localhost:8080 --playing-ticks 1800`. The exact length is passed to all six bots, so V4 uses that supplied length. Override credentials with the environment variables `ALPHA_API_KEY`, `BETA_API_KEY`, `GAMMA_API_KEY`, `DELTA_API_KEY`, `EPSILON_API_KEY`, and `ZETA_API_KEY` when needed.

Logs are prefixed with the team and bot version. Once all six report **SSE stream connected**, start the auction manually; include all six teams in the game's roster. Press **Ctrl+C** to stop every child bot. If one fails, the launcher stops the others and returns an error. On normal game completion it waits for all bots to exit. To watch in the Player Console, use the Spectator key so the browser does not replace one of the bots' connections.

### Launch eight bots together

[run_eight_bots.py](run_eight_bots.py) connects Alpha, Beta, Gamma, Delta, Epsilon, Zeta, Eta and Theta to the server you start manually. Run from the repository root:

```sh
python3 playbot/run_eight_bots.py --mode v3
python3 playbot/run_eight_bots.py --mode v4
python3 playbot/run_eight_bots.py --mode mixed
```

The modes select eight V3, eight V4, or four of each. The default is `mixed`, alternating V3/V4 in team order: **Alpha V3, Beta V4, Gamma V3, Delta V4, Epsilon V3, Zeta V4, Eta V3, Theta V4**. Theta's local display name is Ruthless Solo; its stable identity is Team Theta. All eight use the documented local-profile keys, with environment overrides `ALPHA_API_KEY` through `THETA_API_KEY`.

Defaults are `--server http://localhost:8080 --playing-ticks 50`. Override these for your game; the exact length is supplied to every bot. Add `--v4-auto-ticks` to pass the length to V4 as a provisional auction estimate and enable its duration discovery in PLAYING. V3 still receives the supplied exact length:

```sh
python3 playbot/run_eight_bots.py --mode mixed --playing-ticks 1800 --v4-auto-ticks
```

Include Alpha–Theta in the game's participating roster and wait for eight **SSE stream connected** messages before starting the auction manually. The launcher prefixes logs, stops all child bots with **Ctrl+C**, and stops the group if one bot fails. It can also run as `python3 -m playbot.run_eight_bots` from the repository root.

Shared HTTP/SSE handling, valuation, stock prediction and supply safeguards live in [strategy_common.py](strategy_common.py). The runner makes one trading decision after receiving the tick, zone, market and contract events for the same frame. It refreshes supplier capacity before deciding, confirms actual ownership after auction closures, reconnects SSE, resets strategy caches on a tick rollback or `GAME_RESET`, honors `Retry-After`, and stops mutations as soon as FINISHED arrives. Contracts always use the configured maximum duration, with no new orders after the penultimate tick; a one-tick maximum duration produces no orders because activation leaves no delivery tick.

### Connect twenty registered bots

[run_twenty_bots.py](run_twenty_bots.py) connects twenty teams using a private credentials file, with `--mode mixed` (ten V3 and ten V4, alternating in file order), `--mode v3`, or `--mode v4`. The twenty-team roster registered in this local session is stored in `.codex/twenty-bots.json`, ignored by Git and readable only by its owner. Run from the repository root:

```sh
python3 playbot/run_twenty_bots.py --mode mixed --playing-ticks 50 --wait-for-game
```

The server is started manually. `--wait-for-game` keeps all twenty teams connected for readiness while the previous game is FINISHED, then hands those connections to the real bot processes when LOBBY/AUCTION/PLAYING becomes available. Configure and publish the intended game with **all twenty teams** in its roster before starting the auction manually. For two outposts per player, choose a map with at least forty outposts. A saved eight-player draft is not automatically expanded or published by this launcher.

The optional `--roster PATH` accepts `{"teams": [{"id": 1, "name": "Team Alpha", "apiKey": "YOUR_KEY"}, ...]}` with exactly twenty unique names and keys; it also accepts the array directly. This file holds actual credentials, so keep it outside version control. The launcher reads existing registrations and never creates teams or resets their keys. Local-profile database restarts remove the additional registered teams, so regenerate the roster after such a restart. `--server`, `--log-level`, and `--v4-auto-ticks` work like the eight-bot launcher. Stop the launcher with **Ctrl+C** before reconnecting the same team keys elsewhere.

### Custom game settings and public API limits

The current public `/game/state` publishes auction settings, store summaries, zone populations and each zone's `storeIds`, but omits `playingTicks` and simulation tuning. Therefore **`--playing-ticks` is required for V1–V3**. V4 supports the automatic estimate described below. The other defaults match the server's default rules and can be overridden when the organizer changes them:

| Option | Default |
|---|---|
| `--demand-per-customer` | `1.5` |
| `--elasticity` | `3.0` |
| `--duration-fraction` | `0.1` |
| `--cancel-penalty-percent` | `20` |
| `--fulfillment-target` | `0.8` |
| `--fulfillment-reward` | `0.02` |
| `--stockout-penalty` | `0.05` |
| `--rating-scale` | `0.05` |
| `--min-rating` / `--max-rating` | `0.5` / `5.0` |
| `--max-contracts` | `256` |

For example, `--playing-ticks 75 --duration-fraction 0.2 --demand-per-customer 1.8` derives a 15-tick contract limit. No store names, map IDs, populations or supplier costs are hardcoded. These variants target the server's single product/quality catalog.

The runner reads memberships directly from `/game/state` through each zone's `storeIds` list. When every zone discloses its list, no renderer data is needed, including on the built-in Default map. Older servers fall back to `/game/map`, auction `zoneNames` and PLAYING `zone-stats`. For maps without disclosed memberships or public renderer data, valuations conservatively include undisclosed stores in each zone until membership becomes known. To provide exact membership before the first auction on an older server, pass `--map-data map-data.json`, containing `{"stores": [{"name": "Actual store name", "zones": ["Actual zone name"]}]}` for every store. Use names returned by this game, including any upload suffixes.

V3 simulates Java rounding and largest-remainder allocation exactly for its own store. Rival prices come from public pricing when visible; rival sales remain an estimate because their inventory is absent from `/game/state`. Private prices start at half the reservation price and adapt from observed rating changes. Only competing estimated sales contribute to the sales-weighted zone average. Parallel auction attempts are ordered by estimated profit and spaced by the **team-wide** bid cooldown; V3 expands its sniping window to fit the batch. The current API cannot accept simultaneous bids from one team.

If the organizer resets into a game with different tuning or an explicitly configured length, restart with the new options. All strategy caches and map observations are cleared automatically for resets using the same options. V4 automatic mode rediscovers the contract limit after reset. The tests in [tests/test_strategy_variants.py](tests/test_strategy_variants.py) cover economic edge cases and run all four executables against a local HTTP/SSE fixture; the test command above includes them.

### Sniping increments and value-group opening bids (V2–V4)

V2, V3 and V4 group outposts by their strategy's estimated monetary profit. By default the highest 20% of positive-value positions form the **high** group (rounded up, including ties); the next positions through the 60th percentile form **medium**, and the rest are **low**. Zero-profit outposts are always low. An unbid high-group outpost receives an early opening offer of **100**, capped by the existing valuation, working-capital, balance and server limits. Once a round has any bid, ordinary raises wait for the sniping window. Medium/low outposts keep normal sniping timing.

Sniping raises use an integer drawn uniformly from **2–10**, with one stable random quote per round/current-high-bid/loss-streak combination. The amount is clipped to the affordable ceiling when necessary; a bid is skipped if even the minimum configured raise cannot fit. After **two consecutive confirmed auction losses**, both ends of the raise range increase by **5** for each further loss: 2–10 initially, 7–15 after two losses, 12–20 after three. A confirmed win resets the streak. Only closed rounds with one of our accepted bids count; request rejections, missed rounds, repeated close events and the displayed leader alone do not count as losses. Actual ownership comes from a refreshed snapshot, including fallback awards. The escalation amount is provisional and configurable.

| Option | Default | Meaning |
|---|---:|---|
| `--snipe-min-increment` | 2 | Minimum random raise before loss adjustments |
| `--snipe-max-increment` | 10 | Maximum random raise before loss adjustments |
| `--snipe-loss-threshold` | 2 | Consecutive confirmed losses needed to begin escalation |
| `--snipe-loss-step` | 5 | Added to the raise range per loss from the threshold onward; 0 disables escalation |
| `--opening-bid` | 100 | Opening offer for an unbid high-value outpost; 0 disables early openings |
| `--opening-top-fraction` | 0.2 | Fraction in the high-value group; 0 disables early openings |
| `--auction-seed` | unset | Optional reproducible randomness; independent randomness is used live by default |

These flags work on the V2–V4 executables, the six/eight/twenty-bot launchers and the randomized benchmark. For example, from the repository root:

```sh
python3 playbot/run_twenty_bots.py --mode mixed --wait-for-game --snipe-min-increment 3 --snipe-max-increment 12 --snipe-loss-step 5 --opening-bid 100
python3 playbot/run_randomized_game.py --games 10 --paired --snipe-loss-step 10 --output results.json
```

V4 subtracts the actual proposed amount when ranking current portfolio surplus and reserves existing leading bids. All previous bid ceilings and team-wide cooldowns still apply. The benchmark seeds bidding per scenario and team slot, records the policy/seed in results and trace metadata, and runs the same opening, escalation and ownership-confirmation logic. Its quote randomness remains reproducible across repeated runs. The reference bot and V1 retain their existing auction amounts. Restart live bot processes before the next game to load these changes.

[tests/test_auction_policy.py](tests/test_auction_policy.py) covers the early openings, random ranges, losses, fallback winners, duplicate events, resets, affordability and launcher options. HTTP/SSE integration tests check the changed bids on the real executables.

### V4: sustainable profit and portfolio surplus

Run [bot_v4.py](bot_v4.py) with an exact game length when available, or let it estimate the horizon:

```sh
python3 bot_v4.py --api-key YOUR_TEAM_KEY --playing-ticks 1800
python3 bot_v4.py --api-key YOUR_TEAM_KEY --auction-ticks 1800
python3 bot_v4.py --api-key YOUR_TEAM_KEY
```

`--auction-ticks` supplies a provisional horizon for LOBBY and AUCTION; its default is **50**. Only `--playing-ticks` declares an exact known length. Module execution from the repository root also works: `python3 -m playbot.bot_v4 --api-key YOUR_TEAM_KEY`.

V4 values each position using the supplied time interpolation (`alpha = min(1, ticks / 400)`), dominant ratings 4.5 versus 2.5, and demand-weighted competitive pressure (`beta = 1 / (1 + 0.08 * (N_avg - 1))`). Demand-limited stores use the theoretical profit optimum. Fully controlled zones can use a higher shelf-clearing price; contested positions retain the theoretical price cap in their valuation. The estimates include activation cost, the blended cost of available suppliers and their finite shared capacity. Working capital follows planned throughput, so an unused oversized shelf does not consume the auction budget.

The default two-store limit gets pair analysis in LOBBY. Portfolio valuations account for shared customers, so both stores cannot independently claim the same dominant market share. Connected portfolio stores are evaluated with one common price; controlling an entire duopoly removes its price-comparison pressure. Disjoint positions retain independent prices and additive demand. During PLAYING, V4 searches integer common prices for stores connected through fully owned zones, preserving the existing multi-zone rounding and allocation rules. An empty store keeps its defensive reservation price until it has stock. Ordinary outposts use V3's pricing, and all outposts use V3's stable replenishment targets and profitability checks. Procurement does not buy additional stock for speculative rating gains or shrink replacement orders because of activation costs already lost on old contracts.

Auction choices maximize projected portfolio value minus acquisition bids. Closed or rival-owned stores cannot serve as future partners. Existing owned stores and currently leading bids consume the plan's slots and funding. One future partner can be considered at its displayed minimum next bid, but this uncertain future benefit **does not raise the current bid ceiling**: the ceiling remains 45% of the marginal value of stores actually secured, subject to supplier working capital and available cash. This allows a cheaper lower-ranked position to beat an expensive top-ranked one. Larger store limits use the same pair lookahead incrementally.

Without `--playing-ticks`, V4 sends one deliberately oversized contract request after receiving a complete PLAYING frame and confirming an owned store. The checked server validates the maximum duration **before debiting cash or creating a contract**, and the request uses the largest valid integer duration, above every permitted game length. Its HTTP 400 response reveals the exact contract limit. No probe runs during LOBBY/AUCTION because the server would reject it for the phase before checking duration. Other errors and rate limits are never interpreted as a duration; retries wait for a later frame and respect `Retry-After`.

The game length remains conditional on `--duration-fraction`: at the default `0.1`, a limit of 5 means **50–59 ticks**, while the clamped limit of 1 means **1–19 ticks**. V4 logs the interval, uses its lower bound for conservative endgame decisions, and uses the observed contract cap directly rather than recomputing it from the estimate. A still-running PLAYING tick can tighten the lower bound. Automatic probing cannot provide the exact horizon for the preceding auction or distinguish an unknown nondefault fraction; use the actual fraction and an exact `--playing-ticks` when supplied by the organizer. After reset, cached portfolios and inferred limits are cleared and automatic mode probes again.

[tests/test_bot_v4.py](tests/test_bot_v4.py) checks the monetary formulas, horizon-dependent rankings, portfolio synergy, common prices, funding and duration inference. The HTTP/SSE fixtures also run V4 both with an explicit length and with automatic probing.

[tests/test_strategy_replay.py](tests/test_strategy_replay.py) adds a controlled trading regression on the eight-tribe map with identical ownership and starting cash. Its [replay helper](tests/strategy_replay.py) follows single-product contract timing, shopping, ratings and final inventory/refund scoring. It isolates trading decisions; auctions, networking, SSE delays and rate limits are outside this model, so a replay improvement is not a guarantee of winning every live match. Run it from the repository root with `python3 -m unittest discover -s playbot/tests -p test_strategy_replay.py -v`.

### Live evolutionary training continued from Ivan

[bot_evo.py](bot_evo.py), [generations.py](generations.py) and [arena_manager.py](arena_manager.py) originate from Ivan's G4 checkpoint (`ab80d47`). They run on this branch alongside the existing V3/V4 bots. Evolution retains V3 and V4 controls, three measured elites and fifteen distinct descendants per round; genomes vary auction discipline, supplier offers, contract cycles, pricing, rating value, buffering and endgame behavior. Selection uses server-archived final net worth rather than revenue alone.

The live continuation uses 20 teams and 40 outposts. G4–G9 used 2-second sequential auctions and 1000 ms playing ticks for screening; the final G10 validation restores **10-second sequential auctions**, **2000 ms playing ticks** and **500 playing ticks**. Maps change between rounds and cover a crowded single tribe, isolated monopolies, duopolies, scarce/abundant supply and exact two-/three-tribe intersections. Long games are tested in G6 (500 ticks), G9 (1000 ticks) and G10 (500 ticks). Individual wins on different maps are not directly comparable; controls and retained parents provide context, and this finite suite does not exhaust every possible map or opponent.

The current [training report](training_runs/continuation/REPORT.md), per-round lineups, lineage, map archives and raw server results are stored in [training_runs/continuation/](training_runs/continuation/). Bot logs are in `.codex/training-logs/`, and credentials remain in `.codex/twenty-bots.json`. Each completed match is archived on the server and can be inspected through Game Management. The runner refuses to reset an unrelated running match and requires all twenty bots to connect before starting its auction.

[continue_training.py](continue_training.py) breeds a generation from the previous completed result and runs its real-server match. Start the server manually, then run one stage at a time:

```sh
python3 playbot/continue_training.py --generation 10
```

[bot_trained.py](bot_trained.py) runs the selected saved profile. When the exact horizon is available, supply it. Without it, an Evo/V4 profile uses V4's conditional contract-cap discovery with a provisional 500-tick auction valuation:

```sh
python3 playbot/bot_trained.py --api-key YOUR_TEAM_KEY --playing-ticks 500
python3 playbot/bot_trained.py --api-key YOUR_TEAM_KEY --auction-ticks 500
python3 playbot/bot_trained.py --api-key YOUR_TEAM_KEY --model playbot/trained_models/round-winners/g6.json --playing-ticks 500
```

`--duration-fraction` must match the organizer's rule for automatic discovery (default 0.1). The actual server cap is kept separate from a genome's shorter preferred contract cycle. Short contracts can reduce upfront financing in long games; they still pay the engine's activation overhead. A bounded rating-planning horizon and inventory-only buffering are additional tested candidate features. Genome files preserve which features each candidate actually used.

[run_evolved_bots.py](run_evolved_bots.py) reconnects the twenty saved finalists using the existing private roster and their individual model files. It requires the exact horizon because the lineup also includes baseline controls:

```sh
python3 playbot/run_evolved_bots.py --playing-ticks 500 --wait-for-game
```

The launcher only joins an organizer-configured game; the training runner performs setup and auction start for an explicitly requested training stage. [tests/test_evolution_training.py](tests/test_evolution_training.py) validates checkpoint compatibility, distinct offspring, financing cycles, buffer behavior, duration inference and map geometry.

### Server map with 40 outposts

[random-forty-outposts-seed-42.zip](../maps/random-forty-outposts-seed-42.zip) is a server-uploadable map with 40 outposts, 10 tribes and 5 suppliers, including browser geometry. It has **20 exclusive outposts and 20 shared outposts across 13 populated two-tribe intersections**, preserving the original populations, shelves and suppliers. It supports the twenty-team launcher above. Its [source folder](../maps/random-forty-outposts-seed-42/) contains editable assets and an equivalent `scenario.json` for the offline benchmark.

```sh
python3 playbot/export_random_map.py --seed 42 --tribes 10 --intersections
python3 playbot/run_randomized_game.py --scenario maps/random-forty-outposts-seed-42/scenario.json --mode mixed
```

[export_random_map.py](export_random_map.py) writes a ZIP plus its source folder. `--intersections` derives a circle layout with shared memberships from an economic template, using 2–16 tribes. Every overlap contains a shared outpost, and every tribe retains exclusive outposts. The generated geography defines the exported memberships; it does not attempt to embed an arbitrary simulator hub graph. Without this flag, `clusters`, `crowded` and `isolated` exports retain disjoint circles. Every visible outpost lies inside precisely its configured tribe circles. The overlapping version has a distinct server map name, preserving previously played matches. Import the ZIP in Map Management, select it with all twenty teams in Game Management, publish the game and start the auction manually. The included game configuration defaults to 50 ticks at 2000 ms with a two-outpost limit.

### Randomized 20-player contest benchmark

[run_randomized_game.py](run_randomized_game.py) runs **20 bots and 40 outposts offline**, including auctions and trading. It does not start or connect to a server and needs no API keys or extra packages. From the repository root:

```sh
python3 playbot/run_randomized_game.py
python3 playbot/run_randomized_game.py --mode v3
python3 playbot/run_randomized_game.py --mode v4
python3 playbot/run_randomized_game.py --games 10 --mode mixed --paired --seed 42 --output results.json
```

`mixed` (the default) shuffles ten V3 and ten V4 bots into twenty seats. `--paired` runs each map twice, swapping every V3/V4 seat on the second run while preserving the map and seeded scheduler. This gives both versions each seat in the comparison; it does not guarantee a statistically representative tournament. `varied` uses five each of V1, V2, V3 and V4. The live bot implementations are imported directly; the benchmark does not change their policies.

[random_scenarios.py](random_scenarios.py) generates seeded populations, shelf capacities, supplier prices and capacities, starting balances, and tribe membership. `--topology` chooses `crowded` (1–3 tribes by default), `clusters` (separate groups), `hubs` (overlapping memberships), `isolated` (40 separate tribes, one outpost each), or `random` (sample one of these families). `--tribes 1` puts all outposts in one tribe; `--topology isolated` gives 40 independent monopolies. Every tribe has an outpost and every outpost belongs to a tribe. These economic maps describe membership directly; scenario JSON is a simulator format, not a server-uploadable geographic map ZIP.

```sh
python3 playbot/run_randomized_game.py --topology hubs --tribes 12 --auction zone-parallel
python3 playbot/run_randomized_game.py --games 10 --ticks-range 50 400 --mode varied
python3 playbot/run_randomized_game.py --seed 42 --save-scenarios scenarios --output results.json --trace events.jsonl
python3 playbot/run_randomized_game.py --scenario scenarios/scenario-42.json --mode mixed --paired
python3 playbot/run_randomized_game.py --games 100 --generate-only --save-scenarios scenarios
```

`--auction random|sequential|zone-parallel` selects the auction mode (default: random). Sequential store order and action order are seeded. Zone-parallel batches follow the server's first-zone assignment and singleton merging. Bids obey the team-wide cooldown; payment occurs at award, and an ineligible or insolvent leading bidder can fall back to an older eligible bid. Unsold outposts stay unowned, so **40 offered outposts do not guarantee everyone wins two**. The report includes actual holdings and acquisition costs.

The default horizon is `--ticks 50`; `--ticks-range MIN MAX` samples a horizon per map. The virtual tick interval defaults to **2000 ms**, with no real-time sleeping. Changing `--tick-interval-ms` does not change the number of playing ticks. All bots receive the exact horizon and rules in this benchmark; V4's automatic duration discovery is disabled so horizon uncertainty does not confound policy comparisons. Rival prices are private by default, and rivals' stock and contracts are hidden from policy observations. A saved scenario can set `public_prices` to expose prices.

[simulation.py](simulation.py) shares the old trading replay's implementation and models prepaid supplier queues, activation and expiry, shelf overflow, multi-zone whole-unit demand, sales-weighted rating changes, and final cash + inventory + refundable-contract value. Equal-price supplier queue ties use submission order. General HTTP limits, SSE delays, network races and CPU deadlines are outside this model; real-server testing remains necessary. The simulator schedules bidding on virtual auction polls and trading once after each completed playing tick, excluding the terminal tick.

`--output` writes full scenarios, version assignments, per-player score breakdowns and aggregates after each completed run. Net gain subtracts the starting balance, so auction payments count against performance. Ranks and win credit split ties; `win_share` is a version's share of game victories, and `p10_net_gain` is the lower empirical tenth-percentile player outcome. `--trace` optionally writes JSONL with scenario/lineup metadata, round openings/closures, accepted actions, awards, activations, tick scores and final results. It supports later analysis without exposing private state to a bot.

[tests/test_randomized_game.py](tests/test_randomized_game.py) covers generation, reproducibility, auction accounting, privacy, CLI round trips and economic fixtures. [OfflineSimulationParityTest.java](../game-server/src/test/java/com/hackathon/retail/service/OfflineSimulationParityTest.java) runs the same [fixtures](tests/fixtures/simulation_parity.json) through the actual Java shopping, delivery, queue, expiry and scoring implementations, using in-memory repository doubles:

```sh
python3 -m unittest discover -s playbot/tests -v
cd game-server
mvn -q -Dtest=OfflineSimulationParityTest test
```

To run the original Go bot (Go 1.22+), use:

```sh
go run ./cmd/bot --api-key beta-key-00000000200000000000000 --contract-dur 5
```
