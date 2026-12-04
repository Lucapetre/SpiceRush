package com.hackathon.retail.api;

import com.hackathon.retail.domain.AuctionRoundStatus;
import com.hackathon.retail.domain.GamePhase;
import com.hackathon.retail.domain.GameStatus;
import com.hackathon.retail.dto.GameInitRequest;
import com.hackathon.retail.repository.AuctionRoundRepository;
import com.hackathon.retail.repository.TeamRepository;
import com.hackathon.retail.service.GameScopeService;
import com.hackathon.retail.service.GameService;
import com.hackathon.retail.service.GameStateService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.test.context.ActiveProfiles;
import tools.jackson.databind.ObjectMapper;

import static org.assertj.core.api.Assertions.assertThat;

@SpringBootTest
@ActiveProfiles("local")
class AdminResetIntegrationTest {
    @Autowired private AdminController admin;
    @Autowired private GameService games;
    @Autowired private GameStateService running;
    @Autowired private GameScopeService scope;
    @Autowired private TeamRepository teams;
    @Autowired private AuctionRoundRepository rounds;
    @Autowired private ObjectMapper json;

    @AfterEach
    void cleanUp() {
        games.findActiveGame().ifPresent(game -> games.cancelGame(game.getId()));
        running.reset();
    }

    @ParameterizedTest
    @EnumSource(value = GameStatus.class, names = {"CREATED", "AUCTION", "PLAYING"})
    void resetCancelsActiveGameAndAllowsAnotherMatch(GameStatus status) {
        long id = createPublishedGame();
        if (status != GameStatus.CREATED) admin.startAuction(request());
        if (status == GameStatus.PLAYING) startPlaying();

        assertThat(admin.reset(request()).getStatusCode().value()).isEqualTo(200);

        assertThat(games.getGameStatus(id).status()).isEqualTo(GameStatus.CANCELLED);
        assertThat(games.findActiveGame()).isEmpty();
        assertThat(running.getPhase()).isEqualTo(GamePhase.LOBBY);
        assertThat(running.getCurrentTick()).isZero();
        assertThat(scope.hasSelection()).isFalse();
        assertThat(rounds.count()).isZero();
        assertThat(teams.findAll()).allSatisfy(team -> assertThat(team.getBalance()).isZero());
        var results = games.getGameResults(id);
        assertThat(results.resultsAvailable()).isEqualTo(status != GameStatus.CREATED);
        if (results.resultsAvailable()) {
            assertThat(results.standings()).allSatisfy(team -> assertThat(team.balance()).isEqualTo(100000));
        }

        long nextId = createPublishedGame();
        admin.startAuction(request());
        assertThat(games.getGameStatus(nextId).status()).isEqualTo(GameStatus.AUCTION);
        assertThat(running.getPhase()).isEqualTo(GamePhase.AUCTION);
    }

    @Test
    void resetPreservesFinishedResults() {
        long id = createPublishedGame();
        admin.startAuction(request());
        startPlaying();
        running.finishGame();
        var results = games.getGameResults(id);

        admin.reset(request());

        assertThat(games.getGameResults(id)).isEqualTo(results);
        assertThat(running.getPhase()).isEqualTo(GamePhase.LOBBY);
        createPublishedGame();
        admin.startAuction(request());
    }

    @Test
    void resetRecoversGameLeftActiveByOldReset() {
        long id = createPublishedGame();
        admin.startAuction(request());
        running.reset(); // Reproduce the old endpoint: LOBBY with saved AUCTION status.

        admin.reset(request());

        assertThat(games.getGameStatus(id).status()).isEqualTo(GameStatus.CANCELLED);
        createPublishedGame();
        admin.startAuction(request());
        assertThat(running.getPhase()).isEqualTo(GamePhase.AUCTION);
    }

    private long createPublishedGame() {
        long teamId = teams.findAll().stream().filter(team -> !team.getName().equals("Spectator"))
                .findFirst().orElseThrow().getId();
        var config = json.readValue("""
                {"name":"Reset regression", "tickIntervalMs":60000, "playingTicks":50,
                 "auctionRoundDurationSeconds":600, "auctionPollIntervalMs":60000,
                 "startingBalance":100000, "participatingTeamIds":[%d]}
                """.formatted(teamId), GameInitRequest.class);
        long id = games.initGame(config).getId();
        games.publishGame(id);
        return id;
    }

    private void startPlaying() {
        var allRounds = rounds.findAll();
        allRounds.forEach(round -> round.setStatus(AuctionRoundStatus.CLOSED));
        rounds.saveAll(allRounds);
        running.startGame();
    }

    private MockHttpServletRequest request() {
        var request = new MockHttpServletRequest();
        request.addHeader("X-Admin-Secret", "changeme-local");
        return request;
    }
}
