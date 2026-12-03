"""Mine the full F1 history (1950 -> current) from the Jolpica (Ergast) API.

Every response is cached to data/raw/jolpica/, so re-running only fetches
what is missing. Jolpica allows ~500 requests/hour, so we pace at 7.5 s.
"""
import json
import sys
import time

import requests

from config import JOLPICA_RAW, FIRST_SEASON, CURRENT_SEASON

BASE = "https://api.jolpi.ca/ergast/f1"
PACE_S = 7.5
_last = [0.0]


def get(path, offset=0, limit=100):
    key = path.strip("/").replace("/", "_") + f"_{offset}.json"
    f = JOLPICA_RAW / key
    # past seasons never change; the current season is refreshed after 6 h
    stale = str(CURRENT_SEASON) in key and f.exists() and time.time() - f.stat().st_mtime > 6 * 3600
    if f.exists() and not stale:
        return json.loads(f.read_text(encoding="utf-8"))
    for attempt in range(40):
        wait = PACE_S - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            r = requests.get(f"{BASE}/{path}.json",
                             params={"limit": limit, "offset": offset}, timeout=30)
        except requests.RequestException as e:
            print(f"  net error ({type(e).__name__}); retry {attempt + 1}/40", flush=True)
            time.sleep(min(30 + attempt * 10, 120))
            continue
        if r.status_code == 429:
            print("  429 rate-limited; sleeping 120 s", flush=True)
            time.sleep(120)
            continue
        r.raise_for_status()
        data = r.json()["MRData"]
        f.write_text(json.dumps(data), encoding="utf-8")
        return data
    raise RuntimeError(f"failed {path} offset {offset}")


def get_all(path):
    """Fetch every page of an endpoint; returns list of page payloads."""
    first = get(path, 0)
    pages = [first]
    total = int(first["total"])
    off = 100
    while off < total:
        pages.append(get(path, off))
        off += 100
    return pages


def main():
    seasons = range(FIRST_SEASON, CURRENT_SEASON + 1)
    print("circuits", flush=True)
    get_all("circuits")
    for y in seasons:
        print(f"season {y}", flush=True)
        get_all(f"{y}/races")
        get_all(f"{y}/results")
        if y >= 1958:
            get_all(f"{y}/constructorstandings")
        get_all(f"{y}/driverstandings")
        if y >= 2021:
            get_all(f"{y}/sprint")
        if y >= 2011 and y >= CURRENT_SEASON:
            get_all(f"{y}/qualifying")
    print("=== HISTORY MINING COMPLETE ===", flush=True)


if __name__ == "__main__":
    sys.exit(main())
