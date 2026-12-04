# Live training continuation

Source: Ivan's G4 checkpoint (`ab80d47`), continued on `luca`.

All matches run on the real server with 20 distinct genomes. G4–G9 used 2-second auctions and 1000 ms ticks.

G6 tests 500 ticks and G9 tests 1000 ticks. The final G10 validation restores 10-second auctions, 2000 ms ticks and 500 playing ticks.

| Match | Game ID | Map ID | Ticks | Auction s | Tick ms | Winner | Score | V3 control | V4 control | Awarded |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| Continue-G4-baseline | 10 | 8 | 60 | 2 | 1000 | G4-05-LowRW15-Prior | 382338 | 180056 | — | 34/40 |
| Continue-G5 | 11 | 9 | 60 | 2 | 1000 | G5-01-V3-control | 324248 | 324248 | 290985 | 40/40 |
| Continue-G6 | 12 | 10 | 500 | 2 | 1000 | G6-07-supply-and-b | 2469178 | 100000 | 688407 | 34/40 |
| Continue-G7 | 13 | 11 | 100 | 2 | 1000 | G7-11-pricing-and- | 701886 | 216851 | 303228 | 39/40 |
| Continue-G8 | 14 | 12 | 150 | 2 | 1000 | G8-03-elite | 1412260 | 861031 | 297261 | 38/40 |
| Continue-G9 | 15 | 13 | 1000 | 2 | 1000 | G9-11-generalizati | 10927440 | 100000 | 100000 | 31/40 |
| Continue-G10 | 16 | 14 | 500 | 10 | 2000 | G10-06-contest-timi | 1137293 | 100000 | 540485 | 32/40 |

Each result folder contains the exact lineup and server-archived scores; descendant rounds also record lineage. Raw bot logs are in `.codex/training-logs/`.
Maps change between matches; absolute scores across maps are not directly comparable. Selection uses final net worth within each match.
A different team slot can acquire different stores, so an individual win is evidence for further testing, not proof of universal superiority.
This finite suite covers selected monopoly, duopoly, crowded, scarce/abundant supply and two-/three-tribe intersections; it cannot exhaust every possible map.

## Selected long-horizon profile

**G10-06-contest-timi**, game **16**, **500 ticks**: score **1,137,293**, net gain **1,037,293**, 2 outposts.

The [champion model](../../trained_models/champion.json) and [20-model lineup](../../trained_models/lineup.json) can be run with the standalone trained bot or finalist launcher. [player-results.csv](player-results.csv) contains all player evaluations.

Auction-cost estimates use the owner's last accepted bid for each awarded store; the completeness flag checks log coverage. A fallback to an earlier bid can make this estimate differ from the actual payment. Raw server scores remain the fitness measure.

## Iterations

1. G5: auction discipline, selection thresholds and working-capital reservation.
2. G6: shorter contract cycles, supply markups and replenishment targets; 500-tick evaluation.
3. G7: price/rating planning and inventory-only buffering on duopolies.
4. G8: endgame liquidation, supplier scarcity and capital use with triple intersections.
5. G9: recombination and mutations of the best measured parents; 1000-tick mixed-map evaluation.
6. G10: restored contest timing, wider sniping windows and a fresh mixed-intersection map; 500 ticks at 2000 ms, 10-second auctions.

## Descendants versus retained parents

Both groups compete in the same live match. Store assignments and opponent interactions still vary. A retained parent can win a generation; evolution does not guarantee a monotonic improvement.

| Match | Best retained parent | Best new descendant | Descendant advantage |
|---|---:|---:|---:|
| Continue-G5 | 204,219 | 236,177 | +15.6% |
| Continue-G6 | 444,014 | 2,469,178 | +456.1% |
| Continue-G7 | 464,974 | 701,886 | +51.0% |
| Continue-G8 | 1,412,260 | 1,300,435 | -7.9% |
| Continue-G9 | 5,983,461 | 10,927,440 | +82.6% |
| Continue-G10 | 472,914 | 1,137,293 | +140.5% |

G5's crowded-map winner was the V3 control. G6 introduced explicit short contract cycles after that result; the winning 500-tick candidate used 8-tick contracts. G8 retained the previous pricing/rating parent. G9's 1000-tick winner also used 8-tick contracts, no jump bidding and no proactive supplier markup. A markup cap is inactive when proactive markup is disabled, so it cannot explain that win.

## Final match controls

| Profile | Final score | Outposts |
|---|---:|---:|
| G10-06-contest-timi | 1,137,293 | 2 |
| G10-02-V4-control | 540,485 | 1 |
| G10-01-V3-control | 100,000 | 0 |

A control without outposts measures an auction failure, not its trading policy. The selected profile is the best observed under this final map, lineup and timing, not a universal optimum.

## Changed maps

Every map has 40 outposts. Single/double/triple counts refer to geometric tribe membership; the duopoly map has two outposts per tribe.

| Round | Map archive | Tribes | Single | Double | Triple | Supply factor |
|---|---|---:|---:|---:|---:|---:|
| G5 | [crowded](maps/crowded-1101.zip) | 1 | 40 | 0 | 0 | 0.65 |
| G6 | [isolated](maps/isolated-1102.zip) | 40 | 40 | 0 | 0 | 1.35 |
| G7 | [duopoly](maps/duopoly-1103.zip) | 20 | 40 | 0 | 0 | 1.0 |
| G8 | [mixed-scarce](maps/mixed-scarce-1104.zip) | 9 | 16 | 16 | 8 | 0.65 |
| G9 | [mixed-abundant](maps/mixed-abundant-1105.zip) | 9 | 10 | 14 | 16 | 1.4 |
| G10 | [validation-a](maps/validation-a-1210.zip) | 9 | 14 | 14 | 12 | 0.9 |
