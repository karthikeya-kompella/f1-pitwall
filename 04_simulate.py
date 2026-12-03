import os
import json
import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "output")
os.makedirs(OUT, exist_ok=True)

rng = np.random.default_rng(20261126)

# ---------------------------------------------------------------------------
# calibrated circuit model for 2026 Qatar (Lusail), informed by 2021/23/24 data
# ---------------------------------------------------------------------------
N_LAPS = 57
BASE_LAP = 86.5            # s, representative clean race lap (2024 median ~86.7)
TIRE_OFFSET = {"HARD": 0.0, "MEDIUM": -0.4, "SOFT": -0.9}   # base pace offset vs hard
TIRE_DEG = {"HARD": 0.02, "MEDIUM": 0.05, "SOFT": 0.10}      # s per lap of tyre age
WARMUP = [0.5, 0.2]        # extra time on laps 1,2 of a stint (cold tyres)
PIT_LOSS = 29.0            # s per stop (Lusail long pit lane; 2023/24 median ~28.7)
FUEL_PER_LAP = 0.045       # s/lap fuel gain (for fastest lap estimate)
SOFT_ADVANTAGE = 0.5       # fresh soft vs medium, for fastest lap
SC_PROB = 0.60             # probability of >=1 safety car
SC_LAPS = 5                # neutralized laps under SC
SIGMA_TOTAL = 1.5          # total-race-time noise std (s), per-driver

circuit = {
    "circuit": "Lusail International Circuit",
    "grand_prix": "Qatar Grand Prix 2026",
    "laps": N_LAPS,
    "base_lap_time": BASE_LAP,
    "tire_offset": TIRE_OFFSET,
    "tire_deg_per_lap": TIRE_DEG,
    "warmup_lap_penalty": WARMUP,
    "pit_loss": PIT_LOSS,
    "fuel_effect_per_lap": FUEL_PER_LAP,
    "soft_advantage": SOFT_ADVANTAGE,
    "sc_probability": SC_PROB,
    "sc_laps": SC_LAPS,
    "note": "Calibrated from FastF1 data (Qatar 2021/23/24 + 2026 season). Lusail pit loss ~29s strongly favours a 1-stop.",
}
with open(os.path.join(OUT, "circuit_model.json"), "w") as f:
    json.dump(circuit, f, indent=2)

# ---------------------------------------------------------------------------
# strategy candidates + optimal stint split
# ---------------------------------------------------------------------------
STRATEGIES = [
    ("1-stop M->H", ["MEDIUM", "HARD"]),
    ("1-stop S->H", ["SOFT", "HARD"]),
    ("1-stop H->M", ["HARD", "MEDIUM"]),
    ("1-stop H->S", ["HARD", "SOFT"]),
    ("1-stop S->M", ["SOFT", "MEDIUM"]),
    ("1-stop M->S", ["MEDIUM", "SOFT"]),
    ("2-stop S->M->S", ["SOFT", "MEDIUM", "SOFT"]),
    ("2-stop M->M->S", ["MEDIUM", "MEDIUM", "SOFT"]),
    ("2-stop M->H->S", ["MEDIUM", "HARD", "SOFT"]),
    ("2-stop S->H->M", ["SOFT", "HARD", "MEDIUM"]),
    ("2-stop H->M->S", ["HARD", "MEDIUM", "SOFT"]),
    ("2-stop S->M->H", ["SOFT", "MEDIUM", "HARD"]),
    ("3-stop S->M->S->M", ["SOFT", "MEDIUM", "SOFT", "MEDIUM"]),
]


def stint_total(compound, n):
    if n <= 0:
        return 0.0
    t = n * TIRE_OFFSET[compound] + TIRE_DEG[compound] * n * (n - 1) / 2.0
    if n >= 1:
        t += WARMUP[0]
    if n >= 2:
        t += WARMUP[1]
    return t


def race_total(compounds, split):
    t = sum(stint_total(c, n) for c, n in zip(compounds, split))
    t += (len(compounds) - 1) * PIT_LOSS
    return t


def optimize(compounds):
    """grid-search optimal stint split -> (best_total_overhead, best_split)."""
    k = len(compounds)
    best_t, best_split = np.inf, None
    if k == 2:
        for l1 in range(3, N_LAPS - 2):
            t = race_total(compounds, [l1, N_LAPS - l1])
            if t < best_t:
                best_t, best_split = t, [l1, N_LAPS - l1]
    elif k == 3:
        for l1 in range(3, N_LAPS - 5):
            for l2 in range(3, N_LAPS - l1 - 2):
                l3 = N_LAPS - l1 - l2
                if l3 < 3:
                    continue
                t = race_total(compounds, [l1, l2, l3])
                if t < best_t:
                    best_t, best_split = t, [l1, l2, l3]
    elif k == 4:
        for l1 in range(3, N_LAPS - 9):
            for l2 in range(3, N_LAPS - l1 - 6):
                for l3 in range(3, N_LAPS - l1 - l2 - 3):
                    l4 = N_LAPS - l1 - l2 - l3
                    if l4 < 3:
                        continue
                    t = race_total(compounds, [l1, l2, l3, l4])
                    if t < best_t:
                        best_t, best_split = t, [l1, l2, l3, l4]
    return best_t, best_split


rows = []
for name, comps in STRATEGIES:
    t, split = optimize(comps)
    rows.append({"strategy": name, "compounds": "-".join(comps), "n_stops": len(comps) - 1,
                 "overhead_s": round(t, 2), "pit_laps": ",".join(map(str, split))})

strat_df = pd.DataFrame(rows)
best_overall = strat_df["overhead_s"].min()
strat_df["delta_vs_best_s"] = (strat_df["overhead_s"] - best_overall).round(2)
strat_df = strat_df.sort_values("overhead_s").reset_index(drop=True)
strat_df.to_csv(os.path.join(OUT, "strategy_analysis.csv"), index=False)

print("=== STRATEGY ANALYSIS (57-lap Qatar 2026) ===")
print(strat_df.to_string(index=False))

# ---------------------------------------------------------------------------
# load driver form
# ---------------------------------------------------------------------------
form = pd.read_csv(os.path.join(OUT, "form.csv"))
form["base_pace"] = BASE_LAP * (1.0 + form["pace_frac"])
best_pace = form["base_pace"].min()

# fastest lap prediction (low fuel, race end)
fuel_gain = FUEL_PER_LAP * N_LAPS
form["fastest_lap_potential"] = form["base_pace"] - fuel_gain
fl_time = form["fastest_lap_potential"].min()
# setter probability: faster cars far more likely in clean air at the front
form["fl_weight"] = np.exp(-(form["base_pace"] - best_pace) / 0.15)
form["fastest_lap_prob"] = form["fl_weight"] / form["fl_weight"].sum()

print("\nPredicted fastest lap time: %.3f s" % fl_time)
print("Most likely fastest-lap setter: top 5")
print(form.sort_values("fastest_lap_prob", ascending=False)[
      ["Abbreviation", "Team", "base_pace", "fastest_lap_prob"]].head(5).to_string(index=False))

# ---------------------------------------------------------------------------
# Monte Carlo race simulation
# ---------------------------------------------------------------------------
N_SIM = 20000
drivers = form["DriverNumber"].values
base_pace = form["base_pace"].values
dnf_rate = np.clip(form["dnf_rate"].values, 0.0, 0.9)
n = len(drivers)

best_strategy_name = strat_df.iloc[0]["strategy"]
best_overhead = strat_df.iloc[0]["overhead_s"]

# draw DNF and total-time noise for all sims
dnf = rng.random((N_SIM, n)) < dnf_rate[None, :]
sc = rng.random(N_SIM) < SC_PROB
noise_scale = SIGMA_TOTAL * (1.0 + 0.5 * sc[:, None])   # SC adds chaos
times = base_pace[None, :] * N_LAPS + best_overhead + rng.normal(0, 1, (N_SIM, n)) * noise_scale

times[dnf] = np.nan
order = np.argsort(times, axis=1)
rank = np.empty_like(order)
for i in range(N_SIM):
    rank[i, order[i]] = np.arange(1, n + 1)
rank = np.where(np.isnan(times), np.nan, rank)

POINTS = np.array([25, 18, 15, 12, 10, 8, 6, 4, 2, 1])
points_matrix = np.zeros((N_SIM, n))
for i in range(N_SIM):
    for p, pts in enumerate(POINTS):
        if p < n:
            drv = order[i, p]
            if not np.isnan(rank[i, drv]):
                points_matrix[i, drv] = pts

form["win_prob"] = (rank == 1).sum(axis=0) / N_SIM
form["podium_prob"] = (rank <= 3).sum(axis=0) / N_SIM
form["top10_prob"] = (rank <= 10).sum(axis=0) / N_SIM
form["points_exp"] = points_matrix.mean(axis=0)
form["mean_finish"] = np.nanmean(rank, axis=0)
form["dnf_prob"] = dnf_rate

# order by predicted grid (qualifying)
form = form.sort_values("quali_gap").reset_index(drop=True)
form["pred_grid"] = range(1, n + 1)

cols_out = ["pred_grid", "DriverNumber", "Abbreviation", "FullName", "Team",
            "quali_gap", "base_pace", "win_prob", "podium_prob", "top10_prob",
            "points_exp", "mean_finish", "dnf_prob", "fastest_lap_prob",
            "recommended_strategy", "pit_laps"]
form["recommended_strategy"] = best_strategy_name
form["pit_laps"] = strat_df.iloc[0]["pit_laps"]
form[cols_out].to_csv(os.path.join(OUT, "driver_race_prediction.csv"), index=False)

# fastest lap table
fl = form[["Abbreviation", "FullName", "Team", "base_pace", "fastest_lap_potential",
           "fastest_lap_prob"]].sort_values("fastest_lap_prob", ascending=False)
fl.to_csv(os.path.join(OUT, "fastest_lap_prediction.csv"), index=False)

print("\n=== RACE PREDICTION (top 12 by predicted grid) ===")
print(form[["pred_grid", "Abbreviation", "Team", "win_prob", "podium_prob",
            "points_exp", "mean_finish"]].head(12).round(3).to_string(index=False))

# save a compact sim summary for the dashboard (winning driver counts)
win_counts = pd.Series(order[:, 0]).value_counts().sort_index()
win_df = pd.DataFrame({"DriverNumber": win_counts.index, "sim_wins": win_counts.values})
win_df = win_df.merge(form[["DriverNumber", "Abbreviation", "Team"]], on="DriverNumber")
win_df = win_df.sort_values("sim_wins", ascending=False)
win_df.to_csv(os.path.join(OUT, "sim_win_counts.csv"), index=False)

print("\n=== DONE 04_simulate ===")
