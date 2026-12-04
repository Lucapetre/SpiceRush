# Hărți de comparație — 16 outpost-uri

Cele patru arhive de mai jos se importă individual în server. Fiecare are 16 outpost-uri și include geometria pentru afișarea în browser.

| Arhivă | Triburi | Populație per trib | Outpost-uri exclusive / comune |
|---|---:|---:|---:|
| [one-tribe-sixteen-outposts.zip](one-tribe-sixteen-outposts.zip) | 1 | 3200 | 16 / 0 |
| [four-tribes-sixteen-outposts.zip](four-tribes-sixteen-outposts.zip) | 4 | 800 | 8 / 8 |
| [eight-tribes-sixteen-outposts.zip](eight-tribes-sixteen-outposts.zip) | 8 | 400 | 8 / 8 |
| [sixteen-tribes-sixteen-outposts.zip](sixteen-tribes-sixteen-outposts.zip) | 16 | 200 | 16 / 0 |

## Parametri comuni

Toate hărțile au 3.200 de locuitori, rafturi de 400 și trei foraje cu câte 600 unități/tick, la prețurile 18, 20 și 22 (PRODUCE/STANDARD). Pentru comparații între boți, folosește aceleași setări de joc pe toate hărțile.

Harta cu un singur trib concentrează toată cererea în aceeași zonă. Variantele cu 4 și 8 triburi au câte 8 outpost-uri comune, pentru testarea hub-urilor și a controlului duopolurilor. Harta cu 16 triburi are câte un outpost per trib, iar cercurile teritoriilor sunt complet disjuncte.

Sursele sunt în directoarele cu aceleași nume ca arhivele. Apartenențele YAML și cele JSON coincid exact. Numele au prefixele T01, T04, T08 și T16 pentru a evita coliziunile între cele patru hărți.

## Import și pornire

1. Pornește serverul manual și deschide [Map Management](http://localhost:8080/admin/maps.html).
2. Încarcă fiecare ZIP dorit. Arhivele nu includ subdirectoare sau README-uri.
3. Creează un joc în [Game Management](http://localhost:8080/admin/game-management.html), selectează harta și echipele, apoi publică-l.
4. Pornește boții și apoi licitația. Cu limita de 2 outpost-uri, 16 outpost-uri permit cel mult 8 echipe să își completeze limita. Cu cei 6 boți Alpha–Zeta pot rămâne 4 outpost-uri neadjudecate; serverul închide licitația când toți cei 6 participanți au câte 2.

Datele importate în profilul local în memorie se pierd la repornirea serverului; arhivele rămân disponibile pentru reimport.

Harta anterioară cu 3 triburi și 5 outpost-uri este disponibilă în [three-tribes-five-outposts/](three-tribes-five-outposts/).
