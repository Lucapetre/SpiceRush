// Command bot is the playbot entry point.
// Run with --help to see all available flags.
package main

import (
	"context"
	"flag"
	"log/slog"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"

	"github.com/hackathon/playbot/internal/client"
	"github.com/hackathon/playbot/internal/game"
	"github.com/hackathon/playbot/internal/strategy"
)

func main() {
	// --- Parse CLI flags ---
	// flag.String/Float64/Int register a flag and return a pointer to its value.
	// The value is filled in after flag.Parse() is called below.
	serverURL    := flag.String("server",         "http://localhost:8080", "Game server base URL")
	apiKey       := flag.String("api-key",        "",                      "Team API key (required)")
	bidMult      := flag.Float64("bid-multiplier", 0.3,                    "Fraction of balance to bid (0.0–1.0)")
	priceMargin  := flag.Float64("price-margin",   1.2,                    "Price markup over supplier cost (e.g. 1.2 = +20%)")
	contractQty  := flag.Int("contract-qty",        10,                    "Units per tick per supplier contract")
	contractDur  := flag.Int("contract-dur",         5,                   "Duration in ticks per supplier contract")
	maxContracts := flag.Int("max-contracts",         3,                   "Max simultaneous active contracts")
	logLevel     := flag.String("log-level",        "info",                "Log level: debug, info, or error")

	flag.Parse()

	if *apiKey == "" {
		slog.Error("--api-key is required")
		os.Exit(1)
	}

	// Configure structured logging (slog is Go's built-in structured logger).
	level := slog.LevelInfo
	switch *logLevel {
	case "debug":
		level = slog.LevelDebug
	case "error":
		level = slog.LevelError
	}
	slog.SetDefault(slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: level})))

	slog.Info("starting playbot", "server", *serverURL)

	// --- Bootstrap ---
	// context.Background() is the root context. We'll cancel it on shutdown.
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	c := client.New(*serverURL, *apiKey)

	// Fetch the supplier list once at startup. It never changes.
	suppliers, err := c.GetSuppliers(ctx)
	if err != nil {
		slog.Error("failed to fetch suppliers", "err", err)
		os.Exit(1)
	}
	slog.Info("loaded suppliers", "count", len(suppliers))

	// Resolve the real team name — the leaderboard uses the team name, not the API key.
	me, err := c.GetMe(ctx)
	if err != nil {
		slog.Error("failed to fetch team info", "err", err)
		os.Exit(1)
	}
	slog.Info("team identified", "name", me.TeamName, "balance", me.Balance)

	// Check the current phase before committing to the game loop.
	// If the game is already over there's nothing to do; if it's past LOBBY
	// the bot has joined late and will miss the auction (and thus any store).
	if state, err := c.GetGameState(ctx); err != nil {
		slog.Warn("could not fetch game state at startup", "err", err)
	} else {
		switch state.Phase {
		case "FINISHED":
			slog.Info("game already finished — nothing to do, exiting", "phase", state.Phase)
			os.Exit(0)
		case "AUCTION":
			slog.Warn("joined after the auction started — may miss rounds and win fewer/no stores", "phase", state.Phase)
		case "PLAYING":
			slog.Warn("joined during PLAYING — too late for the auction, so no store; bot will spectate and no-op", "phase", state.Phase)
		}
	}

	gameState := game.New(me.TeamName, me.Balance, suppliers)

	cfg := strategy.Config{
		BidMultiplier: *bidMult,
		PriceMargin:   *priceMargin,
		ContractQty:   *contractQty,
		ContractDur:   *contractDur,
		MaxContracts:  *maxContracts,
	}
	strat := strategy.New(cfg, c, gameState)

	// --- Start SSE goroutine ---
	events := c.StreamEvents(ctx)

	// tickCh signals the strategy goroutine that a new tick has arrived.
	// Buffered size 1: if the strategy is still busy, we skip the current tick
	// rather than queuing up a backlog.
	tickCh := make(chan struct{}, 1)

	// finished is closed once we observe the game entering the FINISHED phase,
	// so the bot can shut itself down instead of waiting for a signal.
	// It may be closed from either the SSE dispatch goroutine or the phase
	// watchdog below, so guard the close with sync.Once.
	finished := make(chan struct{})
	var finishOnce sync.Once
	markFinished := func() { finishOnce.Do(func() { close(finished) }) }

	// SSE dispatch goroutine: apply every event to game state,
	// and signal tickCh on TickEvents.
	go func() {
		for ev := range events {
			gameState.Apply(ev)
			if ev.Tick != nil || ev.Auction != nil {
				// Non-blocking send: drop the signal if channel is full.
				select {
				case tickCh <- struct{}{}:
				default:
				}
			}
			// Once the game is over there's nothing left to do — tell main to exit.
			if ev.Tick != nil && ev.Tick.Phase == "FINISHED" {
				markFinished()
			}
		}
	}()

	// Phase watchdog: independently poll /game/state so the bot still shuts down
	// cleanly if it misses the one-shot FINISHED event (e.g. a network blip right
	// as the game ends). Belt-and-suspenders on top of the SSE FINISHED detection.
	go func() {
		ticker := time.NewTicker(5 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-finished:
				return
			case <-ticker.C:
				if st, err := c.GetGameState(ctx); err == nil && st.Phase == "FINISHED" {
					slog.Info("phase watchdog detected FINISHED")
					markFinished()
					return
				}
			}
		}
	}()

	// --- Start strategy goroutine ---
	go func() {
		// 'range tickCh' receives from the channel until it is closed.
		for range tickCh {
			strat.OnTick(ctx)
		}
	}()

	// --- Wait for shutdown ---
	// Exit when the game finishes, or when the user presses Ctrl+C (SIGINT) /
	// the process receives SIGTERM (e.g. from 'kill' or Docker stop).
	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	select {
	case <-finished:
		slog.Info("game finished — disconnecting")
	case <-sigCh:
		slog.Info("shutting down")
	}
	cancel() // cancels ctx, which stops the SSE reader and strategy goroutine
}
