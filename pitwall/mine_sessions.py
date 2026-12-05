"""Mine lap-level timing + weather with FastF1.

- every 2026 race so far (team pace, tyre degradation, pit stops, weather)
- the upcoming circuit's past races (Abu Dhabi 2021-2025) for its climate
  and degradation baseline
- per-team fastest qualifying lap telemetry at the upcoming circuit (speed
  trace vs distance + corner markers) for the corner-by-corner view

Output: data/raw/sessions/<year>_<round>_<ident>_{laps,weather,results}.csv
"""
import os
import sys
import warnings

import pandas as pd

from config import CACHE, ROOT, SESSIONS_RAW, CURRENT_SEASON

warnings.filterwarnings("ignore")
sys.path.insert(0, str(ROOT))
try:                      # project's existing credential loader (optional)
    import _creds
    _creds.load()
except Exception:
    pass

import fastf1  # noqa: E402

fastf1.Cache.configure(cache_dir=str(CACHE))
fastf1.set_log_level("ERROR")

TD_COLS = ["LapTime", "Sector1Time", "Sector2Time", "Sector3Time",
           "PitInTime", "PitOutTime", "LapStartTime", "Time"]


def to_sec(df):
    df = df.copy()
    for c in df.columns:
        if pd.api.types.is_timedelta64_dtype(df[c]):
            df[c + "_sec"] = df[c].dt.total_seconds()
            df = df.drop(columns=c)
    return df.drop(columns=[c for c in ("LapStartDate", "DriverAhead") if c in df.columns])


def mine(year, rnd, ident="R", telemetry=False):
    tag = f"{year}_{rnd:02d}_{ident}"
    if (SESSIONS_RAW / f"{tag}_laps.csv").exists() and not telemetry:
        print(f"{tag}: cached", flush=True)
        return
    s = fastf1.get_session(year, rnd, ident)
    s.load(laps=True, telemetry=telemetry, weather=True, messages=False)
    meta = dict(Year=year, Round=rnd, Session=ident, EventName=s.event["EventName"])
    laps = to_sec(s.laps)
    for k, v in meta.items():
        laps[k] = v
    laps.to_csv(SESSIONS_RAW / f"{tag}_laps.csv", index=False)
    w = to_sec(s.weather_data)
    for k, v in meta.items():
        w[k] = v
    w.to_csv(SESSIONS_RAW / f"{tag}_weather.csv", index=False)
    r = to_sec(s.results)
    for k, v in meta.items():
        r[k] = v
    r.to_csv(SESSIONS_RAW / f"{tag}_results.csv", index=False)
    print(f"{tag} {meta['EventName']}: {len(laps)} laps, {len(w)} weather rows", flush=True)

    if telemetry:
        rows = []
        for team, tl in s.laps.groupby("Team"):
            fl = tl.pick_fastest()
            if fl is None or pd.isna(fl["LapTime"]):
                continue
            tel = fl.get_car_data().add_distance()
            tel = tel[["Time", "Distance", "Speed", "Throttle", "Brake", "nGear", "RPM"]].copy()
            tel["Time"] = tel["Time"].dt.total_seconds()
            tel["Team"], tel["Driver"] = team, fl["Driver"]
            tel["LapTime_sec"] = fl["LapTime"].total_seconds()
            rows.append(tel)
        pd.concat(rows).assign(**meta).to_csv(SESSIONS_RAW / f"{tag}_telemetry.csv", index=False)
        ci = s.get_circuit_info()
        if ci is not None:
            ci.corners.assign(**meta).to_csv(SESSIONS_RAW / f"{tag}_corners.csv", index=False)
        print(f"{tag}: telemetry for {len(rows)} teams", flush=True)


def main():
    sched = fastf1.get_event_schedule(CURRENT_SEASON, include_testing=False)
    sched.to_csv(SESSIONS_RAW / f"schedule_{CURRENT_SEASON}.csv", index=False)
    done = sched[pd.to_datetime(sched["EventDate"]) < pd.Timestamp.now()]
    jobs = [(CURRENT_SEASON, int(r), "R", False) for r in done["RoundNumber"]]
    # full previous season: gives every circuit a lap-level fingerprint
    prev = fastf1.get_event_schedule(CURRENT_SEASON - 1, include_testing=False)
    jobs += [(CURRENT_SEASON - 1, int(r), "R", False) for r in prev["RoundNumber"]]
    # upcoming circuit history (Abu Dhabi is the season finale every year)
    for y in range(2021, CURRENT_SEASON):
        ys = fastf1.get_event_schedule(y, include_testing=False)
        ad = ys[ys["Location"].str.contains("Yas", na=False)]
        if len(ad):
            rnd = int(ad["RoundNumber"].iloc[0])
            jobs.append((y, rnd, "R", False))
            if y == CURRENT_SEASON - 1:
                jobs.append((y, rnd, "Q", True))
    for job in jobs:
        try:
            mine(*job)
        except Exception as e:
            print(f"{job} FAILED: {type(e).__name__}: {str(e)[:200]}", flush=True)
    print("=== SESSION MINING COMPLETE ===", flush=True)


if __name__ == "__main__":
    main()
