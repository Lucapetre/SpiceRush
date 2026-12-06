# The Spice Rush — Game Manual

In the Spice Basin, each team is a house. Stores are outposts, suppliers are drills, and zone populations are tribes. The single product appears as Spice in the console; the API uses the identifiers `PRODUCE` and `STANDARD`.

Write a **bot** — a program that connects to the server, reads game state, and acts automatically — to compete. You can also practice by hand using the [Player Console](../SERVER_README.md#8-play-by-hand-player-console). The simulation runs in real time (2-second ticks by default); react to server events rather than a fixed clock of your own.

---

## How the Competition Works

You get two things to develop against:

- **The game server** — the same code that runs the competition. Run it with the `local` profile to develop and test. That profile uses an in-memory database, so every server restart is a clean slate.
- **A reference "dumb" bot** — a naive agent that plays the whole game (bids, contracts, prices). Use it to learn the mechanics and as a sparring partner.

**For local practice, start from the [Player Console](http://localhost:8080/player/index.html):**

1. Start the server with the `local` profile using the [README setup instructions](../SERVER_README.md#1-start-the-server-local).
2. Open **http://localhost:8080/player/index.html**, enter a team key such as `alpha-key-0000000100000000000000`, and select **Connect to game**.
3. Connect any opponents or reference bots with distinct team keys before starting.
4. In the Player Console, open **Organizer controls**, enter `changeme-local` (or your `ADMIN_SECRET` override) in **Organizer secret**, and select **Start default game**. This creates and publishes a local game if needed, then starts the auction immediately. PLAYING begins automatically when the auction ends.

Use the Player Console to bid, manage your stores, order supply and set prices. The [admin lobby](http://localhost:8080/admin/lobby.html) is for organizers to monitor readiness and manage a configured game. For custom maps or settings, follow the [README running order](../SERVER_README.md#running-order-important). **On competition day** the organizers run the authoritative server and choose its game configuration.

Local and hosted games use the same engine. Organizers can configure balances, timing, auction strategy, demand, ratings, contract limits, visibility, map and roster. Numbers below are server defaults unless marked as examples. The Player Console's **Start default game** shares Game Management's [local practice defaults](../SERVER_README.md#local-practice-preset): **50 ticks at 2 seconds (100 seconds of PLAYING), 10-second auction rounds**, and the default demand, rating and contract settings used below. A previously published game keeps its own settings. The organizers provide the settings for your competition; use those values in the formulas. Request and stream budgets are server settings. Read effective auction values from `auctionSettings` in `GET /game/state` during LOBBY/AUCTION/PLAYING and obtain other game settings from the organizers.

**Do not hardcode the map.** The local Default map comes from `game-server/src/main/resources/config` (`zones.yaml`, `stores.yaml`, `suppliers.yaml`). Organizers can upload and select a different map. Discover zones, populations, stores, shelf capacities and suppliers at runtime (`GET /game/state`, `GET /stores/{id}`, `GET /suppliers`).

To run the server and reference bot, follow the project [README](../SERVER_README.md).

---

## Your Team and API Key

Your team is **pre-registered**. Organizers create one team per group and give you a name and an **API key** — there is no sign-up. Send the key as a header on every request:

```
X-Api-Key: <your-api-key>
```

URL credentials (`?apiKey=`) are **rejected** (400). Use the header for the SSE stream too.

**Organizers and local testing:** Open **House Management** (`/admin/teams.html`) to create up to **30 houses with specific names**, one per line; blank lines are ignored. Names use the same validation as individual creation, with up to 40 characters each. An invalid or duplicate name rejects the whole batch. Keys are shown only after creation: save them using **Show all / Copy all**, then select the houses in **Game Management** when configuring a game. Individual creation and random batches are also available; see the [README](../SERVER_README.md) for organizer setup.

---

## The Goal

Run a retail business. Your score is your **net worth** at the end; competition standings also account for the classifications described below:

```
net worth = cash balance
          + inventory on your shelves, valued at the lowest supplier price for the product
          + refund value of your QUEUED/ACTIVE contracts (current cancellation value, incl. penalty)
```

CANCELLED/EXPIRED contracts contribute zero. Net worth is recomputed from live state every PLAYING tick (including the last), on leaderboard requests, and when a bot connects. It does not accumulate. Store purchase prices have no resale value in this formula; sales revenue is already reflected in cash. The final leaderboard is frozen when the game finishes.

**Example:** cash of 10,000, 100 units of inventory valued at the map's cheapest supplier price of 18, and live contracts with a cancellation value of 1,200 give `10,000 + 100 × 18 + 1,200 = 13,000` points. The contract value already includes the cancellation penalty.

---

## Phases

```
LOBBY → AUCTION → PLAYING → FINISHED
```

The organizer creates a **DRAFT** game and publishes it as **CREATED**, selecting its map and roster and opening a fresh LOBBY. DRAFT/CREATED are saved-game statuses; players see the phase diagram above. Starting the auction assigns each participating team its starting balance. The server advances automatically to PLAYING when all rounds close and to FINISHED after the configured `playingTicks`. Cancelling during AUCTION or PLAYING saves the game as **CANCELLED**, stops simulation, and sends players a `tick` event with phase **FINISHED**. Cancelling a DRAFT/CREATED game leaves the live phase unchanged.

Read `GET /game/state` at startup and reconnect. During LOBBY/AUCTION, use game-state reads and `auction` events for phase changes; continuous `tick` events arrive during PLAYING and carry its phase. The tick counter stays at 0 through the auction; the first simulation tick is 1.

A well-formed bid, contract or price request in a disallowed phase returns **409** (`WRONG_PHASE`). Invalid/missing credentials return **401**; a non-participating or classified team gets **403**, and ownership failures can return **400**. Read endpoints still require credentials before a game is published; world reads use the local Default map or empty data where no map exists. Reading a store outside the selected map returns **404**; a contract or price write targeting an out-of-map store/supplier returns **409** (`OUTSIDE_GAME_MAP`).

### LOBBY

- Call `GET /teams/me` to mark your team **active** (identified), then open `GET /stream` to become **connected**. Only player teams in the game's configured roster can participate; connecting does not add you to it. Spectator is read-only.
- Identification carries into the auction. If you join late, teams on the roster can still identify with `GET /teams/me` during AUCTION or PLAYING. An accepted bid also counts as participation in the current game, even without prior identification. Connect before the auction so you can bid in every round.
- Optionally set a display name: `PUT /teams/me` `{ "displayName": "Trader" }` (**LOBBY only**). Names are trimmed, Unicode NFC, at most 40 code points, with at least one visible character. Control/direction characters → 400; a name matching another team's fixed or display name after case/whitespace/format normalization → 409 `DISPLAY_NAME_TAKEN`. Always use the stable `teamName` for identity.
- Inspect the world before bidding: `GET /game/state` (stores/zones), `GET /stores/{id}` (shelf capacity). Map order does **not** predict auction order.

### AUCTION

Each store is auctioned **once**. The default strategy is **SEQUENTIAL**; organizers can choose **ZONE_PARALLEL** to offer groups of stores concurrently. Defaults: **100,000 starting cash, 10-second rounds, max 2 stores per team, 500 ms between admitted bid attempts, bids 1–1,000,000.** Read `auctionSettings` in `GET /game/state` for effective values. Store counts come from the map; participants come from the configured roster.

- `auction` SSE events give round id, store, high bid, leader, and an absolute deadline. The server polls by default every 250 ms and broadcasts changed round state, so unchanged rounds do not emit on every poll. Snapshots can be stale; deadlines never extend; reconnect to recover.
- Bid: `POST /auction/bid` `{ "roundId": <id>, "amount": <int> }`. Must be an affordable JSON **integer** above the current high bid and within bounds. Decimals, exponents, strings, null → 400. Equal bids are rejected. You cannot raise or withdraw a leading bid. Acceptance must land before the deadline, so allow for latency.
- Every admitted attempt (even rejected ones) consumes the cooldown. Too-fast → **429** `BID_RATE_LIMITED` with `retryAfterMs`/`Retry-After`; reconnecting or changing rounds does not bypass it.
- Errors: invalid bid/insufficient funds 400; bad key 401; non-participant 403; wrong phase/round, expiry, store-cap, or already-leading 409. On `GAME_RESET` (409) refresh state before retrying.
- At closing, bids are tried from highest to lowest until a participating team below the store cap can pay. The winner pays its accepted bid once; other teams pay nothing. If no bid can win, the store stays unowned (no re-auction). **Keep cash for stock**; spending everything leaves you unable to buy goods. Contracts require PLAYING, which cannot begin until the auction finishes.

The auction ends early when **every team in the game's participating roster owns the configured maximum number of stores** (2 by default). Remaining rounds close without further awards or charges, and PLAYING begins automatically. Only stores on the selected map count toward this check. Spectators and registered teams outside the roster do not delay it; a roster team still below the cap keeps the auction running normally. This applies to both SEQUENTIAL and ZONE_PARALLEL and uses actual awarded ownership, not leading bids.

In **ZONE_PARALLEL**, bids in other open rounds do not reserve cash or store slots. A batch closes in descending order of each round's highest bid, with ties resolved by the leading bid's timestamp. A team that wins one store may then lack cash or slots for another, allowing a lower bid to win there. `CLOSED` events report `winOutcome` (`HIGH_BIDDER`, `FALLBACK`, `NO_BIDS`, `NO_WINNER`); `currentLeader` and `currentHighBid` still describe the highest bid. Confirm the awarded owner with `GET /game/state` or `GET /stores/{id}`.

### PLAYING

Begins automatically when the auction completes. The main phase.

**A tick** is one simulation step: the server advances the whole world at once (deliveries, contract activation/expiry, shopping, ratings), then broadcasts results. Everything "per tick" is measured in these steps, not seconds. Tick interval is configured per game (2 seconds by default); the README's custom game example uses 500 ms. Processing delays can affect wall-clock timing, so **pace off `tick` events**, each carrying the tick number.

**Game length** is configured per game with the required `playingTicks` field (1–100,000). The nominal PLAYING duration is `playingTicks × tickIntervalMs / 1,000` seconds: the local default of 50 ticks at 2,000 ms gives 100 seconds (1 minute 40 seconds). Auction time and processing delays add to the total elapsed time.

**Core loop:** win a store → set its price → sign a contract during PLAYING → wait for activation and deliveries → customers buy → you earn revenue. Prices can be set during AUCTION as soon as you own a store. Set them before the first delivery: stock with no price sells for free.

**What the server does each tick, in order:**

1. **Increment** the tick counter.
2. **Deliver** goods from contracts already ACTIVE at the start of the tick, capped by shelf space.
3. **Expire** overdue QUEUED contracts, then **activate** queued ones that fit in supplier capacity (highest `offeredPrice` first). Newly activated contracts deliver *next* tick.
4. **Expire** ACTIVE contracts at `endTick` and release their supplier capacity.
5. **Shop** — per zone, split population across stores by rating; max demand = `round(customers × DEMAND_PER_CUSTOMER)`; price reduces willing demand; stock is split across a store's zones; revenue credited to owners. Ratings are fixed during shopping.
6. **Re-rate** — update each store's single shared rating once (fulfillment + price comparison), clamped to the floor/ceiling.
7. **Score and finish if due** — recompute net worth; at `playingTicks`, archive results and freeze the final leaderboard after this tick's shopping and ratings.
8. **Broadcast** `tick`, `zone-stats`, and each team's `market`/`contracts`, describing the completed tick. The last tick carries phase `FINISHED`.

ACTIVE contracts get their last delivery on the tick that reaches `endTick`. Because queue activation runs before ACTIVE expiry, capacity released by expiry becomes available to queued contracts on the following tick.

**What your bot should do each tick (or every few):** read `market` (shelf fill, rating); sign replacement supply before contracts expire; tune prices using observed revenue, inventory and ratings; avoid empty shelves (stockout → rating drop) and overflowing shelves (wasted prepaid goods). Contracts cannot be edited. To change supplier, quantity or offer, submit a new contract; cancel an unwanted live contract separately, paying the cancellation penalty.

### FINISHED

The game ends **automatically** after the final tick's deliveries, shopping and ratings. The final score includes the cancellation value of contracts still QUEUED/ACTIVE; finishing does not automatically cancel them or credit those refunds to cash. Stop gameplay actions when you receive phase `FINISHED` and disconnect cleanly.

Final results may include these classifications:

- **DNS — Did not start:** The team did not identify, place an accepted bid or win a store in this game. Being selected for the roster alone does not count as starting.
- **DNQ — Did not qualify:** The team identified or placed an accepted bid in this game but won no store, so it cannot trade during PLAYING. Late identification and accepted bids count too.
- **DSQ — Disqualified:** The organizer has disqualified the team, for example because of a competition rule violation. DSQ takes precedence over DNS/DNQ and remains in the final results unless the organizer clears it.

Participation in an earlier game does not count toward this game's classification. A team that wins a store receives neither DNS nor DNQ. These classifications are separate from the team's score. Classified teams cannot take gameplay actions.

The live/final `/leaderboard` sorts by score and includes classification metadata. Combined competition standings use each team's worst classification across rounds, ordered unclassified → DNQ → DNS → DSQ, then total score within each group.

---

## Connecting — SSE Stream

Your primary input. Connect and reconnect with backoff.

```
GET /stream
X-Api-Key: <your-key>
```

Named events:

| Event | Scope | Contents |
|---|---|---|
| `tick` | public | tick number, phase, leaderboard (participating player teams: teamName, score, balance, totalRevenue, classificationStatus, dsqReason) |
| `market` | **your team** | your stores: rating, shelfCapacity, usedShelfSpace, inventory |
| `contracts` | **your team** | your QUEUED/ACTIVE contracts (full detail) + compact `expired`/`cancelled` ID arrays |
| `auction` | public | roundId, storeName, shelfCapacity, currentHighBid, currentLeader, endsAtEpochMs, status, zoneNames, winOutcome (AUCTION only) |
| `zone-stats` | public | all zones: population, and each store's rating + owner |
| `heartbeat` | — | keep-alive, empty JSON object |

On connect you get a snapshot (`tick`, your `market`/`contracts`, and any open `auction` rounds). Reconnect to recover missed state. Streams expire after 30 min; heartbeats every 15 s. Reconnect opens share a per-team allowance (12/min, burst 12, refill 1/5 s). One stream per key — a new open replaces the old.

**Rate limits (all phases):** 1,000 requests/s per team (burst 2,000). Writes (POST/PUT/DELETE) additionally capped at 100/s (burst 200) and also count toward the 1,000/s. SSE events don't count. Over either limit → 429 with `Retry-After` — honor it. The auction bid cooldown is separate. Prefer SSE over polling; send price updates only when your strategy changes.

These budgets are configurable. Shared IP authentication limits, stream capacity and JSON size limits also apply; see [application.yml](../game-server/src/main/resources/application.yml).

---

## Supplier Contracts

Suppliers are wholesalers. Every supplier delivers `PRODUCE`/`STANDARD` and differs in **listed price** and **capacity**. The bundled local map has **seven suppliers**, prices **18–24**, and combined capacity of **5,027 units per tick**. Names imply nothing about product or quality. Query `GET /suppliers` at runtime for the live list (ids, product, price, total and used capacity).

Sign a contract:

```
POST /contracts
{
  "supplierId": <id>,
  "storeId": <your store id>,
  "quantityPerTick": <units per tick>,
  "offeredPrice": <what you pay per unit, per tick>,
  "durationTicks": <how many ticks the contract runs>
}
```

All five fields require positive JSON **integers** (no decimals/exponents/quotes). Quantity, price and duration also have these constraints, each → 400 without charging:

- **`offeredPrice`** must be **≥ the supplier's listed `pricePerUnit`** and ≤ 1,000,000. You cannot undercut the listed price — you can only offer at or above it to compete for capacity.
- **`quantityPerTick`** ≤ the supplier's total `capacityPerTick`.
- **`durationTicks`** ≤ `max(1, min(playingTicks, floor(playingTicks × maxContractDurationFraction)))`; the default fraction is **0.1** (10% of the total configured game ticks), giving a **5-tick maximum** in the default 50-tick local game. The cap is based on the full game length, so a contract can extend past the final tick. Over the cap → 400 naming the limit.

**Full cost is charged immediately:** `offeredPrice × quantityPerTick × durationTicks`. The contract starts **QUEUED**.

### Contract lifecycle

Four states; `QUEUED → ACTIVE → EXPIRED`, or `QUEUED → EXPIRED`, or early `→ CANCELLED`. EXPIRED/CANCELLED are terminal.

- **QUEUED** — prepaid, waiting for capacity. Each tick the server considers a supplier's queued contracts by `offeredPrice` descending. A contract must fit entirely in remaining capacity; a smaller, lower offer can activate if a larger one does not fit. Higher offers do not displace ACTIVE contracts. Delivers nothing. Expires at `endTick` (before activation) with **no refund** if still waiting. `endTick = submittedTick + durationTicks` stays fixed when the contract activates.
- **ACTIVE** — activation records `startTick` and reserves `quantityPerTick` from the supplier's shared pool. The first delivery is at `startTick + 1`, and the last is at `endTick` if play continues that long. Each delivery is capped by remaining shelf space; **overflow is discarded, no refund**. Queue time therefore reduces the number of deliveries, while the full submitted duration was prepaid.
- **EXPIRED** — reached at `endTick`. No refund (incl. undelivered goods); delivered stock stays. Contributes zero to score.
- **CANCELLED** — via `DELETE /contracts/{id}` (PLAYING, your own contracts only). Refund with penalty (default **20%**, `game.contract-cancel-penalty-percent`):
  ```
  remainingTicks = durationTicks                                   (QUEUED, before endTick)
                 = 0                                               (unstarted, at/after endTick)
                 = max(0, durationTicks − (currentTick − startTick)) (ACTIVE)
  remainingCost  = offeredPrice × quantityPerTick × remainingTicks
  refund         = clamp(remainingCost − floor(remainingCost × penaltyPercent/100), 0, originalCost)
  ```
  ACTIVE capacity is released immediately; delivered goods are kept. The refund equals the contract's current score value, so cancelling an ACTIVE contract is score-neutral at that instant and converts future deliveries into cash.

**Timing and refund example:** submit 10 units/tick at 50/unit for 5 ticks after tick 10, paying `10 × 50 × 5 = 2,500`. Its fixed `endTick` is 15. If it activates at tick 11, it delivers on ticks 12–15: four deliveries, at most 40 units. If it stays QUEUED until tick 15, it expires with no delivery or refund. A `durationTicks` of 1 always expires before it can activate.

If that ACTIVE contract is cancelled after tick 13, the refund formula uses `5 − (13 − 11) = 3` remaining ticks, giving `3 × 10 × 50 × 0.8 = 1,200` at the default penalty. Refunds measure elapsed time from activation (`startTick`).

**Observe:** `GET /suppliers` shows each supplier's `capacityPerTick` and `usedCapacity` (ACTIVE only). Individual player contracts arrive through the `contracts` SSE event; there is no `GET /contracts`. Deduplicate `expired`/`cancelled` IDs, which are sent once per connection and replayed from retained history on reconnect. Clear local contract history on game reset.

Rivals' individual queued contracts are private. Organizers can enable aggregate `queuedQuantity` in `GET /suppliers` via `exposeQueuedDemand`; it is hidden by default. Supplier-association visibility can expose active supplier/team links (see the API reference).

You can hold contracts across multiple suppliers/stores. Defaults allow **256 QUEUED/ACTIVE contracts** and **5,000 total submitted contracts per team since reset**, including cancelled/expired ones. Reaching either budget returns **429** `CONTRACT_LIMIT`.

---

## Setting Prices

One selling price per store for `PRODUCE`/`STANDARD`:

```
PUT /stores/{storeId}/pricing
{ "productCategory": "PRODUCE", "qualityTier": "STANDARD", "price": <int 1..1,000,000> }
```

Integer only; decimals/exponents/quotes/null/out-of-range → 400, price unchanged. **No price set → sells at 0** (customers take goods free). Allowed in **AUCTION or PLAYING**, on stores you own.

A price is a **persistent setting**, not a per-tick action — set once, it stays until you overwrite it. Each tick's shopping/rating reads whatever is stored at that instant. A "set and leave" bot is valid but won't adapt as rivals move the zone average; re-price to react.

By default, players can read prices and inventory only for their own stores. Organizers can enable `publicStoreVisibility` to reveal other stores' prices and inventory. Public `zone-stats` contains ratings and owners; price visibility follows the game settings on the REST reads.

---

## How Customers Shop

Each tick, a zone's customers are split across its **owned, participating stores**, proportional to rating: `customers = round(zonePopulation × storeRating / sumOfEligibleStoreRatings)`. A store rated 4.0 gets approximately twice the customers of one rated 2.0, subject to rounding. Counts are rounded independently, so their sum can differ slightly from the zone population. Unowned stores get no customers.

Demand is **price-elastic**. The product's **reservation price** is `k × wholesaleCost`, where `wholesaleCost` is the average listed supplier price for the product in the selected map and `k` is `demandElasticityK` (default 3). Willing demand falls from max at price 0 to zero at the reservation price, rounded to whole units:

```
maxDemand     = round(customers × DEMAND_PER_CUSTOMER)      (DEMAND_PER_CUSTOMER default 1.5)
willingDemand = round(maxDemand × max(0, 1 − yourPrice / reservationPrice))
sold          = min(willingDemand, stock allocated to this zone)
revenue       = price × sold, credited to you
```

- Price **at or above** the reservation price → willing demand 0 → you sell nothing regardless of stock.
- With ample stock and fixed customer allocation, revenue peaks around **half the reservation price**. Limited stock and changing ratings can shift the best price.

A store serving multiple zones has **one shared shelf**: stock is split across zones proportional to willing demand (whole units, leftovers to largest fractional shares, ties to lower zone id). For example, 7 available units and zone demands of 40 and 60 yield shares of 2.8 and 4.2, allocated as **3 and 4 units**. Zone processing order gives no priority. Demand is computed even before a store's first delivery — a never-stocked store with willing customers takes the same stockout penalty as one that ran out.

---

## How Ratings Work

Every store begins the auction at the game's configured `initialRating` (**3.0** by default). Changing this setting while the game is a DRAFT updates the starting rating for all its stores, including newly selected stores. Ratings are clamped after each tick to the game's floor and ceiling (**0.5 to 5.0** by default). Each store has **one shared rating** across all its zones.

Two signals combine:

**1. Fulfillment.** Sum willing demand and units sold across the store's served zones:

```
gap = unitsSold / willingDemand − FULFILLMENT_TARGET          (FULFILLMENT_TARGET default 0.8)
fulfillmentAdjustment = gap × (gap ≥ 0 ? FULFILLMENT_REWARD_SCALE : STOCKOUT_PENALTY_SCALE)
```
There is no jump at the target. With defaults (target 0.8, reward 0.02, penalty 0.05): serving 100% → +0.004, 90% → +0.002, 80% → 0, 50% → −0.015, 0% → −0.04. A store with no willing demand that tick gets zero. The penalty is measured against **willing** demand — pricing high so few want to buy, then serving them, is **not** a stockout.

**2. Price comparison.** Per zone, the server computes the units-sold-weighted average `PRODUCE` price; selling below the local average helps, above hurts:

```
localPriceDelta = (zoneAverage − yourPrice) / zoneAverage × RATING_DELTA_SCALE   (default 0.05)
priceAdjustment = Σ(unitsSold × localPriceDelta) / totalUnitsSold
```
Each zone's price delta is zero unless **≥2 stores** sell `PRODUCE` there, and zero if its average price is zero. Sum over the zones where this store sold; `totalUnitsSold` is the store's total across all its zones. If the store sold nothing, its price adjustment is zero. Only actual sales count.

```
newRating = clamp(startRating + fulfillmentAdjustment + priceAdjustment, floor, ceiling)
```

**Worked example:** use one zone of 200 customers, two stores rated 3.0, average listed wholesale price 20, and the default demand/rating settings. Each store gets 100 customers, so maximum demand is 150. The reservation price is `3 × 20 = 60`. Stocks below are available after deliveries.

| Calculation | Store A | Store B |
|---|---|---|
| Selling price | 20 | 40 |
| Willing demand | `round(150 × (1 − 20/60)) = 100` | `round(150 × (1 − 40/60)) = 50` |
| Stock / units sold | 80 / 80 | 50 / 50 |
| Revenue | `80 × 20 = 1,600` | `50 × 40 = 2,000` |
| Fulfillment adjustment | `(0.8 − 0.8) × 0.02 = 0` | `(1 − 0.8) × 0.02 = +0.004` |
| Price adjustment | approximately `+0.013889` | approximately `−0.022222` |
| Next rating | approximately **3.013889** | approximately **2.981778** |

The sales-weighted zone average is `(80 × 20 + 50 × 40) / 130 ≈ 27.692308`. Each store sells only in this zone, so its price adjustment is `(27.692308 − price) / 27.692308 × 0.05`. Keep full precision until the final result.

Higher rating → more customers next tick → more demand to sell into, so rating compounds. Serve demand reliably and price competitively to climb.

---

## The Map

The basin is divided into **zones**, each with a population and a set of stores; some stores serve multiple zones and face different rivals in each. Each store has a **shelf capacity** — the maximum `PRODUCE` units it can hold from all suppliers combined. Deliveries use remaining shelf space; overflow is discarded. The bundled local map has **eight zones and 24 stores**. Read the selected map from `GET /game/state` and `GET /stores/{id}`; do not hardcode names, ids, populations or capacities. Map size and team roster are independent. Unbid stores stay unowned and earn nothing.

---

## API Reference (per phase)

The tables below cover player APIs. See the [README API reference](../SERVER_README.md#rest-api-quick-reference) for the complete catalog, including organizer, health and metrics endpoints.

Send `X-Api-Key` on every call. Bot action IDs and numeric body fields require JSON integers; wrong phase → 409 `WRONG_PHASE`, bad key → 401, non-participant/classified team → 403, not-owner → 400. Display-name updates in the wrong phase return 409 without a game-rule code.

### Reads — any phase (degrade gracefully before an active game)

| Method | Endpoint | Returns |
|---|---|---|
| `GET` | `/teams/me` | `{teamName, displayName, balance}`; identifies you in LOBBY, or in AUCTION/PLAYING if you are on the roster |
| `GET` | `/game/state` | phase, tick, `auctionSettings`, stores (rating, owner, visible pricing/financials), zones |
| `GET` | `/stores/{id}` | store detail: rating, shelf capacity; stock/price per visibility (404 if not in map) |
| `GET` | `/suppliers` | suppliers: product, listed price, total + used capacity |
| `GET` | `/leaderboard` | participating player teams: score, balance, totalRevenue and classification |
| `GET` | `/game/map` | selected map ID and optional renderer geometry (`{mapId, data}`); `data` can be null |
| `GET` | `/stream` | SSE stream (see above); connect with header, reconnect on close |

> `GET /admin/supplier-links` exposes ACTIVE supplier→store→team links to players only when `playerSupplierAssociationsVisibility` is enabled (off by default); otherwise it returns 403. Spectator and admin can also view QUEUED links. Derive ordinary capacity and ownership data from `GET /suppliers`, `zone-stats` and `game/state`.

### LOBBY

| Method | Endpoint | Body | Notes |
|---|---|---|---|
| `PUT` | `/teams/me` | `{ displayName }` | **LOBBY only.** Unique display name; 409 `DISPLAY_NAME_TAKEN` on clash. |

### AUCTION

| Method | Endpoint | Body | Notes |
|---|---|---|---|
| `POST` | `/auction/bid` | `{ roundId, amount }` | **AUCTION only.** Integer `amount`, above high bid, within bounds, affordable. Cooldown + 429. |
| `PUT` | `/stores/{id}/pricing` | `{ productCategory, qualityTier, price }` | Owned store; allowed in **AUCTION or PLAYING**. |

### PLAYING

| Method | Endpoint | Body | Notes |
|---|---|---|---|
| `POST` | `/contracts` | `{ supplierId, storeId, quantityPerTick, offeredPrice, durationTicks }` | **PLAYING only.** Own the store; `offeredPrice ≥ supplier price`; within capacity + duration caps; full cost charged up front. |
| `DELETE` | `/contracts/{id}` | — | **PLAYING only.** Your own contract; refund with penalty. |
| `PUT` | `/stores/{id}/pricing` | `{ productCategory, qualityTier, price }` | Owned store (also AUCTION). |

*(Organizer API calls generally require `X-Admin-Secret`. `/admin/supplier-links` follows the viewing rules above; admin HTML pages are public.)*

---

## Common Mistakes

- **Connecting late** — you can still identify during AUCTION/PLAYING if you are on the roster, but closed auction rounds do not reopen. Connect and open `/stream` in LOBBY to catch every round.
- **Offering below the supplier's listed price** — rejected with 400; your `offeredPrice` must be **≥** `pricePerUnit`.
- **Not setting a price** — goods sell at 0, you earn nothing.
- **Over-ordering `quantityPerTick`** beyond shelf capacity — overflow is discarded, still paid for.
- **Underbidding `offeredPrice`** vs rivals — contract sits QUEUED, no goods, money locked.
- **Spending all cash in the auction** — can't sign contracts afterward.
- **Expecting a delivery from `durationTicks: 1`** — it expires in the queue before activation.
- **Requesting too long a `durationTicks`** — capped at a fraction of the game (default 10%); over-cap requests are rejected.
- **Reacting too slowly in the auction** — rounds default to 10 seconds but can be shorter; honor each event's deadline and the cooldown, and allow for latency.
- **Dropping SSE without reconnect** — missed events may carry a new round or phase; reconnect with backoff and refresh.
