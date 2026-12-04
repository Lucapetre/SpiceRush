# 16 Outposts - 04 Tribes

Arhiva de import: [four-tribes-sixteen-outposts.zip](../four-tribes-sixteen-outposts.zip).

Patru triburi dispuse în pătrat: 8 outpost-uri exclusive (câte 2 per trib) și 8 comune, câte 2 în fiecare suprapunere dintre vecinii orizontali/verticali. Fiecare trib deservește 6 outpost-uri. Nu există apartenențe triple.

- Outpost-uri: 16, fiecare cu raft de 400.
- Triburi: 4, fiecare cu 800 de locuitori; total 3.200.
- Outpost-uri exclusive: 8; outpost-uri comune: 8.
- Furnizori: 3 foraje PRODUCE/STANDARD, fiecare cu 600 unități/tick, la prețurile 18, 20 și 22. Capacitate totală: 1.800 unități/tick.
- Setările jocului (durată, rating, cerere, echipe) se aleg separat la crearea jocului.

## Outpost-uri și apartenențe

| Marcaj | Outpost | Triburi deservite |
|---|---|---|
| A | T04 Outpost A | T04 Tribul 01 |
| B | T04 Outpost B | T04 Tribul 01 |
| C | T04 Outpost C | T04 Tribul 02 |
| D | T04 Outpost D | T04 Tribul 02 |
| E | T04 Outpost E | T04 Tribul 03 |
| F | T04 Outpost F | T04 Tribul 03 |
| G | T04 Outpost G | T04 Tribul 04 |
| H | T04 Outpost H | T04 Tribul 04 |
| I | T04 Outpost I | T04 Tribul 01, T04 Tribul 02 |
| J | T04 Outpost J | T04 Tribul 01, T04 Tribul 02 |
| K | T04 Outpost K | T04 Tribul 03, T04 Tribul 04 |
| L | T04 Outpost L | T04 Tribul 03, T04 Tribul 04 |
| M | T04 Outpost M | T04 Tribul 01, T04 Tribul 03 |
| N | T04 Outpost N | T04 Tribul 01, T04 Tribul 03 |
| O | T04 Outpost O | T04 Tribul 02, T04 Tribul 04 |
| P | T04 Outpost P | T04 Tribul 02, T04 Tribul 04 |

Regulile simulării sunt definite în [zones.yaml](zones.yaml). Geometria din [zones-geo.json](zones-geo.json) și [stores-geo.json](stores-geo.json) are exact aceleași apartenențe. Marcajele A–P sunt distincte și în renderer.

## Import

1. Pornește serverul manual și deschide [Map Management](http://localhost:8080/admin/maps.html).
2. Încarcă arhiva ZIP, apoi creează și publică un joc care selectează harta 16 Outposts - 04 Tribes.
3. Selectează echipele participante și pornește boții după publicare, înainte de licitație.

Arhiva conține cele patru fișiere YAML și toate cele trei fișiere de geometrie la rădăcină. Acest README nu este inclus în arhiva de import. Cele patru hărți sunt comparate în [indexul hărților](../README.md).
