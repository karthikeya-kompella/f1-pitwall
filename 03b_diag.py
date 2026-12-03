import os
import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")

pd.set_option("display.width", 250)
pd.set_option("display.max_columns", None)

for year in [2024, 2023]:
    f = f"qatar_{year}_laps.csv"
    q = pd.read_csv(os.path.join(DATA, f))
    q["ts"] = q["TrackStatus"].astype(str)
    med = q["LapTime_sec"].median()
    cm = ((q["LapNumber"] > 1) & q["PitInTime_sec"].isna() & q["PitOutTime_sec"].isna()
          & (q["ts"] == "1") & (q["LapTime_sec"] >= med * 0.88) & (q["LapTime_sec"] <= med * 1.12))
    c = q[cm].copy()
    c["dm"] = c.groupby("DriverNumber")["LapTime_sec"].transform(lambda s: s - s.median())
    c = c[c["TyreLife"].notna()]
    print(f"\n===== QATAR {year} =====")
    print("median lap:", round(med, 2), " clean laps:", len(c))

    # LapTime (dm) vs TyreLife buckets
    c["tl_bucket"] = pd.cut(c["TyreLife"], [0, 1, 2, 3, 5, 8, 12, 16, 20, 25, 40], right=False)
    print("mean dm by TyreLife bucket:")
    print(c.groupby("tl_bucket", observed=True)["dm"].agg(["count", "mean"]).round(3).to_string())

    # LapTime (dm) vs LapNumber buckets (track evolution / fuel)
    c["lap_bucket"] = pd.cut(c["LapNumber"], [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 58], right=False)
    print("mean dm by LapNumber bucket:")
    print(c.groupby("lap_bucket", observed=True)["dm"].agg(["count", "mean"]).round(3).to_string())

    # pit stop_time = PitOut - PitIn (pair inlap -> next outlap)
    stop_times = []
    for dn, grp in q.groupby("DriverNumber"):
        grp = grp.sort_values("LapNumber")
        inlaps = grp[grp["PitInTime_sec"].notna()]
        for _, inlap in inlaps.iterrows():
            outlap = grp[(grp["LapNumber"] == inlap["LapNumber"] + 1) & grp["PitOutTime_sec"].notna()]
            if len(outlap):
                st = outlap.iloc[0]["PitOutTime_sec"] - inlap["PitInTime_sec"]
                if 8 < st < 40:
                    stop_times.append(st)
    print(f"pit stop_time (PitOut-PitIn) n={len(stop_times)} median={np.median(stop_times):.2f} "
          f"p25={np.percentile(stop_times,25):.2f} p75={np.percentile(stop_times,75):.2f}")

    # stint lengths + compounds
    stints = q.groupby(["DriverNumber", "Stint"]).agg(
        n_laps=("LapNumber", "count"),
        compound=("Compound", lambda s: s.mode().iloc[0] if len(s.mode()) else "NA"),
    ).reset_index()
    print("stint length stats (by compound):")
    print(stints.groupby("compound")["n_laps"].agg(["count", "median", "mean"]).round(1).to_string())
