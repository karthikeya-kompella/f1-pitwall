import os
import warnings
import pandas as pd
import numpy as np
import fastf1

warnings.filterwarnings("ignore")

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, "f1cache")
DATA = os.path.join(BASE, "data")
os.makedirs(CACHE, exist_ok=True)
os.makedirs(DATA, exist_ok=True)
fastf1.Cache.configure(cache_dir=CACHE)

LOG = []


def log(msg):
    LOG.append(msg)
    print(msg, flush=True)


def load_session(year, rnd, ident, laps=False):
    s = fastf1.get_session(year, rnd, ident)
    s.load(laps=laps, telemetry=False, weather=False, messages=False)
    return s


def laps_to_seconds(laps):
    df = laps.copy()
    for c in ["LapTime", "Sector1Time", "Sector2Time", "Sector3Time",
              "PitInTime", "PitOutTime", "LapStartTime"]:
        if c in df.columns:
            df[c + "_sec"] = df[c].dt.total_seconds()
    # drop raw timedelta columns to keep CSV clean
    for c in ["LapTime", "Sector1Time", "Sector2Time", "Sector3Time",
              "PitInTime", "PitOutTime", "LapStartTime", "Time",
              "LapStartDate", "SessionTime", "DriverAhead"]:
        if c in df.columns:
            df = df.drop(columns=[c])
    return df


def find_round(sched, *substrings):
    for _, row in sched.iterrows():
        blob = " ".join(str(row.get(k, "")) for k in ["Country", "Location", "OfficialEventName"])
        if all(s in blob for s in substrings):
            return int(row["RoundNumber"])
    return None


# ---------------------------------------------------------------------------
# 2026 season: results + qualifying (rounds 1-21)
# ---------------------------------------------------------------------------
log("Fetching 2026 season schedule...")
sched2026 = fastf1.get_event_schedule(2026, include_testing=False)
sched2026.to_csv(os.path.join(DATA, "season_schedule_2026.csv"), index=False)

race_rows = []
quali_rows = []
for rnd in range(1, 22):
    try:
        rs = load_session(2026, rnd, "R", laps=False)
        r = rs.results.copy()
        r["RoundNumber"] = rnd
        r["EventName"] = rs.event["EventName"]
        race_rows.append(r)

        qs = load_session(2026, rnd, "Q", laps=False)
        q = qs.results.copy()
        q["RoundNumber"] = rnd
        q["EventName"] = qs.event["EventName"]
        quali_rows.append(q)
        log(f"  R{rnd:02d} {rs.event['EventName']}: race {len(r)} drivers, quali {len(q)} drivers")
    except Exception as e:
        log(f"  R{rnd:02d} FAILED: {type(e).__name__}: {str(e)[:120]}")

race_all = pd.concat(race_rows, ignore_index=True)
quali_all = pd.concat(quali_rows, ignore_index=True)
race_all.to_csv(os.path.join(DATA, "season_race_results_2026.csv"), index=False)
quali_all.to_csv(os.path.join(DATA, "season_quali_results_2026.csv"), index=False)
log(f"Saved season results: race {race_all.shape}, quali {quali_all.shape}")

# ---------------------------------------------------------------------------
# Historical Qatar GP laps (2021, 2023, 2024)
# ---------------------------------------------------------------------------
for year in [2021, 2023, 2024]:
    try:
        sched = fastf1.get_event_schedule(year, include_testing=False)
        rnd = find_round(sched, "Lusail")
        if rnd is None:
            rnd = find_round(sched, "Qatar")
        if rnd is None:
            log(f"{year} Qatar: not found in schedule")
            continue
        rs = load_session(year, rnd, "R", laps=True)
        laps = laps_to_seconds(rs.laps)
        laps.to_csv(os.path.join(DATA, f"qatar_{year}_laps.csv"), index=False)
        rs.results.to_csv(os.path.join(DATA, f"qatar_{year}_results.csv"), index=False)
        log(f"{year} Qatar (R{rnd}): {len(laps)} laps saved; {len(rs.results)} drivers")
    except Exception as e:
        log(f"{year} Qatar FAILED: {type(e).__name__}: {str(e)[:120]}")

# ---------------------------------------------------------------------------
# Recent 2026 races with full laps (for current pit-stop loss + pace validation)
# ---------------------------------------------------------------------------
for rnd in [21, 20, 19]:
    try:
        rs = load_session(2026, rnd, "R", laps=True)
        laps = laps_to_seconds(rs.laps)
        laps.to_csv(os.path.join(DATA, f"recent_2026_r{rnd}_laps.csv"), index=False)
        log(f"2026 R{rnd} {rs.event['EventName']}: {len(laps)} laps saved")
    except Exception as e:
        log(f"2026 R{rnd} laps FAILED: {type(e).__name__}: {str(e)[:120]}")

log("=== FETCH COMPLETE ===")
with open(os.path.join(DATA, "fetch_log.txt"), "w") as f:
    f.write("\n".join(LOG))
