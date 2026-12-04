package com.hackathon.retail.service;

import com.hackathon.retail.config.GameMutation;
import com.hackathon.retail.config.GameProperties;
import com.hackathon.retail.config.DiagnosticLog;
import com.hackathon.retail.domain.*;
import com.hackathon.retail.dto.AuctionEvent;
import com.hackathon.retail.repository.*;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.time.Clock;
import java.time.Instant;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.stream.Collectors;

@Service
public class AuctionService {
    @org.springframework.beans.factory.annotation.Autowired private GameScopeService scope;
    private static final Logger log = LoggerFactory.getLogger(AuctionService.class);
    private final AuctionRoundRepository roundRepo;
    private final AuctionBidRepository bidRepo;
    private final TeamRepository teamRepo;
    private final StoreRepository storeRepo;
    private final GameStateService gameStateService;
    private final GameProperties defaults;
    private final Clock clock;
    private final SseService sseService;
    private final ZoneRepository zoneRepo;

    public AuctionService(AuctionRoundRepository roundRepo, AuctionBidRepository bidRepo,
                          TeamRepository teamRepo, StoreRepository storeRepo,
                          GameStateService gameStateService, GameProperties defaults, Clock clock,
                          SseService sseService, ZoneRepository zoneRepo) {
        this.clock = clock;
        this.roundRepo = roundRepo;
        this.bidRepo = bidRepo;
        this.teamRepo = teamRepo;
        this.storeRepo = storeRepo;
        this.gameStateService = gameStateService;
        this.defaults = defaults;
        this.sseService = sseService;
        this.zoneRepo = zoneRepo;
    }

    @GameMutation
    @Transactional
    public void openNextRound() {
        requireAuction();
        if (closeRoundsIfAllParticipantsAtStoreLimit()) return;
        Game g = gameStateService.getActiveGame();
        boolean parallel = g != null && g.getAuctionStrategy() == AuctionStrategy.ZONE_PARALLEL;

        if (parallel) {
            // Close rounds in descending order of leading bid; ties broken by earliest bid timestamp
            // so a team leading multiple rounds at the same amount wins the one they committed to first.
            List<AuctionRound> openRounds = getOpenRounds().stream()
                .sorted(Comparator
                    .comparingLong((AuctionRound r) ->
                        bidRepo.findFirstByRoundIdOrderByAmountDescTimestampAsc(r.getId())
                            .map(AuctionBid::getAmount).orElse(0L)).reversed()
                    .thenComparing(r ->
                        bidRepo.findFirstByRoundIdOrderByAmountDescTimestampAsc(r.getId())
                            .map(b -> b.getTimestamp().toEpochMilli()).orElse(Long.MAX_VALUE)))
                .toList();
            for (AuctionRound open : openRounds) closeRound(open);
            if (closeRoundsIfAllParticipantsAtStoreLimit()) return;

            // Find the minimum batchIndex among remaining PENDING rounds
            List<AuctionRound> pending = scopedRounds(AuctionRoundStatus.PENDING);
            if (pending.isEmpty()) return;
            int nextBatch = pending.stream().mapToInt(r -> r.getBatchIndex() != null ? r.getBatchIndex() : 0).min().getAsInt();

            // Open all rounds in that batch simultaneously
            int duration = g.getAuctionRoundDurationSeconds();
            Instant start = clock.instant();
            Instant end = start.plusSeconds(duration);
            for (AuctionRound r : pending) {
                if (Objects.equals(r.getBatchIndex(), nextBatch)) {
                    r.setStatus(AuctionRoundStatus.OPEN);
                    r.setStartTime(start);
                    r.setEndTime(end);
                    r.setRestricted(false);
                    roundRepo.save(r);
                    log.atInfo().log("auction round {} opened (batch {}): store={}", r.getId(), nextBatch, r.getStore().getName());
                }
            }
        } else {
            scopedRound(AuctionRoundStatus.OPEN).ifPresent(this::closeRound);
            if (closeRoundsIfAllParticipantsAtStoreLimit()) return;
            scopedRound(AuctionRoundStatus.PENDING).ifPresent(round -> {
                int duration = g != null ? g.getAuctionRoundDurationSeconds() : defaults.getAuctionRoundDurationSeconds();
                Instant start = clock.instant();
                round.setStatus(AuctionRoundStatus.OPEN);
                round.setStartTime(start);
                round.setEndTime(start.plusSeconds(duration));
                round.setRestricted(false);
                roundRepo.save(round);
            });
        }
    }

    /** No remaining store can be awarded once every participant owns its quota. */
    @GameMutation
    @Transactional
    public boolean closeRoundsIfAllParticipantsAtStoreLimit() {
        if (gameStateService.getPhase() != GamePhase.AUCTION) return false;
        Set<Long> participants = gameStateService.getParticipantIds();
        if (participants.isEmpty()) return false;
        Game game = gameStateService.getActiveGame();
        int limit = game != null ? game.getAuctionMaxStoresPerTeam() : defaults.getAuctionMaxStoresPerTeam();
        Set<Long> selectedStores = scope == null ? null : scope.current().stores();
        Map<Long, Long> counts = storeRepo.findByOwnerIdIn(participants).stream()
            .filter(store -> selectedStores == null || selectedStores.contains(store.getId()))
            .collect(Collectors.groupingBy(store -> store.getOwner().getId(), Collectors.counting()));
        if (participants.stream().anyMatch(teamId -> counts.getOrDefault(teamId, 0L) < limit)) return false;

        // Existing open rounds still send their normal CLOSED events. With
        // every team ineligible, no further bid can debit cash or win a store.
        for (AuctionRound round : getOpenRounds()) closeRound(round);
        List<AuctionRound> pending = scopedRounds(AuctionRoundStatus.PENDING);
        for (AuctionRound round : pending) {
            round.setStatus(AuctionRoundStatus.CLOSED);
            round.setWinOutcome("NO_BIDS");
        }
        // Never-opened rounds need no SSE event; clients never cached them.
        roundRepo.saveAll(pending);
        DiagnosticLog.committed(log, "auction ending: all {} participants reached store limit {}; skipped {} pending rounds",
            participants.size(), limit, pending.size());
        return true;
    }

    @GameMutation
    @Transactional
    public void closeRound(AuctionRound round) {
        if (scope != null && (!scope.current().stores().contains(round.getStore().getId())
                || !Objects.equals(scope.current().gameId(), round.getGame() == null ? null : round.getGame().getId())))
            throw GameRuleException.conflict("OUTSIDE_GAME", "Auction round is outside the running game");
        AuctionRound locked = roundRepo.findOpenByIdForUpdate(round.getId()).orElse(null);
        if (locked == null) return;
        requireAuction();
        List<AuctionBid> bids = bidRepo.findByRoundIdOrderByAmountDescTimestampAsc(locked.getId());
        boolean topBidderSkipped = false;
        for (AuctionBid bid : bids) {
            Team team = bid.getTeam();
            if (!isEligible(team) || locked.getStore().getOwner() != null) {
                log.atInfo().log("auction round {}: skipping ineligible bidder {} (store limit or not participant)",
                    locked.getId(), team.getId());
                topBidderSkipped = true;
                continue;
            }
            if (teamRepo.debitIfAffordable(team.getId(), bid.getAmount()) == 1) {
                locked.setWinnerTeam(team);
                locked.setWinningBid(bid.getAmount());
                locked.setWinOutcome(topBidderSkipped ? "FALLBACK" : "HIGH_BIDDER");
                locked.getStore().setOwner(team);
                log.atInfo().log("auction round {}: awarded to team {} for {} ({})", locked.getId(), team.getId(), bid.getAmount(), locked.getWinOutcome());
                break;
            }
            log.atInfo().log("auction round {}: bidder {} could not pay {} — trying next", locked.getId(), team.getId(), bid.getAmount());
            topBidderSkipped = true;
        }
        if (locked.getWinnerTeam() == null) locked.setWinOutcome(bids.isEmpty() ? "NO_BIDS" : "NO_WINNER");
        locked.setStatus(AuctionRoundStatus.CLOSED);
        roundRepo.save(locked);

        // Broadcast CLOSED event so clients and bots remove this round from their active-auction map
        var high = bidRepo.findFirstByRoundIdOrderByAmountDescTimestampAsc(locked.getId());
        long highBid = high.map(AuctionBid::getAmount).orElse(0L);
        String leader = high.map(b -> b.getTeam().getName()).orElse(null);
        long endsAt = locked.getEndTime() != null ? locked.getEndTime().toEpochMilli() : 0L;
        List<String> zoneNames = zoneRepo.findByStoreId(locked.getStore().getId()).stream()
                .map(Zone::getName).sorted().toList();
        sseService.broadcastAuction(AuctionEvent.closed(locked.getId(), locked.getStore().getName(),
                locked.getStore().getShelfCapacity(), highBid, leader, endsAt, locked.isRestricted(), zoneNames,
                locked.getWinOutcome()));
    }

    @GameMutation
    @Transactional
    public AuctionBid placeBid(Team team, Long roundId, long amount) {
        requireAuction();
        Game g = gameStateService.getActiveGame();
        long minBid = g != null ? g.getAuctionMinBid() : defaults.getAuctionMinBid();
        long maxBid = g != null ? g.getAuctionMaxBid() : defaults.getAuctionMaxBid();
        int maxStores = g != null ? g.getAuctionMaxStoresPerTeam() : defaults.getAuctionMaxStoresPerTeam();
        if (amount < minBid || amount > maxBid) {
            throw GameRuleException.invalid("BID_OUT_OF_RANGE", "Bid must be between " + minBid + " and " + maxBid);
        }
        // For both SEQUENTIAL and ZONE_PARALLEL: verify the round is currently open and in scope
        roundRepo.findByIdAndStatus(roundId, AuctionRoundStatus.OPEN)
            .orElseThrow(() -> GameRuleException.conflict("NO_OPEN_ROUND", "No open auction round with that id"));
        if (scope != null) {
            var selected = scope.current();
            roundRepo.findScopedRounds(AuctionRoundStatus.OPEN, selected.gameId(), selected.stores())
                .stream().filter(r -> Objects.equals(r.getId(), roundId)).findFirst()
                .orElseThrow(() -> GameRuleException.conflict("WRONG_ROUND", "Round is outside the running game"));
        }
        AuctionRound open = roundRepo.findOpenByIdForUpdate(roundId)
            .orElseThrow(() -> GameRuleException.conflict("ROUND_CLOSED", "Auction round has closed"));
        requireAuction();
        ensureBeforeDeadline(open, clock.instant());
        if (team == null || "Spectator".equals(team.getName())
                || !gameStateService.isParticipant(team.getId())) {
            throw new GameRuleException(HttpStatus.FORBIDDEN, "NOT_PARTICIPANT", "Team is not an auction participant");
        }
        if (scope != null) scope.requireParticipant(team); // also enforces classification check
        if (ownedStores(team).size() >= maxStores) {
            throw GameRuleException.conflict("STORE_LIMIT_REACHED", "Team has reached the store ownership limit");
        }
        Optional<AuctionBid> high = bidRepo.findFirstByRoundIdOrderByAmountDescTimestampAsc(roundId);
        if (high.isPresent()) {
            if (amount <= high.get().getAmount()) {
                throw GameRuleException.invalid("BID_TOO_LOW", "Bid must exceed current high bid of " + high.get().getAmount());
            }
            if (Objects.equals(team.getId(), high.get().getTeam().getId())) {
                throw GameRuleException.conflict("ALREADY_LEADING", "Team is already leading this auction");
            }
        }
        long balance = teamRepo.findBalanceById(team.getId())
            .orElseThrow(() -> new GameRuleException(HttpStatus.FORBIDDEN, "NOT_PARTICIPANT", "Team no longer exists"));
        if (balance < amount) {
            throw GameRuleException.invalid("INSUFFICIENT_FUNDS", "Insufficient balance: have " + balance + ", bid " + amount);
        }
        Instant acceptedAt = clock.instant();
        ensureBeforeDeadline(open, acceptedAt);
        AuctionBid bid = new AuctionBid();
        bid.setRound(open);
        bid.setTeam(team);
        bid.setAmount(amount);
        bid.setTimestamp(acceptedAt);
        AuctionBid saved = bidRepo.save(bid);
        DiagnosticLog.committed(log, "bid placed: round={} amount={} store={}", roundId, amount,
            open.getStore() == null ? "none" : open.getStore().getName());
        return saved;
    }

    private void ensureBeforeDeadline(AuctionRound round, Instant now) {
        if (round.getEndTime() == null || !now.isBefore(round.getEndTime())) {
            throw GameRuleException.conflict("ROUND_EXPIRED", "Auction round has expired");
        }
    }

    private void requireAuction() {
        if (gameStateService.getPhase() != GamePhase.AUCTION) {
            throw GameRuleException.conflict("WRONG_PHASE", "Bidding is only available during AUCTION");
        }
    }

    private boolean isEligible(Team team) {
        Game g = gameStateService.getActiveGame();
        int maxStores = g != null ? g.getAuctionMaxStoresPerTeam() : defaults.getAuctionMaxStoresPerTeam();
        return team != null && !"Spectator".equals(team.getName())
            && gameStateService.isParticipant(team.getId())
            && ownedStores(team).size() < maxStores;
    }

    public Optional<AuctionRound> getOpenRound() {
        return scopedRound(AuctionRoundStatus.OPEN);
    }

    public List<AuctionRound> getOpenRounds() {
        return scopedRounds(AuctionRoundStatus.OPEN);
    }

    private List<Store> ownedStores(Team team) {
        return scope == null ? storeRepo.findByOwnerId(team.getId()) : scope.ownedStores(team.getId());
    }
    private Optional<AuctionRound> scopedRound(AuctionRoundStatus status) {
        if (scope == null) return roundRepo.findFirstByStatusOrderByIdAsc(status);
        var selected = scope.current();
        return selected.stores().isEmpty() ? Optional.empty()
            : roundRepo.findScopedRounds(status, selected.gameId(), selected.stores()).stream().findFirst();
    }

    private List<AuctionRound> scopedRounds(AuctionRoundStatus status) {
        if (scope == null) return roundRepo.findByStatus(status);
        var selected = scope.current();
        return selected.stores().isEmpty() ? List.of()
            : roundRepo.findScopedRounds(status, selected.gameId(), selected.stores());
    }

    public Optional<AuctionBid> currentHighBid(Long roundId) {
        return bidRepo.findFirstByRoundIdOrderByAmountDescTimestampAsc(roundId);
    }

    public boolean allRoundsClosed() {
        if (scope != null) return scopedRound(AuctionRoundStatus.PENDING).isEmpty() && scopedRound(AuctionRoundStatus.OPEN).isEmpty();
        return roundRepo.countByStatus(AuctionRoundStatus.PENDING) == 0
            && roundRepo.countByStatus(AuctionRoundStatus.OPEN) == 0;
    }
}
