"""Race prediction during the race: our pre-race call, and a fresh prediction every lap.

Pre-race: the prediction pitwall/predict.py froze before the race (data/predictions/<RaceKey>.csv).
If a race has no frozen file (races before logging started), the walk-forward prediction from
powerbi/data/fact_prediction.csv is used instead: also made only with data from before that race.

Every lap: simulate the rest of the race from where it stands now.
    finish time = gap to leader now
                + laps left * lap time * pace% / 100       pace = form, blended with this race's laps
                + pit stops still needed * pit loss          tyre age vs stint limit, two-compound rule;
                                                             stint limit learned from this race's finished stints
                + noise ~ N(0, sigma * sqrt(laps left / total laps))
    a future safety car (chance grows with laps left) bunches the gaps up;
    retirements drawn from each driver's DNF rate, scaled by laps left.
4,000 simulated finishes per lap -> win / podium / points chance and expected finishing position.
"""
import json
import logging
import math
import re
import threading
import time

import numpy as np
import pandas as pd

from config import PBI_DATA, DATA

log = logging.getLogger("pitwall.inrace")

N_SIM = 4000
SIGMA_FULL_RACE = 20.0      # s of race-day randomness over a full race distance
PIT_NOISE = 2.5             # s, spread of a pit stop's cost
SC_CHANCE_FULL_RACE = 0.5   # chance of at least one more safety car over a full race distance
SC_BUNCH = 0.3              # gaps keep 30% of their size after a safety-car restart
SC_NOW_BUNCH = {"4": 0.3}   # safety car out right now: gaps are already disappearing
MAX_STINT = {"SOFT": 22, "MEDIUM": 32, "HARD": 45, "INTERMEDIATE": 30, "WET": 40}
DRY = {"SOFT", "MEDIUM", "HARD"}
STINT_MARGIN = 5            # laps beyond the longest finished stint on a compound in this race
MIN_STINTS = 3              # finished stints on a compound before we trust this race's tyre life
OBS_LAPS = 8                # this race's own laps used for pace (median of the last 8 green laps)
FORM_RACES = 6
POINTS = np.array([25, 18, 15, 12, 10, 8, 6, 4, 2, 1] + [0] * 30)


def lap_s(v):
    m = re.match(r"^(\d+):(\d{2}\.\d+)$", str(v or "").strip())
    return int(m.group(1)) * 60 + float(m.group(2)) if m else None


def laps_down(gap):
    m = re.search(r"(\d+)\s*L", str(gap or ""), re.I)
    return int(m.group(1)) if m else None


# ------------------------------------------------------------------ pre-race
def pre_race(race_key):
    """Our prediction made before this race, or None. Keyed by driver code."""
    if race_key is None:
        return None
    f = DATA / "predictions" / f"{race_key}.csv"
    if f.exists():
        p, source = pd.read_csv(f), "frozen before the race"
        made = str(p["MadeAtUtc"].iloc[0]) + " UTC" if "MadeAtUtc" in p else ""
    else:
        fp = PBI_DATA / "fact_prediction.csv"
        if not fp.exists():
            return None
        p = pd.read_csv(fp)
        p = p[p["RaceKey"] == race_key]
        if p.empty:
            return None
        source, made = "walk-forward: made only with races before this one", ""
    # predicted order: win chance, then podium chance, then expected finish - so P1 is our predicted winner
    p = p.sort_values(["WinProb", "PodiumProb", "ExpFinish"], ascending=[False, False, True]).copy()
    p["PredPos"] = range(1, len(p) + 1)
    drivers = {r.DriverCode: dict(win=float(r.WinProb), podium=float(r.PodiumProb), expPos=float(r.ExpFinish),
                                  predPos=int(r.PredPos), grid=int(r.Grid) if pd.notna(r.Grid) else None)
               for r in p.itertuples()}
    w = p.sort_values("WinProb", ascending=False)
    return dict(source=source, made=made, drivers=drivers,
                winner=dict(code=w["DriverCode"].iloc[0], prob=float(w["WinProb"].iloc[0])),
                podium=list(p["DriverCode"].head(3)))


def form(dr, race_key):
    """Pace gap % and DNF rate per driver from the races before race_key (same idea as predict.form)."""
    if dr is None or not len(dr):
        return {}, {}, 0.15
    prior = dr[dr["RaceKey"] < race_key]
    keys = sorted(prior["RaceKey"].unique())[-FORM_RACES:]
    p = prior[prior["RaceKey"].isin(keys)].copy()
    p["w"] = p["RaceKey"].map({k: i + 1 for i, k in enumerate(keys)})
    pace = {}
    for code, g in p.dropna(subset=["DriverPaceGapPct"]).groupby("DriverCode"):
        pace[code] = float(np.average(g["DriverPaceGapPct"], weights=g["w"]))
    dnf_codes = {"R", "N", "D", "E", "W", "F"}
    field = prior["FinishText"].isin(dnf_codes).mean() if len(prior) else 0.15
    rate = prior.assign(d=prior["FinishText"].isin(dnf_codes)).groupby("DriverCode")["d"].mean()
    dnf = {k: float(min(max(0.5 * v + 0.5 * field, 0.02), 0.25)) for k, v in rate.items()}
    return pace, dnf, float(field)


# ------------------------------------------------------------------ in-race
class InRace:
    """Prediction history for one race session. predict() is called once per lap."""

    def __init__(self, key, race_key, dr, pit_loss):
        self.key, self.race_key, self.pit_loss = key, race_key, pit_loss
        self.pre = pre_race(race_key)
        self.pace, self.dnf, self.field_dnf = form(dr, race_key)
        self.history = []                      # one entry per lap
        self.laptimes = {}                     # tla -> [(lap, seconds, green)]
        self.last_lap = None
        self.rng = np.random.default_rng(race_key or 0)

    def record_laps(self, cars, lap, track):
        for c in cars:
            t = lap_s(c.get("last"))
            hist = self.laptimes.setdefault(c["tla"], [])
            if t and (not hist or hist[-1][0] != lap):
                hist.append((lap, t, track == "1" and not c.get("inPit") and not c.get("pitOut")))

    def observed_pace(self):
        """This race's pace: median of each car's last green laps vs the fastest car's median, in %."""
        med = {}
        for tla, h in self.laptimes.items():
            g = [t for _, t, green in h if green][-OBS_LAPS:]
            if len(g) >= 3:
                med[tla] = float(np.median(g))
        if not med:
            return {}, None
        best = min(med.values())
        cut = best * 1.07                       # a car stuck behind a problem is not its pace
        return {k: (v / best - 1) * 100 for k, v in med.items() if v < cut}, best

    def predict(self, cars, lap, total, track, finished):
        running = [c for c in cars if not c["retired"]]
        if not running or not total:
            return None
        left = max(total - (lap or 0), 0)
        obs, lap_time = self.observed_pace()
        lap_time = lap_time or 90.0
        frac = left / total
        k, n = len(running), N_SIM
        gap = np.zeros(k)
        pace = np.zeros(k)
        stops = np.zeros(k)
        dnf = np.zeros(k)
        limits = stint_limits(cars)
        for i, c in enumerate(running):
            down = laps_down(c.get("gap"))
            g = c.get("gapS")
            gap[i] = g if g is not None else (down * lap_time if down else 0.0 if c["pos"] == 1 else 60.0 + c["pos"])
            f = self.pace.get(c["tla"], np.nanmean(list(self.pace.values())) if self.pace else 1.5)
            o = obs.get(c["tla"])
            # trust this race's own laps more as they accumulate
            w_obs = min(len([1 for _, _, green in self.laptimes.get(c["tla"], []) if green]), OBS_LAPS) / OBS_LAPS * 0.6
            pace[i] = f if o is None else (1 - w_obs) * f + w_obs * o
            stops[i] = stops_needed(c, left, limits)
            dnf[i] = self.dnf.get(c["tla"], self.field_dnf) * frac
        if finished or left == 0:                # result is in: the order is the order
            fin = np.arange(1, k + 1)[None, :]
            out = np.zeros((1, k), bool)
        else:
            bunch_now = SC_NOW_BUNCH.get(track, 1.0)
            sc_later = self.rng.random(n) < SC_CHANCE_FULL_RACE * frac
            g = gap * bunch_now * np.where(sc_later, SC_BUNCH, 1.0)[:, None]
            t = (g + left * lap_time * pace / 100 + stops * self.pit_loss
                 + self.rng.normal(0, 1, (n, k)) * np.sqrt(stops * PIT_NOISE ** 2 + (SIGMA_FULL_RACE ** 2) * frac + 0.25))
            out = self.rng.random((n, k)) < dnf
            t = np.where(out, 1e9 + self.rng.random((n, k)), t)
            fin = t.argsort(1).argsort(1) + 1
        res = {}
        for i, c in enumerate(running):
            f_i, o_i = fin[:, i], out[:, i]
            res[c["tla"]] = dict(win=float((f_i == 1).mean()), podium=float((f_i <= 3).mean()),
                                 points=float(((f_i <= 10) & ~o_i).mean()),
                                 expPos=round(float(f_i[~o_i].mean()), 2) if (~o_i).any() else None,
                                 pos=c["pos"], stops=int(stops[i]), pace=round(float(pace[i]), 3))
        for c in cars:
            if c["retired"]:
                res[c["tla"]] = dict(win=0.0, podium=0.0, points=0.0, expPos=None, pos=c["pos"], out=True)
        entry = dict(lap=lap, left=left, track=track, lapTime=round(lap_time, 3), t=time.time(), cars=res)
        if self.history and self.history[-1]["lap"] == lap:
            self.history[-1] = entry
        else:
            self.history.append(entry)
        return entry

    def public(self):
        return dict(pre=self.pre, history=self.history,
                    model=dict(sims=N_SIM, sigmaFullRace=SIGMA_FULL_RACE, scChance=SC_CHANCE_FULL_RACE))


def stint_limits(cars):
    """How long each compound really lasts in THIS race: longest finished stint + margin, capped at the default.
    (Qatar 2026: hards came off after ~25 laps, not the generic 45.)"""
    done = {}
    for c in cars:
        for comp, laps in (c.get("stintLaps") or [])[:-1]:      # the last stint is still running
            if comp in MAX_STINT and laps:
                done.setdefault(comp, []).append(laps)
    lim = dict(MAX_STINT)
    for comp, laps in done.items():
        if len(laps) >= MIN_STINTS:
            lim[comp] = min(MAX_STINT[comp], max(laps) + STINT_MARGIN)
    return lim


def stops_needed(c, left, limits=MAX_STINT):
    """Stops a car still has to make: tyre life left, and the dry-race rule of using two compounds."""
    if left <= 0:
        return 0
    if c.get("inPit"):          # stopping right now: the timing gap doesn't show the pit-lane loss yet
        return 1
    comp, age = c.get("compound") or "", c.get("age") or 0
    used = {x for x in (c.get("tyresFull") or []) if x in DRY}
    n = 0
    if comp in limits and age + left > limits[comp]:
        over = age + left - limits[comp]
        n = 1 + int(over > limits.get("HARD", MAX_STINT["HARD"]))
    if comp in DRY and len(used) < 2 and n == 0:
        n = 1
    return min(n, 2)


class Predictor(threading.Thread):
    """Watches the race state; on every new lap (or a track-status change) runs a fresh prediction."""

    def __init__(self, state, ref, build, year):
        super().__init__(daemon=True, name="pitwall-inrace")
        self.state, self.ref, self.build, self.year = state, ref, build, year
        self.race = None
        self.lock = threading.Lock()
        self.seen = None

    def public(self):
        with self.lock:
            return self.race.public() if self.race else None

    def run(self):
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("in-race prediction failed")
            time.sleep(0.5)

    def tick(self):
        topics, meta = self.state.snapshot()
        info = topics.get("SessionInfo", {}) if topics else {}
        if (info.get("Name") or "") != "Race":
            return
        lc = topics.get("LapCount", {})
        lap, total = lc.get("CurrentLap"), lc.get("TotalLaps")
        track = str((topics.get("TrackStatus") or {}).get("Status", "1"))
        status = (topics.get("SessionStatus") or {}).get("Status", "")
        key = (meta["source"], (info.get("Meeting") or {}).get("Name"), info.get("Path") or info.get("StartDate"))
        mark = (lap, track, status)
        with self.lock:
            fresh = self.race is None or self.race.key != key or (self.race.last_lap or 0) > (lap or 0)
        if not fresh and mark == self.seen:
            return
        p = self.build(topics, meta, self.ref, self.year)
        s = p["session"]
        with self.lock:
            if fresh:
                circ_pit = (s.get("model") or {}).get("pitLoss") or 22.0
                self.race = InRace(key, s.get("raceKey"), self.ref.dr, circ_pit)
                log.info("in-race prediction started for %s", key[1])
            r = self.race
            r.record_laps(p["cars"], lap, track)
            if lap and lap >= 1:
                r.predict(p["cars"], lap, total, track, finished=status in ("Finished", "Finalised", "Ends"))
            r.last_lap = lap
        self.seen = mark
