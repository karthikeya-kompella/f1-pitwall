"""One command to refresh everything:  python pitwall/run_all.py [--skip-mining]

mine (cached, resumable) -> warehouse -> analytics -> outlook -> Power BI project.
After it finishes, open powerbi/PitWall.pbip and press Refresh.
"""
import runpy
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

steps = ["mine_history", "mine_sessions"] if "--skip-mining" not in sys.argv else []
steps += ["build_warehouse", "analytics", "outlook", "build_pbip", "build_preview"]

for s in steps:
    t = time.time()
    print(f"\n=== {s} ===", flush=True)
    runpy.run_path(str(HERE / f"{s}.py"), run_name="__main__")
    print(f"--- {s} done in {time.time() - t:.0f}s", flush=True)
