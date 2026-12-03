import os
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")

pd.set_option("display.max_columns", None)
pd.set_option("display.width", 300)

# laps files
for f in ["qatar_2021_laps.csv", "qatar_2023_laps.csv", "qatar_2024_laps.csv",
          "recent_2026_r21_laps.csv", "recent_2026_r20_laps.csv", "recent_2026_r19_laps.csv"]:
    p = os.path.join(DATA, f)
    if not os.path.exists(p):
        print(f"\n== {f}: MISSING ==")
        continue
    df = pd.read_csv(p)
    print(f"\n== {f} == shape={df.shape}")
    print("columns:", list(df.columns))
    print("Compound:", sorted(df["Compound"].dropna().unique()) if "Compound" in df else "n/a")
    print("TrackStatus:", sorted(df["TrackStatus"].dropna().unique()) if "TrackStatus" in df else "n/a")
    if "PitInTime_sec" in df:
        print("pit-ins (PitInTime notna):", df["PitInTime_sec"].notna().sum(),
              " pit-outs (PitOutTime notna):", df["PitOutTime_sec"].notna().sum())
    if "LapTime_sec" in df:
        print("LapTime_sec range:", round(df["LapTime_sec"].min(),2), "-", round(df["LapTime_sec"].max(),2))

# season results statuses + time format
r = pd.read_csv(os.path.join(DATA, "season_race_results_2026.csv"))
print("\n== season results Status counts ==")
print(r["Status"].value_counts(dropna=False).to_string())
print("\nSample of non-Finished rows:")
print(r[r["Status"] != "Finished"][["DriverId","Status","Position","Time","Laps","Points"]].head(12).to_string())
print("\nUnique drivers:", r["DriverId"].nunique())
print(r.groupby("TeamName")["DriverId"].nunique().sort_values(ascending=False).to_string())
