# Hărți de comparație

## Hartă pentru 20 de jucători — 40 de outpost-uri

[random-forty-outposts-seed-42.zip](random-forty-outposts-seed-42.zip) este o hartă importabilă pe server: **40 de outpost-uri, 10 triburi și 5 furnizori**, cu geometrie pentru browser. Are **20 de outpost-uri exclusive și 20 comune**, distribuite în **13 intersecții între câte două triburi**; fiecare intersecție conține cel puțin un outpost. Apartenențele economice sunt calculate din geometria cercurilor. Populațiile, rafturile și furnizorii păstrează valorile variantei inițiale cu seed-ul 42. Sursele editabile și scenariul echivalent pentru simulator sunt în [random-forty-outposts-seed-42/](random-forty-outposts-seed-42/).

Arhiva include un preset de 50 de tick-uri la 2.000 ms și limita de două outpost-uri per echipă. După import, selectează această hartă și toate cele 20 de echipe în Game Management, publică jocul și pornește licitația manual. Harta poate fi regenerată din rădăcina proiectului:

```sh
python3 playbot/export_random_map.py --seed 42 --tribes 10 --intersections
```

[Exportatorul](../playbot/export_random_map.py) poate genera și alte seed-uri și numere de triburi. `--intersections` construiește o geometrie cu suprapuneri, pornind de la parametrii economici ai scenariului; suportă 2–16 triburi. Fără acest flag, topologiile `clusters`, `crowded` și `isolated` păstrează cercuri disjuncte; ultima folosește implicit 40 de triburi. Geometria circulară este verificată să coincidă exact cu apartenențele economice. Varianta cu intersecții are un nume distinct la import, astfel încât meciurile deja jucate pe harta inițială să își păstreze datele.

## Hărți cu 16 outpost-uri

Cele patru arhive de mai jos se importă individual în server. Fiecare are 16 outpost-uri și include geometria pentru afișarea în browser.

| Arhivă | Triburi | Populație per trib | Outpost-uri exclusive / comune |
|---|---:|---:|---:|
| [one-tribe-sixteen-outposts.zip](one-tribe-sixteen-outposts.zip) | 1 | 3200 | 16 / 0 |
| [four-tribes-sixteen-outposts.zip](four-tribes-sixteen-outposts.zip) | 4 | 800 | 8 / 8 |
| [eight-tribes-sixteen-outposts.zip](eight-tribes-sixteen-outposts.zip) | 8 | 400 | 8 / 8 |
| [sixteen-tribes-sixteen-outposts.zip](sixteen-tribes-sixteen-outposts.zip) | 16 | 200 | 16 / 0 |

## Parametri comuni

Cele patru hărți cu 16 outpost-uri au 3.200 de locuitori, rafturi de 400 și trei foraje cu câte 600 unități/tick, la prețurile 18, 20 și 22 (PRODUCE/STANDARD). Pentru comparații între boți, folosește aceleași setări de joc pe toate hărțile.

Harta cu un singur trib concentrează toată cererea în aceeași zonă. Variantele cu 4 și 8 triburi au câte 8 outpost-uri comune, pentru testarea hub-urilor și a controlului duopolurilor. Harta cu 16 triburi are câte un outpost per trib, iar cercurile teritoriilor sunt complet disjuncte.

Sursele sunt în directoarele cu aceleași nume ca arhivele. Apartenențele YAML și cele JSON coincid exact. Numele au prefixele T01, T04, T08 și T16 pentru a evita coliziunile între cele patru hărți.

## Import și pornire

1. Pornește serverul manual și deschide [Map Management](http://localhost:8080/admin/maps.html).
2. Încarcă fiecare ZIP dorit. Arhivele nu includ subdirectoare sau README-uri.
3. Creează un joc în [Game Management](http://localhost:8080/admin/game-management.html), selectează harta și echipele, apoi publică-l.
4. Pornește boții și apoi licitația. Cu limita de 2 outpost-uri, 16 outpost-uri permit cel mult 8 echipe să își completeze limita. Cu cei 6 boți Alpha–Zeta pot rămâne 4 outpost-uri neadjudecate; serverul închide licitația când toți cei 6 participanți au câte 2.

Datele importate în profilul local în memorie se pierd la repornirea serverului; arhivele rămân disponibile pentru reimport.

Harta anterioară cu 3 triburi și 5 outpost-uri este disponibilă în [three-tribes-five-outposts/](three-tribes-five-outposts/).
