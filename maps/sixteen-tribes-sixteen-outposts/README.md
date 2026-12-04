# 16 Outposts - 16 Tribes

Arhiva de import: [sixteen-tribes-sixteen-outposts.zip](../sixteen-tribes-sixteen-outposts.zip).

Șaisprezece triburi complet separate. Fiecare are exact un outpost, fără apartenențe comune și fără intersecții geometrice între teritorii. Centrele vecine sunt la 6.000 m; raza este 2.300 m, deci rămâne un spațiu de 1.400 m între cercuri.

- Outpost-uri: 16, fiecare cu raft de 400.
- Triburi: 16, fiecare cu 200 de locuitori; total 3.200.
- Outpost-uri exclusive: 16; outpost-uri comune: 0.
- Furnizori: 3 foraje PRODUCE/STANDARD, fiecare cu 600 unități/tick, la prețurile 18, 20 și 22. Capacitate totală: 1.800 unități/tick.
- Setările jocului (durată, rating, cerere, echipe) se aleg separat la crearea jocului.

## Outpost-uri și apartenențe

| Marcaj | Outpost | Triburi deservite |
|---|---|---|
| A | T16 Outpost A | T16 Tribul 01 |
| B | T16 Outpost B | T16 Tribul 02 |
| C | T16 Outpost C | T16 Tribul 03 |
| D | T16 Outpost D | T16 Tribul 04 |
| E | T16 Outpost E | T16 Tribul 05 |
| F | T16 Outpost F | T16 Tribul 06 |
| G | T16 Outpost G | T16 Tribul 07 |
| H | T16 Outpost H | T16 Tribul 08 |
| I | T16 Outpost I | T16 Tribul 09 |
| J | T16 Outpost J | T16 Tribul 10 |
| K | T16 Outpost K | T16 Tribul 11 |
| L | T16 Outpost L | T16 Tribul 12 |
| M | T16 Outpost M | T16 Tribul 13 |
| N | T16 Outpost N | T16 Tribul 14 |
| O | T16 Outpost O | T16 Tribul 15 |
| P | T16 Outpost P | T16 Tribul 16 |

Regulile simulării sunt definite în [zones.yaml](zones.yaml). Geometria din [zones-geo.json](zones-geo.json) și [stores-geo.json](stores-geo.json) are exact aceleași apartenențe. Marcajele A–P sunt distincte și în renderer.

## Import

1. Pornește serverul manual și deschide [Map Management](http://localhost:8080/admin/maps.html).
2. Încarcă arhiva ZIP, apoi creează și publică un joc care selectează harta 16 Outposts - 16 Tribes.
3. Selectează echipele participante și pornește boții după publicare, înainte de licitație.

Arhiva conține cele patru fișiere YAML și toate cele trei fișiere de geometrie la rădăcină. Acest README nu este inclus în arhiva de import. Cele patru hărți sunt comparate în [indexul hărților](../README.md).
