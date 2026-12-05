import os
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")

pd.set_option("display.max_columns", None)
pd.set_option("display.width", 300)

for f in ["season_race_results_2026.csv", "season_quali_results_2026.csv", "qatar_2021_laps.csv"]:
    p = os.path.join(DATA, f)
    if not os.path.exists(p):
        print(f"== {f}: MISSING ==")
        continue
    df = pd.read_csv(p)
    print(f"\n== {f} == shape={df.shape}")
    print("columns:", list(df.columns))
    print(df.head(3).to_string())
