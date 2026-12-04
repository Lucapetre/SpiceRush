package com.hackathon.retail.service;

import com.hackathon.retail.config.GameProperties;
import com.hackathon.retail.config.CredentialPolicy;
import com.hackathon.retail.config.DisplayNameValidator;
import com.hackathon.retail.config.GameMutation;
import com.hackathon.retail.config.DiagnosticLog;
import com.hackathon.retail.config.ApiKeyHasher;
import com.hackathon.retail.api.SseController;
import com.hackathon.retail.domain.*;
import com.hackathon.retail.dto.CompetitionClassificationResponse;
import com.hackathon.retail.dto.GameInitRequest;
import com.hackathon.retail.dto.GameStatusResponse;
import com.hackathon.retail.dto.GameResultsResponse;
import com.hackathon.retail.dto.TeamCreateRequest;
import com.hackathon.retail.dto.TeamBulkCreateRequest;
import com.hackathon.retail.dto.TeamNamedBulkCreateRequest;
import com.hackathon.retail.dto.TeamBulkDeleteResponse;
import com.hackathon.retail.dto.TeamCredentialsResponse;
import com.hackathon.retail.dto.TeamSummaryResponse;
import com.hackathon.retail.repository.*;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Lazy;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import jakarta.persistence.EntityManager;

import java.time.Clock;
import java.time.Instant;
import java.security.SecureRandom;
import java.util.Base64;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

@Service
public class GameService {
    @Autowired private GameScopeService scope;
    private static final Logger log = LoggerFactory.getLogger(GameService.class);
    @Autowired private GameStateService running;
    @Autowired @Lazy private SimulationEngine simulationEngine;
    @Autowired private ScoringService scoring;
    @Autowired private EntityManager entityManager;
    @Autowired private Clock clock;
    @Autowired private AuctionBidRepository teamBids;
    @Autowired private SupplierContractRepository teamContracts;
    @Autowired private SseService teamStreams;
    @org.springframework.beans.factory.annotation.Value("${admin.secret}") private String adminSecret;
    private static final SecureRandom TEAM_KEY_RANDOM = new SecureRandom();
    private static final String[] TEAM_ADJECTIVES = {"Amber", "Arctic", "Azure", "Bold", "Bright",
            "Coral", "Cosmic", "Crimson", "Emerald", "Golden", "Indigo", "Jade",
            "Lunar", "Mighty", "Ruby", "Silver", "Solar", "Swift", "Violet", "Wild"};
    private static final String[] TEAM_ANIMALS = {"Badgers", "Bears", "Cobras", "Dolphins",
            "Dragons", "Eagles", "Falcons", "Foxes", "Geckos", "Hawks", "Herons",
            "Jaguars", "Lions", "Lynxes", "Otters", "Owls", "Pandas", "Ravens", "Tigers", "Wolves"};

    private static final List<GameStatus> INACTIVE_STATUSES =
            List.of(GameStatus.DRAFT, GameStatus.FINISHED, GameStatus.CANCELLED);

    private static final List<GameStatus> RUNNING_STATUSES =
            List.of(GameStatus.CREATED, GameStatus.AUCTION, GameStatus.PLAYING);

    private final GameRepository gameRepo;
    private final GameTeamStateRepository teamStateRepo;
    private final GameStoreStateRepository storeStateRepo;
    private final GameSupplierStateRepository supplierStateRepo;
    private final GameStoreInventoryRepository inventorySnapshotRepo;
    private final GameStorePricingRepository pricingSnapshotRepo;
    private final TeamRepository teamRepo;
    private final StoreRepository storeRepo;
    private final SupplierRepository supplierRepo;
    private final ShelfInventoryRepository shelfInventoryRepo;
    private final StorePricingRepository storePricingRepo;
    private final AuctionRoundRepository auctionRoundRepo;
    private final ZoneRepository zoneRepo;
    private final GameMapRepository mapRepo;
    private final GameProperties defaultProps;

    public GameService(GameRepository gameRepo,
                       GameTeamStateRepository teamStateRepo,
                       GameStoreStateRepository storeStateRepo,
                       GameSupplierStateRepository supplierStateRepo,
                       GameStoreInventoryRepository inventorySnapshotRepo,
                       GameStorePricingRepository pricingSnapshotRepo,
                       TeamRepository teamRepo,
                       StoreRepository storeRepo,
                       SupplierRepository supplierRepo,
                       ShelfInventoryRepository shelfInventoryRepo,
                       StorePricingRepository storePricingRepo,
                       AuctionRoundRepository auctionRoundRepo,
                       ZoneRepository zoneRepo,
                       GameMapRepository mapRepo,
                       GameProperties defaultProps) {
        this.gameRepo = gameRepo;
        this.teamStateRepo = teamStateRepo;
        this.storeStateRepo = storeStateRepo;
        this.supplierStateRepo = supplierStateRepo;
        this.inventorySnapshotRepo = inventorySnapshotRepo;
        this.pricingSnapshotRepo = pricingSnapshotRepo;
        this.teamRepo = teamRepo;
        this.storeRepo = storeRepo;
        this.supplierRepo = supplierRepo;
        this.shelfInventoryRepo = shelfInventoryRepo;
        this.storePricingRepo = storePricingRepo;
        this.auctionRoundRepo = auctionRoundRepo;
        this.zoneRepo = zoneRepo;
        this.mapRepo = mapRepo;
        this.defaultProps = defaultProps;
    }

    @Transactional(readOnly = true)
    public List<TeamSummaryResponse> listTeams() {
        Set<String> connected = teamStreams.getConnectedTeams();
        DeletionReferences references = deletionReferences();
        return teamRepo.findAll().stream().sorted(Comparator.comparing(Team::getId))
                .map(t -> {
                    String reason = teamDeletionReason(t, connected, references);
                    return new TeamSummaryResponse(t.getId(), t.getName(), t.getDisplayName(),
                            "Spectator".equals(t.getName()), t.isActive(), connected.contains(t.getName()),
                            reason == null, reason);
                })
                .toList();
    }

    @GameMutation
    @Transactional
    public TeamCredentialsResponse createTeam(TeamCreateRequest request) {
        String name = validateTeamName(request.name());
        String nameKey = DisplayNameValidator.comparisonKey(name);
        List<Team> existing = teamRepo.findAll();
        boolean taken = existing.stream().anyMatch(other ->
                nameKey.equals(DisplayNameValidator.comparisonKey(other.getName()))
                || nameKey.equals(DisplayNameValidator.comparisonKey(other.getDisplayName())));
        if (taken) throw GameRuleException.conflict("TEAM_NAME_TAKEN",
                "Team name is already used or reserved by another team");

        Set<String> hashes = existing.stream().map(Team::getApiKeyHash).collect(Collectors.toCollection(HashSet::new));
        return createTeamWithKey(name, hashes);
    }

    @GameMutation
    @Transactional
    public List<TeamCredentialsResponse> createTeams(TeamBulkCreateRequest request) {
        if (request.count() == null || request.count() < 1 || request.count() > 1000)
            throw new IllegalArgumentException("Team count must be an integer from 1 to 1000");
        List<Team> existing = teamRepo.findAll();
        Set<String> names = new HashSet<>();
        Set<String> hashes = new HashSet<>();
        for (Team team : existing) {
            names.add(DisplayNameValidator.comparisonKey(team.getName()));
            names.add(DisplayNameValidator.comparisonKey(team.getDisplayName()));
            hashes.add(team.getApiKeyHash());
        }
        List<TeamCredentialsResponse> credentials = new ArrayList<>(request.count());
        for (int i = 0; i < request.count(); i++) {
            String name;
            do {
                byte[] suffix = new byte[4];
                TEAM_KEY_RANDOM.nextBytes(suffix);
                name = "Team " + TEAM_ADJECTIVES[TEAM_KEY_RANDOM.nextInt(TEAM_ADJECTIVES.length)]
                        + " " + TEAM_ANIMALS[TEAM_KEY_RANDOM.nextInt(TEAM_ANIMALS.length)]
                        + " " + HexFormat.of().formatHex(suffix);
            } while (!names.add(DisplayNameValidator.comparisonKey(name)));
            credentials.add(createTeamWithKey(DisplayNameValidator.validate(name), hashes));
        }
        return List.copyOf(credentials);
    }

    @GameMutation
    @Transactional
    public List<TeamCredentialsResponse> createNamedTeams(TeamNamedBulkCreateRequest request) {
        if (request.names() == null || request.names().isEmpty() || request.names().size() > 30)
            throw new IllegalArgumentException("Provide between 1 and 30 house names");
        List<Team> existing = teamRepo.findAll();
        Set<String> names = new HashSet<>();
        Set<String> hashes = new HashSet<>();
        for (Team team : existing) {
            names.add(DisplayNameValidator.comparisonKey(team.getName()));
            names.add(DisplayNameValidator.comparisonKey(team.getDisplayName()));
            hashes.add(team.getApiKeyHash());
        }
        List<String> validatedNames = new ArrayList<>(request.names().size());
        for (int i = 0; i < request.names().size(); i++) {
            String name;
            try {
                name = validateTeamName(request.names().get(i));
            } catch (IllegalArgumentException invalid) {
                throw new IllegalArgumentException("House " + (i + 1) + ": " + invalid.getMessage());
            }
            if (!names.add(DisplayNameValidator.comparisonKey(name)))
                throw GameRuleException.conflict("TEAM_NAME_TAKEN",
                        "House " + (i + 1) + " (" + name + "): name is already used or duplicated in this batch");
            validatedNames.add(name);
        }
        // Validate the entire batch before persisting any houses or generating their keys.
        List<TeamCredentialsResponse> credentials = new ArrayList<>(validatedNames.size());
        for (String name : validatedNames) credentials.add(createTeamWithKey(name, hashes));
        return List.copyOf(credentials);
    }

    private static String validateTeamName(String raw) {
        String name = DisplayNameValidator.validate(raw);
        String nameKey = DisplayNameValidator.comparisonKey(name);
        if (nameKey.equals(DisplayNameValidator.comparisonKey(SseController.ADMIN_STREAM)))
            throw new IllegalArgumentException("That team name is reserved for the administrator stream");
        // Spectator privileges depend on this exact identity, rather than its display name.
        return nameKey.equals(DisplayNameValidator.comparisonKey("Spectator")) ? "Spectator" : name;
    }

    @GameMutation
    @Transactional
    public TeamCredentialsResponse resetTeamApiKey(long teamId) {
        Team team = teamRepo.findById(teamId)
                .orElseThrow(() -> new IllegalArgumentException("Team not found: " + teamId));
        Set<String> hashes = teamRepo.findAll().stream()
                .filter(t -> !t.getId().equals(teamId))
                .map(Team::getApiKeyHash)
                .collect(Collectors.toCollection(HashSet::new));
        String key, hash;
        do {
            byte[] random = new byte[32];
            TEAM_KEY_RANDOM.nextBytes(random);
            key = Base64.getUrlEncoder().withoutPadding().encodeToString(random);
            hash = ApiKeyHasher.hash(key);
        } while (!hashes.add(hash));
        CredentialPolicy.requireTeamKey(key);
        team.setApiKey(key);
        teamRepo.save(team);
        DiagnosticLog.committed(log, "team api key reset: id={} name={}", team.getId(), team.getName());
        return new TeamCredentialsResponse(team.getId(), team.getName(), key);
    }

    private TeamCredentialsResponse createTeamWithKey(String name, Set<String> hashes) {
        String key, hash;
        do {
            byte[] random = new byte[32];
            TEAM_KEY_RANDOM.nextBytes(random);
            key = Base64.getUrlEncoder().withoutPadding().encodeToString(random);
            hash = ApiKeyHasher.hash(key);
        } while (key.equals(adminSecret) || !hashes.add(hash));
        CredentialPolicy.requireTeamKey(key);

        Team team = new Team();
        team.setName(name);
        team.setApiKey(key);
        // Balances and participation are assigned when a game starts.
        teamRepo.save(team);
        DiagnosticLog.committed(log, "team created: id={} name={}", team.getId(), name);
        return new TeamCredentialsResponse(team.getId(), team.getName(), key);
    }

    @GameMutation
    @Transactional
    public List<TeamCredentialsResponse> resetAllApiKeys() {
        List<Team> teams = teamRepo.findAll().stream().sorted(Comparator.comparing(Team::getId)).toList();
        Set<String> hashes = new HashSet<>();
        List<TeamCredentialsResponse> results = new ArrayList<>(teams.size());
        for (Team team : teams) {
            String key, hash;
            do {
                byte[] random = new byte[32];
                TEAM_KEY_RANDOM.nextBytes(random);
                key = Base64.getUrlEncoder().withoutPadding().encodeToString(random);
                hash = ApiKeyHasher.hash(key);
            } while (!hashes.add(hash));
            CredentialPolicy.requireTeamKey(key);
            team.setApiKey(key);
            teamRepo.save(team);
            results.add(new TeamCredentialsResponse(team.getId(), team.getName(), key));
        }
        DiagnosticLog.committed(log, "all api keys reset: count={}", results.size());
        return List.copyOf(results);
    }

    @GameMutation
    @Transactional
    public TeamBulkDeleteResponse deleteAllTeams() {
        List<Team> existing = teamRepo.findAll().stream().sorted(Comparator.comparing(Team::getId)).toList();
        Set<String> connected = teamStreams.getConnectedTeams();
        DeletionReferences references = deletionReferences();
        List<Long> eligible = new ArrayList<>();
        List<TeamBulkDeleteResponse.SkippedTeam> skipped = new ArrayList<>();
        for (Team team : existing) {
            String reason = teamDeletionReason(team, connected, references);
            if (reason == null) eligible.add(team.getId());
            else skipped.add(new TeamBulkDeleteResponse.SkippedTeam(team.getId(), team.getName(), reason));
        }
        try {
            // Bound each IN clause for portability to databases with parameter limits.
            for (int start = 0; start < eligible.size(); start += 500)
                teamRepo.deleteAllByIdInBatch(eligible.subList(start, Math.min(start + 500, eligible.size())));
            teamRepo.flush();
        } catch (org.springframework.dao.DataIntegrityViolationException referenced) {
            throw GameRuleException.conflict("TEAM_IN_USE", "Saved activity changed; no teams were deleted. Refresh and retry");
        }
        DiagnosticLog.committed(log, "teams bulk deleted: count={} skipped={}", eligible.size(), skipped.size());
        return new TeamBulkDeleteResponse(eligible.size(), List.copyOf(skipped));
    }

    @GameMutation
    @Transactional
    public void deleteTeam(long teamId) {
        Team team = teamRepo.findById(teamId)
                .orElseThrow(() -> new java.util.NoSuchElementException("Team not found"));
        String reason = teamDeletionReason(team, teamStreams.getConnectedTeams());
        if (reason != null) throw GameRuleException.conflict("TEAM_IN_USE", reason);
        try {
            teamRepo.delete(team);
            teamRepo.flush();
        } catch (org.springframework.dao.DataIntegrityViolationException referenced) {
            throw GameRuleException.conflict("TEAM_IN_USE", "Team is referenced by saved activity and cannot be deleted");
        }
        DiagnosticLog.committed(log, "team deleted: id={} name={}", teamId, team.getName());
    }

    private String teamDeletionReason(Team team, Set<String> connected) {
        return teamDeletionReason(team, connected, null);
    }

    private record DeletionReferences(Set<Long> assignments, Set<Long> bids, Set<Long> wins,
                                      Set<Long> contracts, Set<Long> stores, Set<Long> archivedStores) {}

    private DeletionReferences deletionReferences() {
        return new DeletionReferences(Set.copyOf(teamStateRepo.findAssignedTeamIds()),
                Set.copyOf(teamBids.findTeamIdsWithBids()), Set.copyOf(auctionRoundRepo.findWinnerTeamIds()),
                Set.copyOf(teamContracts.findTeamIdsWithContracts()), Set.copyOf(storeRepo.findOwnerTeamIds()),
                Set.copyOf(storeStateRepo.findOwnerTeamIds()));
    }

    private String teamDeletionReason(Team team, Set<String> connected, DeletionReferences refs) {
        Long id = team.getId();
        if (running.isParticipant(id)) return "Team belongs to the currently selected game";
        if (connected.contains(team.getName())) return "Disconnect the team's live stream before deleting it";
        if (refs == null ? teamStateRepo.existsByTeamId(id) : refs.assignments().contains(id)) return "Team is assigned to a saved game. Draft assignments can be removed; historical assignments must be retained";
        if (refs == null ? teamBids.existsByTeamId(id) : refs.bids().contains(id)) return "Team has saved auction bids";
        if (refs == null ? auctionRoundRepo.existsByWinnerTeamId(id) : refs.wins().contains(id)) return "Team has saved auction wins";
        if (refs == null ? teamContracts.countByTeamId(id) != 0 : refs.contracts().contains(id)) return "Team has saved supplier contracts";
        if (refs == null ? storeRepo.existsByOwnerId(id) : refs.stores().contains(id)) return "Team owns a store";
        if (refs == null ? storeStateRepo.existsByOwnerId(id) : refs.archivedStores().contains(id)) return "Team owns a store in a saved game";
        if (team.getBalance() != 0 || team.getTotalRevenue() != 0) return "Team has recorded financial activity";
        return null;
    }

    /** Returns the currently active game (CREATED, AUCTION, or PLAYING), or throws. */
    public Game getActiveGame() {
        return gameRepo.findTopByStatusNotInOrderByIdDesc(INACTIVE_STATUSES)
                .orElseThrow(() -> new IllegalStateException("No active game. Initialize a game first."));
    }

    /** Returns the most recent game regardless of status (for admin display). */
    public java.util.Optional<Game> findMostRecentGame() {
        return gameRepo.findTopByOrderByIdDesc();
    }

    /** Returns all games newest-first (for admin list). */
    @Transactional(readOnly = true)
    public List<GameStatusResponse> listGames() {
        return gameRepo.findAllByOrderByIdDesc().stream()
                .map(g -> getGameStatus(g.getId()))
                .toList();
    }

    /** Returns the currently active game if present, or empty. */
    public java.util.Optional<Game> findActiveGame() {
        return gameRepo.findTopByStatusNotInOrderByIdDesc(INACTIVE_STATUSES);
    }

    @com.hackathon.retail.config.GameMutation
    @Transactional
    public Game initGame(GameInitRequest req) {
        if (running.getPhase() == GamePhase.AUCTION || running.getPhase() == GamePhase.PLAYING)
            throw GameRuleException.conflict("GAME_RUNNING", "Cancel or finish the running game before initializing another");
        // Block only if a game is already running (CREATED/AUCTION/PLAYING). Multiple DRAFTs are allowed.
        gameRepo.findTopByStatusInOrderByIdDesc(RUNNING_STATUSES).ifPresent(g -> {
            throw new IllegalStateException(
                    "Game " + g.getId() + " is still active (status=" + g.getStatus() + "). Cancel or finish it first.");
        });

        // Resolve the map: use provided mapId, or fall back to the Default map.
        GameMap map = null;
        if (req.mapId() != null) {
            map = mapRepo.findById(req.mapId())
                    .orElseThrow(() -> new IllegalArgumentException("Map not found: " + req.mapId()));
        } else {
            map = mapRepo.findByName("Default").orElseThrow(() ->
                    new IllegalArgumentException("Upload and select a map before configuring a game"));
        }

        Game game = new Game();
        game.setName(req.name());
        game.setStatus(GameStatus.DRAFT);
        game.setMap(map);
        game.setStartingBalance(req.startingBalance());
        game.setTickIntervalMs(req.tickIntervalMs());
        game.setPlayingTicks(req.playingTicks());
        game.setAuctionRoundDurationSeconds(req.auctionRoundDurationSeconds());
        game.setCompetitionLabel(req.competitionLabel() != null && !req.competitionLabel().isBlank() ? req.competitionLabel().strip() : null);
        applyGameParams(game, req);
        game.setCurrentTick(0);
        game.setCreatedAt(Instant.now());
        gameRepo.save(game);

        List<Team> teams = teamRepo.findAllById(req.participatingTeamIds());
        if (teams.size() != req.participatingTeamIds().size()) {
            throw new IllegalArgumentException("One or more team IDs not found");
        }
        for (Team team : teams) {
            GameTeamState state = new GameTeamState();
            state.setGame(game);
            state.setTeam(team);
            state.setBalance(0);
            state.setTotalRevenue(0);
            state.setActive(true);
            teamStateRepo.save(state);
        }

        // Store states: only stores reachable through the map's zones (or all stores when no map).
        Set<Store> mapStores = resolveMapStores(map);
        for (Store store : mapStores) {
            GameStoreState state = new GameStoreState();
            state.setGame(game);
            state.setStore(store);
            state.setOwner(null);
            state.setCurrentRating(game.getInitialRating());
            storeStateRepo.save(state);
        }

        for (Supplier supplier : resolveMapSuppliers(map)) {
            GameSupplierState state = new GameSupplierState();
            state.setGame(game);
            state.setSupplier(supplier);
            state.setUsedCapacity(0);
            supplierStateRepo.save(state);
        }

        DiagnosticLog.committed(log, "game created: id={} name={} map={} ticks={} teams={}",
                game.getId(), game.getName(), map.getName(), game.getPlayingTicks(), teams.size());
        return game;
    }

    @com.hackathon.retail.config.GameMutation
    @Transactional
    public void startAuctionForGame(Long gameId) {
        if (running.getPhase() != GamePhase.LOBBY)
            throw GameRuleException.conflict("RESET_REQUIRED", "Reset the previous game before starting an auction");
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        if (game.getStatus() != GameStatus.CREATED) {
            throw new IllegalStateException("Can only start auction from CREATED status, current: " + game.getStatus());
        }

        // Mirror starting balances and initial ratings into live columns
        List<GameTeamState> teamStates = teamStateRepo.findByGame(game);
        Set<Long> participants = teamStates.stream().map(ts -> ts.getTeam().getId()).collect(Collectors.toSet());
        if (teamStates.stream().anyMatch(ts -> "Spectator".equals(ts.getTeam().getName())))
            throw new IllegalArgumentException("Spectator cannot participate in an auction");
        scope.select(game, participants);
        for (GameTeamState ts : teamStates) {
            Team team = ts.getTeam();
            team.setBalance(game.getStartingBalance());
            team.setTotalRevenue(0);
            // Preserve identification; selection alone does not mean the team showed up.
            teamRepo.save(team);
        }

        List<GameStoreState> storeStates = storeStateRepo.findByGame(game);
        for (GameStoreState ss : storeStates) {
            // The game setting is authoritative, including for drafts saved by older versions.
            ss.setCurrentRating(game.getInitialRating());
            storeStateRepo.save(ss);
            Store store = ss.getStore();
            store.setOwner(null);
            store.setCurrentRating(ss.getCurrentRating());
            storeRepo.save(store);
        }

        for (Supplier supplier : scope.suppliers()) {
            supplier.setUsedCapacity(0);
            supplierRepo.save(supplier);
        }

        // Create PENDING auction rounds per store in the game's map, scoped to this game
        Set<Store> mapStores = resolveMapStores(game.getMap());
        if (game.getAuctionStrategy() == AuctionStrategy.ZONE_PARALLEL) {
            List<List<Store>> batches = calculateBatches(game.getMap(), mapStores);
            for (int batchIdx = 0; batchIdx < batches.size(); batchIdx++) {
                for (Store store : batches.get(batchIdx)) {
                    AuctionRound round = new AuctionRound();
                    round.setStore(store);
                    round.setGame(game);
                    round.setStatus(AuctionRoundStatus.PENDING);
                    round.setRestricted(false);
                    round.setBatchIndex(batchIdx);
                    auctionRoundRepo.save(round);
                }
            }
        } else {
            for (Store store : mapStores) {
                AuctionRound round = new AuctionRound();
                round.setStore(store);
                round.setGame(game);
                round.setStatus(AuctionRoundStatus.PENDING);
                round.setRestricted(false);
                auctionRoundRepo.save(round);
            }
        }

        game.setStatus(GameStatus.AUCTION);
        gameRepo.save(game);
        running.transitionToAuction(participants);
        simulationEngine.startSchedulers(game);
        DiagnosticLog.committed(log, "game auction started: id={} name={} teams={}", game.getId(), game.getName(), participants.size());
    }

    @com.hackathon.retail.config.GameMutation
    @Transactional
    public void startGameForGame(Long gameId) {
        if (!java.util.Objects.equals(scope.current().gameId(), gameId))
            throw GameRuleException.conflict("OUTSIDE_GAME", "Game is not the running game");
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        if (game.getStatus() != GameStatus.AUCTION) {
            throw new IllegalStateException("Can only start game from AUCTION status, current: " + game.getStatus());
        }
        running.startGame();
        game.setStatus(GameStatus.PLAYING);
        game.setStartedAt(Instant.now());
        gameRepo.save(game);
        simulationEngine.startSchedulers(game);
        DiagnosticLog.committed(log, "game started: id={} name={}", game.getId(), game.getName());
    }

    @GameMutation
    @Transactional
    public void finishGame(Long gameId) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        if (game.getStatus() == GameStatus.FINISHED || game.getStatus() == GameStatus.CANCELLED) {
            return;
        }
        if (!java.util.Objects.equals(scope.current().gameId(), gameId))
            throw GameRuleException.conflict("OUTSIDE_GAME", "Game is not the running game");

        // Capture the selected game's final state before live data can be reset.
        archiveLiveState(game);

        game.setCurrentTick(running.getCurrentTick());
        game.setStatus(GameStatus.FINISHED);
        game.setFinishedAt(clock.instant());
        gameRepo.save(game);
        stopSchedulersAfterCommit();
        DiagnosticLog.committed(log, "game finish persisted: id={} name={} tick={}",
            gameId, game.getName(), running.getCurrentTick());
    }

    @com.hackathon.retail.config.GameMutation
    @Transactional
    public void cancelGame(Long gameId) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        if (game.getStatus() == GameStatus.FINISHED || game.getStatus() == GameStatus.CANCELLED) {
            throw new IllegalStateException("Game is already " + game.getStatus());
        }
        boolean isRunningGame = java.util.Objects.equals(scope.current().gameId(), gameId)
                && (running.getPhase() == GamePhase.AUCTION || running.getPhase() == GamePhase.PLAYING);
        if (isRunningGame) {
            archiveLiveState(game);
            game.setCurrentTick(running.getCurrentTick());
        }
        game.setStatus(GameStatus.CANCELLED);
        game.setFinishedAt(clock.instant());
        gameRepo.save(game);
        running.cancelRunningGame(gameId);
        if (isRunningGame) stopSchedulersAfterCommit();
        DiagnosticLog.committed(log, "game cancelled: id={} name={}", gameId, game.getName());
    }

    /** Cancel and archive the active match before clearing its live state. */
    @GameMutation
    @Transactional
    public void resetGame() {
        // Also clears saved AUCTION/PLAYING statuses left behind by an older reset.
        findActiveGame().ifPresent(game -> cancelGame(game.getId()));
        stopSchedulersAfterCommit();
        running.reset();
    }

    @Transactional
    public void disqualifyTeam(Long gameId, Long teamId, String reason) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        Team team = teamRepo.findById(teamId)
                .orElseThrow(() -> new IllegalArgumentException("Team not found: " + teamId));
        GameTeamState ts = teamStateRepo.findByGameAndTeam(game, team)
                .orElseThrow(() -> GameRuleException.conflict("TEAM_NOT_IN_GAME", "Team is not part of this game"));
        ts.setClassificationStatus("DSQ");
        ts.setDsqReason(reason);
        teamStateRepo.save(ts);
        log.atInfo().log("team {} disqualified from game {}: {}", teamId, gameId, reason);
    }

    @Transactional
    public void clearDisqualification(Long gameId, Long teamId) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        Team team = teamRepo.findById(teamId)
                .orElseThrow(() -> new IllegalArgumentException("Team not found: " + teamId));
        GameTeamState ts = teamStateRepo.findByGameAndTeam(game, team)
                .orElseThrow(() -> GameRuleException.conflict("TEAM_NOT_IN_GAME", "Team is not part of this game"));
        ts.setClassificationStatus(null);
        ts.setDsqReason(null);
        teamStateRepo.save(ts);
        log.atInfo().log("disqualification cleared for team {} in game {}", teamId, gameId);
    }

    @GameMutation
    @Transactional
    public void deleteDraftGame(Long gameId) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        if (game.getStatus() != GameStatus.DRAFT) {
            throw new IllegalStateException("Only DRAFT games can be deleted, current: " + game.getStatus());
        }
        teamStateRepo.deleteAll(teamStateRepo.findByGame(game));
        storeStateRepo.deleteAll(storeStateRepo.findByGame(game));
        supplierStateRepo.deleteAll(supplierStateRepo.findByGame(game));
        gameRepo.delete(game);
        DiagnosticLog.committed(log, "game deleted: id={} name={}", gameId, game.getName());
    }

    @GameMutation
    @Transactional
    public void updateDraftGame(Long gameId, GameInitRequest req) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        if (game.getStatus() != GameStatus.DRAFT) {
            throw new IllegalStateException("Only DRAFT games can be edited, current: " + game.getStatus());
        }

        GameMap map = null;
        if (req.mapId() != null) {
            map = mapRepo.findById(req.mapId())
                    .orElseThrow(() -> new IllegalArgumentException("Map not found: " + req.mapId()));
        } else {
            map = mapRepo.findByName("Default").orElseThrow(() ->
                    new IllegalArgumentException("Upload and select a map before configuring a game"));
        }

        game.setMap(map);
        game.setName(req.name());
        game.setStartingBalance(req.startingBalance());
        game.setTickIntervalMs(req.tickIntervalMs());
        game.setPlayingTicks(req.playingTicks());
        game.setAuctionRoundDurationSeconds(req.auctionRoundDurationSeconds());
        game.setCompetitionLabel(req.competitionLabel() != null && !req.competitionLabel().isBlank() ? req.competitionLabel().strip() : null);
        applyGameParams(game, req);
        gameRepo.save(game);

        List<Team> teams = teamRepo.findAllById(req.participatingTeamIds());
        if (teams.size() != req.participatingTeamIds().size()) {
            throw new IllegalArgumentException("One or more team IDs not found");
        }
        DiagnosticLog.committed(log, "game updated: id={} name={} teams={}", gameId, game.getName(), teams.size());
        Set<Long> newTeamIds = teams.stream().map(Team::getId).collect(Collectors.toSet());

        // Update team states: remove deselected, add newly selected, keep existing
        Map<Long, GameTeamState> existing = teamStateRepo.findByGame(game).stream()
                .collect(Collectors.toMap(s -> s.getTeam().getId(), s -> s));
        for (Long removedId : existing.keySet().stream()
                .filter(id -> !newTeamIds.contains(id)).toList()) {
            teamStateRepo.delete(existing.get(removedId));
        }
        for (Team team : teams) {
            if (!existing.containsKey(team.getId())) {
                GameTeamState state = new GameTeamState();
                state.setGame(game);
                state.setTeam(team);
                state.setBalance(0);
                state.setTotalRevenue(0);
                state.setActive(true);
                teamStateRepo.save(state);
            }
        }

        // Drafts have no simulation history: refresh initial ratings for retained and new stores.
        Set<Store> mapStores = resolveMapStores(map);
        Set<Long> newStoreIds = mapStores.stream().map(Store::getId).collect(Collectors.toSet());
        Map<Long, GameStoreState> existingStores = storeStateRepo.findByGame(game).stream()
                .collect(Collectors.toMap(s -> s.getStore().getId(), s -> s));
        for (Long removedId : existingStores.keySet().stream()
                .filter(id -> !newStoreIds.contains(id)).toList()) {
            storeStateRepo.delete(existingStores.get(removedId));
        }
        for (Store store : mapStores) {
            GameStoreState state = existingStores.get(store.getId());
            if (state == null) {
                state = new GameStoreState();
                state.setGame(game);
                state.setStore(store);
                state.setOwner(null);
            }
            state.setCurrentRating(game.getInitialRating());
            storeStateRepo.save(state);
        }

        // Update supplier states: remove suppliers no longer in map, add new ones
        List<Supplier> mapSuppliers = resolveMapSuppliers(map);
        Set<Long> newSupplierIds = mapSuppliers.stream().map(Supplier::getId).collect(Collectors.toSet());
        Map<Long, GameSupplierState> existingSuppliers = supplierStateRepo.findByGame(game).stream()
                .collect(Collectors.toMap(s -> s.getSupplier().getId(), s -> s));
        for (Long removedId : existingSuppliers.keySet().stream()
                .filter(id -> !newSupplierIds.contains(id)).toList()) {
            supplierStateRepo.delete(existingSuppliers.get(removedId));
        }
        for (Supplier supplier : mapSuppliers) {
            if (!existingSuppliers.containsKey(supplier.getId())) {
                GameSupplierState state = new GameSupplierState();
                state.setGame(game);
                state.setSupplier(supplier);
                state.setUsedCapacity(0);
                supplierStateRepo.save(state);
            }
        }
    }

    @com.hackathon.retail.config.GameMutation
    @Transactional
    public void publishGame(Long gameId) {
        if (running.getPhase() == GamePhase.AUCTION || running.getPhase() == GamePhase.PLAYING)
            throw GameRuleException.conflict("GAME_RUNNING", "Cancel or finish the running game before publishing another");
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        if (game.getStatus() != GameStatus.DRAFT) {
            throw new IllegalStateException("Can only publish a DRAFT game, current: " + game.getStatus());
        }
        gameRepo.findTopByStatusInOrderByIdDesc(RUNNING_STATUSES).ifPresent(g -> {
            if (!g.getId().equals(gameId)) {
                throw new IllegalStateException(
                        "Game " + g.getId() + " is already running (status=" + g.getStatus() + "). Cancel it first.");
            }
        });
        // Publication opens a fresh lobby after the previous game's results were archived.
        Set<Long> participants = teamStateRepo.findByGame(game).stream()
                .map(ts -> ts.getTeam().getId()).collect(Collectors.toSet());
        running.reset();
        scope.select(game, participants);
        game.setStatus(GameStatus.CREATED);
        gameRepo.save(game);
        DiagnosticLog.committed(log, "game published: id={} name={} teams={}", gameId, game.getName(), participants.size());
    }

    @Transactional(readOnly = true)
    public GameStatusResponse getGameStatus(Long gameId) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        List<GameTeamState> teamStates = teamStateRepo.findByGame(game);
        return gameStatus(game, teamStates);
    }

    private GameStatusResponse gameStatus(Game game, List<GameTeamState> teamStates) {
        List<GameStatusResponse.TeamInfo> teams = teamStates.stream()
                .map(ts -> new GameStatusResponse.TeamInfo(
                        ts.getTeam().getId(), ts.getTeamName() != null ? ts.getTeamName() : ts.getTeam().getName(), ts.isActive()))
                .toList();
        Long mapId = game.getMap() != null ? game.getMap().getId() : null;
        String mapName = game.getMap() != null ? game.getMap().getName() : null;
        return new GameStatusResponse(
                game.getId(),
                game.getName(),
                game.getStatus(),
                game.getStartingBalance(),
                game.getTickIntervalMs(),
                game.getPlayingTicks(),
                game.getAuctionRoundDurationSeconds(),
                game.getCurrentTick(),
                game.getCreatedAt(),
                game.getStartedAt(),
                game.getFinishedAt(),
                mapId,
                mapName,
                teams,
                game.getAuctionPollIntervalMs(),
                game.getAuctionBidCooldownMs(),
                game.getAuctionMaxStoresPerTeam(),
                game.getAuctionMinBid(),
                game.getAuctionMaxBid(),
                game.getContractCancelPenaltyPercent(),
                game.getMaxContractDurationFraction(),
                game.getInitialRating(),
                game.getMinRating(),
                game.getMaxRating(),
                game.getDemandPerCustomer(),
                game.getFulfillmentTarget(),
                game.getFulfillmentRewardScale(),
                game.getStockoutPenaltyScale(),
                game.getRatingDeltaScale(),
                game.getDemandElasticityK(),
                game.isPublicStoreVisibility(),
                game.isExposeQueuedDemand(),
                game.isSpectatorPriceVisibility(),
                game.isPlayerStoreRevenueVisibility(),
                game.isPlayerStoreRevenueSummaryVisibility(),
                game.isPlayerSupplierAssociationsVisibility(),
                game.getCompetitionLabel());
    }

    @Transactional(readOnly = true)
    public GameResultsResponse getGameResults(Long gameId) {
        Game game = gameRepo.findById(gameId).orElseThrow(() -> new GameRuleException(
                org.springframework.http.HttpStatus.NOT_FOUND, "GAME_NOT_FOUND", "Game not found: " + gameId));
        List<GameTeamState> teamStates = teamStateRepo.findByGame(game);
        GameStatusResponse status = gameStatus(game, teamStates);
        boolean available = (game.getStatus() == GameStatus.FINISHED || game.getStatus() == GameStatus.CANCELLED)
                && !teamStates.isEmpty() && teamStates.stream().allMatch(ts -> ts.getFinalScore() != null
                && ts.getInventoryValue() != null && ts.getContractRefundValue() != null && ts.getTeamName() != null);
        if (!available) return new GameResultsResponse(status, false, List.of(), List.of(), List.of());

        // These repositories hold snapshots; never use the mutable live balances, ratings or stock.
        List<GameStoreState> storeStates = storeStateRepo.findByGame(game);
        Map<Long, String> names = teamStates.stream().collect(Collectors.toMap(ts -> ts.getTeam().getId(), GameTeamState::getTeamName));
        Map<Long, Long> ownedStores = storeStates.stream().filter(ss -> ss.getOwner() != null)
                .collect(Collectors.groupingBy(ss -> ss.getOwner().getId(), Collectors.counting()));
        List<GameTeamState> sorted = teamStates.stream().filter(ts -> !"Spectator".equals(ts.getTeamName())).sorted(Comparator
                .comparing(GameTeamState::getFinalScore).reversed().thenComparing(ts -> ts.getTeam().getId())).toList();
        List<GameResultsResponse.TeamResult> standings = new ArrayList<>();
        int rank = 0;
        Long previousScore = null;
        for (int i = 0; i < sorted.size(); i++) {
            GameTeamState ts = sorted.get(i);
            if (!ts.getFinalScore().equals(previousScore)) rank = i + 1;
            previousScore = ts.getFinalScore();
            standings.add(new GameResultsResponse.TeamResult(rank, ts.getTeam().getId(), ts.getTeamName(), ts.isActive(),
                    ts.getFinalScore(), ts.getBalance(), ts.getTotalRevenue(), ts.getInventoryValue(),
                    ts.getContractRefundValue(), ownedStores.getOrDefault(ts.getTeam().getId(), 0L)));
        }
        var inventory = inventorySnapshotRepo.findByGame(game).stream()
                .sorted(Comparator.comparing(GameStoreInventory::getProductCategory).thenComparing(GameStoreInventory::getQualityTier))
                .collect(Collectors.groupingBy(s -> s.getStore().getId(), Collectors.mapping(s ->
                        new GameResultsResponse.InventoryResult(s.getProductCategory(), s.getQualityTier(), s.getQuantity()), Collectors.toList())));
        var prices = pricingSnapshotRepo.findByGame(game).stream()
                .sorted(Comparator.comparing(GameStorePricing::getProductCategory).thenComparing(GameStorePricing::getQualityTier))
                .collect(Collectors.groupingBy(s -> s.getStore().getId(), Collectors.mapping(s ->
                        new GameResultsResponse.PriceResult(s.getProductCategory(), s.getQualityTier(), s.getPrice()), Collectors.toList())));
        var stores = storeStates.stream().sorted(Comparator.comparing(ss -> ss.getStore().getId())).map(ss -> {
            Long ownerId = ss.getOwner() != null ? ss.getOwner().getId() : null;
            long storeId = ss.getStore().getId();
            return new GameResultsResponse.StoreResult(storeId, ss.getStore().getName(), ownerId, names.get(ownerId),
                    ss.getCurrentRating(), inventory.getOrDefault(storeId, List.of()), prices.getOrDefault(storeId, List.of()));
        }).toList();
        var suppliers = supplierStateRepo.findByGame(game).stream().sorted(Comparator.comparing(ss -> ss.getSupplier().getId()))
                .map(ss -> new GameResultsResponse.SupplierResult(ss.getSupplier().getId(), ss.getSupplier().getName(),
                        ss.getSupplier().getProductCategory(), ss.getSupplier().getQualityTier(),
                        ss.getSupplier().getCapacityPerTick(), ss.getUsedCapacity())).toList();
        return new GameResultsResponse(status, true, standings, stores, suppliers);
    }

    /** Applies optional per-game params from the request, falling back to config defaults. */
    private void applyGameParams(Game game, com.hackathon.retail.dto.GameInitRequest req) {
        game.setAuctionPollIntervalMs(req.auctionPollIntervalMs() != null ? req.auctionPollIntervalMs() : defaultProps.getAuctionPollIntervalMs());
        game.setAuctionBidCooldownMs(req.auctionBidCooldownMs() != null ? req.auctionBidCooldownMs() : defaultProps.getAuctionBidCooldownMs());
        game.setAuctionMaxStoresPerTeam(req.auctionMaxStoresPerTeam() != null ? req.auctionMaxStoresPerTeam() : defaultProps.getAuctionMaxStoresPerTeam());
        game.setAuctionMinBid(req.auctionMinBid() != null ? req.auctionMinBid() : defaultProps.getAuctionMinBid());
        game.setAuctionMaxBid(req.auctionMaxBid() != null ? req.auctionMaxBid() : defaultProps.getAuctionMaxBid());
        game.setContractCancelPenaltyPercent(req.contractCancelPenaltyPercent() != null ? req.contractCancelPenaltyPercent() : defaultProps.getContractCancelPenaltyPercent());
        game.setMaxContractDurationFraction(req.maxContractDurationFraction() != null ? req.maxContractDurationFraction() : defaultProps.getMaxContractDurationFraction());
        game.setInitialRating(req.initialRating() != null ? req.initialRating() : defaultProps.getInitialRating());
        game.setMinRating(req.minRating() != null ? req.minRating() : defaultProps.getMinRating());
        game.setMaxRating(req.maxRating() != null ? req.maxRating() : defaultProps.getMaxRating());
        game.setDemandPerCustomer(req.demandPerCustomer() != null ? req.demandPerCustomer() : defaultProps.getDemandPerCustomer());
        game.setFulfillmentTarget(req.fulfillmentTarget() != null ? req.fulfillmentTarget() : defaultProps.getFulfillmentTarget());
        game.setFulfillmentRewardScale(req.fulfillmentRewardScale() != null ? req.fulfillmentRewardScale() : defaultProps.getFulfillmentRewardScale());
        game.setStockoutPenaltyScale(req.stockoutPenaltyScale() != null ? req.stockoutPenaltyScale() : defaultProps.getStockoutPenaltyScale());
        game.setRatingDeltaScale(req.ratingDeltaScale() != null ? req.ratingDeltaScale() : defaultProps.getRatingDeltaScale());
        game.setDemandElasticityK(req.demandElasticityK() != null ? req.demandElasticityK() : defaultProps.getDemandElasticityK());
        game.setPublicStoreVisibility(req.publicStoreVisibility() != null ? req.publicStoreVisibility() : defaultProps.isPublicStoreVisibility());
        game.setExposeQueuedDemand(req.exposeQueuedDemand() != null ? req.exposeQueuedDemand() : defaultProps.isExposeQueuedDemand());
        game.setSpectatorPriceVisibility(req.spectatorPriceVisibility() != null ? req.spectatorPriceVisibility() : defaultProps.isSpectatorPriceVisibility());
        game.setPlayerStoreRevenueVisibility(req.playerStoreRevenueVisibility() != null ? req.playerStoreRevenueVisibility() : defaultProps.isPlayerStoreRevenueVisibility());
        game.setPlayerStoreRevenueSummaryVisibility(req.playerStoreRevenueSummaryVisibility() != null ? req.playerStoreRevenueSummaryVisibility() : defaultProps.isPlayerStoreRevenueSummaryVisibility());
        game.setPlayerSupplierAssociationsVisibility(req.playerSupplierAssociationsVisibility() != null ? req.playerSupplierAssociationsVisibility() : defaultProps.isPlayerSupplierAssociationsVisibility());
        if (req.auctionStrategy() != null) {
            try {
                game.setAuctionStrategy(AuctionStrategy.valueOf(req.auctionStrategy()));
            } catch (IllegalArgumentException e) {
                throw new IllegalArgumentException("Unknown auctionStrategy: " + req.auctionStrategy());
            }
        }
    }

    private Set<Store> resolveMapStores(GameMap map) {
        List<Zone> zones = zoneRepo.findByMap(map);
        return zones.stream()
                .flatMap(z -> z.getStores().stream())
                .collect(Collectors.toSet());
    }

    /**
     * Groups stores into balanced zone batches for ZONE_PARALLEL auction strategy.
     * Each store is assigned to exactly one zone (the one with the lowest id that contains it).
     * Batches are balanced so no batch has only 1 store (singleton batches are merged into neighbours).
     */
    private List<List<Store>> calculateBatches(GameMap map, Set<Store> stores) {
        Set<Long> storeIds = stores.stream().map(Store::getId).collect(Collectors.toSet());
        List<Zone> zones = zoneRepo.findByMap(map).stream()
                .sorted(Comparator.comparingLong(Zone::getId))
                .toList();

        // Assign each store to its first (lowest-id) zone — deduplicates multi-zone stores
        Set<Long> assigned = new HashSet<>();
        List<List<Store>> rawBatches = new ArrayList<>();
        for (Zone zone : zones) {
            List<Store> batch = new ArrayList<>();
            for (Store store : zone.getStores()) {
                if (storeIds.contains(store.getId()) && assigned.add(store.getId())) {
                    batch.add(store);
                }
            }
            if (!batch.isEmpty()) rawBatches.add(batch);
        }

        // Balance: merge any singleton batch into the smallest adjacent batch
        // Keep iterating until no singletons remain (or only one batch total)
        boolean changed = true;
        while (changed && rawBatches.size() > 1) {
            changed = false;
            for (int i = 0; i < rawBatches.size(); i++) {
                if (rawBatches.get(i).size() == 1) {
                    // Merge into smaller neighbour (prefer next, fall back to previous)
                    int mergeInto = (i + 1 < rawBatches.size()) ? i + 1 : i - 1;
                    rawBatches.get(mergeInto).addAll(rawBatches.get(i));
                    rawBatches.remove(i);
                    changed = true;
                    break;
                }
            }
        }

        return rawBatches;
    }
    private List<Supplier> resolveMapSuppliers(GameMap map) {
        return supplierRepo.findByMap(map);
    }

    private void stopSchedulersAfterCommit() {
        if (TransactionSynchronizationManager.isSynchronizationActive()) {
            TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
                // Stop while the mutation lock is still held, before another game can start.
                @Override public void afterCommit() { simulationEngine.stopSchedulers(); }
            });
        } else simulationEngine.stopSchedulers();
    }

    @Transactional
    public GameStatusResponse setCompetitionLabel(Long gameId, String label) {
        Game game = gameRepo.findById(gameId)
                .orElseThrow(() -> new IllegalArgumentException("Game not found: " + gameId));
        game.setCompetitionLabel(label == null || label.isBlank() ? null : label.strip());
        gameRepo.save(game);
        return getGameStatus(gameId);
    }

    @Transactional(readOnly = true)
    public List<String> listCompetitionLabels() {
        return gameRepo.findDistinctCompetitionLabels();
    }

    @Transactional(readOnly = true)
    public CompetitionClassificationResponse getCompetitionClassification(String label) {
        List<Game> games = gameRepo.findByCompetitionLabelOrderByIdAsc(label);
        if (games.isEmpty()) throw new GameRuleException(
                org.springframework.http.HttpStatus.NOT_FOUND, "COMPETITION_NOT_FOUND",
                "No games found for competition: " + label);

        List<CompetitionClassificationResponse.RoundInfo> rounds = games.stream()
                .map(g -> new CompetitionClassificationResponse.RoundInfo(
                        g.getId(), g.getName(), g.getStatus().name()))
                .toList();

        Map<String, Long[]> scoresByTeam = new java.util.LinkedHashMap<>();
        Map<String, Boolean> inProgressFlags = new HashMap<>();
        Map<String, String[]> classificationByTeam = new HashMap<>();

        for (int i = 0; i < games.size(); i++) {
            final int roundIdx = i;
            Game game = games.get(i);
            boolean playing = game.getStatus() == GameStatus.PLAYING;
            List<GameTeamState> states = teamStateRepo.findByGame(game);
            for (GameTeamState ts : states) {
                String name = ts.getTeamName() != null ? ts.getTeamName() : ts.getTeam().getName();
                if ("Spectator".equals(name)) continue;
                scoresByTeam.computeIfAbsent(name, k -> new Long[games.size()]);
                classificationByTeam.computeIfAbsent(name, k -> new String[games.size()]);
                Long score = ts.getFinalScore() != null ? ts.getFinalScore()
                        : (playing ? ts.getBalance() : null);
                scoresByTeam.get(name)[roundIdx] = score;
                classificationByTeam.get(name)[roundIdx] = ts.getClassificationStatus();
                if (playing && score != null) inProgressFlags.put(name + ":" + roundIdx, true);
            }
        }

        List<CompetitionClassificationResponse.TeamRow> standings = scoresByTeam.entrySet().stream()
                .map(e -> {
                    String teamName = e.getKey();
                    Long[] scores = e.getValue();
                    String[] classifications = classificationByTeam.getOrDefault(teamName, new String[scores.length]);
                    long overall = 0;
                    List<CompetitionClassificationResponse.RoundScore> roundScores = new ArrayList<>();
                    for (int i = 0; i < scores.length; i++) {
                        boolean inProg = inProgressFlags.containsKey(teamName + ":" + i);
                        roundScores.add(new CompetitionClassificationResponse.RoundScore(scores[i], inProg, classifications[i]));
                        if (scores[i] != null) overall += scores[i];
                    }
                    // Worst status across all rounds: DSQ > DNS > DNQ > null
                    String worstStatus = null;
                    for (String s : classifications) {
                        if (s != null) {
                            if (worstStatus == null || statusRank(s) > statusRank(worstStatus)) worstStatus = s;
                        }
                    }
                    return new CompetitionClassificationResponse.TeamRow(teamName, roundScores, overall, worstStatus);
                })
                .sorted(Comparator
                    .<CompetitionClassificationResponse.TeamRow>comparingInt(r -> statusRank(r.classificationStatus()))
                    .thenComparingLong(r -> -r.overallScore()))
                .toList();

        return new CompetitionClassificationResponse(label, rounds, standings);
    }

    private static int statusRank(String status) {
        if (status == null) return 0;
        return switch (status) {
            case "DNQ" -> 1;
            case "DNS" -> 2;
            case "DSQ" -> 3;
            default -> 0;
        };
    }

    private void archiveLiveState(Game game) {
        for (GameTeamState ts : teamStateRepo.findByGame(game)) {
            Team team = ts.getTeam();
            // Tick revenue and contract payments use bulk SQL, bypassing managed entities.
            entityManager.refresh(team);
            boolean wonAny = auctionRoundRepo.existsByGameAndWinnerTeam(game, team);
            // Late bidders need not have identified in the lobby. Only this game's bids count.
            boolean started = team.isActive() || wonAny || teamBids.existsByRound_GameAndTeam(game, team);
            var result = scoring.computeScoreBreakdown(team);
            ts.setBalance(team.getBalance());
            ts.setTotalRevenue(team.getTotalRevenue());
            ts.setActive(started);
            ts.setFinalScore(result.finalScore());
            ts.setInventoryValue(result.inventoryValue());
            ts.setContractRefundValue(result.contractRefundValue());
            ts.setTeamName(team.getName());
            // Auto-detect DNS/DNQ; never overwrite a DSQ set by admin
            if (!"DSQ".equals(ts.getClassificationStatus())) {
                if (!started) {
                    ts.setClassificationStatus("DNS");
                } else {
                    ts.setClassificationStatus(wonAny ? null : "DNQ");
                }
            }
            teamStateRepo.save(ts);
        }
        for (GameStoreState ss : storeStateRepo.findByGame(game)) {
            Store store = ss.getStore();
            ss.setOwner(store.getOwner());
            ss.setCurrentRating(store.getCurrentRating());
            storeStateRepo.save(ss);
        }
        for (GameSupplierState sus : supplierStateRepo.findByGame(game)) {
            sus.setUsedCapacity(sus.getSupplier().getUsedCapacity());
            supplierStateRepo.save(sus);
        }

        // Snapshot inventory and pricing for all stores in this game's scope.
        Set<Store> gameStores = resolveMapStores(game.getMap());
        inventorySnapshotRepo.deleteByGame(game);
        for (Store store : gameStores) {
            for (ShelfInventory inv : shelfInventoryRepo.findByStoreId(store.getId())) {
                GameStoreInventory snap = new GameStoreInventory();
                snap.setGame(game);
                snap.setStore(store);
                snap.setProductCategory(inv.getProductCategory());
                snap.setQualityTier(inv.getQualityTier());
                snap.setQuantity(inv.getQuantity());
                inventorySnapshotRepo.save(snap);
            }
        }
        pricingSnapshotRepo.deleteByGame(game);
        for (Store store : gameStores) {
            for (StorePricing sp : storePricingRepo.findByStoreId(store.getId())) {
                GameStorePricing snap = new GameStorePricing();
                snap.setGame(game);
                snap.setStore(store);
                snap.setProductCategory(sp.getProductCategory());
                snap.setQualityTier(sp.getQualityTier());
                snap.setPrice(sp.getPrice());
                pricingSnapshotRepo.save(snap);
            }
        }
    }
}
