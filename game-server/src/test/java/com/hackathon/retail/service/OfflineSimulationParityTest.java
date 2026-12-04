package com.hackathon.retail.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.hackathon.retail.config.GameProperties;
import com.hackathon.retail.domain.*;
import com.hackathon.retail.repository.*;
import jakarta.persistence.EntityManager;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.nio.file.Path;
import java.time.Clock;
import java.util.*;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Shared golden cases must pass both the Python simulator and the actual Java economics. */
class OfflineSimulationParityTest {
    @Test
    void sharedFixturesMatchShoppingContractTimingAndFinalScoring() throws Exception {
        JsonNode fixtures = new ObjectMapper().readTree(Path.of("..", "playbot", "tests", "fixtures",
            "simulation_parity.json").toFile());
        for (JsonNode fixture : fixtures) checkFixture(fixture);
    }

    private void checkFixture(JsonNode fixture) {
        var inventoryRepo = mock(ShelfInventoryRepository.class);
        var contractRepo = mock(SupplierContractRepository.class);
        var supplierRepo = mock(SupplierRepository.class);
        var storeRepo = mock(StoreRepository.class);
        var zoneRepo = mock(ZoneRepository.class);
        var pricingRepo = mock(StorePricingRepository.class);
        var teamRepo = mock(TeamRepository.class);
        var state = mock(GameStateService.class);
        var defaults = new GameProperties();
        var scoring = new ScoringService(inventoryRepo, contractRepo, supplierRepo, storeRepo, state, defaults);
        var engine = new SimulationEngine(inventoryRepo, contractRepo, supplierRepo, storeRepo, zoneRepo,
            mock(TransactionRepository.class), pricingRepo, state, mock(SseService.class), scoring,
            teamRepo, mock(EntityManager.class), defaults, mock(AuctionService.class), Clock.systemUTC(),
            mock(ContractEventFactory.class));
        JsonNode scenario = fixture.get("scenario");
        var game = new Game();
        JsonNode rules = scenario.get("rules");
        game.setDemandPerCustomer(rules.get("demand_per_customer").asDouble());
        game.setDemandElasticityK(rules.get("elasticity").asDouble());
        game.setFulfillmentTarget(rules.get("fulfillment_target").asDouble());
        game.setFulfillmentRewardScale(rules.get("fulfillment_reward").asDouble());
        game.setStockoutPenaltyScale(rules.get("stockout_penalty").asDouble());
        game.setRatingDeltaScale(rules.get("rating_scale").asDouble());
        game.setMinRating(rules.get("min_rating").asDouble());
        game.setMaxRating(rules.get("max_rating").asDouble());
        game.setContractCancelPenaltyPercent((int) Math.round(rules.get("cancel_penalty").asDouble() * 100));
        when(state.getActiveGame()).thenReturn(game);
        long[] currentTick = {fixture.get("tick").asLong()};
        when(state.getCurrentTick()).thenAnswer(call -> currentTick[0]);

        Map<Long, Team> teams = new LinkedHashMap<>();
        for (long index = 0; index < 2; index++) {
            Team team = new Team();
            ReflectionTestUtils.setField(team, "id", index);
            team.setName("Team " + index);
            team.setBalance(scenario.get("settings").get("startingBalance").asLong());
            teams.put(index, team);
        }
        Map<Long, Store> stores = new LinkedHashMap<>();
        Map<Long, ShelfInventory> inventory = new LinkedHashMap<>();
        List<StorePricing> prices = new ArrayList<>();
        int storeIndex = 0;
        for (JsonNode source : scenario.get("stores")) {
            Store store = new Store();
            long id = source.get("id").asLong();
            ReflectionTestUtils.setField(store, "id", id);
            store.setName(source.get("name").asText());
            store.setShelfCapacity(source.get("shelfCapacity").asInt());
            store.setCurrentRating(scenario.get("initial_rating").asDouble());
            JsonNode owner = fixture.get("owners").get(storeIndex++);
            if (!owner.isNull()) store.setOwner(teams.get(owner.asLong()));
            stores.put(id, store);
            JsonNode initial = fixture.get("initial_stores").path(String.valueOf(id));
            ShelfInventory inv = new ShelfInventory();
            inv.setStore(store);
            inv.setProductCategory("PRODUCE");
            inv.setQualityTier("STANDARD");
            inv.setQuantity(initial.path("quantity").asInt(0));
            inventory.put(id, inv);
            if (initial.has("price")) {
                StorePricing price = new StorePricing();
                price.setStore(store);
                price.setProductCategory("PRODUCE");
                price.setQualityTier("STANDARD");
                price.setPrice(initial.get("price").asLong());
                prices.add(price);
            }
        }
        List<Zone> zones = new ArrayList<>();
        for (JsonNode source : scenario.get("zones")) {
            Zone zone = new Zone();
            ReflectionTestUtils.setField(zone, "id", source.get("id").asLong());
            zone.setName(source.get("name").asText());
            zone.setPopulation(source.get("population").asInt());
            for (JsonNode store : scenario.get("stores")) {
                for (JsonNode name : store.get("zones")) {
                    if (name.asText().equals(zone.getName())) zone.getStores().add(stores.get(store.get("id").asLong()));
                }
            }
            zones.add(zone);
        }
        Map<Long, Supplier> suppliers = new LinkedHashMap<>();
        for (JsonNode source : scenario.get("suppliers")) {
            Supplier supplier = new Supplier();
            ReflectionTestUtils.setField(supplier, "id", source.get("id").asLong());
            supplier.setProductCategory("PRODUCE");
            supplier.setQualityTier("STANDARD");
            supplier.setPricePerUnit(source.get("pricePerUnit").asLong());
            supplier.setCapacityPerTick(source.get("capacityPerTick").asInt());
            suppliers.put(supplier.getId(), supplier);
        }
        Map<Long, SupplierContract> contracts = new LinkedHashMap<>();
        for (JsonNode source : fixture.get("contracts")) {
            SupplierContract contract = new SupplierContract();
            ReflectionTestUtils.setField(contract, "id", source.get("contractId").asLong());
            contract.setTeam(teams.values().stream().filter(t -> t.getName().equals(source.get("team").asText())).findFirst().orElseThrow());
            contract.setStore(stores.get(source.get("storeId").asLong()));
            contract.setSupplier(suppliers.get(source.get("supplierId").asLong()));
            contract.setQuantityPerTick(source.get("quantityPerTick").asInt());
            contract.setOfferedPrice(source.get("offeredPrice").asLong());
            contract.setDurationTicks(source.get("durationTicks").asInt());
            contract.setEndTick(source.get("endTick").asLong());
            contract.setStartTick(source.get("startTick").isNull() ? null : source.get("startTick").asLong());
            contract.setStatus(ContractStatus.valueOf(source.get("status").asText()));
            if (contract.getStatus() == ContractStatus.ACTIVE)
                contract.getSupplier().setUsedCapacity(contract.getSupplier().getUsedCapacity() + contract.getQuantityPerTick());
            contracts.put(contract.getId(), contract);
        }
        when(zoneRepo.findAllWithStores()).thenReturn(zones);
        when(supplierRepo.findAll()).thenReturn(new ArrayList<>(suppliers.values()));
        when(supplierRepo.findById(anyLong())).thenAnswer(call -> Optional.ofNullable(suppliers.get(call.getArgument(0))));
        when(pricingRepo.findByStoreIdIn(anyCollection())).thenReturn(prices);
        when(inventoryRepo.findByStoreId(anyLong())).thenAnswer(call -> List.of(inventory.get(call.getArgument(0))));
        when(inventoryRepo.sumQuantityByStoreId(anyLong())).thenAnswer(call -> inventory.get(call.getArgument(0)).getQuantity());
        when(inventoryRepo.findByStoreIdAndProductCategoryAndQualityTier(anyLong(), anyString(), anyString()))
            .thenAnswer(call -> Optional.of(inventory.get(call.getArgument(0))));
        when(inventoryRepo.findByStoreIdIn(anyCollection())).thenAnswer(call -> {
            Collection<Long> ids = call.getArgument(0);
            return ids.stream().map(inventory::get).toList();
        });
        when(storeRepo.findByOwnerId(anyLong())).thenAnswer(call -> stores.values().stream()
            .filter(s -> s.getOwner() != null && s.getOwner().getId().equals(call.getArgument(0))).toList());
        when(contractRepo.findByStatus(any())).thenAnswer(call -> contracts.values().stream()
            .filter(c -> c.getStatus() == call.getArgument(0)).toList());
        when(contractRepo.findByTeamIdAndStatusIn(anyLong(), anyList())).thenAnswer(call -> {
            List<ContractStatus> statuses = call.getArgument(1);
            return contracts.values().stream().filter(c -> c.getTeam().getId().equals(call.getArgument(0))
                && statuses.contains(c.getStatus())).toList();
        });
        when(contractRepo.expireQueuedIfDue(anyLong(), anyLong())).thenAnswer(call -> {
            contracts.get(call.getArgument(0)).setStatus(ContractStatus.EXPIRED);
            return 1;
        });
        when(contractRepo.activateIfQueued(anyLong(), anyLong())).thenAnswer(call -> {
            SupplierContract contract = contracts.get(call.getArgument(0));
            contract.setStatus(ContractStatus.ACTIVE);
            contract.setStartTick(call.getArgument(1));
            return 1;
        });
        when(contractRepo.expireIfActive(anyLong())).thenAnswer(call -> {
            contracts.get(call.getArgument(0)).setStatus(ContractStatus.EXPIRED);
            return 1;
        });
        doAnswer(call -> {
            Team team = teams.get(call.getArgument(0));
            long revenue = call.getArgument(1);
            team.setBalance(team.getBalance() + revenue);
            team.setTotalRevenue(team.getTotalRevenue() + revenue);
            return null;
        }).when(teamRepo).addRevenue(anyLong(), anyLong());

        for (JsonNode expected : fixture.get("expected")) {
            currentTick[0]++;
            List<SupplierContract> active = contracts.values().stream().filter(c -> c.getStatus() == ContractStatus.ACTIVE).toList();
            for (SupplierContract contract : active) engine.processDelivery(contract, currentTick[0]);
            ReflectionTestUtils.invokeMethod(engine, "processSupplierQueue", currentTick[0]);
            ReflectionTestUtils.invokeMethod(engine, "expireContracts", active, currentTick[0]);
            ReflectionTestUtils.invokeMethod(engine, "simulateShopping", currentTick[0], game);
            assertThat(currentTick[0]).isEqualTo(expected.get("tick").asLong());
            for (Store store : stores.values()) {
                JsonNode target = expected.get("stores").get(String.valueOf(store.getId()));
                assertThat(inventory.get(store.getId()).getQuantity()).as(fixture.get("name").asText()).isEqualTo(target.get("quantity").asInt());
                assertThat(store.getCurrentRating()).isCloseTo(target.get("rating").asDouble(), within(1e-12));
            }
            for (Team team : teams.values()) {
                assertThat(team.getTotalRevenue()).isEqualTo(expected.get("revenue").get(team.getName()).asLong());
                assertThat(scoring.computeScore(team)).isEqualTo(expected.get("scores").get(team.getName()).asLong());
            }
            for (Supplier supplier : suppliers.values())
                assertThat(supplier.getUsedCapacity()).isEqualTo(expected.get("used_capacity").get(String.valueOf(supplier.getId())).asInt());
            for (SupplierContract contract : contracts.values()) {
                JsonNode target = expected.get("contracts").get(String.valueOf(contract.getId()));
                assertThat(contract.getStatus().name()).isEqualTo(target.get("status").asText());
                assertThat(contract.getStartTick()).isEqualTo(target.get("startTick").isNull() ? null : target.get("startTick").asLong());
            }
        }
    }
}
