package com.hackathon.retail.api;

import com.hackathon.retail.domain.*;
import com.hackathon.retail.repository.*;
import com.hackathon.retail.service.*;
import com.hackathon.retail.config.GameMutation;
import com.hackathon.retail.config.GameProperties;
import com.hackathon.retail.config.ApiKeyFilter;
import com.hackathon.retail.config.InputSanitizer;
import com.hackathon.retail.config.RequestTeam;
import com.hackathon.retail.config.DiagnosticContext;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;
import jakarta.servlet.http.HttpServletRequest;
import java.util.*;
import java.util.stream.Collectors;

@RestController
public class GameController {
    @org.springframework.beans.factory.annotation.Autowired private com.hackathon.retail.service.GameScopeService scope;

    private final GameStateService gameStateService;
    private final GameService gameService;
    private final StoreRepository storeRepo;
    private final ZoneRepository zoneRepo;
    private final ShelfInventoryRepository inventoryRepo;
    private final StorePricingRepository pricingRepo;
    private final TeamRepository teamRepo;
    private final ScoringService scoringService;
    private final SupplierRepository supplierRepo;
    private final SupplierContractRepository contractRepo;
    private final StoreFinancialsService storeFinancialsService;
    private final SseService sseService;
    private final GameProperties gameDefaults;
    private final String adminSecret;

    public GameController(GameStateService gameStateService, GameService gameService,
                          StoreRepository storeRepo,
                          ZoneRepository zoneRepo, ShelfInventoryRepository inventoryRepo,
                          StorePricingRepository pricingRepo, TeamRepository teamRepo,
                          ScoringService scoringService, SupplierRepository supplierRepo,
                          SupplierContractRepository contractRepo, StoreFinancialsService storeFinancialsService,
                          SseService sseService, GameProperties gameDefaults, @Value("${admin.secret}") String adminSecret) {
        this.gameStateService = gameStateService;
        this.gameService = gameService;
        this.storeRepo = storeRepo;
        this.zoneRepo = zoneRepo;
        this.inventoryRepo = inventoryRepo;
        this.pricingRepo = pricingRepo;
        this.teamRepo = teamRepo;
        this.scoringService = scoringService;
        this.supplierRepo = supplierRepo;
        this.contractRepo = contractRepo;
        this.storeFinancialsService = storeFinancialsService;
        this.sseService = sseService;
        this.gameDefaults = gameDefaults;
        this.adminSecret = adminSecret;
    }

    @GetMapping("/game/state")
    @Transactional(readOnly = true)
    public ResponseEntity<Map<String, Object>> getState(HttpServletRequest request) {
        Game activeGame = gameService.findActiveGame().orElse(null);
        StoreViewer viewer = resolveViewer(request, activeGame);
        Map<String, Object> state = new LinkedHashMap<>();
        GamePhase phase = gameStateService.getPhase();
        state.put("phase", phase);
        state.put("gameName", activeGame != null ? activeGame.getName() : null);
        state.put("mapId", scope == null ? null : scope.current().mapId());
        com.hackathon.retail.dto.AuctionSettings auctionSettings = activeGame != null
            ? new com.hackathon.retail.dto.AuctionSettings(
                activeGame.getStartingBalance(), activeGame.getAuctionRoundDurationSeconds(),
                activeGame.getAuctionPollIntervalMs(), activeGame.getAuctionBidCooldownMs(),
                activeGame.getAuctionMaxStoresPerTeam(), activeGame.getAuctionMinBid(), activeGame.getAuctionMaxBid())
            : gameDefaults.auctionSettings();
        state.put("auctionSettings", auctionSettings);
        List<Team> teams = scope == null ? teamRepo.findAll() : scope.teams();
        Map<String, String> displayNames = new LinkedHashMap<>();
        for (Team team : teams) displayNames.put(team.getName(), team.getDisplayName());
        state.put("teamDisplayNames", displayNames);
        if (phase == GamePhase.LOBBY) {
            Set<String> connected = sseService.getConnectedTeams();
            state.put("lobbyTeams", teams.stream()
                .filter(team -> !"Spectator".equals(team.getName()))
                .map(team -> Map.<String, Object>of(
                    "name", team.getName(), "displayName", team.getDisplayName(),
                    "connected", connected.contains(team.getName())))
                .toList());
        }
        long tick = gameStateService.getCurrentTick();
        state.put("tick", tick);
        state.put("storeRevenueVisible", viewer.storeRevenueVisible());
        state.put("storeRevenueSummaryVisible", viewer.storeRevenueSummaryVisible());
        state.put("supplierAssociationsVisible", viewer.supplierAssociationsVisible());

        List<Store> stores = scope == null ? storeRepo.findAll() : scope.stores();
        List<Long> storeIds = stores.stream().map(Store::getId).toList();
        Map<Long, Map<String, Object>> financials = viewer.storeRevenueVisible() || viewer.storeRevenueSummaryVisible()
            ? storeFinancialsService.summarize(storeIds, gameStateService.getCompletedTick()) : Map.of();
        Map<Long, List<Map<String, Object>>> pricing = new HashMap<>();
        boolean publicStore = activeGame != null ? activeGame.isPublicStoreVisibility() : gameDefaults.isPublicStoreVisibility();
        List<Long> pricedStoreIds = stores.stream().filter(store -> canReadPrices(store, viewer, publicStore)).map(Store::getId).toList();
        if (!pricedStoreIds.isEmpty()) {
            for (StorePricingRepository.PublicStorePrice price : pricingRepo.findPublicPricingByStoreIds(pricedStoreIds)) {
                pricing.computeIfAbsent(price.getStoreId(), ignored -> new ArrayList<>()).add(Map.of(
                    "productCategory", price.getProductCategory(), "qualityTier", price.getQualityTier(),
                    "price", price.getPrice()));
            }
        }
        state.put("stores", stores.stream().map(s -> {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", s.getId());
            m.put("name", s.getName());
            m.put("rating", s.getCurrentRating());
            m.put("owner", s.getOwner() != null ? s.getOwner().getName() : null);
            m.put("pricing", canReadPrices(s, viewer, publicStore) ? pricing.getOrDefault(s.getId(), List.of()) : null);
            m.put("financials", visibleFinancials(financials.get(s.getId()), viewer));
            return m;
        }).toList());
        state.put("zones", (scope == null ? zoneRepo.findAllWithStores() : scope.zones()).stream().map(z -> Map.of(
            "id", z.getId(), "name", z.getName(), "population", z.getPopulation(),
            "storeIds", z.getStores().stream().map(Store::getId).toList()
        )).toList());
        return ResponseEntity.ok(state);
    }

    @GetMapping("/stores/{id}")
    @Transactional(readOnly = true)
    public ResponseEntity<Map<String, Object>> getStore(@PathVariable long id, HttpServletRequest request) {
        if (scope != null && !scope.current().stores().contains(id))
            throw new NoSuchElementException("Store not found in the selected game map: " + id);
        Store store = storeRepo.findById(id)
            .orElseThrow(() -> new NoSuchElementException("Store not found: " + id));
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("id", store.getId());
        result.put("name", store.getName());
        result.put("rating", store.getCurrentRating());
        result.put("shelfCapacity", store.getShelfCapacity());
        result.put("owner", store.getOwner() != null ? store.getOwner().getName() : null);
        Game activeGame = gameService.findActiveGame().orElse(null);
        StoreViewer viewer = resolveViewer(request, activeGame);
        boolean publicStore = activeGame != null ? activeGame.isPublicStoreVisibility() : gameDefaults.isPublicStoreVisibility();
        if (viewer.allInventory() || ownsStore(store, viewer) || publicStore) {
            result.put("inventory", inventoryRepo.findByStoreId(id).stream().map(i -> Map.of(
                "productCategory", i.getProductCategory(),
                "qualityTier", i.getQualityTier(),
                "quantity", i.getQuantity()
            )).toList());
        }
        if (canReadPrices(store, viewer, publicStore)) {
            result.put("pricing", pricingRepo.findByStoreId(id).stream().map(p -> Map.of(
                "productCategory", p.getProductCategory(),
                "qualityTier", p.getQualityTier(),
                "price", p.getPrice()
            )).toList());
        }
        result.put("financials", viewer.storeRevenueVisible() || viewer.storeRevenueSummaryVisible()
            ? visibleFinancials(storeFinancialsService.summarize(List.of(id), gameStateService.getCompletedTick()).get(id), viewer) : null);
        return ResponseEntity.ok(result);
    }

    @GetMapping("/leaderboard")
    @Transactional(readOnly = true)
    public ResponseEntity<List<Map<String, Object>>> getLeaderboard() {
        List<Team> teams = teamRepo.findAll();
        return ResponseEntity.ok(scoringService.computeLeaderboard(teams));
    }

    @GetMapping("/suppliers")
    @Transactional(readOnly = true)
    public ResponseEntity<List<Map<String, Object>>> getSuppliers(HttpServletRequest request) {
        Game activeGame = gameService.findActiveGame().orElse(null);
        StoreViewer viewer = resolveViewer(request, activeGame);
        Map<Long, List<String>> activeTeams = new HashMap<>();
        if (scope != null && viewer.supplierAssociationsVisible()) {
            scope.contracts(ContractStatus.ACTIVE).forEach(c -> {
                List<String> recipients = activeTeams.computeIfAbsent(c.getSupplier().getId(), id -> new ArrayList<>());
                if (!recipients.contains(c.getTeam().getName())) recipients.add(c.getTeam().getName());
            });
            activeTeams.values().forEach(java.util.Collections::sort);
        } else if (viewer.supplierAssociationsVisible()) {
            for (SupplierContractRepository.SupplierTeam recipient : contractRepo.findSupplierTeamsByStatus(ContractStatus.ACTIVE))
                activeTeams.computeIfAbsent(recipient.getSupplierId(), id -> new ArrayList<>()).add(recipient.getTeamName());
        }
        boolean exposeQueued = activeGame != null ? activeGame.isExposeQueuedDemand() : gameDefaults.isExposeQueuedDemand();
        Map<Long, Long> queuedBySupplier = scope != null && exposeQueued
            ? scope.contracts(ContractStatus.QUEUED).stream().collect(Collectors.groupingBy(
                c -> c.getSupplier().getId(), Collectors.summingLong(c -> c.getQuantityPerTick())))
            : exposeQueued
            ? contractRepo.sumQueuedQuantityBySupplier().stream()
                .collect(Collectors.toMap(r -> (Long) r[0], r -> (Long) r[1]))
            : Map.of();
        return ResponseEntity.ok((scope == null ? supplierRepo.findAll() : scope.suppliers()).stream().map(s -> {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", s.getId());
            m.put("name", s.getName());
            m.put("productCategory", s.getProductCategory());
            m.put("qualityTier", s.getQualityTier());
            m.put("pricePerUnit", s.getPricePerUnit());
            m.put("capacityPerTick", s.getCapacityPerTick());
            m.put("usedCapacity", s.getUsedCapacity());
            m.put("activeTeams", viewer.supplierAssociationsVisible() ? activeTeams.getOrDefault(s.getId(), List.of()) : null);
            if (exposeQueued) {
                m.put("queuedQuantity", queuedBySupplier.getOrDefault(s.getId(), 0L));
            }
            return m;
        }).toList());
    }

    @GetMapping("/teams/me")
    @GameMutation
    @Transactional
    public ResponseEntity<Map<String, Object>> getMyTeam(HttpServletRequest req) {
        Team team = RequestTeam.resolveFresh(req, teamRepo);
        // Identification is informational, including late arrivals among the selected participants.
        GamePhase phase = gameStateService.getPhase();
        boolean canIdentify = phase == GamePhase.LOBBY
                || ((phase == GamePhase.AUCTION || phase == GamePhase.PLAYING)
                    && gameStateService.isParticipant(team.getId()));
        if (canIdentify && !team.isActive()) {
            team.setActive(true);
            teamRepo.save(team);
        }
        return ResponseEntity.ok(Map.of("teamName", team.getName(), "displayName", team.getDisplayName(), "balance", team.getBalance()));
    }

    private Map<String, Object> visibleFinancials(Map<String, Object> summary, StoreViewer viewer) {
        if (summary == null || !viewer.storeRevenueVisible() && !viewer.storeRevenueSummaryVisible()) return null;
        Map<String, Object> visible = new LinkedHashMap<>();
        visible.put("tick", summary.get("tick"));
        if (viewer.storeRevenueVisible()) visible.put("totalRevenue", summary.get("totalRevenue"));
        if (viewer.storeRevenueSummaryVisible()) {
            for (String field : List.of("windowTicks", "recentRevenue", "previousRevenue")) visible.put(field, summary.get(field));
        }
        return visible;
    }

    private record StoreViewer(Long teamId, boolean allInventory, boolean allPrices, boolean storeRevenueVisible,
                               boolean storeRevenueSummaryVisible, boolean supplierAssociationsVisible) {}

    private StoreViewer resolveViewer(HttpServletRequest request, Game g) {
        Team team = request.getAttribute(ApiKeyFilter.AUTHENTICATED_TEAM) instanceof Team t ? t : null;
        if (team == null) {
            String key = InputSanitizer.sanitizeApiKey(request.getHeader("X-Api-Key"));
            team = key == null ? null : teamRepo.findByApiKey(key).orElse(null);
        }
        boolean admin = adminSecret != null && !adminSecret.isBlank()
            && adminSecret.equals(request.getHeader("X-Admin-Secret"));
        if (team != null) DiagnosticContext.team(request, team.getName());
        else if (admin) DiagnosticContext.team(request, "admin");
        boolean spectator = team != null && "Spectator".equals(team.getName());
        boolean spectatorPrices = g != null ? g.isSpectatorPriceVisibility() : gameDefaults.isSpectatorPriceVisibility();
        boolean storeRevenue = g != null ? g.isPlayerStoreRevenueVisibility() : gameDefaults.isPlayerStoreRevenueVisibility();
        boolean storeRevenueSummary = g != null ? g.isPlayerStoreRevenueSummaryVisibility() : gameDefaults.isPlayerStoreRevenueSummaryVisibility();
        boolean supplierAssoc = g != null ? g.isPlayerSupplierAssociationsVisibility() : gameDefaults.isPlayerSupplierAssociationsVisibility();
        return new StoreViewer(team != null ? team.getId() : null, spectator,
            admin || spectatorPrices && spectator,
            admin || spectator || team != null && storeRevenue,
            admin || spectator || team != null && storeRevenueSummary,
            admin || spectator || team != null && supplierAssoc);
    }

    private boolean ownsStore(Store store, StoreViewer viewer) {
        return store.getOwner() != null && store.getOwner().getId().equals(viewer.teamId());
    }

    private boolean canReadPrices(Store store, StoreViewer viewer, boolean publicStore) {
        return viewer.allPrices() || publicStore || ownsStore(store, viewer);
    }
}
