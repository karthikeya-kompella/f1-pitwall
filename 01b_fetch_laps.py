import os
import warnings
import pandas as pd
import numpy as np

warnings.filterwarnings("ignore")

import _creds
_creds.load()  # sets F1_USERNAME / F1_PASSWORD before FastF1 signs in

import fastf1

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, "f1cache")
DATA = os.path.join(BASE, "data")
os.makedirs(CACHE, exist_ok=True)
os.makedirs(DATA, exist_ok=True)
fastf1.Cache.configure(cache_dir=CACHE)


def log(msg):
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


# --- Qatar 2023 + 2024 laps (modern-era circuit model) ---------------------
for year in [2023, 2024]:
    try:
        sched = fastf1.get_event_schedule(year, include_testing=False)
        rnd = find_round(sched, "Lusail") or find_round(sched, "Qatar")
        rs = load_session(year, rnd, "R", laps=True)
        laps = laps_to_seconds(rs.laps)
        laps.to_csv(os.path.join(DATA, f"qatar_{year}_laps.csv"), index=False)
        rs.results.to_csv(os.path.join(DATA, f"qatar_{year}_results.csv"), index=False)
        log(f"{year} Qatar (R{rnd}): {len(laps)} laps saved; {len(rs.results)} drivers")
    except Exception as e:
        log(f"{year} Qatar FAILED: {type(e).__name__}: {str(e)[:200]}")

# --- recent 2026 races with laps (current pit timing + pace cross-check) ---
for rnd in [21, 20, 19]:
    try:
        rs = load_session(2026, rnd, "R", laps=True)
        laps = laps_to_seconds(rs.laps)
        laps.to_csv(os.path.join(DATA, f"recent_2026_r{rnd}_laps.csv"), index=False)
        rs.results.to_csv(os.path.join(DATA, f"recent_2026_r{rnd}_results.csv"), index=False)
        log(f"2026 R{rnd} {rs.event['EventName']}: {len(laps)} laps saved")
    except Exception as e:
        log(f"2026 R{rnd} laps FAILED: {type(e).__name__}: {str(e)[:200]}")

# --- patch Hungary 2026 (R11) race results ---------------------------------
try:
    rs = load_session(2026, 11, "R", laps=False)
    r = rs.results.copy()
    r["RoundNumber"] = 11
    r["EventName"] = rs.event["EventName"]
    p = os.path.join(DATA, "season_race_results_2026.csv")
    old = pd.read_csv(p)
    old = old[old["RoundNumber"] != 11]
    merged = pd.concat([old, r], ignore_index=True)
    merged.to_csv(p, index=False)
    log(f"Hungary R11 race results patched: {len(r)} drivers; total rows now {len(merged)}")
except Exception as e:
    log(f"Hungary R11 patch FAILED: {type(e).__name__}: {str(e)[:200]}")

log("=== REFETCH COMPLETE ===")
