# 16 Outposts - 08 Tribes

Arhiva de import: [eight-tribes-sixteen-outposts.zip](../eight-tribes-sixteen-outposts.zip).

Opt triburi dispuse pe două rânduri: 8 outpost-uri exclusive (câte 1 per trib) și 8 comune. Cele 4 triburi din colțuri au câte 2 outpost-uri, iar cele 4 interioare au câte 4. Nu există apartenențe triple.

- Outpost-uri: 16, fiecare cu raft de 400.
- Triburi: 8, fiecare cu 400 de locuitori; total 3.200.
- Outpost-uri exclusive: 8; outpost-uri comune: 8.
- Furnizori: 3 foraje PRODUCE/STANDARD, fiecare cu 600 unități/tick, la prețurile 18, 20 și 22. Capacitate totală: 1.800 unități/tick.
- Setările jocului (durată, rating, cerere, echipe) se aleg separat la crearea jocului.

## Outpost-uri și apartenențe

| Marcaj | Outpost | Triburi deservite |
|---|---|---|
| A | T08 Outpost A | T08 Tribul 01 |
| B | T08 Outpost B | T08 Tribul 02 |
| C | T08 Outpost C | T08 Tribul 03 |
| D | T08 Outpost D | T08 Tribul 04 |
| E | T08 Outpost E | T08 Tribul 05 |
| F | T08 Outpost F | T08 Tribul 06 |
| G | T08 Outpost G | T08 Tribul 07 |
| H | T08 Outpost H | T08 Tribul 08 |
| I | T08 Outpost I | T08 Tribul 01, T08 Tribul 02 |
| J | T08 Outpost J | T08 Tribul 02, T08 Tribul 03 |
| K | T08 Outpost K | T08 Tribul 03, T08 Tribul 04 |
| L | T08 Outpost L | T08 Tribul 05, T08 Tribul 06 |
| M | T08 Outpost M | T08 Tribul 06, T08 Tribul 07 |
| N | T08 Outpost N | T08 Tribul 07, T08 Tribul 08 |
| O | T08 Outpost O | T08 Tribul 02, T08 Tribul 06 |
| P | T08 Outpost P | T08 Tribul 03, T08 Tribul 07 |

Regulile simulării sunt definite în [zones.yaml](zones.yaml). Geometria din [zones-geo.json](zones-geo.json) și [stores-geo.json](stores-geo.json) are exact aceleași apartenențe. Marcajele A–P sunt distincte și în renderer.

## Import

1. Pornește serverul manual și deschide [Map Management](http://localhost:8080/admin/maps.html).
2. Încarcă arhiva ZIP, apoi creează și publică un joc care selectează harta 16 Outposts - 08 Tribes.
3. Selectează echipele participante și pornește boții după publicare, înainte de licitație.

Arhiva conține cele patru fișiere YAML și toate cele trei fișiere de geometrie la rădăcină. Acest README nu este inclus în arhiva de import. Cele patru hărți sunt comparate în [indexul hărților](../README.md).
