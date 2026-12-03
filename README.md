# PitWall — F1 team principal dashboard (Power BI)

Pick a team and see its whole story: 75 years of lineage history, 2026 form, where
the lap time goes, how the car reacts to heat and rain, what the next race looks like
under five scenarios, and which strategy to run, with probabilities rather than opinions.

```
python pitwall/run_all.py            # mine -> warehouse -> analytics -> outlook -> Power BI project
python pitwall/run_all.py --skip-mining   # rebuild from cached data only
```
Then open **`powerbi/PitWall.pbip`** in Power BI Desktop and press **Refresh**.
The project reads the CSVs in `powerbi/data/` through the `DataFolder` parameter. If you move
the folder, change the parameter under *Transform data → Edit parameters*.

## Pipeline

| Step | File | What it does |
|---|---|---|
| Mine history | `pitwall/mine_history.py` | Jolpica (Ergast) API, 1950 → today: races, results, sprints, standings, 2026 qualifying. Cached per request; past seasons never re-download. |
| Mine sessions | `pitwall/mine_sessions.py` | FastF1: every lap of every 2025–26 race with tyres, sectors, speed traps and weather, plus the next circuit's history and last year's quali telemetry. |
| Warehouse | `pitwall/build_warehouse.py` | Everything into one DuckDB file (`data/pitwall.duckdb`). Re-running replaces tables, so row counts stay stable. |
| Analytics + mining | `pitwall/analytics.py` | Lineage history, 2026 KPIs, tyre degradation with confidence intervals, pit-lane times, circuit k-means clusters, each team's response to temperature, rain and circuit type, grid → finish transition matrix, corner-by-corner time loss. |
| Outlook | `pitwall/outlook.py` | Next race: expected weather from the circuit's history, strategy Monte Carlo (mean / P10 / P90), undercut probability curve, 20,000-race simulation × 5 scenarios, constructors' final-position odds, a written brief per team. |
| Power BI | `pitwall/build_pbip.py` | Writes the PBIP project (TMDL model: 42 tables, 48 relationships, 119 DAX measures; PBIR report: 11 pages). Checks every visual's field references and every relationship's key types, and the report JSON validates against Microsoft's published schemas. |
| Browser preview | `pitwall/build_preview.py` | Writes `powerbi/preview/data.js` for `powerbi/preview/team_overview.html`, a clickable browser mock-up of all 11 pages (serve the folder with `python -m http.server 8765 --directory powerbi/preview`). |

## Dashboard pages

1. **Team Overview** — constructors' position, points, wins, podiums, poles, finish rate, gap to the cars ahead and behind, cumulative-points race, points per weekend, teammate head-to-head.
2. **Team History** — titles, wins, podiums by season, championship position by year, regulation eras, best circuits. Follows lineage (e.g. Toleman → Benetton → Renault → Lotus F1 → Alpine).
3. **Pace & Tyres** — qualifying vs race-pace gap per race, every team's quali/race map, degradation per compound with 95 % CI against the field, pit-lane performance.
4. **Conditions & Track Fit** — pace change per +10 °C, wet vs dry, strength by circuit cluster, every team's condition profile.
5. **Next Race Outlook** — expected air/track temp, rain and safety-car chance, pit loss, how much grid position matters; expected points, win/podium probabilities by scenario; the written brief; driver Monte Carlo; the team's record at this circuit.
6. **Strategy Room** — strategy table with pit windows, outcome spread, two risk profiles (best average vs safest worst case), undercut curve.
7. **Championship** — standings, who is still mathematically alive, final-position probability matrix.
8. **Data Mining Lab** — grid-slot → outcome probabilities by era, circuit fingerprints, titles by lineage.
9. **Where The Lap Time Goes** — corner-by-corner loss to the fastest team at the next circuit, speed traces.
10. **Method & Limits**.

## Stage gates (checked by the code)

- Corner-zone losses sum to the official lap gap within 0.2 s (printed by `analytics.py`). Each trace is pinned to its official lap time, so the corner split, not the total, is the real output.
- Re-ingest leaves row counts unchanged (the warehouse replaces tables).
- Championship points reconcile with the official standings (race + sprint).

## Limitations — stated honestly

**Not in any public source:** tyre temperature and pressure, fuel load, brake pressure, ERS
deployment, set-up. Degradation is *inferred* from fuel-corrected lap-time decay, never measured.
Fuel effect is an *assumed* 0.055 s/lap.

**Data quality:** telemetry is ~4 Hz. Before 2026, "poles" use grid P1 as a proxy, so grid
penalties can move them. Weather is session-level averages. The FastF1 laps cover 2025–26 plus
the next circuit's history; deeper history is results-level only.

**Models:** degradation is linear (no tyre cliff, no track evolution). Strategy assumptions:
a stop under the safety car costs 50 %, and maximum stint lengths are S22/M32/H45. Circuit clusters come
from k = 4 k-means on z-scored fingerprints, so treat the labels as descriptions, not ground truth.
Temperature and wet sensitivities come from about 20 races per team: they are directional. The race
simulation's overtaking difficulty is calibrated so its grid-to-finish correlation matches the
circuit's 2014+ history.

**We claim** a working system that decomposes lap time, quantifies degradation, simulates
strategy with explicit uncertainty and explains itself from data it can point at.
**We do not claim** accuracy comparable to a real F1 team, or the ability to predict a race result.

Data: Jolpica F1 API (community successor to Ergast) and FastF1. This is an educational project,
not affiliated with Formula 1 or the FIA.

## Live timing and private deployment (all free)

`pitwall/live/` adds a login-protected web server around the dashboard:

| File | What it does |
|---|---|
| `feed.py` | Connects to F1's live-timing feed (the one the official app uses) with a **free formula1.com account**: no F1 TV needed. Also replays any finished session from F1's archive, for testing and demos. |
| `model.py` | Turns raw timing into pit-wall numbers every update: positions, gaps, tyres and tyre age, stint life, live points, where each car would rejoin if it boxed now (cheaper under SC/VSC), undercut chance on the car ahead, and the championship as it would stand if the race ended now. |
| `server.py` | FastAPI server: login page (bcrypt password hash, signed 12-hour cookie, lock-out after 5 wrong attempts), the dashboard, `/api/live`. Starts the live feed 10 minutes before every session and stops it after. About 1 h and 6 h after qualifying, sprints and races it reruns `run_all.py` (mining is incremental), and open pages reload with the new data. |
| `hashpw.py` | Makes the password hash. |

### Run it on your PC

1. Make your login: `python pitwall/live/hashpw.py` and copy the printed hash.
2. Create `.pitwall.env` in the project folder (it is gitignored):
   ```
   PITWALL_USER=<your username>
   PITWALL_PASSWORD_HASH=<the hash>
   PITWALL_SECRET=<any long random string>
   ```
   The F1 account is read from `.f1creds.env` as before.
3. `python pitwall/live/server.py`, then open http://127.0.0.1:8770 and sign in. The **Live** tab shows the session when one is running; otherwise it offers "Replay last race".

### Deploy free on Hugging Face Spaces (private)

1. Create a free account at huggingface.co, then **New Space**: SDK **Docker**, hardware **CPU basic (free)**, visibility **Private**.
2. In the Space's **Settings → Variables and secrets**, add these as **secrets**: `PITWALL_USER`, `PITWALL_PASSWORD_HASH`, `PITWALL_SECRET`, `F1_USERNAME`, `F1_PASSWORD`.
3. Upload to the Space: `Dockerfile`, `requirements.txt`, `.dockerignore`, `pitwall/`, `powerbi/data/`, `powerbi/preview/`, and `data/` (the mined cache, so refreshes stay incremental). Do **not** upload `.f1creds.env`, `_creds.py` or `.pitwall.env`. Add this header at the top of the Space's README.md:
   ```
   ---
   title: PitWall
   sdk: docker
   app_port: 7860
   ---
   ```
4. The Space builds and starts. Open it and sign in with your PitWall login. A private Space also requires your Hugging Face login, so there are two locks.

Free-tier limits: the Space sleeps after about 48 hours with no visits, and the live feed only runs while it is awake, so open it once before a race weekend. Its disk resets on restart (the image's data is restored; post-session refreshes are redone at the next session).

Alternative: run the server on your own PC during race weekends and share it with a free Cloudflare Tunnel (`cloudflared tunnel --url http://127.0.0.1:8770`).

**Data and image rights:** F1's live timing, driver photos and car images belong to Formula 1. Keep the deployment private (as set up here); do not publish it.
