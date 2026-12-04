package com.hackathon.retail.service;

import com.hackathon.retail.domain.AuctionRound;
import com.hackathon.retail.domain.AuctionRoundStatus;
import com.hackathon.retail.domain.AuctionStrategy;
import com.hackathon.retail.domain.GamePhase;
import com.hackathon.retail.domain.GameStatus;
import com.hackathon.retail.domain.Store;
import com.hackathon.retail.domain.Team;
import com.hackathon.retail.dto.GameInitRequest;
import com.hackathon.retail.repository.AuctionRoundRepository;
import com.hackathon.retail.repository.StoreRepository;
import com.hackathon.retail.repository.TeamRepository;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.transaction.support.TransactionTemplate;
import tools.jackson.databind.ObjectMapper;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;

@SpringBootTest
@ActiveProfiles("local")
class AuctionCompletionIntegrationTest {
    @Autowired private GameService games;
    @Autowired private GameStateService running;
    @Autowired private GameScopeService scope;
    @Autowired private AuctionService auctions;
    @Autowired private SimulationEngine simulation;
    @Autowired private TeamRepository teams;
    @Autowired private StoreRepository stores;
    @Autowired private AuctionRoundRepository rounds;
    @Autowired private TransactionTemplate transactions;
    @Autowired private ObjectMapper json;

    private final List<Long> extraStoreIds = new ArrayList<>();

    @AfterEach
    void cleanUp() {
        simulation.stopSchedulers();
        games.findActiveGame().ifPresent(game -> games.cancelGame(game.getId()));
        running.reset();
        stores.deleteAllById(extraStoreIds);
    }

    @Test
    void finalSecondStoreAwardSkipsRemainingRoundsAndStartsPlaying() {
        List<Team> roster = playerTeams(2);
        long gameId = startAuction(roster, AuctionStrategy.SEQUENTIAL, 2);
        for (Team team : List.of(roster.get(0), roster.get(0), roster.get(1))) {
            auctions.placeBid(team, auctions.getOpenRound().orElseThrow().getId(), 1);
            auctions.openNextRound();
        }
        long finalRound = auctions.getOpenRound().orElseThrow().getId();
        auctions.placeBid(roster.get(1), finalRound, 7);
        assertThat(pendingRounds()).isPositive();
        expireOpenRounds();

        simulation.auctionTick();

        assertPlaying(gameId);
        assertThat(scope.ownedStores(roster.get(0).getId())).hasSize(2);
        assertThat(scope.ownedStores(roster.get(1).getId())).hasSize(2);
        assertThat(teams.findBalanceById(roster.get(0).getId())).contains(99998L);
        assertThat(teams.findBalanceById(roster.get(1).getId())).contains(99992L);
        AuctionRound won = rounds.findById(finalRound).orElseThrow();
        assertThat(won.getWinningBid()).isEqualTo(7L);
        assertThat(won.getWinOutcome()).isEqualTo("HIGH_BIDDER");
        assertThat(rounds.findAll().stream().filter(round -> round.getStartTime() == null).toList())
            .isNotEmpty().allSatisfy(round -> {
                assertThat(round.getWinnerTeam()).isNull();
                assertThat(round.getWinningBid()).isNull();
                assertThat(round.getWinOutcome()).isEqualTo("NO_BIDS");
            });
    }

    @ParameterizedTest
    @EnumSource(AuctionStrategy.class)
    void quotaReachedDuringAwardDoesNotOpenAnotherRoundOrBatch(AuctionStrategy strategy) {
        Team team = playerTeams(1).getFirst();
        long gameId = startAuction(List.of(team), strategy, 1);
        long first = auctions.getOpenRound().orElseThrow().getId();
        auctions.placeBid(team, first, 9);
        assertThat(pendingRounds()).isPositive();
        expireOpenRounds();

        simulation.auctionTick();

        assertPlaying(gameId);
        assertThat(scope.ownedStores(team.getId())).hasSize(1);
        assertThat(teams.findBalanceById(team.getId())).contains(99991L);
        assertThat(rounds.findAll().stream().filter(round -> round.getStartTime() == null).toList()).isNotEmpty();
    }

    @ParameterizedTest
    @EnumSource(AuctionStrategy.class)
    void fullRosterEndsUnexpiredAuctionWithoutWaitingForDeadline(AuctionStrategy strategy) {
        List<Team> roster = playerTeams(2);
        long gameId = startAuction(roster, strategy, 2);
        assignOwnership(roster, 2, Set.of());
        assertThat(auctions.getOpenRounds()).allSatisfy(round -> assertThat(round.getEndTime()).isAfter(Instant.now()));

        simulation.auctionTick();

        assertPlaying(gameId);
        // Registered teams outside this roster, including Spectator, own no
        // stores and must not keep this game's auction alive.
        assertThat(teams.count()).isGreaterThan(roster.size());
        for (Team team : roster) assertThat(teams.findBalanceById(team.getId())).contains(100000L);
    }

    @Test
    void participantBelowLimitKeepsAuctionRunningEvenWhenLeadingForSecondStore() {
        List<Team> roster = playerTeams(2);
        startAuction(roster, AuctionStrategy.SEQUENTIAL, 2);
        AuctionRound open = auctions.getOpenRound().orElseThrow();
        Long offeredStore = open.getStore().getId();
        assignOwnership(List.of(roster.get(0)), 2, Set.of(offeredStore));
        assignOwnership(List.of(roster.get(1)), 1, Set.of(offeredStore));
        auctions.placeBid(roster.get(1), open.getId(), 1);

        simulation.auctionTick();

        assertThat(running.getPhase()).isEqualTo(GamePhase.AUCTION);
        assertThat(auctions.getOpenRound().orElseThrow().getId()).isEqualTo(open.getId());
        assertThat(scope.ownedStores(roster.get(1).getId())).hasSize(1);
        assertThat(pendingRounds()).isPositive();
    }

    @Test
    void configuredLimitThreeDoesNotEndWhenEveryoneOwnsTwo() {
        List<Team> roster = playerTeams(2);
        long gameId = startAuction(roster, AuctionStrategy.SEQUENTIAL, 3);
        Long offeredStore = auctions.getOpenRound().orElseThrow().getStore().getId();
        assignOwnership(roster, 2, Set.of(offeredStore));

        simulation.auctionTick();

        assertThat(running.getPhase()).isEqualTo(GamePhase.AUCTION);
        assignOwnership(roster, 1, Set.of(offeredStore));
        simulation.auctionTick();
        assertPlaying(gameId);
    }

    @Test
    void storesOutsideSelectedMapDoNotCompleteParticipantQuota() {
        List<Team> roster = playerTeams(2);
        startAuction(roster, AuctionStrategy.SEQUENTIAL, 2);
        Long offeredStore = auctions.getOpenRound().orElseThrow().getStore().getId();
        assignOwnership(List.of(roster.get(0)), 2, Set.of(offeredStore));
        assignOwnership(List.of(roster.get(1)), 1, Set.of(offeredStore));
        Store outside = new Store();
        outside.setName("Outside selected map - auction regression");
        outside.setShelfCapacity(100);
        outside.setCurrentRating(3);
        outside.setOwner(roster.get(1));
        extraStoreIds.add(stores.save(outside).getId());

        simulation.auctionTick();

        assertThat(running.getPhase()).isEqualTo(GamePhase.AUCTION);
        assertThat(scope.ownedStores(roster.get(1).getId())).hasSize(1);
    }

    @Test
    void earlyClosureDoesNotChargeAnExistingBidAfterRosterReachesLimit() {
        List<Team> roster = playerTeams(2);
        long gameId = startAuction(roster, AuctionStrategy.SEQUENTIAL, 2);
        AuctionRound open = auctions.getOpenRound().orElseThrow();
        Set<Long> exclude = Set.of(open.getStore().getId());
        assignOwnership(List.of(roster.get(0)), 2, exclude);
        assignOwnership(List.of(roster.get(1)), 1, exclude);
        auctions.placeBid(roster.get(1), open.getId(), 500);
        assignOwnership(List.of(roster.get(1)), 1, exclude);

        simulation.auctionTick();

        assertPlaying(gameId);
        assertThat(rounds.findById(open.getId()).orElseThrow().getWinOutcome()).isEqualTo("NO_WINNER");
        for (Team team : roster) assertThat(teams.findBalanceById(team.getId())).contains(100000L);
    }

    private List<Team> playerTeams(int count) {
        return teams.findAll().stream().filter(team -> !team.getName().equals("Spectator"))
            .sorted(Comparator.comparing(Team::getId)).limit(count).toList();
    }

    private long startAuction(List<Team> roster, AuctionStrategy strategy, int limit) {
        String ids = roster.stream().map(team -> team.getId().toString()).collect(java.util.stream.Collectors.joining(","));
        var config = json.readValue("""
            {"name":"Auction completion regression", "tickIntervalMs":60000, "playingTicks":50,
             "auctionRoundDurationSeconds":600, "auctionPollIntervalMs":60000,
             "startingBalance":100000, "participatingTeamIds":[%s],
             "auctionStrategy":"%s", "auctionMaxStoresPerTeam":%d}
            """.formatted(ids, strategy, limit), GameInitRequest.class);
        long id = games.initGame(config).getId();
        games.publishGame(id);
        games.startAuctionForGame(id);
        simulation.stopSchedulers();
        auctions.openNextRound();
        return id;
    }

    private void assignOwnership(List<Team> roster, int quantityEach, Set<Long> exclude) {
        transactions.executeWithoutResult(status -> {
            List<Store> available = stores.findAllById(scope.current().stores()).stream()
                .filter(store -> store.getOwner() == null && !exclude.contains(store.getId()))
                .sorted(Comparator.comparing(Store::getId)).toList();
            assertThat(available).hasSizeGreaterThanOrEqualTo(roster.size() * quantityEach);
            int index = 0;
            for (Team team : roster) {
                for (int i = 0; i < quantityEach; i++) available.get(index++).setOwner(team);
            }
        });
    }

    private void expireOpenRounds() {
        transactions.executeWithoutResult(status -> {
            for (AuctionRound round : rounds.findByStatus(AuctionRoundStatus.OPEN)) round.setEndTime(Instant.EPOCH);
        });
    }

    private long pendingRounds() {
        return rounds.countByStatus(AuctionRoundStatus.PENDING);
    }

    private void assertPlaying(long gameId) {
        assertThat(running.getPhase()).isEqualTo(GamePhase.PLAYING);
        assertThat(games.getGameStatus(gameId).status()).isEqualTo(GameStatus.PLAYING);
        assertThat(running.getCurrentTick()).isZero();
        assertThat(running.getPlayingTicks()).isEqualTo(50);
        assertThat(auctions.allRoundsClosed()).isTrue();
        assertThat(rounds.findAll()).allSatisfy(round -> assertThat(round.getStatus()).isEqualTo(AuctionRoundStatus.CLOSED));
    }
}
