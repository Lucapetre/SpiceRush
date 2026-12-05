# Server LAN SpiceRush (până la 10 vs 10 boți pe același WiFi)

Acest director conține scripturile necesare pentru a porni un server **SpiceRush** accesibil în rețeaua locală (WiFi/LAN) — **legat pe `0.0.0.0:<PORT>`, nu pe `localhost`** — astfel încât echipa noastră și o echipă adversă să își poată conecta boții în același meci (până la **10 boți per echipă**, **maxim 20 de boți** în total).

- [lan_server.py](file:///home/alex/Code/hack-2026/SpiceRush/lan-server/lan_server.py) — pornește `game-server` pe toate interfețele de rețea (`0.0.0.0`), încarcă harta cu 40 de outposturi, creează până la `10 + 10` echipe cu chei API unice, publică un meci cu licitație `SEQUENTIAL` (500 de tickuri implicit) și oferă control interactiv din terminal.
- [run_team_bots.py](file:///home/alex/Code/hack-2026/SpiceRush/lan-server/run_team_bots.py) — lansează până la 10 boți de pe PC-ul nostru (implicit `spicebot` cu modelul [final-sniper.json](file:///home/alex/Code/hack-2026/SpiceRush/pybot/models/final-sniper.json)) folosind fișierul de chei generat.

---

## Cerințe

1. **Ambele echipe sunt conectate la aceeași rețea WiFi** (sau LAN).
2. **Pe PC-ul host (cel care pornește serverul):**
   - Java 25 și Maven 3.9+ (`mvn` în `PATH`)
   - Python 3.10+ (scriptul serverului folosește doar biblioteca standard)
3. **Pe PC-ul care rulează `spicebot`:**
   - Python 3.10+ cu pachetul `requests` instalat (`pip install -r pybot/requirements.txt`).
4. **Pe PC-ul echipei adverse:** orice limbaj/bot capabil să facă cereri HTTP + SSE către `http://<IP_HOST>:<PORT>`.

---

## Pasul 1 — Hostul pornește serverul LAN

Din rădăcina repository-ului (`SpiceRush/`):

```bash
python3 lan-server/lan_server.py --port 8080 --team-a-bots 10 --team-b-bots 10
```

> Dacă portul `8080` este deja ocupat pe PC-ul host, folosește alt port, de exemplu `--port 8090`.
> Dacă ai deja dependențele Maven descărcate și vrei pornire fără acces la internet, adaugă `--offline`.

La pornire, scriptul:
1. Pornește `game-server` pe `--server.address=0.0.0.0` și `--server.port=<PORT>` (inclusiv actuatorul `/health` pe același port).
2. Încarcă harta implicită de competiție ([random-forty-outposts-seed-42.zip](file:///home/alex/Code/hack-2026/SpiceRush/maps/random-forty-outposts-seed-42.zip) — 40 de outposturi).
3. Creează chei unice pentru `OurTeam-01..10` și `RivalTeam-01..10`.
4. Salvează cheile în `lan-server/.state/` (director ignorat de Git):
   - `lan-server/.state/team-a-keys.json` — doar cheile echipei noastre;
   - `lan-server/.state/team-b-keys.json` — doar cheile echipei adverse (**fără** `adminSecret` și **fără** cheile noastre);
   - `lan-server/.state/host-info.json` — informații complete pentru host (`adminSecret`, ID-uri, loguri în `server.log`).
5. Inițializează și publică jocul în `LOBBY` cu licitație **exclusiv `SEQUENTIAL`**, **500 de tickuri**, `100,000` cash inițial per bot.

### Opțiuni CLI pentru `lan_server.py`

| Opțiune | Implicit | Descriere |
|---|---|---|
| `--bind` | `0.0.0.0` | Adresa pe care ascultă serverul (`0.0.0.0` = toate interfețele, inclusiv WiFi). |
| `--port` | `8080` | Portul TCP pe care ascultă serverul (`1024–65535`). |
| `--advertise-ip` | auto-detectat | IP-ul LAN afișat în fișierele JSON și banner (util dacă ai VPN/Docker/VirtualBox). |
| `--admin-secret` | generat aleator | Secretul pentru `/admin/*` (header `X-Admin-Secret`). |
| `--team-a-name` / `--team-b-name` | `OurTeam` / `RivalTeam` | Prefixele numelor de echipe din joc. |
| `--team-a-bots` / `--team-b-bots` | `10` / `10` | Numărul de locuri/chei generate per echipă (`1–10`, max `20` total). |
| `--playing-ticks` | `500` | Durata fazei `PLAYING` în tickuri. |
| `--tick-ms` | `2000` | Intervalul dintre tickuri (ms). `500 × 2000 ms ≈ 16.7 min` + licitația. |
| `--auction-seconds` | `10` | Durata unei runde de licitație secvențială (secunde). |
| `--starting-balance` | `100000` | Bugetul de start pentru fiecare bot. |
| `--map` | `maps/random-forty-outposts-seed-42.zip` | Arhiva ZIP a hărții (40 outposturi pentru 20 boți × 2 magazine). |
| `--auto-start` | oprit | Pornește automat licitația când toți boții așteptați sunt conectați. |
| `--verbose` | oprit | Afișează și logurile Spring Boot direct în consolă. |
| `--offline` | oprit | Trimite `-o` la `mvn` (folosește doar cache-ul local `~/.m2`). |

---

## Pasul 2 — Rețea WiFi și deschiderea portului (Firewall)

### 1. Verifică IP-ul LAN al hostului
`lan_server.py` încearcă să detecteze automat IP-ul WiFi și îl scrie în `LAN URL (bots)`. Dacă pe PC există interfețe virtuale (Docker, VPN, WSL), verifică manual IP-ul plăcii WiFi și pasează-l cu `--advertise-ip <IP>`:

- **Linux:** `ip -4 addr show` sau `hostname -I` (caută o adresă de forma `192.168.x.x` sau `10.x.x.x` pe interfața `wlan0` / `wlp...`).
- **macOS:** `ipconfig getifaddr en0`
- **Windows:** `ipconfig` (caută `IPv4 Address` sub adaptorul Wi-Fi).

### 2. Deschide portul în Firewall (pe PC-ul host)
Exemplu pentru portul `8080` (înlocuiește `8080` dacă folosești alt port):

- **Ubuntu / Debian (`ufw`):**
  ```bash
  sudo ufw allow 8080/tcp
  ```
- **Fedora / RHEL (`firewalld`):**
  ```bash
  sudo firewall-cmd --add-port=8080/tcp
  ```
- **Windows (PowerShell ca Administrator):**
  ```powershell
  New-NetFirewallRule -DisplayName "SpiceRush LAN 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
  ```
- **macOS:** la prima pornire a procesului `java`, acceptă conexiunile de rețea în fereastra popup (*Allow incoming network connections*).

### 3. Test rapid de conectivitate de pe PC-ul echipei adverse
Înainte să porniți boții, echipa adversă poate verifica dacă ajunge la server:

```bash
curl http://<IP_HOST>:<PORT>/health
```
Răspuns așteptat: `{"status":"UP"}` (sau status HTTP `200`).

> **Notă despre WiFi public / de campus / hackathon:** Unele rețele WiFi au activată opțiunea *AP Isolation / Client Isolation* (dispozitivele de pe același WiFi nu se pot conecta între ele). Dacă `curl http://<IP_HOST>:<PORT>/health` dă timeout chiar și cu firewall-ul deschis, faceți un **hotspot de pe telefon** și conectați ambele laptopuri la acel hotspot.

---

## Pasul 3 — Trimiterea cheilor către echipa adversă

1. Trimite echipei adverse **doar** fișierul:
   ```text
   lan-server/.state/team-b-keys.json
   ```
   (sau copiază-le URL-ul serverului și lista lor de 10 chei `RivalTeam-01` .. `RivalTeam-10` afișată în terminal).
2. **Nu trimite** `host-info.json` (conține `adminSecret`) și **nu trimite** `team-a-keys.json` (conține cheile noastre).
3. **Regulă critică — 1 bot = 1 API key unică:**
   Fiecare instanță de bot trebuie să folosească propria cheie din listă. Dacă doi boți se conectează cu aceeași cheie la `/stream` (SSE), serverul o închide automat pe prima conexiune.

---

## Pasul 4 — Conectarea boților noștri (până la 10 boți)

Într-un alt terminal pe PC-ul nostru (din rădăcina repository-ului):

```bash
python3 lan-server/run_team_bots.py --keys lan-server/.state/team-a-keys.json
```

Comanda pornește automat toți boții din `team-a-keys.json` (implicit 10 instanțe `spicebot` cu modelul [final-sniper.json](file:///home/alex/Code/hack-2026/SpiceRush/pybot/models/final-sniper.json) și licitație `SEQUENTIAL`).

Alte exemple utile:
```bash
# Pornește doar primii 5 boți
python3 lan-server/run_team_bots.py --keys lan-server/.state/team-a-keys.json --count 5

# Păstrează boții porniți între mai multe meciuri consecutive (când hostul rulează comanda `new`)
python3 lan-server/run_team_bots.py --keys lan-server/.state/team-a-keys.json --persist

# Folosește modelul alternativ final.json (fără auction sniping)
python3 lan-server/run_team_bots.py --keys lan-server/.state/team-a-keys.json --model pybot/models/final.json

# Salvează logurile fiecărui bot separat
python3 lan-server/run_team_bots.py --keys lan-server/.state/team-a-keys.json --log-dir lan-server/.state/bot-logs
```

Pentru un singur `spicebot` pornit manual:
```bash
cd pybot
python3 -m spicebot --model models/final-sniper.json --server http://<IP_HOST>:<PORT> --api-key <UNA_DIN_CHEILE_TEAM_A> --playing-ticks 500
```

---

## Pasul 5 — Conectarea boților echipei adverse (până la 10 boți)

Echipa adversă primește `team-b-keys.json`, care are această structură:

```json
{
  "server": "http://192.168.1.42:8080",
  "spectatorKey": "spectator00000000000000000000000",
  "teamGroup": "RivalTeam",
  "matchSettings": {
    "playingTicks": 500,
    "tickIntervalMs": 2000,
    "auctionRoundDurationSeconds": 10,
    "startingBalance": 100000,
    "auctionStrategy": "SEQUENTIAL",
    "maxStoresPerTeam": 2,
    "maxContractDurationFraction": 0.1
  },
  "teams": [
    { "id": 9, "name": "RivalTeam-01", "apiKey": "..." },
    ...
  ]
}
```

Detalii de integrare pentru boții lor:
- **Base URL:** valoarea din `"server"`, ex. `http://<IP_HOST>:<PORT>` (să **nu** folosească `localhost`!).
- **Autentificare:** header HTTP `X-Api-Key: <apiKey>` la toate cererile (nu trimiteți cheia ca parametru în URL, serverul respinge `?apiKey=...` cu HTTP `400`).
- **Parametrii jocului:**
  - `playingTicks`: `500`
  - `tickIntervalMs`: `2000`
  - `auctionStrategy`: `SEQUENTIAL` (un outpost pe rundă, `10` secunde / rundă)
  - `startingBalance`: `100000`
  - `maxStoresPerTeam`: `2`
  - `maxContractDurationFraction`: `0.1` (durata maximă a unui contract = `50` tickuri pentru jocuri de 500 de tickuri)
- **Endpoint-uri principale:**
  - `GET /teams/me` — identificare în `LOBBY` și detalii echipă
  - `GET /game/state` — faza curentă, tick, magazine, zone, setări licitație
  - `GET /game/map` — ID hartă și geometrie
  - `GET /suppliers` — lista furnizorilor
  - `GET /stream` — stream SSE cu evenimente (`auction`, `tick`, `zone-stats`, `market`, `contracts`, etc.)
  - `POST /auction/bid` — plasare ofertă (`{"roundId": ..., "amount": ...}`)
  - `POST /contracts` — semnare contract cu furnizor
  - `DELETE /contracts/{id}` — anulare contract
  - `PUT /stores/{id}/pricing` — setare preț magazin
  - `GET /leaderboard` — clasament curent

Test rapid cu `curl` pentru una dintre cheile lor:
```bash
curl http://<IP_HOST>:<PORT>/teams/me -H "X-Api-Key: <API_KEY_DIN_TEAM_B>"
```

Dacă folosesc tot un bot bazat pe scriptul din repo, fiecare din cei 10 boți ai lor trebuie pornit cu `--server http://<IP_HOST>:<PORT> --api-key <API_KEY_UNIC> --playing-ticks 500`.

---

## Pasul 6 — Pornirea meciului, spectatori și rejucare

### În terminalul hostului (`lan>`)
- `status` — arată câți boți din `OurTeam` și `RivalTeam` sunt conectați în `LOBBY` (plus cine lipsește).
- `start` — pornește licitația când toți boții sunt conectați (sau `start!` pentru a porni chiar dacă mai lipsesc boți).
- `results` — afișează clasamentul individual și rezumatul comparativ **OurTeam vs RivalTeam** (calificați, DNQ/DNS, cel mai bun scor, scor mediu).
- `new` — creează și publică un meci nou pe același server, **păstrând exact aceleași chei API** pentru ambele echipe! (Boții porniți cu `--persist` se reconectează automat; altfel trebuie reporniți).
- `cancel` — anulează meciul curent.
- `quit` — oprește serverul curat.

### În browser (Spectator și Admin)
- **Spectator (ambele echipe pot urmări live):**
  Deschideți `http://<IP_HOST>:<PORT>/player/index.html` și conectați-vă cu cheia de spectator:
  ```text
  spectator00000000000000000000000
  ```
- **Admin Lobby (doar hostul):**
  `http://<IP_HOST>:<PORT>/admin/lobby.html` (folosind `Admin Secret` afișat la pornirea serverului).

---

## Probleme frecvente (Troubleshooting)

- **Echipa adversă nu se poate conecta (`Connection timed out` / `Connection refused`):**
  - Verifică firewall-ul pe PC-ul host pentru portul configurat (`--port`).
  - Verifică dacă `--advertise-ip` corespunde cu IP-ul plăcii WiFi (nu un IP de Docker `172.17.x.x` sau VPN).
  - Verifică dacă WiFi-ul nu are *Client Isolation*; în caz afirmativ, folosiți un hotspot de telefon.
- **Portul `8080` este deja folosit:**
  - Pornește serverul pe alt port: `python3 lan-server/lan_server.py --port 8090`.
- **Serverul întoarce `HTTP 401 Invalid or missing API key`:**
  - Profilul `local` folosește baza de date H2 în memorie. Dacă ai repornit `lan_server.py`, s-au generat **chei noi** — retrimite noul `team-b-keys.json`.
- **Serverul întoarce `HTTP 429` la autentificare:**
  - Există o limită de `30` autentificări eșuate / minut / IP (`failed-authentication-per-ip-per-minute`). Dacă toate cererile vin de pe un singur IP cu o cheie greșită, așteaptă 1 minut sau verifică cheia trimisă în headerul `X-Api-Key`.
- **Boții apar `DNS` sau `DNQ`:**
  - Pornește toți boții *înainte* de a rula comanda `start`, și verifică cu `status` că sunt conectați (`connected`) în `LOBBY`.
  - Asigură-te că boții primesc `--playing-ticks 500` (fără el, `spicebot` presupune un joc de 50 de tickuri și subevaluează magazinele la licitație).
