# The Spice Rush — House Console

Play a house in your browser and inspect API requests while learning to build a bot.

## Run locally

From the repository root, with Java 25 and Maven 3.9+:

```sh
cd game-server
mvn spring-boot:run "-Dspring-boot.run.profiles=local"
```

1. Open **http://localhost:8080/player/index.html**, enter a team key such as `alpha-key-0000000100000000000000`, and select **Connect to game**.
2. Connect opponents or bots using distinct team keys before starting.
3. Open **Organizer controls**, enter `changeme-local` (or your `ADMIN_SECRET` override), and select **Start default game**.

The button starts an already published game or creates one with shared defaults: **50 ticks at 2 seconds, 10-second auction rounds**, all player teams and the first available map. The auction starts immediately; PLAYING begins automatically when it ends.

To watch only, connect with `spectator00000000000000000000000`. For custom games and bot setup, see the [project README](../SERVER_README.md).

## Playing

- **Lobby:** set your display name and wait for the organizer.
- **Auction:** inspect outposts and submit bids.
- **Playing:** select an owned outpost and use **Stock & prices**, **Order supply**, and **Contracts**.
- **Leaderboards:** follow standings and final results. Open **API request log** to inspect your requests and responses.

Click map markers for details; drag to pan and scroll to zoom. See the [Game Manual](../docs/GAME_MANUAL.md) for phases, rules, and scoring.

After editing console files, restart through Maven. IDE runs using compiled resources need `mvn process-resources` before restarting; packaged JARs need rebuilding.
