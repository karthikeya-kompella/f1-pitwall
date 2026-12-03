import os
import json
import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(BASE, "output")
os.makedirs(OUT, exist_ok=True)

pd.set_option("display.width", 250)
pd.set_option("display.max_columns", None)

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def load_laps(fname):
    df = pd.read_csv(os.path.join(DATA, fname))
    df["ts"] = df["TrackStatus"].astype(str)
    return df

def ts_has(df, flag):
    return df["ts"].str.contains(flag, regex=False)

def clean_mask(laps, ref_lo, ref_hi):
    m = (
        (laps["LapNumber"] > 1)
        & laps["PitInTime_sec"].isna()
        & laps["PitOutTime_sec"].isna()
        & (laps["ts"] == "1")
        & (laps["LapTime_sec"] >= ref_lo)
        & (laps["LapTime_sec"] <= ref_hi)
    )
    if "IsAccurate" in laps.columns:
        m = m & (laps["IsAccurate"] == True)
    return m

# ---------------------------------------------------------------------------
# 1. current 2026 grid (from Las Vegas R21)
# ---------------------------------------------------------------------------
r21 = pd.read_csv(os.path.join(DATA, "recent_2026_r21_results.csv"))
grid = r21[["DriverNumber", "DriverId", "Abbreviation", "FullName", "TeamName"]].copy()
grid = grid.drop_duplicates("DriverNumber")

# normalize team names
TEAM_MAP = {
    "Red Bull Racing": "Red Bull", "Red Bull": "Red Bull",
    "Alpine F1 Team": "Alpine", "Alpine": "Alpine",
    "Cadillac F1 Team": "Cadillac", "Cadillac": "Cadillac",
    "Racing Bulls": "Racing Bulls", "RB F1 Team": "Racing Bulls",
    "Haas F1 Team": "Haas", "Haas": "Haas",
    "Aston Martin": "Aston Martin", "Aston Martin F1 Team": "Aston Martin",
}
grid["Team"] = grid["TeamName"].map(TEAM_MAP).fillna(grid["TeamName"])
grid = grid.sort_values("DriverNumber").reset_index(drop=True)
print("CURRENT GRID (%d drivers):" % len(grid))
print(grid.to_string(index=False))

# ---------------------------------------------------------------------------
# 2. qualifying pace (gap to pole) from season quali results
# ---------------------------------------------------------------------------
quali = pd.read_csv(os.path.join(DATA, "season_quali_results_2026.csv"))
for c in ["Q1", "Q2", "Q3"]:
    quali[c + "_sec"] = pd.to_timedelta(quali[c], errors="coerce").dt.total_seconds()

# best time for each driver in each quali session
quali["best"] = quali[["Q3_sec", "Q2_sec", "Q1_sec"]].min(axis=1)
# pole = min best per round
pole = quali.groupby("RoundNumber")["best"].min().rename("pole")
quali = quali.merge(pole, on="RoundNumber")
quali["gap_pole"] = quali["best"] - quali["pole"]

# last N quali appearances, median gap
quali = quali.sort_values("RoundNumber")
quali_gap = (
    quali.dropna(subset=["gap_pole"])
    .groupby("DriverNumber")
    .apply(lambda g: g.sort_values("RoundNumber").tail(8)["gap_pole"].median(), include_groups=False)
    .rename("quali_gap")
)
grid = grid.merge(quali_gap, left_on="DriverNumber", right_index=True, how="left")

# ---------------------------------------------------------------------------
# 3. race pace (fractional delta) from recent dry races R19 (Mexico), R21 (Vegas)
# ---------------------------------------------------------------------------
pace_rows = []
for f, name in [("recent_2026_r21_laps.csv", "Las Vegas"), ("recent_2026_r19_laps.csv", "Mexico")]:
    laps = load_laps(f)
    med = laps["LapTime_sec"].median()
    cm = clean_mask(laps, med * 0.9, med * 1.1)
    clean = laps[cm]
    # per-driver median clean
    dmed = clean.groupby("DriverNumber")["LapTime_sec"].median()
    sess_med = dmed.median()
    frac = (dmed / sess_med) - 1.0
    pace_rows.append(frac.rename(name))
pace = pd.concat(pace_rows, axis=1)
pace["pace_frac"] = pace.mean(axis=1)
grid = grid.merge(pace[["pace_frac"]], left_on="DriverNumber", right_index=True, how="left")

# ---------------------------------------------------------------------------
# 4. DNF rate + points + standings from season results
# ---------------------------------------------------------------------------
res = pd.read_csv(os.path.join(DATA, "season_race_results_2026.csv"))
res["dnf"] = res["Status"].isin(["Retired", "Did not start"]).astype(int)
dnf = res.groupby("DriverNumber")["dnf"].mean().rename("dnf_rate")
grid = grid.merge(dnf, left_on="DriverNumber", right_index=True, how="left")

pts = res.groupby("DriverNumber")["Points"].sum().rename("points_total")
grid = grid.merge(pts, left_on="DriverNumber", right_index=True, how="left")

# season mean finishing position (classified only)
fin = res.copy()
fin["fin_pos"] = pd.to_numeric(fin["ClassifiedPosition"], errors="coerce")
fin = fin[fin["fin_pos"].notna()]
finpos = fin.groupby("DriverNumber")["fin_pos"].mean().rename("mean_finish")
grid = grid.merge(finpos, left_on="DriverNumber", right_index=True, how="left")

# ---------------------------------------------------------------------------
# 5. Qatar circuit model from 2023 + 2024 (modern cars), cross-check 2021
# ---------------------------------------------------------------------------
circuit = {}
all_q = []
for y in [2023, 2024]:
    l = load_laps(f"qatar_{y}_laps.csv")
    l["year"] = y
    all_q.append(l)
q = pd.concat(all_q, ignore_index=True)

base_lap = q[q["LapTime_sec"].between(80, 95)]["LapTime_sec"].median()
circuit["laps"] = 57
circuit["base_lap_time"] = round(float(base_lap), 3)

# --- tire degradation (per compound) + fuel effect via least squares ---
med_q = q["LapTime_sec"].median()
cm = clean_mask(q, med_q * 0.88, med_q * 1.12)
clean = q[cm].copy()
# demean per driver to isolate tire + fuel
clean["dm"] = clean.groupby("DriverNumber")["LapTime_sec"].transform(lambda s: s - s.median())
clean = clean[(clean["dm"].abs() < 3.0)]
clean = clean[clean["Compound"].isin(["SOFT", "MEDIUM", "HARD"])]
clean = clean[clean["TyreLife"].notna()]
print(f"clean laps for tire regression: {len(clean)}")

X = np.column_stack([
    (clean["Compound"] == "SOFT").astype(float) * clean["TyreLife"],
    (clean["Compound"] == "MEDIUM").astype(float) * clean["TyreLife"],
    (clean["Compound"] == "HARD").astype(float) * clean["TyreLife"],
    clean["LapNumber"].astype(float),
])
y = clean["dm"].values
coef, *_ = np.linalg.lstsq(X, y, rcond=None)
deg = {"SOFT": float(coef[0]), "MEDIUM": float(coef[1]), "HARD": float(coef[2])}
fuel = float(coef[3])
circuit["tire_deg_per_lap"] = {k: round(v, 4) for k, v in deg.items()}
circuit["fuel_effect_per_lap"] = round(fuel, 4)

# --- pit stop loss ---
pit_losses = []
for (dn, stint), grp in q.groupby(["DriverNumber", "Stint"]):
    ins = grp[grp["PitInTime_sec"].notna()]
    outs = grp[grp["PitOutTime_sec"].notna()]
    if len(ins) == 0 or len(outs) == 0:
        continue
    inlap = ins.iloc[0]
    outlap = outs.iloc[-1]
    ref = q[(q["DriverNumber"] == dn)]["LapTime_sec"].median()
    if np.isnan(inlap["LapTime_sec"]) or np.isnan(outlap["LapTime_sec"]):
        continue
    stop_time = outlap["PitOutTime_sec"] - inlap["PitInTime_sec"]
    loss = stop_time + (inlap["LapTime_sec"] + outlap["LapTime_sec"] - 2 * ref)
    if 5 < loss < 45:
        pit_losses.append(loss)
circuit["pit_loss"] = round(float(np.median(pit_losses)), 2)
circuit["pit_loss_n"] = int(len(pit_losses))

# --- safety car / VSC probability ---
sc_laps = q[ts_has(q, "4") | ts_has(q, "5")]
circuit["sc_lap_share"] = round(float(len(sc_laps) / len(q)), 3)
circuit["n_hist_races"] = 2  # 2023 + 2024

# --- observed strategy distribution (1/2/3 stops) from 2023+2024 ---
stops = q.groupby(["year", "DriverNumber"])["Stint"].nunique().reset_index()
stops["stops"] = stops["Stint"] - 1
strat_dist = stops["stops"].value_counts().sort_index().to_dict()
circuit["observed_stops_dist"] = {int(k): int(v) for k, v in strat_dist.items()}

# --- fastest lap + pole context from historical Qatar ---
for y in [2021, 2023, 2024]:
    l = load_laps(f"qatar_{y}_laps.csv")
    fl = l["LapTime_sec"].min()
    circuit[f"fastest_lap_{y}"] = round(float(fl), 3)

with open(os.path.join(OUT, "circuit_model.json"), "w") as f:
    json.dump(circuit, f, indent=2)

# ---------------------------------------------------------------------------
# save form + grid
# ---------------------------------------------------------------------------
grid["pace_frac"] = grid["pace_frac"].fillna(0.0)
grid["quali_gap"] = grid["quali_gap"].fillna(grid["quali_gap"].median())
grid["dnf_rate"] = grid["dnf_rate"].fillna(grid["dnf_rate"].median())
grid["points_total"] = grid["points_total"].fillna(0.0)
grid["mean_finish"] = grid["mean_finish"].fillna(15.0)
# predicted grid order by quali gap
grid = grid.sort_values("quali_gap").reset_index(drop=True)
grid["pred_grid"] = range(1, len(grid) + 1)
grid.to_csv(os.path.join(OUT, "form.csv"), index=False)

print("\n=== CIRCUIT MODEL ===")
print(json.dumps(circuit, indent=2))
print("\n=== FORM (sorted by predicted grid) ===")
show = grid[["pred_grid", "DriverNumber", "Abbreviation", "Team", "quali_gap",
             "pace_frac", "dnf_rate", "points_total", "mean_finish"]]
print(show.to_string(index=False, float_format=lambda v: f"{v:.3f}"))
print("\n=== DONE 03_model ===")
