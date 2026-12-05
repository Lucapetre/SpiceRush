# 20 training maps near supply/demand 1.25

Selected from completed session `20261205T162754Z`: the 20 closest maps among
2000 distinct 40-outpost maps. Original populations, shelves, supplier
prices/capacities and tribe memberships are unchanged.

Training ratio = total supplier capacity per tick / (total population * 1.5 * 0.5).
Range: 1.246620892 to 1.253762714; mean: 1.250996928.
Against full nominal demand (population * 1.5), these ratios are half as large:
0.623310446 to 0.626881357. Actual demand varies with prices,
ratings, ownership and shelf capacity. These maps do not have a 1.25 ratio
against full nominal demand.

## Import

Extract the collection ZIP, then import each individual map ZIP into the server.
Each individual archive contains the four required map YAML files and a
`generation.json` with source provenance and a 500-tick, SEQUENTIAL preset:
20 players, 40 outposts, max 2 outposts per player, starting cash 100,000.
The original training cash for each map is recorded separately in the manifest.
No browser geometry is added; the economic map is preserved exactly.

For the LAN server, from the repository root, for example:

```bash
.venv/bin/python lan-server/lan_server.py --map maps/training-supply-1.25/01-tribal-42198909.zip --playing-ticks 500 --team-a-bots 10 --team-b-bots 10
```

[manifest.csv](manifest.csv) lists every map and both ratios.
[manifest.json](manifest.json) includes full provenance and checksums.
