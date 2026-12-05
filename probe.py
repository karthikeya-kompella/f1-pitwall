import os
import pandas as pd
import fastf1

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, "f1cache")
os.makedirs(CACHE, exist_ok=True)
fastf1.Cache.configure(cache_dir=CACHE)

pd.set_option("display.max_columns", None)
pd.set_option("display.width", 250)
pd.set_option("display.max_rows", 200)

print("fastf1", fastf1.__version__)

sched = fastf1.get_event_schedule(2026, include_testing=False)
cols = ["RoundNumber", "Country", "Location", "OfficialEventName", "EventDate", "EventName", "EventFormat"]
print("=== 2026 events ===")
print(sched[cols].to_string())
