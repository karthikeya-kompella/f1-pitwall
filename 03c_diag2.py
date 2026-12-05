import os
import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")


def clean(df):
    q = df.copy()
    q["ts"] = q["TrackStatus"].astype(str)
    med = q["LapTime_sec"].median()
    m = ((q["LapNumber"] > 1) & q["PitInTime_sec"].isna() & q["PitOutTime_sec"].isna()
         & (q["ts"] == "1") & (q["LapTime_sec"] >= med * 0.88) & (q["LapTime_sec"] <= med * 1.12)
         & q["TyreLife"].notna())
    c = q[m].copy()
    c["dm"] = c.groupby("DriverNumber")["LapTime_sec"].transform(lambda s: s - s.median())
    return c


def pit_times(df):
    q = df.copy()
    stop_times = []
    for dn, grp in q.groupby("DriverNumber"):
        grp = grp.sort_values("LapNumber")
        for _, inlap in grp[grp["PitInTime_sec"].notna()].iterrows():
            outlap = grp[(grp["LapNumber"] == inlap["LapNumber"] + 1) & grp["PitOutTime_sec"].notna()]
            if len(outlap):
                st = outlap.iloc[0]["PitOutTime_sec"] - inlap["PitInTime_sec"]
                if 8 < st < 45:
                    stop_times.append(st)
    return stop_times


# ---- pit loss cross-check across circuits ----
for f, lbl in [("qatar_2021_laps.csv", "Qatar 2021"), ("qatar_2023_laps.csv", "Qatar 2023"),
               ("qatar_2024_laps.csv", "Qatar 2024"), ("recent_2026_r21_laps.csv", "Las Vegas 2026"),
               ("recent_2026_r19_laps.csv", "Mexico 2026")]:
    q = pd.read_csv(os.path.join(DATA, f))
    st = pit_times(q)
    if st:
        print(f"{lbl}: n={len(st)} median={np.median(st):.2f} p25={np.percentile(st,25):.2f} p75={np.percentile(st,75):.2f}")
    else:
        print(f"{lbl}: no pit times")


# ---- tire deg: within-stint slope minus global trend ----
for year in [2024, 2023]:
    q = pd.read_csv(os.path.join(DATA, f"qatar_{year}_laps.csv"))
    c = clean(q)
    # global trend slope (dm vs LapNumber)
    A = np.vstack([c["LapNumber"], np.ones(len(c))]).T
    trend, _ = np.linalg.lstsq(A, c["dm"], rcond=None)[0]
    print(f"\n== Qatar {year}: global trend slope = {trend:.4f} s/lap (n={len(c)})")

    # within-stint slope (dm vs TyreLife), per compound, exclude warm-up (TyreLife>=3)
    slopes = {"SOFT": [], "MEDIUM": [], "HARD": []}
    for (dn, stint), grp in c.groupby(["DriverNumber", "Stint"]):
        g = grp[grp["TyreLife"] >= 3].sort_values("TyreLife")
        if len(g) < 4:
            continue
        comp = g["Compound"].mode()
        if len(comp) == 0:
            continue
        comp = comp.iloc[0]
        if comp not in slopes:
            continue
        B = np.vstack([g["TyreLife"], np.ones(len(g))]).T
        s, _ = np.linalg.lstsq(B, g["dm"], rcond=None)[0]
        slopes[comp].append(s)
    for comp in ["SOFT", "MEDIUM", "HARD"]:
        v = slopes[comp]
        if v:
            med_slope = np.median(v)
            deg = med_slope - trend
            print(f"   {comp:6s}: n_stints={len(v):2d} within-slope={med_slope:.4f}  deg={deg:.4f} s/lap")
        else:
            print(f"   {comp:6s}: no data")
