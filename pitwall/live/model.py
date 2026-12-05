"""Turn the raw live-timing state into what a pit wall looks at.

Per car: position, gap, interval, last lap, tyre + age, stint life, stops, live points,
where it would rejoin if it boxed now, its undercut chance on the car ahead and the threat
from the car behind. Per championship: standings before this session + live points.

Tyre and pit-loss numbers come from the same circuit model as the pre-race outlook
(powerbi/data/fact_upcoming_conditions.csv). For any other circuit (e.g. when replaying an older
race) they fall back to that circuit's history in fact_race_conditions.csv, with fixed compound
offsets; the payload says which was used.
"""
import math

import pandas as pd

from config import PBI_DATA, FASTF1_TEAM, TEAMS

RACE_POINTS = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1]
SPRINT_POINTS = [8, 7, 6, 5, 4, 3, 2, 1]
MAX_STINT = {"SOFT": 22, "MEDIUM": 32, "HARD": 45, "INTERMEDIATE": 30, "WET": 40}
UNDERCUT_SIGMA = 0.5        # s, lap-to-lap noise (same as outlook.py)
UNDERCUT_RANGE = 3.5        # s, only cars this close can realistically undercut
NEUTRAL_PIT_FACTOR = {"4": 0.5, "6": 0.6, "7": 0.6}   # SC / VSC make a stop cheaper
TRACK = {"1": "Green", "2": "Yellow", "3": "Flag", "4": "Safety Car", "5": "Red Flag", "6": "VSC",
         "7": "VSC ending"}


def _csv(name):
    p = PBI_DATA / f"{name}.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame()


class Reference:
    """Pre-race tables, loaded once and reloaded after the pipeline refreshes them."""

    def __init__(self):
        self.load()

    def load(self):
        self.races = _csv("dim_race")
        self.cur = _csv("fact_current_drivers")
        self.dr = _csv("fact_driver_race")
        self.up = _csv("fact_upcoming_conditions")
        self.cond = _csv("fact_race_conditions")
        self.by_code = {r.Code: r for r in self.cur.itertuples()} if len(self.cur) else {}

    def race_key(self, meeting, year):
        r = self.races[(self.races.Season == year) & (self.races.RaceName == meeting)]
        return (int(r.RaceKey.iloc[0]), r.CircuitId.iloc[0]) if len(r) else (None, None)

    def circuit(self, circuit_id):
        u = self.up[self.up.CircuitId == circuit_id] if len(self.up) else self.up
        if len(u):
            u = u.iloc[0]
            return dict(source="pre-race circuit model", pit_loss=float(u.PitLoss),
                        off={k: float(u[f"Offset_{k}"]) for k in ("SOFT", "MEDIUM", "HARD")},
                        deg={k: float(u[f"Deg_{k}"]) for k in ("SOFT", "MEDIUM", "HARD")})
        h = self.cond[self.cond.CircuitId == circuit_id] if len(self.cond) else self.cond
        deg_m = float(h.Deg.median()) if len(h) and h.Deg.notna().any() else 0.06
        pit = float(h.PitLaneTime.median()) + 2.0 if len(h) and h.PitLaneTime.notna().any() else 22.0
        return dict(source="circuit history (fallback)", pit_loss=pit,
                    off={"SOFT": -0.75, "MEDIUM": -0.35, "HARD": 0.0},
                    deg={"SOFT": deg_m * 1.6, "MEDIUM": deg_m, "HARD": deg_m * 0.7})

    def baseline(self, race_key, session_name):
        """Points before this session: all earlier rounds, plus this weekend's sprint during the race."""
        if not len(self.dr) or race_key is None:
            return {}, {}
        d = self.dr[self.dr.RaceKey < race_key]
        drv = d.groupby("DriverCode").WeekendPoints.sum().to_dict()
        team = d.groupby("TeamKey").WeekendPoints.sum().to_dict()
        if session_name == "Race":
            sp = self.dr[self.dr.RaceKey == race_key]
            for r in sp.itertuples():
                if r.SprintPoints:
                    drv[r.DriverCode] = drv.get(r.DriverCode, 0) + r.SprintPoints
                    team[r.TeamKey] = team.get(r.TeamKey, 0) + r.SprintPoints
        return drv, team


def _num(s):
    """'+1.234' -> 1.234, '' -> 0 (leader), 'LAP 5' / '1 L' -> None (lapped or not timed)."""
    if s is None:
        return None
    s = str(s).strip()
    if s == "":
        return 0.0
    try:
        return float(s.lstrip("+"))
    except ValueError:
        return None


def _phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def build(topics, meta, ref, year):
    info = topics.get("SessionInfo", {})
    meeting = (info.get("Meeting") or {}).get("Name", "")
    sname = info.get("Name", "")
    is_race = sname in ("Race", "Sprint")
    race_key, circuit_id = ref.race_key(meeting, year)
    circ = ref.circuit(circuit_id)
    lc = topics.get("LapCount", {})
    track = str((topics.get("TrackStatus") or {}).get("Status", "1"))
    w = topics.get("WeatherData", {})
    pit_loss = circ["pit_loss"] * NEUTRAL_PIT_FACTOR.get(track, 1.0)
    laps_left = (lc.get("TotalLaps") or 0) - (lc.get("CurrentLap") or 0)

    dl = topics.get("DriverList", {})
    td = (topics.get("TimingData") or {}).get("Lines", {})
    ta = (topics.get("TimingAppData") or {}).get("Lines", {})
    cars = []
    for num, line in td.items():
        d = dl.get(num, {})
        if not isinstance(d, dict):
            continue
        tla = d.get("Tla", num)
        known = ref.by_code.get(tla)
        team_key = FASTF1_TEAM.get(d.get("TeamName", "")) or (known.TeamKey if known is not None else None)
        stints = ta.get(num, {}).get("Stints", [])
        stints = [s for s in (stints.values() if isinstance(stints, dict) else stints) if isinstance(s, dict)]
        last = stints[-1] if stints else {}
        comp = last.get("Compound", "")
        age = last.get("TotalLaps")
        pos = line.get("Position")
        retired = bool(line.get("Retired") or line.get("Stopped"))
        best = line.get("BestLapTime") or {}
        cars.append(dict(
            num=num, tla=tla, name=d.get("FullName", tla).title() if d.get("FullName") else tla,
            team=d.get("TeamName", ""), teamKey=team_key, color="#" + d.get("TeamColour", "888888"),
            headshot=(known.HeadshotUrl if known is not None else d.get("HeadshotUrl")),
            pos=int(pos) if str(pos).isdigit() else 99,
            # the leader's gap/interval read "LAP n": that is lap count, not a gap
            gap="" if str(pos) == "1" else line.get("GapToLeader", ""),
            gapS=0.0 if str(pos) == "1" else _num(line.get("GapToLeader")),
            interval="" if str(pos) == "1" else (line.get("IntervalToPositionAhead") or {}).get("Value", ""),
            intS=None if str(pos) == "1" else _num((line.get("IntervalToPositionAhead") or {}).get("Value")),
            last=(line.get("LastLapTime") or {}).get("Value", ""), best=best.get("Value", ""),
            laps=line.get("NumberOfLaps"), inPit=bool(line.get("InPit")), pitOut=bool(line.get("PitOut")),
            stops=line.get("NumberOfPitStops") or 0, retired=retired,
            compound=comp, age=age, new=str(last.get("New", "")).lower() == "true",
            stintLife=round(100 * age / MAX_STINT[comp]) if age is not None and comp in MAX_STINT else None,
            tyres=[s.get("Compound", "")[:1] for s in stints],
            tyresFull=[s.get("Compound", "") for s in stints],
            stintLaps=[[s.get("Compound", ""), s.get("TotalLaps")] for s in stints],
        ))
    cars.sort(key=lambda c: c["pos"])

    # live points, box-now rejoin position, undercut on the car ahead / threat from the car behind
    running = [c for c in cars if not c["retired"]]
    table = SPRINT_POINTS if sname == "Sprint" else RACE_POINTS
    for i, c in enumerate(cars):
        c["points"] = table[c["pos"] - 1] if is_race and not c["retired"] and c["pos"] <= len(table) else 0
        c["rejoin"] = c["undercut"] = c["threat"] = None
        if not is_race or c["retired"] or c["gapS"] is None:
            continue
        after = c["gapS"] + pit_loss
        c["rejoin"] = 1 + sum(1 for o in running if o is not c and o["gapS"] is not None and o["gapS"] < after)
        c["rejoinLoss"] = c["rejoin"] - c["pos"]
    for i, c in enumerate(running):
        ahead = running[i - 1] if i > 0 else None
        if ahead and _undercut_ok(c, ahead):
            c["undercut"] = dict(on=ahead["tla"], prob=_undercut_prob(c, ahead, circ))
            ahead["threat"] = dict(by=c["tla"], prob=c["undercut"]["prob"])

    # championship = before this session + live
    base_d, base_t = ref.baseline(race_key, sname)
    live_t = {}
    for c in cars:
        if c["teamKey"]:
            live_t[c["teamKey"]] = live_t.get(c["teamKey"], 0) + c["points"]
    champ_d = _rank([dict(code=c["tla"], name=c["name"], teamKey=c["teamKey"],
                          base=float(base_d.get(c["tla"], 0)), live=c["points"]) for c in cars])
    champ_c = _rank([dict(code=k, name=TEAMS.get(k, (k,))[0], teamKey=k, base=float(base_t.get(k, 0)),
                          live=live_t.get(k, 0)) for k in sorted(set(base_t) | set(live_t))])

    rc = (topics.get("RaceControlMessages") or {}).get("Messages", [])
    rc = [m for m in rc if isinstance(m, dict)][-8:][::-1]
    return _safe(dict(
        meta=meta,
        session=dict(meeting=meeting, name=sname, isRace=is_race, raceKey=race_key, circuit=circuit_id,
                     lap=lc.get("CurrentLap"), totalLaps=lc.get("TotalLaps"), lapsLeft=laps_left,
                     status=(topics.get("SessionStatus") or {}).get("Status", ""),
                     track=dict(code=track, label=TRACK.get(track, track)),
                     clock=(topics.get("ExtrapolatedClock") or {}).get("Remaining"),
                     weather=dict(air=w.get("AirTemp"), track=w.get("TrackTemp"), rain=w.get("Rainfall"),
                                  humidity=w.get("Humidity"), wind=w.get("WindSpeed")),
                     model=dict(source=circ["source"], pitLoss=round(circ["pit_loss"], 1),
                                pitLossNow=round(pit_loss, 1))),
        cars=cars, champD=champ_d, champC=champ_c,
        rc=[dict(lap=m.get("Lap"), msg=m.get("Message", ""), cat=m.get("Category", "")) for m in rc],
    ))


def _safe(o):
    """JSON-ready: NaN/inf -> None, numpy scalars -> Python."""
    if isinstance(o, dict):
        return {k: _safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_safe(v) for v in o]
    if hasattr(o, "item") and not isinstance(o, str):
        o = o.item()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    return o


def _undercut_ok(c, ahead):
    return (c["intS"] is not None and 0 < c["intS"] <= UNDERCUT_RANGE and not c["inPit"] and not ahead["inPit"]
            and c["compound"] in ("SOFT", "MEDIUM", "HARD") and ahead["compound"] in ("SOFT", "MEDIUM", "HARD"))


def _undercut_prob(c, ahead, circ):
    """Lap after the stop: attacker on fresh tyres vs rival's next lap on worn tyres (same as outlook.undercut)."""
    fresh = "HARD" if c["compound"] in ("SOFT", "MEDIUM") else "MEDIUM"
    rival = circ["off"][ahead["compound"]] + circ["deg"][ahead["compound"]] * ((ahead["age"] or 0) + 1)
    new = circ["off"][fresh] + circ["deg"][fresh] * 1
    gain = rival - new
    return round(_phi((gain - c["intS"]) / UNDERCUT_SIGMA), 3)


def _rank(rows):
    for r in rows:
        r["total"] = r["base"] + r["live"]
    rows.sort(key=lambda r: (-r["total"], -r["live"]))
    by_base = sorted(rows, key=lambda r: -r["base"])
    base_pos = {id(r): i + 1 for i, r in enumerate(by_base)}
    for i, r in enumerate(rows):
        r["pos"], r["move"] = i + 1, base_pos[id(r)] - (i + 1)
    return rows
