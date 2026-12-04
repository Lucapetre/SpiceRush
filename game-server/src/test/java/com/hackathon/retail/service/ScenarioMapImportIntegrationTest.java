package com.hackathon.retail.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.hackathon.retail.domain.GameMap;
import com.hackathon.retail.domain.Zone;
import com.hackathon.retail.repository.SupplierRepository;
import com.hackathon.retail.repository.ZoneRepository;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.transaction.annotation.Transactional;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;

@SpringBootTest
@ActiveProfiles("local")
@Transactional
class ScenarioMapImportIntegrationTest {
    private static final List<String> SCENARIOS = List.of(
        "one-tribe-sixteen-outposts", "four-tribes-sixteen-outposts",
        "eight-tribes-sixteen-outposts", "sixteen-tribes-sixteen-outposts");

    @Autowired private MapUploadService uploads;
    @Autowired private ZoneRepository zones;
    @Autowired private SupplierRepository suppliers;
    private final ObjectMapper json = new ObjectMapper();

    @ParameterizedTest
    @CsvSource({
        "one-tribe-sixteen-outposts, 1, 0",
        "four-tribes-sixteen-outposts, 4, 8",
        "eight-tribes-sixteen-outposts, 8, 8",
        "sixteen-tribes-sixteen-outposts, 16, 0"
    })
    void archiveImportsWithExpectedCountsAndMatchingRendererMembership(String slug, int tribeCount, int sharedCount)
            throws IOException {
        GameMap map = upload(slug);
        var summary = uploads.getMap(map.getId());
        assertThat(summary.storeCount()).isEqualTo(16);
        assertThat(summary.zoneCount()).isEqualTo(tribeCount);
        assertThat(summary.supplierCount()).isEqualTo(3);

        List<Zone> importedZones = zones.findByMap(map);
        assertThat(importedZones).allSatisfy(zone -> assertThat(zone.getPopulation()).isEqualTo(3200 / tribeCount));
        assertThat(importedZones.stream().mapToInt(Zone::getPopulation).sum()).isEqualTo(3200);
        Map<String, Set<String>> memberships = new HashMap<>();
        for (Zone zone : importedZones) {
            for (var store : zone.getStores()) {
                assertThat(store.getShelfCapacity()).isEqualTo(400);
                memberships.computeIfAbsent(store.getName(), ignored -> new HashSet<>()).add(zone.getName());
            }
        }
        assertThat(memberships).hasSize(16);
        assertThat(memberships.values().stream().filter(member -> member.size() == 2).count()).isEqualTo(sharedCount);
        if (tribeCount == 1) assertThat(importedZones.getFirst().getStores()).hasSize(16);
        if (tribeCount == 16) assertThat(importedZones).allSatisfy(zone -> assertThat(zone.getStores()).hasSize(1));

        var importedSuppliers = suppliers.findByMap(map);
        assertThat(importedSuppliers).extracting(supplier -> supplier.getPricePerUnit())
            .containsExactlyInAnyOrder(18L, 20L, 22L);
        assertThat(importedSuppliers).allSatisfy(supplier -> {
            assertThat(supplier.getCapacityPerTick()).isEqualTo(600);
            assertThat(supplier.getProductCategory()).isEqualTo("PRODUCE");
            assertThat(supplier.getQualityTier()).isEqualTo("STANDARD");
        });

        JsonNode geometry = json.valueToTree(uploads.getRendererData(map.getId()));
        assertThat(geometry.get("stores").size()).isEqualTo(16);
        assertThat(geometry.get("zones").size()).isEqualTo(tribeCount);
        Set<String> labels = new HashSet<>();
        for (JsonNode store : geometry.get("stores")) {
            Set<String> visibleMembership = new HashSet<>();
            store.get("zones").forEach(zone -> visibleMembership.add(zone.asText()));
            assertThat(visibleMembership).isEqualTo(memberships.get(store.get("name").asText()));
            assertThat(store.get("shelfCapacity").asInt()).isEqualTo(400);
            labels.add(store.get("markerLabel").asText());
        }
        assertThat(labels).hasSize(16);
    }

    @Test
    void allFourMapsCanCoexistWithoutRenamingStoresOrTribes() throws IOException {
        Set<String> names = new HashSet<>();
        Set<String> storeNames = new HashSet<>();
        Set<String> tribeNames = new HashSet<>();
        for (String slug : SCENARIOS) {
            GameMap map = upload(slug);
            assertThat(names.add(map.getName())).isTrue();
            JsonNode geometry = json.valueToTree(uploads.getRendererData(map.getId()));
            for (JsonNode store : geometry.get("stores")) assertThat(storeNames.add(store.get("name").asText())).isTrue();
            for (JsonNode tribe : geometry.get("zones")) assertThat(tribeNames.add(tribe.get("name").asText())).isTrue();
        }
        assertThat(names).hasSize(4);
        assertThat(storeNames).hasSize(64);
        assertThat(tribeNames).hasSize(29);
    }

    private GameMap upload(String slug) throws IOException {
        byte[] archive = Files.readAllBytes(Path.of("..", "maps", slug + ".zip"));
        return uploads.uploadMap(new MockMultipartFile("file", slug + ".zip", "application/zip", archive));
    }
}
