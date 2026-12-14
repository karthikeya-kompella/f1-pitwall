# PitWall — F1 Team Principal Dashboard

An end-to-end Formula 1 analytics system: it mines 75 years of race history and
every lap of the 2025–26 seasons, builds a DuckDB warehouse, runs statistics,
data mining and Monte Carlo simulation, and generates an **11-page Power BI
dashboard** — plus a login-protected **live timing server** for race weekends.

Pick a team and see its whole story: lineage history, current form, where the
lap time goes, how the car reacts to heat and rain, what the next race looks like
under five scenarios, and which strategy to run — with probabilities, not opinions.

---

## Highlights

- **Data engineering** — incremental mining of the Jolpica (Ergast) API and FastF1 into one DuckDB warehouse
- **Statistics** — tyre degradation with 95 % confidence intervals, fuel-corrected lap times, sensitivity to temperature and rain
- **Data mining** — k-means circuit clusters, grid → finish transition matrices, corner-by-corner time loss
- **Simulation** — strategy Monte Carlo (mean / P10 / P90), undercut probability, 20,000-race simulation × 5 scenarios, championship odds
- **Prediction** — race-winner model with walk-forward testing on every 2026 race and a frozen pre-race prediction log
- **BI** — Power BI project generated in code: 42 tables, 48 relationships, 119 DAX measures, 11 pages, validated against Microsoft's schemas
- **Real-time** — live-timing feed, in-race predictions every lap, secure login, free private deployment

## Architecture

```
Jolpica API (1950 → today) ─┐
FastF1 (2025–26 laps,       ├─► mine_*.py ─► DuckDB warehouse ─► analytics.py ─► outlook.py ─► predict.py
 tyres, weather, telemetry) ┘    (cached,      (data/pitwall.duckdb)  KPIs, degradation,  weather, strategy,  winner model,
                                 incremental)                          clusters, transitions Monte Carlo        walk-forward
                                                                                    │
                                                        build_pbip.py ◄─────────────┘
                                                            │
                                    Power BI project (powerbi/PitWall.pbip) + browser preview
                                                            │
F1 live timing ─► live/feed.py ─► live/model.py ─► live/server.py (FastAPI, login, /api/live)
```

Run the whole batch pipeline with one command:

```bash
python pitwall/run_all.py                 # mine → warehouse → analytics → outlook → prediction → Power BI
python pitwall/run_all.py --skip-mining   # rebuild from cached data only
```

## Pipeline

| Step | File | What it does |
|---|---|---|
| Mine history | `pitwall/mine_history.py` | Races, results, sprints, standings and 2026 qualifying from 1950 to today. Cached per request; past seasons never re-download. |
| Mine sessions | `pitwall/mine_sessions.py` | Every lap of every 2025–26 race with tyres, sectors, speed traps and weather, plus the next circuit's history and last year's qualifying telemetry. |
| Warehouse | `pitwall/build_warehouse.py` | Loads everything into `data/pitwall.duckdb`; re-running replaces tables, so row counts stay stable. |
| Analytics | `pitwall/analytics.py` | Lineage history, 2026 KPIs, tyre degradation with CIs, pit-lane times, circuit k-means clusters, temperature/rain/circuit-type response, grid → finish transitions, corner-by-corner time loss. |
| Outlook | `pitwall/outlook.py` | Next race: expected weather, strategy Monte Carlo, undercut curve, 20,000-race simulation × 5 scenarios, constructors' final-position odds, a written brief per team. |
| Prediction | `pitwall/predict.py` | Trains and tests the race-winner model on every 2026 race, predicts the next race and keeps an honest prediction log. |
| Power BI | `pitwall/build_pbip.py` | Writes the PBIP project (TMDL model + PBIR report) and checks every field reference and relationship key type. |
| Preview | `pitwall/build_preview.py` | Data for a clickable browser mock-up of all pages (`powerbi/preview/`). |

## Dashboard Pages

1. **Team Overview** — position, points, wins, podiums, poles, finish rate, gaps, points race, teammate head-to-head
2. **Team History** — titles, wins and championship position by season, regulation eras, best circuits; follows team lineage (e.g. Toleman → Benetton → Renault → Lotus F1 → Alpine)
3. **Pace & Tyres** — qualifying vs race pace, degradation per compound with 95 % CI, pit-lane performance
4. **Conditions & Track Fit** — pace change per +10 °C, wet vs dry, strength by circuit cluster
5. **Next Race Outlook** — expected conditions, safety-car chance, expected points and win/podium probabilities by scenario, written brief
6. **Strategy Room** — strategies with pit windows, outcome spread, best-average vs safest-worst-case, undercut curve
7. **Championship** — standings, who can still win, final-position probability matrix
8. **Data Mining Lab** — grid-slot → outcome probabilities by era, circuit fingerprints, titles by lineage
9. **Where the Lap Time Goes** — corner-by-corner loss to the fastest team, speed traces
10. **Method & Limits**

## Validation Built Into the Code

- Corner-zone losses sum to the official lap gap within 0.2 s
- Re-ingesting data leaves row counts unchanged
- Championship points reconcile with the official standings (race + sprint)
- Race-winner model evaluated walk-forward, using only data available before each race

## Tech Stack

| Area | Technology |
|---|---|
| Language | Python 3.11 |
| Data sources | Jolpica F1 API (successor to Ergast), FastF1 |
| Warehouse | DuckDB |
| Analysis & ML | pandas, NumPy, SciPy, scikit-learn |
| BI | Power BI (PBIP: TMDL semantic model, PBIR report, DAX) |
| Live server | FastAPI, Uvicorn, SignalR client, bcrypt, signed cookies |
| Deployment | Docker, Hugging Face Spaces (private), Cloudflare Tunnel |

## Getting Started

```bash
git clone https://github.com/karthikeya-kompella/f1-pitwall.git
cd f1-pitwall
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python pitwall/run_all.py
```

Then open **`powerbi/PitWall.pbip`** in Power BI Desktop and click **Refresh**.
The model reads the CSVs in `powerbi/data/` through the `DataFolder` parameter
(*Transform data → Edit parameters* if you move the folder).

Browser preview without Power BI:

```bash
python -m http.server 8765 --directory powerbi/preview
```

## Live Timing Server

`pitwall/live/` wraps the dashboard in a private web app for race weekends.

| File | Role |
|---|---|
| `feed.py` | Connects to F1's live-timing feed with a free formula1.com account; can replay any finished session for demos |
| `model.py` | Turns raw timing into pit-wall numbers: gaps, tyres and tyre age, live points, rejoin position if a car pits now (cheaper under SC/VSC), undercut chance, live championship |
| `inrace.py` | Pre-race prediction plus a fresh prediction every lap |
| `server.py` | FastAPI app: login (bcrypt hash, signed 12-hour cookie, lock-out after 5 failed attempts), dashboard, `/api/live`; starts the feed 10 minutes before each session and refreshes the pipeline after it |
| `hashpw.py` | Generates the password hash |

**Run locally**

1. `python pitwall/live/hashpw.py` and copy the hash
2. Create `.pitwall.env` (git-ignored):
   ```
   PITWALL_USER=<username>
   PITWALL_PASSWORD_HASH=<hash>
   PITWALL_SECRET=<long random string>
   ```
   The F1 account is read from `.f1creds.env`.
3. `python pitwall/live/server.py` and open http://127.0.0.1:8770

**Deploy privately for free (Hugging Face Spaces)**

1. Create a **Docker** Space on **CPU basic (free)** with visibility **Private**
2. Add secrets: `PITWALL_USER`, `PITWALL_PASSWORD_HASH`, `PITWALL_SECRET`, `F1_USERNAME`, `F1_PASSWORD`
3. Upload `Dockerfile`, `requirements.txt`, `.dockerignore`, `pitwall/`, `powerbi/data/`,
   `powerbi/preview/` and `data/` — never the credential files — and add this header to the Space README:
   ```
   ---
   title: PitWall
   sdk: docker
   app_port: 7860
   ---
   ```

Free Spaces sleep after about 48 hours without visits, so open it before a race
weekend. Alternative: run the server locally and share it with
`cloudflared tunnel --url http://127.0.0.1:8770`.

## Limitations

- **Not in any public source:** tyre temperature and pressure, fuel load, brake
  pressure, ERS deployment, set-up. Degradation is *inferred* from fuel-corrected
  lap times; the fuel effect is an assumed 0.055 s/lap.
- **Data:** telemetry is about 4 Hz; before 2026, "poles" use grid P1 as a proxy;
  weather is session-level; lap-level data covers 2025–26 (older seasons are
  results-level).
- **Models:** linear degradation (no tyre cliff or track evolution); assumed stint
  limits (S22 / M32 / H45) and a 50 % cheaper stop under the safety car; circuit
  clusters (k = 4) are descriptive; weather sensitivities come from about 20 races
  per team and are directional; the race simulation's overtaking difficulty is
  calibrated to each circuit's 2014+ grid-to-finish correlation.

PitWall decomposes lap time, quantifies degradation, simulates strategy with
explicit uncertainty and explains itself from data it can point to. It does not
claim the accuracy of a real F1 team or the ability to predict race results reliably.

## Learning Course

`course/` contains a 14-session course (one notebook each) that walks through
the whole project — from pandas and REST APIs to DuckDB, statistics, k-means,
Monte Carlo, predictive modelling, Power BI, real-time systems and deployment.

## Project Structure

```
├── pitwall/              pipeline: mining, warehouse, analytics, outlook, prediction, Power BI
│   └── live/             live timing, in-race model, secure server
├── powerbi/              PitWall.pbip project, data/ CSVs, preview/
├── course/               14-session learning course
├── 01_fetch.py … 04_simulate.py, PitWall_*.ipynb   original race-prediction prototype
├── output/               prototype outputs
├── Dockerfile, requirements.txt
```

## Data and Rights

Data from the Jolpica F1 API and FastF1. Formula 1 live timing, images and marks
belong to Formula 1 — keep live deployments private. Educational project, not
affiliated with Formula 1 or the FIA.

## Author

**Karthikeya Kompella** — [GitHub](https://github.com/karthikeya-kompella) ·
[LinkedIn](https://www.linkedin.com/in/karthikeyakompella/)
