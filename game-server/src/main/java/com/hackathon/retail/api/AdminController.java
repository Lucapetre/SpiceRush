package com.hackathon.retail.api;

import com.hackathon.retail.dto.GameInitRequest;
import com.hackathon.retail.dto.GameStatusResponse;
import com.hackathon.retail.dto.GameResultsResponse;
import com.hackathon.retail.dto.CompetitionClassificationResponse;
import com.hackathon.retail.dto.MapSummaryResponse;
import com.hackathon.retail.dto.TeamCreateRequest;
import com.hackathon.retail.dto.TeamNamedBulkCreateRequest;
import com.hackathon.retail.dto.TeamBulkCreateRequest;
import com.hackathon.retail.dto.TeamBulkDeleteResponse;
import com.hackathon.retail.dto.TeamCredentialsResponse;
import com.hackathon.retail.dto.TeamSummaryResponse;
import com.hackathon.retail.repository.*;
import com.hackathon.retail.domain.Game;
import com.hackathon.retail.domain.GameTeamState;
import com.hackathon.retail.domain.Team;
import com.hackathon.retail.config.GameMutation;
import com.hackathon.retail.service.*;
import jakarta.validation.Valid;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.http.CacheControl;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;
import jakarta.servlet.http.HttpServletRequest;

import java.io.IOException;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/admin")
public class AdminController {
    private final GameStateService gameStateService;
    private final GameService gameService;
    private final AuctionService auctionService;
    private final SseService sseService;
    private final TeamRepository teamRepo;
    private final StoreRepository storeRepo;
    private final GameTeamStateRepository teamStateRepo;
    private final MapUploadService mapUploadService;

    @Value("${admin.secret}")
    private String adminSecret;

    public AdminController(GameStateService gameStateService, GameService gameService,
                           AuctionService auctionService, SseService sseService,
                           TeamRepository teamRepo, StoreRepository storeRepo,
                           GameTeamStateRepository teamStateRepo,
                           MapUploadService mapUploadService) {
        this.gameStateService = gameStateService;
        this.gameService = gameService;
        this.auctionService = auctionService;
        this.sseService = sseService;
        this.teamRepo = teamRepo;
        this.storeRepo = storeRepo;
        this.teamStateRepo = teamStateRepo;
        this.mapUploadService = mapUploadService;
    }

    // --- Team management (same admin header guard as game/map management) ---

    @GetMapping("/teams")
    public ResponseEntity<List<TeamSummaryResponse>> listTeams(HttpServletRequest request) {
        validateAdmin(request);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(gameService.listTeams());
    }

    @PostMapping("/teams")
    public ResponseEntity<TeamCredentialsResponse> createTeam(
            @Valid @RequestBody TeamCreateRequest body, HttpServletRequest request) {
        validateAdmin(request);
        return ResponseEntity.status(201).cacheControl(CacheControl.noStore()).body(gameService.createTeam(body));
    }

    @DeleteMapping("/teams/{id}")
    public ResponseEntity<Void> deleteTeam(@PathVariable long id, HttpServletRequest request) {
        validateAdmin(request);
        gameService.deleteTeam(id);
        return ResponseEntity.noContent().cacheControl(CacheControl.noStore()).build();
    }

    @PostMapping("/teams/bulk")
    public ResponseEntity<List<TeamCredentialsResponse>> createTeams(
            @Valid @RequestBody TeamBulkCreateRequest body, HttpServletRequest request) {
        validateAdmin(request);
        return ResponseEntity.status(201).cacheControl(CacheControl.noStore()).body(gameService.createTeams(body));
    }

    @PostMapping("/teams/named-bulk")
    public ResponseEntity<List<TeamCredentialsResponse>> createNamedTeams(
            @Valid @RequestBody TeamNamedBulkCreateRequest body, HttpServletRequest request) {
        validateAdmin(request);
        return ResponseEntity.status(201).cacheControl(CacheControl.noStore()).body(gameService.createNamedTeams(body));
    }

    @PostMapping("/teams/{id}/reset-key")
    public ResponseEntity<TeamCredentialsResponse> resetTeamKey(@PathVariable long id, HttpServletRequest request) {
        validateAdmin(request);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(gameService.resetTeamApiKey(id));
    }

    @PostMapping("/teams/reset-keys")
    public ResponseEntity<List<TeamCredentialsResponse>> resetAllTeamKeys(HttpServletRequest request) {
        validateAdmin(request);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(gameService.resetAllApiKeys());
    }

    @DeleteMapping("/teams")
    public ResponseEntity<TeamBulkDeleteResponse> deleteAllTeams(HttpServletRequest request) {
        validateAdmin(request);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(gameService.deleteAllTeams());
    }

    // --- Game lifecycle ---

    @PostMapping("/game/init")
    public ResponseEntity<?> initGame(@Valid @RequestBody GameInitRequest req, HttpServletRequest httpReq) {
        validateAdmin(httpReq);
        var game = gameService.initGame(req);
        return ResponseEntity.ok(Map.of("gameId", game.getId()));
    }

    @PostMapping("/game/{id}/start-auction")
    @GameMutation
    @org.springframework.transaction.annotation.Transactional
    public ResponseEntity<?> startAuctionForGame(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        gameService.startAuctionForGame(id);
        auctionService.openNextRound();
        return ResponseEntity.ok().build();
    }

    @PostMapping("/game/{id}/start-game")
    @GameMutation
    public ResponseEntity<?> startGameForGame(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        gameService.startGameForGame(id);
        return ResponseEntity.ok().build();
    }

    @PostMapping("/game/{id}/cancel")
    public ResponseEntity<?> cancelGame(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        gameService.cancelGame(id);
        return ResponseEntity.ok().build();
    }

    @GetMapping("/game/{id}/status")
    public ResponseEntity<GameStatusResponse> getGameStatus(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok(gameService.getGameStatus(id));
    }

    @GetMapping("/games")
    public ResponseEntity<List<GameStatusResponse>> listGames(HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(gameService.listGames());
    }

    @GetMapping("/game/{id}/results")
    public ResponseEntity<GameResultsResponse> getGameResults(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(gameService.getGameResults(id));
    }

    @DeleteMapping("/game/{id}")
    public ResponseEntity<?> deleteGame(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        gameService.deleteDraftGame(id);
        return ResponseEntity.ok().build();
    }

    @PutMapping("/game/{id}")
    public ResponseEntity<?> updateGame(@PathVariable long id,
                                        @Valid @RequestBody GameInitRequest body,
                                        HttpServletRequest req) {
        validateAdmin(req);
        gameService.updateDraftGame(id, body);
        return ResponseEntity.ok(gameService.getGameStatus(id));
    }

    // --- Legacy endpoints (delegate to active game) ---

    @PostMapping("/start-auction")
    @GameMutation
    @org.springframework.transaction.annotation.Transactional
    public ResponseEntity<?> startAuction(HttpServletRequest req) {
        validateAdmin(req);
        gameStateService.startAuction();
        auctionService.openNextRound();
        return ResponseEntity.ok().build();
    }

    @PostMapping("/start-game")
    @GameMutation
    public ResponseEntity<?> startGame(HttpServletRequest req) {
        validateAdmin(req);
        gameStateService.startGame();
        return ResponseEntity.ok().build();
    }

    @PostMapping("/reset")
    @GameMutation
    public ResponseEntity<?> reset(HttpServletRequest req) {
        validateAdmin(req);
        gameService.resetGame();
        return ResponseEntity.ok().build();
    }

    @GetMapping("/status")
    public ResponseEntity<?> status(HttpServletRequest req) {
        validateAdmin(req);
        var statusMap = new java.util.LinkedHashMap<String, Object>();
        statusMap.put("phase", gameStateService.getPhase());
        statusMap.put("tick", gameStateService.getCurrentTick());
        statusMap.put("sseConnections", sseService.getConnectionCount());
        statusMap.put("teams", teamRepo.count());
        statusMap.put("lobby", lobbyRoster());
        // Report the most recent non-finished/cancelled game, including DRAFT.
        gameService.findMostRecentGame().ifPresent(g -> {
            statusMap.put("gameId", g.getId());
            statusMap.put("gameName", g.getName());
            statusMap.put("gameStatus", g.getStatus());
        });
        return ResponseEntity.ok(statusMap);
    }

    @GetMapping("/lobby")
    public ResponseEntity<?> lobby(HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok(Map.of(
            "phase", gameStateService.getPhase(),
            "teams", lobbyRoster()
        ));
    }

    @PostMapping("/game/{id}/publish")
    public ResponseEntity<?> publishGame(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        gameService.publishGame(id);
        return ResponseEntity.ok().build();
    }

    // --- Team classification ---

    @PostMapping("/game/{gameId}/team/{teamId}/disqualify")
    public ResponseEntity<?> disqualifyTeam(
            @PathVariable long gameId, @PathVariable long teamId,
            @RequestBody Map<String, String> body, HttpServletRequest req) {
        validateAdmin(req);
        gameService.disqualifyTeam(gameId, teamId, body.get("reason"));
        return ResponseEntity.ok().build();
    }

    @DeleteMapping("/game/{gameId}/team/{teamId}/disqualify")
    public ResponseEntity<?> clearDisqualification(
            @PathVariable long gameId, @PathVariable long teamId, HttpServletRequest req) {
        validateAdmin(req);
        gameService.clearDisqualification(gameId, teamId);
        return ResponseEntity.ok().build();
    }

    // --- Competition management ---

    @PatchMapping("/game/{id}/competition-label")
    public ResponseEntity<?> setCompetitionLabel(@PathVariable long id,
                                                  @RequestBody Map<String, String> body,
                                                  HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .body(gameService.setCompetitionLabel(id, body.get("label")));
    }

    @GetMapping("/competitions")
    public ResponseEntity<List<String>> listCompetitions(HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .body(gameService.listCompetitionLabels());
    }

    @GetMapping("/competitions/{label}/classification")
    public ResponseEntity<CompetitionClassificationResponse> getClassification(
            @PathVariable String label, HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .body(gameService.getCompetitionClassification(label));
    }

    // --- Map management ---

    @PostMapping("/map/upload")
    public ResponseEntity<?> uploadMap(@RequestParam("file") MultipartFile file,
                                       HttpServletRequest req) throws IOException {
        validateAdmin(req);
        var map = mapUploadService.uploadMap(file);
        return ResponseEntity.ok(Map.of("mapId", map.getId(), "name", map.getName()));
    }

    @GetMapping("/maps")
    public ResponseEntity<List<MapSummaryResponse>> listMaps(HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok(mapUploadService.listMaps());
    }

    @GetMapping("/map/{id}")
    public ResponseEntity<MapSummaryResponse> getMap(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok(mapUploadService.getMap(id));
    }

    @GetMapping(value = "/map/{id}/archive", produces = "application/zip")
    public ResponseEntity<byte[]> downloadMapArchive(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .header("Content-Disposition", "attachment; filename=\"map-" + id + ".zip\"")
                .body(mapUploadService.getArchive(id));
    }

    @DeleteMapping("/map/{id}")
    public ResponseEntity<?> deleteMap(@PathVariable long id, HttpServletRequest req) {
        validateAdmin(req);
        mapUploadService.deleteMap(id);
        return ResponseEntity.ok().build();
    }

    @GetMapping("/map/{id}/configuration")
    public ResponseEntity<Map<String, Object>> getMapConfiguration(@PathVariable long id, HttpServletRequest req) throws IOException {
        validateAdmin(req);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(mapUploadService.getGameConfiguration(id));
    }

    private java.util.List<Map<String, Object>> lobbyRoster() {
        java.util.Set<String> connected = sseService.getConnectedTeams();
        // Load classification state for the active game (if any)
        java.util.Map<Long, GameTeamState> classificationByTeam = new java.util.HashMap<>();
        gameService.findActiveGame().ifPresent(game -> {
            for (GameTeamState ts : teamStateRepo.findByGame(game)) {
                classificationByTeam.put(ts.getTeam().getId(), ts);
            }
        });
        return teamRepo.findAll().stream()
            .filter(t -> !"Spectator".equals(t.getName()))
            .map(t -> {
                Map<String, Object> m = new java.util.LinkedHashMap<>();
                m.put("id", t.getId());
                m.put("name", t.getName());
                m.put("displayName", t.getDisplayName());
                m.put("active", t.isActive());
                m.put("connected", connected.contains(t.getName()));
                m.put("stores", storeRepo.findByOwnerId(t.getId()).stream()
                    .map(s -> Map.of("id", s.getId(), "name", s.getName()))
                    .toList());
                GameTeamState ts = classificationByTeam.get(t.getId());
                if (ts != null) {
                    m.put("classificationStatus", ts.getClassificationStatus());
                    m.put("dsqReason", ts.getDsqReason());
                }
                return m;
            })
            .toList();
    }

    private void validateAdmin(HttpServletRequest req) {
        String secret = req.getHeader("X-Admin-Secret");
        if (!adminSecret.equals(secret)) {
            throw new SecurityException("Invalid admin secret");
        }
    }
}
