# The Spice Rush — Hackathon Game Server

**Read the [Game Manual](docs/GAME_MANUAL.md) first** to understand the rules and phases before setting up the server or bot.

A real-time spice-trading competition for ~20 rival houses. Each team writes an AI agent that bids for outposts, signs contracts with drills, sets spice prices and competes to supply the tribes. Houses are ranked by net worth at game end.

The browser interfaces present the Spice Basin through original desert-world names and the bundled desert atlas.

| Story term | API representation |
|---|---|
| House | team |
| Outpost | store |
| Drill | supplier |
| Tribe | zone population |
| Spice | PRODUCE / STANDARD |

The bundled locations use names such as Goldsand Trading Post and Amber Supply Cooperative. API responses include their stored names and IDs; discover them at runtime. Uploaded location names may receive numeric suffixes to avoid collisions with existing maps.

Ratings compare actual sales within each zone and tick: the zone's average price is weighted by units sold, and each zone's price adjustment is weighted by its share of that store's total sales. Unsold listings and zones with only one selling store have no price-based rating effect; fulfillment rewards and stockout penalties still apply. See [How Ratings Work](docs/GAME_MANUAL.md#how-ratings-work) for formulas and a worked example.

---

## Prerequisites

- Java 25 (SapMachine JDK recommended)
- Maven 3.9+ (`mvn` on your PATH)
- Python 3.10+ (for the reference bot; no extra packages), or Go 1.22+ for the original Go implementation

The `curl` examples use Bash syntax, including line continuations. On Windows, run them in Git Bash. The Maven and Go commands also work in PowerShell.

---

## 1. Start the server (local)

```bash
cd game-server
mvn spring-boot:run "-Dspring-boot.run.profiles=local"
```

Server starts at `http://localhost:8080`, bound to loopback. The H2 browser console is disabled by default.

In IntelliJ, run `com.hackathon.retail.RetailSimApplication` with **Program arguments** set to `--spring.profiles.active=local`. Passing only `local` does not activate the profile.

Local profile uses H2 in-memory DB. **Every restart wipes all data** — teams are re-seeded automatically from the Liquibase changeset.

Local server defaults (game timing is supplied when creating a game):

- Tick interval: 2,000 ms
- Auction round duration: 10 seconds
- Admin secret: `changeme-local`

The playing length is required per game as `playingTicks`. Game Management and the Player Console's local shortcut share a default of **50 ticks at 2,000 ms**: **100 seconds (1 minute 40 seconds)** of PLAYING, plus auction time.

Outside the `local`/`test` profiles, set `ADMIN_SECRET` to a random secret of 32–256 characters.

---

## 2. Team API keys

The local profile enables the demo seed context and pre-seeds teams on startup. Keys for local practice:

| Team | API Key |
|---|---|
| Team Alpha | `alpha-key-0000000100000000000000` |
| Team Beta | `beta-key-00000000200000000000000` |
| Team Gamma | `gamma-key-0000000300000000000000` |
| Team Delta | `delta-key-0000000400000000000000` |
| Team Epsilon | `epsilon-key-00000050000000000000` |
| Team Zeta | `zeta-key-00000006000000000000000` |
| Team Eta | `eta-key-000000007000000000000000` |
| Team Theta | `theta-key-0000000800000000000000` |
| Spectator | `spectator00000000000000000000000` |

A fresh database without the demo seed context has no seeded teams. Open **Team Management** from the [admin dashboard](http://localhost:8080/admin/dashboard.html) to register teams individually, create up to 30 named houses, or generate 1–1,000 random teams per batch. Generated API keys are displayed once; save them immediately. The database stores only SHA-256 hashes. Keys can be reset from Team Management if lost.

Register a team named `Spectator` for read-only access. Select player teams in Game Management when creating a game; exclude Spectator from the participating roster. Unused teams can be deleted, but teams referenced by saved games or activity, or with live connections, are retained.

The examples below use local demo credentials. For a hosted server, use its HTTPS URL and the credentials issued for that environment.

---

## Running order (important)

**For local practice, start from the [Player Console](http://localhost:8080/player/index.html).**

1. **Start the server** with the `local` profile using [section 1](#1-start-the-server-local). It boots into `LOBBY`.
2. **Open `http://localhost:8080/player/index.html`.** Enter a team key, such as `alpha-key-0000000100000000000000`, and select **Connect to game**.
3. **Connect the other players or bots** before starting. Use a distinct team key for each player or bot; see [section 4](#4-run-the-reference-bot-optional) for the reference bot.
4. **Open Organizer controls in the Player Console.** Enter `changeme-local` (or your `ADMIN_SECRET` override) in **Organizer secret**, then select **Start default game**.
5. **Bid in the auction**, then trade when PLAYING begins automatically. Keep the Player Console open to manage stores, supply and prices.

**Start default game** creates and publishes a local practice game when needed, then starts the auction immediately. The [admin lobby](http://localhost:8080/admin/lobby.html) is for organizers to monitor readiness and manage a configured game; the Player Console provides the local setup shortcut and the controls competitors use to play.

For a custom map, roster or settings, [create and publish a game](#3-initialize-a-game) before connecting players and bots. **Start default game** will then start that published game. Organizers can also use the [auction API](#5-start-the-auction).

Readiness is informational; the organizer decides when to start the auction. Starting the auction assigns the configured starting balance to every selected team. Once all auction rounds close, PLAYING starts automatically; simulation ticks run from 1 through `playingTicks`, and the final `tick` event carries phase `FINISHED`.

### Local practice preset

When the Player Console creates a game, it includes all registered player teams and uses the first available map. It shares Game Management's defaults: **100,000 starting cash, 50 ticks at 2,000 ms (100 seconds of PLAYING), and 10-second auction rounds**. Demand, ratings and contract limits use the server defaults:

| Setting | Local practice value |
|---|---|
| Initial store rating | 3.0 |
| Demand per customer per tick | 1.5 |
| Fulfillment reward scale | 0.02 |
| Stockout penalty scale | 0.05 |
| Maximum contract duration | 10% of the configured game ticks (`maxContractDurationFraction: 0.1`): **5 ticks** in this preset |

Game Management can remember your edits; the local shortcut uses these defaults when it creates a game. To use custom settings, create and publish that game first. The manual's default-based examples use the same demand, rating and contract settings.

---

## 3. Initialize a game

For custom local practice or organizer setup, create a game in Game Management or use the request below. The [Player Console quick start](#running-order-important) handles this step automatically for its local preset. This request configures 500 ms per tick, 1,800 playing ticks (about 15 minutes), and 2-second auction rounds. Game duration is specified as the required `playingTicks` field. Discover team IDs with `GET /admin/teams` and replace the example roster as needed.

The nominal PLAYING duration in minutes is `playingTicks × tickIntervalMs / 60,000`; auction time and processing delays add to the total elapsed time. [GameProperties.java](game-server/src/main/java/com/hackathon/retail/config/GameProperties.java) supplies defaults for tick and auction timing; the playing tick count is supplied per game.

```bash
curl -X POST http://localhost:8080/admin/game/init \
  -H "X-Admin-Secret: changeme-local" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Local practice",
    "tickIntervalMs": 500,
    "playingTicks": 1800,
    "auctionRoundDurationSeconds": 2,
    "startingBalance": 100000,
    "participatingTeamIds": [1, 2, 3, 4, 5],
    "mapId": null
  }'
```

| Field | Description |
|---|---|
| `name` | Required game name, up to 200 characters |
| `competitionLabel` | Optional label grouping games into one competition, up to 255 characters |
| `tickIntervalMs` | Required milliseconds between ticks, 500–60,000 |
| `playingTicks` | Required number of ticks in PLAYING, 1–100,000 |
| `auctionRoundDurationSeconds` | Required seconds per auction round, 1–600 |
| `startingBalance` | Required starting cash per team, 1–10,000,000; assigned at auction start |
| `participatingTeamIds` | Nonempty list of registered player team IDs |
| `mapId` | Map ID; omitted or `null` uses Default if it exists. Otherwise upload and select a map |

Optional auction, contract, rating, demand and visibility fields are listed in [GameInitRequest.java](game-server/src/main/java/com/hackathon/retail/dto/GameInitRequest.java). `PUT /admin/game/{id}` uses the same request body to replace a DRAFT game's settings and roster.

The game's `initialRating` (default **3.0**) applies to every store. Changing it in a DRAFT updates that game's starting ratings, including any newly selected stores. All stores begin the auction at the game's configured initial rating.

The response contains `gameId`. Replace `{id}` below with that value. The game starts in **DRAFT** status. Publish it to **CREATED** status to select its map and roster and open a fresh **LOBBY**, then connect the bot:

```bash
curl -X POST http://localhost:8080/admin/game/{id}/publish \
  -H "X-Admin-Secret: changeme-local"
```

---

## 4. Run the reference bot (optional)

`playbot` contains a Python reference bot that bids, signs contracts and sets prices automatically. Requires Python 3.10+, with no extra packages. The original Go implementation is also available; see the [bot README](playbot/README.md).

While the server is in **LOBBY**, start the bot before selecting **Start default game** in the Player Console. For a custom game, initialize and publish it first. Run from the repository root:

```sh
cd playbot
python3 bot.py --api-key beta-key-00000000200000000000000
```

This uses the local Team Beta key and `http://localhost:8080`, so you can play as Team Alpha in the browser. On Windows, use `py` or `python` instead of `python3` if needed. For another server/team, use `--server https://YOUR_SERVER --api-key YOUR_TEAM_KEY`. Each browser player and bot needs a distinct team key. The Python bot defaults to 5-tick contracts, matching the local preset; use `--contract-dur` to match a custom game's limit.

Wait until the bot is connected before starting the auction from **Organizer controls** in the Player Console. Organizers can also verify readiness through [Monitor](#7-monitor). The bot exits when the game finishes; **Ctrl+C** stops it early.

See the [bot README](playbot/README.md) for options and running additional instances.

---

## 5. Start the auction

For local browser practice, use **Organizer controls → Start default game** at [the Player Console](http://localhost:8080/player/index.html), following [Running order](#running-order-important). The request below starts an already configured and published game.

**Start only after the participating teams are connected and ready in the lobby** — see [Running order](#running-order-important), [Run the reference bot](#4-run-the-reference-bot-optional) and [Monitor](#7-monitor). The first round opens immediately.

```bash
curl -X POST http://localhost:8080/admin/game/{id}/start-auction \
  -H "X-Admin-Secret: changeme-local"
```

Replace `{id}` with the game ID returned by the init call. You can also use the admin dashboard buttons.

The default auction strategy offers stores one at a time. Use the current `roundId` from auction SSE events; the example below assumes round 1 is open and Team Alpha bids 5000:

```bash
curl -X POST http://localhost:8080/auction/bid \
  -H "X-Api-Key: alpha-key-0000000100000000000000" \
  -H "Content-Type: application/json" \
  -d '{"roundId": 1, "amount": 5000}'
```

Each store is offered once. Rounds default to 10 seconds; the practice-game request above uses 2 seconds. Only the game's selected player teams participate. The default cap is two stores per team, with a 500 ms cooldown between admitted attempts, including invalid bids. A bid must exceed the current high bid; equal bids are rejected, and the leader cannot raise its own bid. At closing, the highest bid whose team still qualifies and can pay wins; if no bid can win, the store stays unowned.

Once every team in the participating roster owns the configured maximum number of stores (two by default), the server closes remaining rounds without further awards or charges and starts PLAYING immediately. The same rule applies to both auction strategies; actual ownership on the selected map determines whether the cap has been reached.

**Our competition uses SEQUENTIAL auctions only.** The team's simulators (`pybot/spicesim`, `playbot`) support only SEQUENTIAL and reject ZONE_PARALLEL; see [AGENTS.md](AGENTS.md). For reference, the server also supports `auctionStrategy: ZONE_PARALLEL`, which offers groups of stores concurrently. Bids do not reserve cash or store slots across rounds. Rounds close in descending order of their highest bid (ties by leading-bid timestamp), so earlier awards can force a later round to use a lower bid. Check the store's owner after closing; `currentLeader` in auction events remains the highest bidder even for a fallback award.

Server defaults come from [GameProperties.java](game-server/src/main/java/com/hackathon/retail/config/GameProperties.java) and the active profile. Per-game auction values are published as `auctionSettings` by `GET /game/state`. See [auction rules](docs/GAME_MANUAL.md#auction).

---

## Maps

The game world (zones, stores, suppliers) is packaged into named **Maps**. Local runs include a Default map loaded from classpath YAMLs. A fresh production database starts without maps, teams, or games: upload a map in Map Management, create or generate teams in Team Management, then select the map and teams in Game Management to configure and start a game.

### Upload a map

A map is a ZIP file containing four YAML files at its root:

| File | Contents |
|---|---|
| `map.yaml` | `name` and `description` |
| `stores.yaml` | Store definitions (name, shelf capacity); starting rating comes from the game's `initialRating` (default 3.0) |
| `zones.yaml` | Zone definitions (name, population, store membership) |
| `suppliers.yaml` | Supplier definitions (category, quality tier, cost, capacity) |

Optional root files are `generation.json` for saved configuration and `outline.json`, `stores-geo.json`, `zones-geo.json` for rendering. Include all three geometry files together if supplying map visuals. Other archive members and nested directories are rejected.

```bash
curl -X POST http://localhost:8080/admin/map/upload \
  -H "X-Admin-Secret: changeme-local" \
  -F "file=@my-map.zip"
```

Returns `mapId` and `name`. Use that `mapId` in `POST /admin/game/init`.

### Map endpoints

```bash
# List all maps
curl http://localhost:8080/admin/maps \
  -H "X-Admin-Secret: changeme-local"

# Map detail (zone/store/supplier counts)
curl http://localhost:8080/admin/map/{id} \
  -H "X-Admin-Secret: changeme-local"

# Delete a map (cannot delete "Default")
curl -X DELETE http://localhost:8080/admin/map/{id} \
  -H "X-Admin-Secret: changeme-local"
```

Open **Maps** from the admin dashboard to upload, browse and delete maps. Select a map when creating a game in **Game Management**.

---

## 6. Start the game

The auction transitions to the PLAYING phase **automatically** once all auction rounds have closed. Set prices on stores as soon as you own them during AUCTION, then submit supplier contracts during PLAYING. Contracts start QUEUED and first deliver on the tick after activation; queue time consumes their fixed lifetime. Stock with no selling price is sold for free. See the [tick order](docs/GAME_MANUAL.md#playing) and [contract timing example](docs/GAME_MANUAL.md#contract-lifecycle).

The manual endpoint also requires all auction rounds to be closed; an early request returns HTTP 409:

```bash
curl -X POST http://localhost:8080/admin/game/{id}/start-game \
  -H "X-Admin-Secret: changeme-local"
```

---

## 7. Monitor

Organizers can open the admin dashboard, then select **Lobby** for phase, tick and team readiness, or the results/leaderboard pages for standings. Competitors connect and play through [the Player Console](http://localhost:8080/player/index.html).

```
http://localhost:8080/admin/dashboard.html
```

Lobby readiness as JSON: during LOBBY, `active` means the team has identified via `GET /teams/me`, and `connected` means it has a live SSE stream. Identification is preserved when the auction starts. Teams on the roster can also identify during AUCTION or PLAYING. Connect before the auction to avoid missing bids; roster selection alone does not count as participation.

```bash
curl http://localhost:8080/admin/lobby \
  -H "X-Admin-Secret: changeme-local"
```

Live leaderboard:

```bash
curl http://localhost:8080/leaderboard \
  -H "X-Api-Key: spectator00000000000000000000000"
```

Final classifications refer to the current game: **DNS (Did not start)** means no identification, accepted bid or auction win; **DNQ (Did not qualify)** means the team identified or placed an accepted bid but won no store. **DSQ (Disqualified)** is set by the organizer and takes precedence. See the [manual's classification rules](docs/GAME_MANUAL.md#finished).

Spectator SSE stream for monitoring alongside a running bot:

```bash
curl -N http://localhost:8080/stream -H "X-Api-Key: spectator00000000000000000000000"
```

Game state:

```bash
curl http://localhost:8080/game/state \
  -H "X-Api-Key: spectator00000000000000000000000"
```

---

## 8. Play by hand (Player Console)

A human-playable browser client with a live request/response log — the fastest way to learn
the API before writing a bot. Served same-origin by the game-server:

```
http://localhost:8080/player/index.html
```

For local practice, connect with a team key, open **Organizer controls**, enter `changeme-local` (or your `ADMIN_SECRET` override), and select **Start default game**. Connect opponents first; this action starts the auction immediately. Follow [Running order](#running-order-important) for the complete local setup.

Connect with a team key and play the auction and game by hand — bid, sign/cancel supplier
contracts, set prices — while every action shows the exact API call a bot would make. The map
uses the bundled desert atlas or the selected map's uploaded geometry, with overlapping
zones and live store ownership; no third-party map tiles are used at runtime. See
[`player-console/README.md`](player-console/README.md).

---

## 9. Reset

For the next match, finish or cancel the active game, then create and publish a new draft. Publication resets live state and opens a fresh LOBBY. Cancelling during AUCTION/PLAYING archives the current results, saves status `CANCELLED`, and sends phase `FINISHED` to players; cancelling a DRAFT/CREATED game does not produce a results snapshot.

The manual reset endpoint cancels any active game, archives its results if it is in AUCTION/PLAYING, then clears live game state and returns to LOBBY:

```bash
curl -X POST http://localhost:8080/admin/reset \
  -H "X-Admin-Secret: changeme-local"
```

This clears live auctions, contracts, inventory, prices and transactions; clears the selected map/roster and final leaderboard; resets ownership, ratings and the tick counter; zeroes balances and revenue; and marks teams as unidentified (`active: false`). Teams and saved game records remain. Existing SSE connections can remain connected.

After **Reset game** in the Player Console, connect players and bots again, then select **Start default game** to create and start a fresh match. Finished/cancelled results and saved drafts are retained. The reference bot exits when a running match is cancelled; restart it before starting the next match.

---

## Common pitfalls

- **Stale API key** — a local server restart wipes H2. Seeded keys return to the table above; keys for newly created teams or reset credentials are lost. Recreate those teams and save their new keys.
- **Bot misses auction** — start the bot *before* `start-auction` and verify it's connected/ready in the lobby. A team that missed the auction has no stores to trade from.
- **Missing admin secret** — activate the `local` profile for local practice. Other non-test profiles require a random `ADMIN_SECRET`; Spring's generated security password is unrelated.
- **H2 console** — disabled by default. To enable locally, set `development.h2-console-enabled: true` in [application-local.yml](game-server/src/main/resources/application-local.yml). Then open `http://localhost:8082` (JDBC URL: `jdbc:h2:mem:retailsim`, user `sa`, no password).

---

## REST API quick reference

All examples below use Team Alpha (`alpha-key-0000000100000000000000`). Replace with your own key.

Game reads require valid credentials. Before a game is published, local reads use the Default map; an unseeded environment can return empty world data. Publishing selects the game's map and roster. Trading requires the appropriate phase, a participating player team and ownership of the target store. Replace sample store, supplier and contract IDs with IDs returned by the API.

```bash
# Your team info
curl http://localhost:8080/teams/me \
  -H "X-Api-Key: alpha-key-0000000100000000000000"

# Current game phase and tick
curl http://localhost:8080/game/state \
  -H "X-Api-Key: alpha-key-0000000100000000000000"

# List suppliers
curl http://localhost:8080/suppliers \
  -H "X-Api-Key: alpha-key-0000000100000000000000"

# Sign a supplier contract (supplierId=1, storeId=2, 10 units/tick at 50/unit for 5 ticks)
curl -X POST http://localhost:8080/contracts \
  -H "X-Api-Key: alpha-key-0000000100000000000000" \
  -H "Content-Type: application/json" \
  -d '{"supplierId": 1, "storeId": 2, "quantityPerTick": 10, "offeredPrice": 50, "durationTicks": 5}'

# Cancel a contract
curl -X DELETE http://localhost:8080/contracts/7 \
  -H "X-Api-Key: alpha-key-0000000100000000000000"

# Set pricing on a store (storeId=2)
curl -X PUT http://localhost:8080/stores/2/pricing \
  -H "X-Api-Key: alpha-key-0000000100000000000000" \
  -H "Content-Type: application/json" \
  -d '{"productCategory": "PRODUCE", "qualityTier": "STANDARD", "price": 60}'

# Store details
curl http://localhost:8080/stores/2 \
  -H "X-Api-Key: alpha-key-0000000100000000000000"

# Leaderboard
curl http://localhost:8080/leaderboard \
  -H "X-Api-Key: alpha-key-0000000100000000000000"
```

### Team endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/teams/me` | team | Team info; identifies you in LOBBY, or in AUCTION/PLAYING if you are on the roster |
| `PUT` | `/teams/me` | team | Set a unique display name during LOBBY |
| `GET` | `/game/state` | team/admin | Current phase, tick and visible world data |
| `GET` | `/game/map` | team/admin | Selected map ID and optional renderer geometry |
| `GET` | `/stream` | team/admin (header) | SSE event stream |
| `POST` | `/auction/bid` | team | Place a bid |
| `GET` | `/suppliers` | team/admin | List suppliers for the selected map |
| `GET` | `/admin/supplier-links` | team/admin | ACTIVE supplier/store/team links when player visibility is enabled; Spectator/admin also see QUEUED links |
| `POST` | `/contracts` | team | Sign a supplier contract |
| `DELETE` | `/contracts/{id}` | team | Cancel a contract |
| `PUT` | `/stores/{id}/pricing` | team | Set store pricing |
| `GET` | `/stores/{id}` | team/admin | Store details, subject to visibility settings |
| `GET` | `/leaderboard` | team | Current rankings |

### Admin endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/admin/game/init` | admin | Create a new game (DRAFT status) |
| `GET` | `/admin/teams` | admin | List teams without API keys |
| `POST` | `/admin/teams` | admin | Register a team; return its generated key once |
| `POST` | `/admin/teams/bulk` | admin | Create 1–1,000 random player teams from an integer `count`; return all generated name/key pairs once |
| `POST` | `/admin/teams/named-bulk` | admin | Create 1–30 houses from a `names` array; validate the entire batch and return all name/key pairs once |
| `POST` | `/admin/teams/{id}/reset-key` | admin | Generate a new key for one team; return it once |
| `POST` | `/admin/teams/reset-keys` | admin | Generate new keys for all teams; return them once |
| `DELETE` | `/admin/teams` | admin | Delete eligible teams; return `deletedCount` and `skipped` teams with reasons |
| `DELETE` | `/admin/teams/{id}` | admin | Delete an unused team and revoke its credential; 409 if referenced or connected |
| `GET` | `/admin/games` | admin | List saved games, newest first |
| `PUT` | `/admin/game/{id}` | admin | Replace a DRAFT game's settings and roster using the init request body |
| `DELETE` | `/admin/game/{id}` | admin | Delete a DRAFT game |
| `POST` | `/admin/game/{id}/publish` | admin | Publish game DRAFT → CREATED |
| `POST` | `/admin/game/{id}/start-auction` | admin | Begin auction phase |
| `POST` | `/admin/game/{id}/start-game` | admin | Start PLAYING only after all auction rounds close |
| `POST` | `/admin/game/{id}/cancel` | admin | Cancel the game |
| `GET` | `/admin/game/{id}/status` | admin | Game status and details |
| `GET` | `/admin/game/{id}/results` | admin | Archived standings, stores and suppliers; `resultsAvailable: false` until a finished/cancelled snapshot exists |
| `POST` | `/admin/game/{gameId}/team/{teamId}/disqualify` | admin | Set a participating team's classification to DSQ; body `{"reason": "..."}` |
| `DELETE` | `/admin/game/{gameId}/team/{teamId}/disqualify` | admin | Clear a team's classification and disqualification reason |
| `PATCH` | `/admin/game/{id}/competition-label` | admin | Set a competition label with `{"label": "..."}`; null/blank clears it |
| `GET` | `/admin/competitions` | admin | List distinct competition labels |
| `GET` | `/admin/competitions/{label}/classification` | admin | Round scores and overall standings for a competition; URL-encode the label |
| `POST` | `/admin/start-auction` | admin | Begin auction phase (legacy entry point) |
| `POST` | `/admin/start-game` | admin | Start PLAYING only after all auction rounds close |
| `POST` | `/admin/reset` | admin | Reset game state |
| `GET` | `/admin/status` | admin | Server status (phase, tick, SSE connections, lobby) |
| `GET` | `/admin/lobby` | admin | Per-team lobby readiness (identified + connected) |
| `POST` | `/admin/map/upload` | admin | Upload a ZIP map (multipart) |
| `GET` | `/admin/maps` | admin | List all maps |
| `GET` | `/admin/map/{id}` | admin | Map detail (counts) |
| `GET` | `/admin/map/{id}/archive` | admin | Download the uploaded ZIP; 404 if no archive exists |
| `GET` | `/admin/map/{id}/configuration` | admin | Saved `gameConfiguration` from `generation.json`; 404 if unavailable |
| `DELETE` | `/admin/map/{id}` | admin | Delete a map; Default is protected, referenced maps return 409 |

### Health and metrics endpoints

These operational APIs use the same server port.

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health` | none | Server health status; component details are hidden |
| `GET` | `/metrics` | admin | List available metric names |
| `GET` | `/metrics/{metricName}` | admin | Metric measurements and tags; optional `tag=key:value` filters |

Auth headers: teams use `X-Api-Key: alpha-key-0000000100000000000000` (replace with your key); admin uses `X-Admin-Secret: changeme-local`.
For SSE, use the same authentication header. URL credentials are rejected. Each identity has one stream: opening another with the same key replaces its existing connection. Use Spectator for monitoring alongside a bot. Streams default to a 30-minute lifetime and 15-second heartbeats; reconnect with backoff for a current snapshot. Request, contract, history and stream limits are configured in [application.yml](game-server/src/main/resources/application.yml).

The game uses one product with uniform quality: `productCategory: PRODUCE`, `qualityTier: STANDARD`. `STANDARD` is a fixed API/storage identifier; players have no quality choice. All suppliers deliver this same product, and each store needs one selling price.

API errors return JSON such as `{"error": "<message>"}`; game-rule errors also include a `code`. Field validation returns HTTP 400 with `{"errors": {"field": "message"}}`, while invalid JSON returns HTTP 400 with an `error` message.

The write-request fields `price`, `offeredPrice`, `amount`, `quantityPerTick`, and `durationTicks` require JSON integers. Use `"amount": 125`; decimals (`125.0`, `125.9`), exponent notation (`1e2`), quoted numbers (`"125"`), and missing/null values are rejected. Values are never rounded or truncated.

| Fields | Allowed range (inclusive) |
|---|---|
| Retail `price` | `1` to `1,000,000` |
| Contract `offeredPrice` | Supplier's listed `pricePerUnit` to `1,000,000` |
| Auction `amount` | Published `auctionSettings.minBid` to `auctionSettings.maxBid` (default `1` to `1,000,000`) |
| Contract `quantityPerTick` | `1` to the chosen supplier's total `capacityPerTick` |
| Contract `durationTicks` | `1` to `max(1, min(playingTicks, floor(playingTicks × maxContractDurationFraction)))`; the default fraction is `0.1` |

Invalid numeric formats or out-of-range values return HTTP 400 without creating a bid/contract, charging the team, or changing an existing price. Valid integer requests still undergo the normal affordability and game-rule checks.

Contract budgets default to 256 QUEUED/ACTIVE contracts and 5,000 total submitted contracts per team since reset, including cancelled/expired ones. Reaching either limit returns HTTP 429 with `CONTRACT_LIMIT`.

The catalog is defined in [products.yaml](game-server/src/main/resources/config/products.yaml). The bundled [suppliers.yaml](game-server/src/main/resources/config/suppliers.yaml) defines seven suppliers with a combined capacity of **5,027 units per tick** and listed prices of **18–24** per unit, all supplying `PRODUCE/STANDARD`. Contract offers must meet the chosen supplier's listed price.

Pricing rejects pairs outside the catalog with HTTP 400. Uploaded map ZIPs must also use the same pair in every supplier definition. Demand uses the average listed supplier price for the product in the selected map; inventory scoring uses its cheapest listed price.

The catalog loads at startup; bundled map fixtures load only in local/test profiles. Existing database maps keep their stored definitions; editing YAML does not migrate them. Restart the local in-memory server for fresh bundled data. For a persistent database, upload a new map and select it for a new game. Startup validates all stored suppliers against the catalog, including inactive maps.

---

## Docs

- Game manual: [`docs/GAME_MANUAL.md`](docs/GAME_MANUAL.md)
- Bot README: [`playbot/README.md`](playbot/README.md)
- Player console: [`player-console/README.md`](player-console/README.md)
