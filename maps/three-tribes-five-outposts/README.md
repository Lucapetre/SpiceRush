# Trei triburi, cinci outposturi

Harta importabila este [three-tribes-five-outposts.zip](../three-tribes-five-outposts.zip).
Teritoriile sunt dispuse de la vest la est: Duna, Oaza, Stanca. Exista doua
intersectii intre perechi de triburi; nu exista intersectie tripla.

| Marcaj | Outpost | Triburi deservite |
|---|---|---|
| 1 | Outpost Duna | Doar Tribul Dunei |
| 2 | Outpost Oaza | Doar Tribul Oazei |
| 3 | Outpost Stanca | Doar Tribul Stancii |
| 4 | Pasajul Duna-Oaza | Tribul Dunei + Tribul Oazei |
| 5 | Pasajul Oaza-Stanca | Tribul Oazei + Tribul Stancii |

Fiecare trib are 300 de locuitori. Fiecare outpost are capacitatea 400.
Cele trei foraje pot fi folosite de orice echipa, indiferent de numele lor;
livreaza fiecare 500 de unitati/tick, la preturile 18, 20 si 22.
Toate livreaza `PRODUCE/STANDARD`, conform catalogului jocului.

Apartenenta folosita de simulare este definita explicit in [zones.yaml](zones.yaml).
Coordonatele si razele din [zones-geo.json](zones-geo.json) si
[stores-geo.json](stores-geo.json) respecta exact aceeasi apartenenta.

## Import si pornire

1. Porneste serverul cu profilul `local`.
2. Deschide [Maps](http://localhost:8080/admin/maps.html), autentifica-te cu
   `changeme-local` si incarca arhiva ZIP.
3. Termina sau anuleaza jocul activ, daca exista.
4. In [Game Management](http://localhost:8080/admin/game-management.html), creeaza
   un joc nou, selecteaza harta **Three Tribes - Five Outposts** si echipele,
   apoi publica jocul.
5. Porneste botii dupa publicare, conecteaza jucatorii sau spectatorul in
   [Player Console](http://localhost:8080/player/index.html), apoi porneste licitatia.

Arhiva include toate cele trei fisiere de geometrie, deci harta este vizibila
in browser. Datele incarcate se pierd la repornirea serverului local in memorie;
arhiva poate fi importata din nou.

Pentru a reface arhiva dupa modificarea surselor, din acest director:

```sh
zip -j ../three-tribes-five-outposts.zip map.yaml stores.yaml zones.yaml suppliers.yaml outline.json stores-geo.json zones-geo.json
```
