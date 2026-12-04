# 16 Outposts - 01 Tribe

Arhiva de import: [one-tribe-sixteen-outposts.zip](../one-tribe-sixteen-outposts.zip).

Un singur trib deservește toate cele 16 outpost-uri. Este scenariul de concurență maximă pe aceeași populație.

- Outpost-uri: 16, fiecare cu raft de 400.
- Triburi: 1, fiecare cu 3200 de locuitori; total 3.200.
- Outpost-uri exclusive: 16; outpost-uri comune: 0.
- Furnizori: 3 foraje PRODUCE/STANDARD, fiecare cu 600 unități/tick, la prețurile 18, 20 și 22. Capacitate totală: 1.800 unități/tick.
- Setările jocului (durată, rating, cerere, echipe) se aleg separat la crearea jocului.

## Outpost-uri și apartenențe

| Marcaj | Outpost | Triburi deservite |
|---|---|---|
| A | T01 Outpost A | T01 Tribul 01 |
| B | T01 Outpost B | T01 Tribul 01 |
| C | T01 Outpost C | T01 Tribul 01 |
| D | T01 Outpost D | T01 Tribul 01 |
| E | T01 Outpost E | T01 Tribul 01 |
| F | T01 Outpost F | T01 Tribul 01 |
| G | T01 Outpost G | T01 Tribul 01 |
| H | T01 Outpost H | T01 Tribul 01 |
| I | T01 Outpost I | T01 Tribul 01 |
| J | T01 Outpost J | T01 Tribul 01 |
| K | T01 Outpost K | T01 Tribul 01 |
| L | T01 Outpost L | T01 Tribul 01 |
| M | T01 Outpost M | T01 Tribul 01 |
| N | T01 Outpost N | T01 Tribul 01 |
| O | T01 Outpost O | T01 Tribul 01 |
| P | T01 Outpost P | T01 Tribul 01 |

Regulile simulării sunt definite în [zones.yaml](zones.yaml). Geometria din [zones-geo.json](zones-geo.json) și [stores-geo.json](stores-geo.json) are exact aceleași apartenențe. Marcajele A–P sunt distincte și în renderer.

## Import

1. Pornește serverul manual și deschide [Map Management](http://localhost:8080/admin/maps.html).
2. Încarcă arhiva ZIP, apoi creează și publică un joc care selectează harta 16 Outposts - 01 Tribe.
3. Selectează echipele participante și pornește boții după publicare, înainte de licitație.

Arhiva conține cele patru fișiere YAML și toate cele trei fișiere de geometrie la rădăcină. Acest README nu este inclus în arhiva de import. Cele patru hărți sunt comparate în [indexul hărților](../README.md).
