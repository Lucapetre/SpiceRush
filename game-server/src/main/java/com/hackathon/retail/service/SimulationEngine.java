package com.hackathon.retail.service;

import java.time.Clock;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.stream.Collectors;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.TaskScheduler;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import jakarta.annotation.PostConstruct;

import java.time.Instant;
import java.util.concurrent.ScheduledFuture;

import com.hackathon.retail.config.GameMutation;
import com.hackathon.retail.config.DiagnosticContext;
import com.hackathon.retail.config.DiagnosticLog;
import com.hackathon.retail.config.GameProperties;
import com.hackathon.retail.domain.AuctionBid;
import com.hackathon.retail.domain.AuctionRound;
import com.hackathon.retail.domain.AuctionStrategy;
import com.hackathon.retail.domain.ContractStatus;
import com.hackathon.retail.domain.Game;
import com.hackathon.retail.domain.GamePhase;
import com.hackathon.retail.domain.ShelfInventory;
import com.hackathon.retail.domain.Store;
import com.hackathon.retail.domain.StorePricing;
import com.hackathon.retail.domain.Supplier;
import com.hackathon.retail.domain.SupplierContract;
import com.hackathon.retail.domain.Team;
import com.hackathon.retail.domain.Transaction;
import com.hackathon.retail.domain.Zone;
import com.hackathon.retail.dto.AuctionEvent;
import com.hackathon.retail.dto.MarketEvent;
import com.hackathon.retail.dto.TickEvent;
import com.hackathon.retail.dto.ZoneStatsEvent;
import com.hackathon.retail.repository.ShelfInventoryRepository;
import com.hackathon.retail.repository.StorePricingRepository;
import com.hackathon.retail.repository.StoreRepository;
import com.hackathon.retail.repository.SupplierContractRepository;
import com.hackathon.retail.repository.SupplierRepository;
import com.hackathon.retail.repository.TeamRepository;
import com.hackathon.retail.repository.TransactionRepository;
import com.hackathon.retail.repository.ZoneRepository;

import jakarta.persistence.EntityManager;

@Service
public class SimulationEngine {
    @org.springframework.beans.factory.annotation.Autowired private GameScopeService scope;
	private static final Logger log = LoggerFactory.getLogger(SimulationEngine.class);

	private record ProductKey(String category, String quality) {
	}

	private record Sale(Zone zone, Store store, ProductKey product, int quantity, long unitPrice) {
	}

	private final ShelfInventoryRepository inventoryRepo;
	private final SupplierContractRepository contractRepo;
	private final SupplierRepository supplierRepo;
	private final StoreRepository storeRepo;
	private final ZoneRepository zoneRepo;
	private final TransactionRepository transactionRepo;
	private final StorePricingRepository pricingRepo;
	private final GameStateService gameStateService;
	private final SseService sseService;
	private final ScoringService scoringService;
	private final TeamRepository teamRepo;
	private final EntityManager entityManager;
	private final GameProperties defaults;
	private final AuctionService auctionService;
	private final Clock clock;
	private final ContractEventFactory contractEvents;

	// Last auction frame broadcast, so the 250ms poll skips re-sending identical
	// state.
	// Single scheduled writer; volatile keeps the read cheap and visible without
	// locking.
	private volatile Map<Long, AuctionEvent> lastAuctionBroadcast;

	@Autowired private TaskScheduler taskScheduler;
	@Autowired @org.springframework.context.annotation.Lazy private SimulationEngine self;
	private volatile ScheduledFuture<?> tickFuture;
	private volatile ScheduledFuture<?> auctionFuture;

	public SimulationEngine(ShelfInventoryRepository inventoryRepo, SupplierContractRepository contractRepo,
			SupplierRepository supplierRepo, StoreRepository storeRepo, ZoneRepository zoneRepo,
			TransactionRepository transactionRepo, StorePricingRepository pricingRepo,
			GameStateService gameStateService, SseService sseService, ScoringService scoringService,
			TeamRepository teamRepo, EntityManager entityManager, GameProperties defaults, AuctionService auctionService,
			Clock clock, ContractEventFactory contractEvents) {
		this.clock = clock;
		this.contractEvents = contractEvents;
		this.inventoryRepo = inventoryRepo;
		this.contractRepo = contractRepo;
		this.supplierRepo = supplierRepo;
		this.storeRepo = storeRepo;
		this.zoneRepo = zoneRepo;
		this.transactionRepo = transactionRepo;
		this.pricingRepo = pricingRepo;
		this.gameStateService = gameStateService;
		this.sseService = sseService;
		this.scoringService = scoringService;
		this.teamRepo = teamRepo;
		this.entityManager = entityManager;
		this.defaults = defaults;
		this.auctionService = auctionService;
	}

	@GameMutation
	@Transactional
	public void tick() {
		if (gameStateService.getPhase() != GamePhase.PLAYING)
			return;

		try (var ignored = DiagnosticContext.open()) {
			long tick = gameStateService.incrementTick();
			MDC.put("tick", String.valueOf(tick));
			MDC.put("team", "game-loop");
			MDC.put("game", gameStateService.getActiveGameId() == null ? "none" : String.valueOf(gameStateService.getActiveGameId()));
			log.atDebug().log("Tick {}", tick);

			// Read ACTIVE contracts once and share across delivery + expiry (was two
			// findByStatus scans).
			List<SupplierContract> activeContracts = scope == null ? contractRepo.findByStatus(ContractStatus.ACTIVE) : scope.contracts(ContractStatus.ACTIVE);
			int deliveriesProcessed = processDeliveries(activeContracts, tick);
			QueueResult queue = processSupplierQueue(tick);
			int expired = queue.expired() + expireContracts(activeContracts, tick);
			Game activeGame = gameStateService.getActiveGame();
			long[] salesStats = simulateShopping(tick, activeGame);
			DiagnosticLog.committed(log, "tick={} deliveredUnits={} activated={} expired={} sold={} revenue={}",
					tick, deliveriesProcessed, queue.activated(), expired, salesStats[0], salesStats[1]);

			if (gameStateService.isPlayingTimeExpired()) {
				gameStateService.finishGame("time_expired");
			}

			broadcastEvents(tick);
			gameStateService.markTickCompleted(tick);
		}
	}

	@GameMutation
	@Transactional
	public void auctionTick() {
		if (gameStateService.getPhase() != GamePhase.AUCTION)
			return;

		try (var ignored = DiagnosticContext.open()) {
			MDC.put("team", "game-loop");
			MDC.put("game", gameStateService.getActiveGameId() == null ? "none" : String.valueOf(gameStateService.getActiveGameId()));
			if (auctionService.closeRoundsIfAllParticipantsAtStoreLimit()) {
				DiagnosticLog.committed(log, "all participants reached store limit; phase=PLAYING reason=store_limits_reached");
				lastAuctionBroadcast = null;
				gameStateService.startGame();
				return;
			}
			Game g = gameStateService.getActiveGame();
			boolean parallel = g != null && g.getAuctionStrategy() == AuctionStrategy.ZONE_PARALLEL;

			if (parallel) {
				List<AuctionRound> openRounds = auctionService.getOpenRounds();
				boolean batchExpired = !openRounds.isEmpty() &&
					openRounds.stream().allMatch(r -> r.getEndTime() != null && !clock.instant().isBefore(r.getEndTime()));
				if (batchExpired || openRounds.isEmpty()) {
					if (batchExpired) {
						for (AuctionRound r : openRounds) {
							DiagnosticLog.committed(log, "auction round {} closing: store={} winner={} bid={}",
								r.getId(), r.getStore().getName(),
								auctionService.currentHighBid(r.getId()).map(b -> b.getTeam().getName()).orElse("none"),
								auctionService.currentHighBid(r.getId()).map(b -> String.valueOf(b.getAmount())).orElse("0"));
						}
					}
					auctionService.openNextRound();
					openRounds = auctionService.getOpenRounds();
					for (AuctionRound r : openRounds) {
						DiagnosticLog.committed(log, "auction round {} opened (parallel batch): store={}", r.getId(), r.getStore().getName());
					}
				}
			} else {
				// Sequential: advance single round if expired
				AuctionRound round = auctionService.getOpenRound().orElse(null);
				if (round != null && round.getEndTime() != null && !clock.instant().isBefore(round.getEndTime())) {
					DiagnosticLog.committed(log, "auction round {} closing: store={} winner={} bid={}",
							round.getId(), round.getStore().getName(),
							auctionService.currentHighBid(round.getId()).map(b -> b.getTeam().getName()).orElse("none"),
							auctionService.currentHighBid(round.getId()).map(b -> String.valueOf(b.getAmount())).orElse("0"));
					auctionService.openNextRound();
					round = auctionService.getOpenRound().orElse(null);
					if (round != null) DiagnosticLog.committed(log, "auction round {} opened: store={}", round.getId(), round.getStore().getName());
				}
			}

			// If all rounds are closed, transition to PLAYING phase automatically.
			if (auctionService.allRoundsClosed()) {
				DiagnosticLog.committed(log, "all auction rounds closed; phase=PLAYING reason=auctions_complete");
				lastAuctionBroadcast = null; // clear so a later game's first frame always sends
				gameStateService.startGame();
				return;
			}

			// Build current snapshot of open rounds and broadcast any changes
			List<AuctionRound> openRounds = auctionService.getOpenRounds();
			if (openRounds.isEmpty()) return;

			Map<Long, AuctionEvent> currentSnapshot = new LinkedHashMap<>();
			for (AuctionRound r : openRounds) {
				var high = auctionService.currentHighBid(r.getId());
				long highBid = high.map(AuctionBid::getAmount).orElse(0L);
				String leader = high.map(b -> b.getTeam().getName()).orElse(null);
				long endsAt = r.getEndTime() != null ? r.getEndTime().toEpochMilli() : 0L;
				List<String> zoneNames = zoneRepo.findByStoreId(r.getStore().getId()).stream()
						.map(Zone::getName).sorted().toList();
				currentSnapshot.put(r.getId(), AuctionEvent.open(r.getId(), r.getStore().getName(),
						r.getStore().getShelfCapacity(), highBid, leader, endsAt, r.isRestricted(), zoneNames));
			}
			// Only broadcast events that have changed since last tick
			Map<Long, AuctionEvent> prev = lastAuctionBroadcast;
			for (AuctionEvent event : currentSnapshot.values()) {
				if (prev == null || !event.equals(prev.get(event.roundId()))) {
					sseService.broadcastAuction(event);
				}
			}
			lastAuctionBroadcast = currentSnapshot;
		}
	}

	@PostConstruct
	void resumeSchedulersIfGameActive() {
		Game g = gameStateService.getActiveGame();
		if (g != null && (g.getStatus() == com.hackathon.retail.domain.GameStatus.AUCTION
				|| g.getStatus() == com.hackathon.retail.domain.GameStatus.PLAYING)) {
			startSchedulers(g);
		}
	}

	public void startSchedulers(Game game) {
		stopSchedulers();
		tickFuture = taskScheduler.schedule(self::tick, ctx -> {
			Instant prev = ctx.lastScheduledExecution();
			Game g = gameStateService.getActiveGame();
			long ms = g != null ? g.getTickIntervalMs() : defaults.getTickIntervalMs();
			return (prev != null ? prev : Instant.now()).plusMillis(ms);
		});
		auctionFuture = taskScheduler.schedule(self::auctionTick, ctx -> {
			Instant prev = ctx.lastScheduledExecution();
			Game g = gameStateService.getActiveGame();
			long ms = g != null ? g.getAuctionPollIntervalMs() : defaults.getAuctionPollIntervalMs();
			return (prev != null ? prev : Instant.now()).plusMillis(ms);
		});
	}

	public void stopSchedulers() {
		ScheduledFuture<?> tf = tickFuture;
		ScheduledFuture<?> af = auctionFuture;
		if (tf != null) { tf.cancel(false); tickFuture = null; }
		if (af != null) { af.cancel(false); auctionFuture = null; }
	}

	private int processDeliveries(List<SupplierContract> activeContracts, long tick) {
		int[] count = {0};
		activeContracts.forEach(c -> count[0] += processDelivery(c, tick));
		return count[0];
	}

	public int processDelivery(SupplierContract contract, long tick) {
        if (scope != null && !scope.contains(contract)) return 0;
		Store store = contract.getStore();
		Supplier supplier = contract.getSupplier();
		int currentTotal = Optional.ofNullable(inventoryRepo.sumQuantityByStoreId(store.getId())).orElse(0);
		int available = store.getShelfCapacity() - currentTotal;
		int toDeliver = Math.min(contract.getQuantityPerTick(), available);
		if (toDeliver <= 0)
			return 0;

		ShelfInventory inv = inventoryRepo.findByStoreIdAndProductCategoryAndQualityTier(store.getId(),
				supplier.getProductCategory(), supplier.getQualityTier()).orElseGet(() -> {
					ShelfInventory i = new ShelfInventory();
					i.setStore(store);
					i.setProductCategory(supplier.getProductCategory());
					i.setQualityTier(supplier.getQualityTier());
					i.setQuantity(0);
					return i;
				});
		inv.setQuantity(inv.getQuantity() + toDeliver);
		inventoryRepo.save(inv);
		return toDeliver;
	}

	private record QueueResult(int activated, int expired) {}

	private QueueResult processSupplierQueue(long tick) {
		List<SupplierContract> queued = scope == null ? contractRepo.findByStatus(ContractStatus.QUEUED) : scope.contracts(ContractStatus.QUEUED);
		int expired = 0;
		for (SupplierContract contract : queued) {
			if (tick >= contract.getEndTick() && contractRepo.expireQueuedIfDue(contract.getId(), tick) == 1) {
				// Synchronize the managed entity after the conditional bulk update.
				contract.setStatus(ContractStatus.EXPIRED);
				expired++;
			}
		}
		Map<Long, List<SupplierContract>> bySupplier = queued.stream()
				.filter(c -> tick < c.getEndTick())
				.collect(Collectors.groupingBy(c -> c.getSupplier().getId()));

		int[] activated = {0};
		bySupplier.forEach((supplierId, contracts) -> {
			Supplier supplier = supplierRepo.findById(supplierId).orElseThrow();
			contracts.stream().sorted(Comparator.comparingLong(SupplierContract::getOfferedPrice).reversed())
					.forEach(c -> {
						if (supplier.getRemainingCapacity() >= c.getQuantityPerTick()
								&& contractRepo.activateIfQueued(c.getId(), tick) == 1) {
							// quantityPerTick is already loaded; the bulk update only flipped status
							// (not read here), so no refresh round-trip is needed.
							supplier.setUsedCapacity(supplier.getUsedCapacity() + c.getQuantityPerTick());
							supplierRepo.save(supplier);
							activated[0]++;
						}
					});
		});
		return new QueueResult(activated[0], expired);
	}

	private int expireContracts(List<SupplierContract> activeContracts, long tick) {
		int[] count = {0};
		activeContracts.stream().filter(c -> tick >= c.getEndTick()).forEach(c -> {
			if (contractRepo.expireIfActive(c.getId()) != 1)
				return;
			// quantityPerTick and supplier are already loaded on the managed entity; the
			// bulk
			// update only changed status (which we don't read here), so no refresh is
			// needed.
			Supplier s = c.getSupplier();
			s.setUsedCapacity(s.getUsedCapacity() - c.getQuantityPerTick());
			supplierRepo.save(s);
			count[0]++;
		});
		return count[0];
	}

	private long[] simulateShopping(long tick, Game g) {
		List<Sale> sales = new ArrayList<>();
		// Average wholesale cost per SKU, read once per tick.
		Map<ProductKey, Double> wholesaleBySku = (scope == null ? supplierRepo.findAll() : scope.suppliers()).stream()
				.collect(Collectors.groupingBy(
						s -> new ProductKey(s.getProductCategory(), s.getQualityTier()),
						Collectors.averagingDouble(Supplier::getPricePerUnit)));
		double k = g != null ? g.getDemandElasticityK() : defaults.getDemandElasticityK();

		// Zones with their stores + owners fetched in one query (was lazy per
		// zone/store).
		List<Zone> zones = scope == null ? zoneRepo.findAllWithStores() : scope.zones();

		// Preload pricing for every owned store in one query, into store -> (SKU ->
		// price),
		// replacing the per-SKU findByStoreIdAndProductCategoryAndQualityTier
		// point-selects.
		List<Long> ownedStoreIds = zones.stream().flatMap(z -> z.getStores().stream()).filter(s -> s.getOwner() != null)
				.map(Store::getId).distinct().toList();
		Map<Long, Map<ProductKey, Long>> priceByStore = new HashMap<>();
		if (!ownedStoreIds.isEmpty()) {
			for (StorePricing p : pricingRepo.findByStoreIdIn(ownedStoreIds)) {
				priceByStore.computeIfAbsent(p.getStore().getId(), _ -> new HashMap<>())
						.put(new ProductKey(p.getProductCategory(), p.getQualityTier()), p.getPrice());
			}
		}

		// Accumulate per-store revenue and the new transaction rows so the DB writes
		// can be
		// batched after the loop instead of one UPDATE/INSERT per SKU/store.
		Map<Long, Long> revenueByOwner = new LinkedHashMap<>();
		List<Transaction> txToSave = new ArrayList<>();
		// Collect each store's raw demand in every served zone before consuming its
		// shared shelf. Transaction demand is finalized to willing demand below.
		Map<Store, List<Transaction>> demandByStore = new LinkedHashMap<>();
		zones.forEach(zone -> {
			List<Store> ownedStores = zone.getStores().stream().filter(s -> s.getOwner() != null)
                .filter(s -> scope == null || scope.current().stores().contains(s.getId())
                    && scope.current().participants().contains(s.getOwner().getId())).toList();
			if (ownedStores.isEmpty())
				return;

			double totalRating = ownedStores.stream().mapToDouble(Store::getCurrentRating).sum();
			int zonePopulation = zone.getPopulation();

			for (Store store : ownedStores) {
				int customers = totalRating > 0
						? (int) Math.round(zonePopulation * store.getCurrentRating() / totalRating)
						: zonePopulation / ownedStores.size();

				int demandPool = (int) Math.round(customers * (g != null ? g.getDemandPerCustomer() : defaults.getDemandPerCustomer()));
				Transaction tx = new Transaction();
				tx.setTick(tick);
				tx.setStore(store);
				tx.setZone(zone);
				tx.setItemsDemanded(demandPool);
				txToSave.add(tx);
				demandByStore.computeIfAbsent(store, _ -> new ArrayList<>()).add(tx);
			}
		});

		Map<Store, int[]> demandBook = new LinkedHashMap<>(); // store -> {totalDemanded, totalSold}
		demandByStore.forEach((store, transactions) -> {
			// Stable zone order breaks equal rounding ties independently of query order.
			transactions.sort(Comparator.comparingLong(tx -> tx.getZone().getId()));
			int[] pools = transactions.stream().mapToInt(Transaction::getItemsDemanded).toArray();
			int[] remaining = pools.clone();
			int[] willingTotal = new int[pools.length];
			Map<ProductKey, Long> storePrices = priceByStore.getOrDefault(store.getId(), Map.of());
			Map<ProductKey, ShelfInventory> inventoryByProduct = new LinkedHashMap<>();
			for (ShelfInventory inv : inventoryRepo.findByStoreId(store.getId())) {
				inventoryByProduct.put(new ProductKey(inv.getProductCategory(), inv.getQualityTier()), inv);
			}
			// Supplied products attract demand even before a store's first delivery.
			// A missing inventory row represents zero stock; no row needs to be created.
			wholesaleBySku.keySet().forEach(product -> inventoryByProduct.putIfAbsent(product, null));
			for (var entry : inventoryByProduct.entrySet()) {
				ProductKey product = entry.getKey();
				ShelfInventory inv = entry.getValue();
				long itemPrice = storePrices.getOrDefault(product, 0L);
				Double wholesale = wholesaleBySku.get(product);
				double fraction = wholesale == null || wholesale <= 0 || k <= 0
						? 1.0 : Math.max(0.0, 1.0 - itemPrice / (k * wholesale));
				int[] demand = new int[pools.length];
				for (int i = 0; i < pools.length; i++) {
					int willing = (int) Math.round(pools[i] * fraction);
					willingTotal[i] += willing;
					demand[i] = Math.min(willing, remaining[i]);
				}
				if (inv == null)
					continue;
				int[] allocated = allocateStock(inv.getQuantity(), demand);
				int sold = 0;
				for (int i = 0; i < allocated.length; i++) {
					int take = allocated[i];
					if (take == 0)
						continue;
					Transaction tx = transactions.get(i);
					sales.add(new Sale(tx.getZone(), store, product, take, itemPrice));
					remaining[i] -= take;
					sold += take;
					tx.setItemsSold(tx.getItemsSold() + take);
					if (itemPrice > 0)
						tx.setRevenue(tx.getRevenue() + itemPrice * take);
				}
				if (sold > 0) {
					inv.setQuantity(inv.getQuantity() - sold);
					inventoryRepo.save(inv);
				}
			}
			int[] book = new int[2];
			for (int i = 0; i < transactions.size(); i++) {
				Transaction tx = transactions.get(i);
				// Fulfillment still uses price-elastic willing demand, capped by the pool.
				tx.setItemsDemanded(Math.min(willingTotal[i], pools[i]));
				book[0] += tx.getItemsDemanded();
				book[1] += tx.getItemsSold();
				if (tx.getRevenue() > 0)
					revenueByOwner.merge(store.getOwner().getId(), tx.getRevenue(), Long::sum);
			}
			demandBook.put(store, book);
		});

		// Batched writes: revenue per owner, all transaction rows, then rating per
		// store.
		revenueByOwner.forEach(teamRepo::addRevenue);
		transactionRepo.saveAll(txToSave);

		updateRatings(sales, demandBook, g);

		long totalSold = sales.stream().mapToLong(Sale::quantity).sum();
		long totalRevenue = revenueByOwner.values().stream().mapToLong(Long::longValue).sum();
		return new long[]{totalSold, totalRevenue};
	}

	/** Proportional whole-unit shares; leftover units go to the largest remainders. */
	private int[] allocateStock(int stock, int[] demand) {
		int[] allocated = new int[demand.length];
		long totalDemand = 0;
		for (int quantity : demand)
			totalDemand += quantity;
		if (totalDemand == 0 || stock == 0)
			return allocated;
		int available = (int) Math.min(stock, totalDemand);
		int leftover = available;
		long[] remainders = new long[demand.length];
		List<Integer> indices = new ArrayList<>();
		for (int i = 0; i < demand.length; i++) {
			long numerator = (long) available * demand[i];
			allocated[i] = (int) (numerator / totalDemand);
			leftover -= allocated[i];
			remainders[i] = numerator % totalDemand;
			indices.add(i);
		}
		indices.sort(Comparator.<Integer>comparingLong(i -> remainders[i]).reversed().thenComparingInt(i -> i));
		for (int i = 0; i < leftover; i++)
			allocated[indices.get(i)]++;
		return allocated;
	}

	private double computeFulfillmentDelta(int demanded, int sold, Game g) {
		if (demanded <= 0)
			return 0;
		double fulfilled = (double) sold / demanded;
		double target = g != null ? g.getFulfillmentTarget() : defaults.getFulfillmentTarget();
		double rewardScale = g != null ? g.getFulfillmentRewardScale() : defaults.getFulfillmentRewardScale();
		double penaltyScale = g != null ? g.getStockoutPenaltyScale() : defaults.getStockoutPenaltyScale();
		return fulfilled >= target ? (fulfilled - target) * rewardScale
				: -(target - fulfilled) * penaltyScale;
	}

	private void updateRatings(List<Sale> sales, Map<Store, int[]> demandBook, Game g) {
		Map<Store, Double> priceDeltas = new HashMap<>();
		Map<Zone, List<Sale>> salesByZone = sales.stream()
				.collect(Collectors.groupingBy(Sale::zone, LinkedHashMap::new, Collectors.toList()));
		for (List<Sale> zoneSales : salesByZone.values()) {
			Map<ProductKey, Double> avgPrices = computeZoneAveragePrices(zoneSales);
			for (Sale sale : zoneSales) {
				Double avg = avgPrices.get(sale.product());
				if (avg == null || avg == 0)
					continue;
				double diff = (avg - sale.unitPrice()) / avg;
				int totalSold = demandBook.get(sale.store())[1];
				double weight = (double) sale.quantity() / totalSold;
				double ratingDeltaScale = g != null ? g.getRatingDeltaScale() : defaults.getRatingDeltaScale();
				priceDeltas.merge(sale.store(), weight * diff * ratingDeltaScale, Double::sum);
			}
		}

		double maxRating = g != null ? g.getMaxRating() : defaults.getMaxRating();
		double minRating = g != null ? g.getMinRating() : defaults.getMinRating();
		demandBook.forEach((store, book) -> {
			double delta = computeFulfillmentDelta(book[0], book[1], g) + priceDeltas.getOrDefault(store, 0.0);
			double newRating = Math.min(maxRating, Math.max(minRating, store.getCurrentRating() + delta));
			store.setCurrentRating(newRating);
			storeRepo.save(store);
		});
	}

	private Map<ProductKey, Double> computeZoneAveragePrices(List<Sale> sales) {
		Map<ProductKey, List<Sale>> salesByProduct = sales.stream().collect(Collectors.groupingBy(Sale::product));
		Map<ProductKey, Double> averages = new HashMap<>();
		salesByProduct.forEach((key, productSales) -> {
			// No competing sales means no price-based rating change.
			if (productSales.stream().map(Sale::store).distinct().count() < 2)
				return;
			long units = productSales.stream().mapToLong(Sale::quantity).sum();
			double saleValue = productSales.stream().mapToDouble(sale -> (double) sale.unitPrice() * sale.quantity())
					.sum();
			averages.put(key, saleValue / units);
		});
		return averages;
	}

	private void broadcastEvents(long tick) {
		List<Team> teams = scope == null ? teamRepo.findAll() : scope.teams();
		// Bulk balance updates bypass JPA's managed Team instances.
		teams.forEach(entityManager::refresh);
		List<Map<String, Object>> leaderboard = scoringService.computeLeaderboard(teams);
		TickEvent tickEvent = new TickEvent(tick, gameStateService.getPhase().name(),
				leaderboard
						.stream().map(e -> new TickEvent.LeaderboardEntry((String) e.get("teamName"),
								(long) e.get("score"), (long) e.get("balance"), (long) e.get("totalRevenue"),
								(String) e.get("classificationStatus"), (String) e.get("dsqReason")))
						.toList());
		sseService.broadcastTick(tickEvent);

		// Zones with stores + owners in one query (was lazy getStores()/getOwner() per
		// row).
		ZoneStatsEvent zoneStats = new ZoneStatsEvent((scope == null ? zoneRepo.findAllWithStores() : scope.zones()).stream()
				.map(z -> new ZoneStatsEvent.ZoneStat(z.getId(), z.getName(), z.getPopulation(),
						z.getStores().stream().map(s -> new ZoneStatsEvent.StoreStat(s.getId(), s.getName(),
								s.getCurrentRating(), s.getOwner() != null ? s.getOwner().getName() : null)).toList()))
				.toList());
		sseService.broadcastZoneStats(zoneStats);

		// Batch every team's owned stores and their inventory into two queries, then
		// build each
		// team's market feed from the in-memory maps (was findByOwnerId + per-store
		// findByStoreId).
		List<Long> teamIds = teams.stream().map(Team::getId).filter(Objects::nonNull).toList();
		Map<Long, List<Store>> storesByOwner = teamIds.isEmpty() ? Map.of()
				: storeRepo.findByOwnerIdIn(teamIds).stream().filter(s -> s.getOwner() != null)
                    .filter(s -> scope == null || scope.current().stores().contains(s.getId()))
						.collect(Collectors.groupingBy(s -> s.getOwner().getId()));
		List<Long> allStoreIds = storesByOwner.values().stream().flatMap(List::stream).map(Store::getId).toList();
		Map<Long, List<ShelfInventory>> invByStore = allStoreIds.isEmpty() ? Map.of()
				: inventoryRepo.findByStoreIdIn(allStoreIds).stream()
						.collect(Collectors.groupingBy(i -> i.getStore().getId()));

		for (Team team : teams) {
			try (var ignored = DiagnosticContext.open()) {
				MDC.put("team", DiagnosticLog.safe(team.getName()));
				List<Store> teamStores = storesByOwner.getOrDefault(team.getId(), List.of());
				MarketEvent marketEvent = new MarketEvent(teamStores.stream().map(s -> {
					List<ShelfInventory> inv = invByStore.getOrDefault(s.getId(), List.of());
					int used = inv.stream().mapToInt(ShelfInventory::getQuantity).sum();
					return new MarketEvent.StoreState(s.getId(), s.getName(), s.getCurrentRating(), s.getShelfCapacity(),
							used, inv.stream().map(i -> new MarketEvent.InventoryItem(i.getProductCategory(),
									i.getQualityTier(), i.getQuantity())).toList());
				}).toList());
				sseService.sendMarket(team.getName(), marketEvent);
				sseService.sendContracts(team.getName(), () -> contractEvents.forTeamCommitted(team.getId()));
			}
		}
	}
}
