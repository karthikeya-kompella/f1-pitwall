"""Race-winner model: train it, test it on every 2026 race, predict the next race, and keep an honest log.

    python pitwall/predict.py            (run_all.py runs it after outlook.py)

How a prediction is made (same steps as PitWall_Race_Prediction.ipynb):
  1. Data       results, qualifying and laps for the season, from the DuckDB warehouse.
  2. Cleaning   race laps: drop lap 1, pit laps, non-green laps, wet tyres and slow outliers; fuel-correct.
  3. Features   per driver and race: race pace gap % (median clean lap vs the best team), qualifying gap %.
                "Form" = recency-weighted mean of the last 6 races before the race being predicted (no peeking).
  4. Model      race time  = race_seconds * pace% / 100 + traffic * (grid - 1) + noise
                pace%      = form race pace + beta * (this weekend's quali gap - form quali gap)
                noise ~ N(0, sigma); retirements drawn from each driver's DNF rate. 4,000-20,000 simulated races.
                Win/podium odds = w * simulation + (1 - w) * how often that grid slot won / made the podium (2014-25).
  5. Training   beta, sigma, traffic chosen by grid search. Walk-forward test: every race from the 7th scored
                race on is predicted with settings tuned only on earlier races, and compared with a baseline
                that only knows the grid (how often each grid slot won or reached the podium, 2014-2025).
  6. Predict    next race with the real grid once qualifying is done. That prediction is written to
                data/predictions/<RaceKey>.csv once and never rewritten, so it can be checked after the race.

Outputs (powerbi/data): fact_prediction (driver x race), fact_prediction_race (race), dim_prediction_model.
"""
import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from config import WAREHOUSE, PBI_DATA, DATA, ROOT, CURRENT_SEASON

LOG_DIR = DATA / "predictions"
POINTS = np.array([25, 18, 15, 12, 10, 8, 6, 4, 2, 1] + [0] * 30)
FUEL_S_PER_LAP = 0.055
FORM_RACES = 6
MIN_PRIOR_RACES = 3
DRYING_Q1_Q2 = -2.0              # median car >2% faster in Q2 than Q1 = track drying (dry sessions: ~ -0.6%)
WORSENING_Q2_Q3 = 0.3            # median car >0.3% slower in Q3 than Q2 = conditions got worse (dry: ~ -0.4%)
QUALI_DELTA_CAP = 0.5            # one session can move a pace estimate by at most 0.5%
QUALI_MAX_GAP = 7.0              # % off pole (F1's own 107% rule); slower = not a representative lap
DNF_CODES = {"R", "N", "D", "E", "W", "F"}
# search space for training
BETAS = [0.0, 0.5, 0.75, 1.0]
SIGMAS = [10, 15, 20, 30, 45, 60]
TRAFFIC = [0.0, 1.0, 2.0, 3.0, 5.0]
BLEND = [1.0, 0.75, 0.5, 0.25, 0.0]   # weight on the simulation vs the grid-history baseline
N_BACKTEST, N_LIVE = 4000, 20000
WARMUP_RACES = 6                 # races used only for tuning before the first scored prediction


# ------------------------------------------------------------------ 1. data
def load(con):
    res = con.sql(f"""SELECT season*100+round RaceKey, round Round, driverId DriverId, code DriverCode,
                             teamKey TeamKey, grid Grid, position Finish, positionText FinishText, timeMillis
                      FROM results WHERE season={CURRENT_SEASON}""").df()
    qc = con.sql(f"""SELECT season*100+round RaceKey, driverId DriverId, position QualiPos, Q1, Q2, Q3
                     FROM quali_current WHERE season={CURRENT_SEASON}""").df()
    laps = con.sql(f"""SELECT Year*100+Round RaceKey, Driver DriverCode, teamKey TeamKey, LapNumber, LapTime_sec,
                              PitInTime_sec, PitOutTime_sec, TrackStatus, Compound, Deleted
                       FROM laps WHERE Year={CURRENT_SEASON} AND Session='R'""").df()
    races = con.sql(f"""SELECT season*100+round RaceKey, round Round, raceName RaceName, circuitId CircuitId, date
                        FROM races WHERE season={CURRENT_SEASON} ORDER BY round""").df()
    hist = con.sql("""SELECT grid, position, positionText FROM results
                      WHERE season BETWEEN 2014 AND 2025 AND grid > 0""").df()
    return res, qc, laps, races, hist


# ------------------------------------------------------------------ 2. cleaning
def lap_seconds(s):
    """'1:23.956' -> 83.956; blanks -> NaN."""
    s = s.fillna("").astype(str).str.strip()
    ok = s.str.match(r"^\d+:\d{2}\.\d+$")
    out = pd.Series(np.nan, index=s.index)
    mm = s[ok].str.split(":", expand=True)
    if len(mm):
        out[ok] = mm[0].astype(float) * 60 + mm[1].astype(float)
    return out


def clean_quali(qc):
    q = qc.copy()
    for c in ["Q1", "Q2", "Q3"]:
        q[c + "s"] = lap_seconds(q[c])
    q["Best"] = q[["Q3s", "Q2s", "Q1s"]].min(axis=1)
    q["QualiGap"] = (q["Best"] / q.groupby("RaceKey")["Best"].transform("min") - 1) * 100
    # a lap 7%+ off pole (outside F1's 107% rule) is a crash or a failure, not pace: treat as unknown
    q.loc[q["QualiGap"] > QUALI_MAX_GAP, "QualiGap"] = np.nan
    # changing conditions (rain, drying track) make gaps measure timing, not pace: drop the session
    q.loc[q["RaceKey"].isin(changing_conditions(q).index[changing_conditions(q)["Changing"]]), "QualiGap"] = np.nan
    return q[["RaceKey", "DriverId", "QualiPos", "QualiGap"]]


def changing_conditions(q):
    """Per session: median % change Q1->Q2 and Q2->Q3 for the same cars. Dry sessions get a little faster each part."""
    r = q.groupby("RaceKey").apply(lambda g: pd.Series(dict(
        Q1toQ2=((g["Q2s"] - g["Q1s"]) / g["Q1s"] * 100).median(),
        Q2toQ3=((g["Q3s"] - g["Q2s"]) / g["Q2s"] * 100).median())), include_groups=False)
    r["Changing"] = (r["Q1toQ2"] < DRYING_Q1_Q2) | (r["Q2toQ3"] > WORSENING_Q2_Q3)
    return r


def clean_laps(laps):
    """Representative green-flag race laps, fuel-corrected. Returns (clean laps, filter report)."""
    l = laps.copy()
    l["TrackStatus"] = l["TrackStatus"].astype(str).str.replace(r"\.0$", "", regex=True)
    report = [("all race laps", len(l))]
    steps = [
        ("has a lap time", l["LapTime_sec"].notna()),
        ("not lap 1", l["LapNumber"] > 1),
        ("not a pit in/out lap", l["PitInTime_sec"].isna() & l["PitOutTime_sec"].isna()),
        ("green flag only", l["TrackStatus"] == "1"),
        ("dry tyres", l["Compound"].isin(["SOFT", "MEDIUM", "HARD"])),
        ("not deleted", l["Deleted"].fillna(False).astype(bool) == False),  # noqa: E712
    ]
    keep = pd.Series(True, index=l.index)
    for name, m in steps:
        keep &= m
        report.append((name, int(keep.sum())))
    l = l[keep].copy()
    med = l.groupby("RaceKey")["LapTime_sec"].transform("median")
    l = l[l["LapTime_sec"] < med * 1.07]
    report.append(("within 107% of race median", len(l)))
    l["FuelCorrLap"] = l["LapTime_sec"] + FUEL_S_PER_LAP * (l["LapNumber"] - 1)
    return l, pd.DataFrame(report, columns=["Filter", "LapsLeft"])


# ------------------------------------------------------------------ 3. features
def race_pace(clean):
    """Driver's median clean lap vs the fastest team's median lap, in %."""
    dm = clean.groupby(["RaceKey", "DriverCode", "TeamKey"])["FuelCorrLap"].median().rename("DrvMed").reset_index()
    best = clean.groupby(["RaceKey", "TeamKey"])["FuelCorrLap"].median().groupby("RaceKey").min().rename("Best")
    dm = dm.merge(best, on="RaceKey")
    dm["PaceGap"] = (dm["DrvMed"] / dm["Best"] - 1) * 100
    return dm[["RaceKey", "DriverCode", "PaceGap"]]


def driver_race_table(res, q, pace):
    d = res.merge(q, on=["RaceKey", "DriverId"], how="left").merge(pace, on=["RaceKey", "DriverCode"], how="left")
    d["Classified"] = d["FinishText"].astype(str).str.isdigit()
    d["DNF"] = d["FinishText"].isin(DNF_CODES)
    d["Grid"] = d["Grid"].where(d["Grid"] > 0, d.groupby("RaceKey")["Grid"].transform("size"))   # pit lane = last
    return d.sort_values(["RaceKey", "Finish"]).reset_index(drop=True)


def form(d, before_rk, drivers):
    """Recency-weighted form from the last FORM_RACES races strictly before `before_rk`.
    drivers: DataFrame with DriverId, DriverCode, TeamKey (the entry list of the race being predicted)."""
    prior_keys = sorted(d.loc[d["RaceKey"] < before_rk, "RaceKey"].unique())
    recent = prior_keys[-FORM_RACES:]
    w = {rk: i + 1 for i, rk in enumerate(recent)}
    p = d[d["RaceKey"].isin(recent)].copy()
    p["w"] = p["RaceKey"].map(w)

    def wmean(g, col):
        g = g.dropna(subset=[col])
        return np.average(g[col], weights=g["w"]) if len(g) else np.nan

    f = p.groupby("DriverId").apply(lambda g: pd.Series(dict(R=wmean(g, "PaceGap"), Q=wmean(g, "QualiGap"))),
                                    include_groups=False) if len(p) else pd.DataFrame()
    f = f.reindex(columns=["R", "Q"])
    out = drivers.merge(f, left_on="DriverId", right_index=True, how="left")
    team = p.groupby("TeamKey")[["PaceGap", "QualiGap"]].mean()
    out["R"] = out["R"].fillna(out["TeamKey"].map(team["PaceGap"])).fillna(p["PaceGap"].quantile(0.8))
    out["Q"] = out["Q"].fillna(out["TeamKey"].map(team["QualiGap"])).fillna(p["QualiGap"].quantile(0.8))
    allp = d[d["RaceKey"] < before_rk]
    field = allp["DNF"].mean()
    rate = allp.groupby("DriverId")["DNF"].mean()
    out["DNFRate"] = (0.5 * out["DriverId"].map(rate).fillna(field) + 0.5 * field).clip(0.02, 0.25)
    race_sec = d.loc[(d["RaceKey"] < before_rk) & (d["Finish"] == 1), "timeMillis"].median() / 1000
    return out.reset_index(drop=True), float(race_sec if race_sec == race_sec else 5400.0), len(prior_keys)


# ------------------------------------------------------------------ 4. model
def draws(n, k, seed):
    r = np.random.default_rng(seed)
    return r.standard_normal((n, k)), r.random((n, k)), r.random((n, k))


def simulate(R, Q, Qweek, grid, dnf_rate, race_sec, beta, sigma, traffic, Z, U, J):
    """Finishing positions (n x k) and DNF mask. Z, U, J = shared random draws (same luck for every setting)."""
    Qweek = np.where(np.isnan(Qweek), Q, Qweek)
    pace = R + beta * np.clip(Qweek - Q, -QUALI_DELTA_CAP, QUALI_DELTA_CAP)
    t = race_sec * pace / 100 + traffic * (grid - 1) + sigma * Z
    dnf = U < dnf_rate
    t = np.where(dnf, 1e9 + J, t)
    fin = t.argsort(1).argsort(1) + 1
    return fin, dnf


def summarise(fin, dnf):
    return dict(WinProb=(fin == 1).mean(0), PodiumProb=(fin <= 3).mean(0),
                PointsProb=((fin <= 10) & ~dnf).mean(0), ExpPoints=np.where(dnf, 0, POINTS[fin - 1]).mean(0),
                ExpFinish=fin.mean(0))


def grid_baseline(hist):
    """P(win) and P(podium) by grid slot, 2014-2025 (all circuits). The 'just look at the grid' benchmark."""
    h = hist.copy()
    h["win"] = h["positionText"] == "1"
    h["pod"] = h["positionText"].isin(["1", "2", "3"])
    b = h.groupby("grid")[["win", "pod"]].mean().reindex(range(1, 31)).fillna(0.0)
    return b


def blend(probs, grid, base, w):
    """Final probabilities = w * simulation + (1 - w) * grid history. ExpFinish/points stay from the simulation."""
    bw = base["win"].reindex(grid).fillna(0).values
    bp = base["pod"].reindex(grid).fillna(0).values
    bw = bw / bw.sum() if bw.sum() else bw
    bp = bp * 3 / bp.sum() if bp.sum() else bp
    out = dict(probs)
    out["WinProb"] = w * probs["WinProb"] + (1 - w) * bw
    out["PodiumProb"] = np.clip(w * probs["PodiumProb"] + (1 - w) * bp, 0, 1)
    return out


# ------------------------------------------------------------------ 5. training + backtest
def race_cases(d):
    """One case per 2026 race with enough history: features known before the race + what actually happened."""
    cases = []
    for rk in sorted(d["RaceKey"].unique()):
        entry = d[d["RaceKey"] == rk]
        fo, race_sec, n_prior = form(d, rk, entry[["DriverId", "DriverCode", "TeamKey"]])
        if n_prior < MIN_PRIOR_RACES:
            continue
        fo = fo.merge(entry[["DriverId", "Grid", "QualiGap", "Finish", "FinishText", "Classified"]], on="DriverId")
        cases.append(dict(RaceKey=int(rk), Round=int(entry["Round"].iloc[0]), f=fo, race_sec=race_sec))
    return cases


def score(case, probs, base):
    f = case["f"]
    actual_win = (f["FinishText"] == "1").values
    actual_pod = f["FinishText"].isin(["1", "2", "3"]).values
    eps = 1e-4
    pw, pp = np.clip(probs["WinProb"], eps, 1), np.clip(probs["PodiumProb"], eps, 1 - eps)
    bw = np.clip(base["win"].reindex(f["Grid"].values).values, eps, 1)
    bw = bw / bw.sum()
    bp = np.clip(base["pod"].reindex(f["Grid"].values).values, eps, 1 - eps)
    bp = bp * 3 / bp.sum()
    bp = np.clip(bp, eps, 1 - eps)
    pod_ll = lambda p: -(actual_pod * np.log(p) + (~actual_pod) * np.log(1 - p)).sum() / 3
    cls = f["Classified"].values
    return dict(
        WinLogLoss=float(-np.log(pw[actual_win][0])) if actual_win.any() else np.nan,
        BaselineWinLogLoss=float(-np.log(bw[actual_win][0])) if actual_win.any() else np.nan,
        PodiumLogLoss=float(pod_ll(pp)), BaselinePodiumLogLoss=float(pod_ll(bp)),
        PodiumBrier=float(((pp - actual_pod) ** 2).mean()), BaselinePodiumBrier=float(((bp - actual_pod) ** 2).mean()),
        Spearman=float(spearmanr(probs["ExpFinish"][cls], f["Finish"].values[cls])[0]) if cls.sum() > 3 else np.nan,
    )


def run_case(case, beta, sigma, traffic, w=1.0, base=None, n=N_BACKTEST, seed=None):
    f = case["f"]
    Z, U, J = draws(n, len(f), case["RaceKey"] if seed is None else seed)
    fin, dnf = simulate(f["R"].values, f["Q"].values, f["QualiGap"].values.astype(float), f["Grid"].values,
                        f["DNFRate"].values, case["race_sec"], beta, sigma, traffic, Z, U, J)
    p = summarise(fin, dnf)
    return blend(p, f["Grid"].values, base, w) if base is not None else p


def score_grid(cases, base, n=2000):
    """Score every parameter setting on every race once. Walk-forward tuning then just averages rows."""
    rows = []
    for i, c in enumerate(cases):
        for beta in BETAS:
            for sigma in SIGMAS:
                for tr in TRAFFIC:
                    sim = run_case(c, beta, sigma, tr, n=n)
                    for w in BLEND:
                        sc = score(c, blend(sim, c["f"]["Grid"].values, base, w), base)
                        rows.append(dict(Case=i, RaceKey=c["RaceKey"], beta=beta, sigma=sigma, traffic=tr, w=w,
                                         WinLogLoss=sc["WinLogLoss"], PodiumLogLoss=sc["PodiumLogLoss"]))
    return pd.DataFrame(rows)


def best_params(sg, before_case=None):
    """Setting with the lowest mean (win log-loss + podium log-loss) over races [0, before_case)."""
    x = sg if before_case is None else sg[sg["Case"] < before_case]
    g = x.groupby(["beta", "sigma", "traffic", "w"])[["WinLogLoss", "PodiumLogLoss"]].mean()
    g["Objective"] = g["WinLogLoss"] + g["PodiumLogLoss"]
    g = g.sort_values("Objective").reset_index()
    b = g.iloc[0]
    return dict(beta=float(b["beta"]), sigma=float(b["sigma"]), traffic=float(b["traffic"]), w=float(b["w"])), g


def walk_forward(cases, sg, base, warmup=WARMUP_RACES):
    """Predict each race with settings tuned only on the races before it - exactly what a live user would get."""
    drows, rrows = [], []
    for i, c in enumerate(cases):
        if i < warmup:
            continue
        params, _ = best_params(sg, i)
        p = run_case(c, base=base, **params)
        s = score(c, p, base)
        f = c["f"]
        pr = pd.DataFrame(dict(RaceKey=c["RaceKey"], DriverId=f["DriverId"], DriverCode=f["DriverCode"],
                               TeamKey=f["TeamKey"], Grid=f["Grid"], **p,
                               ActualFinish=f["Finish"], ActualFinishText=f["FinishText"]))
        pr["PredRank"] = pr["WinProb"].rank(ascending=False, method="first").astype(int)
        drows.append(pr)
        rrows.append(dict(race_row(c["RaceKey"], c["Round"], pr, s, "walk-forward", "backtest"), **params))
    return pd.concat(drows, ignore_index=True), pd.DataFrame(rrows)


def race_row(rk, rnd, pr, s, split, source):
    pw = pr.sort_values("WinProb", ascending=False)
    top3_pred = set(pr.sort_values("PodiumProb", ascending=False)["DriverCode"].head(3))
    act = pr[pr["ActualFinishText"].astype(str) == "1"]
    act3 = set(pr[pr["ActualFinishText"].astype(str).isin(["1", "2", "3"])]["DriverCode"])
    pole = pr.sort_values("Grid")["DriverCode"].iloc[0]
    row = dict(RaceKey=rk, Round=rnd, Split=split, Source=source,
               PredWinner=pw["DriverCode"].iloc[0], PredWinnerProb=float(pw["WinProb"].iloc[0]),
               PredPodium=" ".join(pr.sort_values("PodiumProb", ascending=False)["DriverCode"].head(3)),
               Polesitter=pole)
    if len(act):
        a = act.iloc[0]
        row.update(ActualWinner=a["DriverCode"], ActualWinnerProb=float(a["WinProb"]),
                   ActualWinnerPredRank=int(a["PredRank"]),
                   ActualPodium=" ".join(pr[pr["ActualFinishText"].astype(str).isin(["1", "2", "3"])]
                                         .sort_values("ActualFinish")["DriverCode"]),
                   WinnerHit=int(row["PredWinner"] == a["DriverCode"]), PodiumHits=len(top3_pred & act3),
                   PolesitterWon=int(pole == a["DriverCode"]), Status="Final", **(s or {}))
    else:
        row.update(Status="Pending")
    return row


# ------------------------------------------------------------------ 6. next race
def weekend_quali(rk, race_name, d, qc_clean):
    """Qualifying for race rk: warehouse first, else F1's live-timing archive (free F1 account)."""
    q = qc_clean[qc_clean["RaceKey"] == rk]
    if len(q) >= 15:
        return q.rename(columns={"QualiPos": "Grid"})[["DriverId", "Grid", "QualiGap"]], "Jolpica"
    try:
        sys.path.insert(0, str(ROOT / "pitwall" / "live"))
        from feed import season_index, load_archive, RaceState
        idx = season_index(CURRENT_SEASON)
        path = None
        for m in idx["Meetings"]:                  # match the meeting by name (Index.json has no round number)
            if m.get("Name") == race_name:
                path = {x.get("Name"): x.get("Path") for x in m.get("Sessions", [])}.get("Qualifying")
        if not path:
            return None, "none"
        st = RaceState()
        for _, topic, data in load_archive(path, ["DriverList", "TimingData"]):
            st.apply(topic, data)
        tp, _ = st.snapshot()
        dl, lines = tp.get("DriverList", {}), tp.get("TimingData", {}).get("Lines", {})
        rows = []
        for num, l in lines.items():
            bl = l.get("BestLapTimes") or {}
            bl = bl if isinstance(bl, list) else [bl[k] for k in sorted(bl, key=int)]
            secs = lap_seconds(pd.Series([(x or {}).get("Value", "") for x in bl]))
            rows.append(dict(DriverCode=dl.get(num, {}).get("Tla"), Grid=int(l.get("Position") or 99),
                             Best=secs.min()))
        q = pd.DataFrame(rows).dropna(subset=["DriverCode"])
        if len(q) < 15 or q["Best"].isna().all():
            return None, "none"
        q["QualiGap"] = (q["Best"] / q["Best"].min() - 1) * 100
        q.loc[q["QualiGap"] > QUALI_MAX_GAP, "QualiGap"] = np.nan
        last = d.sort_values("RaceKey").drop_duplicates("DriverCode", keep="last")[["DriverCode", "DriverId"]]
        q = q.merge(last, on="DriverCode", how="left")
        return q[["DriverId", "Grid", "QualiGap"]].dropna(subset=["DriverId"]), "F1 live-timing archive"
    except Exception as exc:                     # no network / no F1 account: predict without the real grid
        print(f"qualifying not available ({type(exc).__name__})")
        return None, "none"


def predict_next(d, races, qc_clean, params, base):
    done = set(d["RaceKey"])
    nxt = races[~races["RaceKey"].isin(done)]
    if nxt.empty:
        return None, None
    race = nxt.iloc[0]
    rk = int(race["RaceKey"])
    last_rk = d["RaceKey"].max()
    entry = d[d["RaceKey"] == last_rk][["DriverId", "DriverCode", "TeamKey"]]
    fo, race_sec, _ = form(d, rk, entry)
    q, src = weekend_quali(rk, race["RaceName"], d, qc_clean)
    if q is not None:
        fo = fo.merge(q, on="DriverId", how="left")
        fo["Grid"] = fo["Grid"].fillna(len(fo)).rank(method="first").astype(int)
        grid_known = True
    else:                                          # before qualifying: expected grid from quali form
        fo["Grid"] = fo["Q"].rank(method="first").astype(int)
        fo["QualiGap"] = np.nan
        grid_known, src = False, "expected from form"
    case = dict(RaceKey=rk, Round=int(race["Round"]), f=fo, race_sec=race_sec)
    p = run_case(case, base=base, n=N_LIVE, **params)
    pr = pd.DataFrame(dict(RaceKey=rk, DriverId=fo["DriverId"], DriverCode=fo["DriverCode"], TeamKey=fo["TeamKey"],
                           Grid=fo["Grid"], **p, ActualFinish=np.nan, ActualFinishText=None))
    pr["PredRank"] = pr["WinProb"].rank(ascending=False, method="first").astype(int)
    pr["GridSource"] = src
    return pr, grid_known


def log_prediction(pr, params):
    """Freeze the first real-grid prediction of a race. Never overwritten."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    f = LOG_DIR / f"{int(pr['RaceKey'].iloc[0])}.csv"
    if f.exists():
        return f, False
    out = pr.copy()
    out["MadeAtUtc"] = pd.Timestamp.utcnow().strftime("%Y-%m-%d %H:%M")
    out["Params"] = json.dumps(params)
    out.to_csv(f, index=False)
    return f, True


def logged_predictions():
    if not LOG_DIR.exists():
        return {}
    return {int(f.stem): pd.read_csv(f) for f in sorted(LOG_DIR.glob("*.csv"))}


# ------------------------------------------------------------------ main
def main():
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    res, qc, laps, races, hist = load(con)
    q = clean_quali(qc)
    clean, report = clean_laps(laps)
    d = driver_race_table(res, q, race_pace(clean))
    base = grid_baseline(hist)
    cases = race_cases(d)
    sg = score_grid(cases, base)
    drv, rac = walk_forward(cases, sg, base)
    drv["Source"] = "backtest"
    params, _ = best_params(sg)                      # settings for the next race: tuned on every finished race
    print(f"tuned on {len(cases)} races: {params}")

    # races that have a frozen pre-race prediction: show that one, scored against the result
    for rk, logp in logged_predictions().items():
        act = d[d["RaceKey"] == rk]
        if act.empty:
            continue
        lp = logp.drop(columns=["ActualFinish", "ActualFinishText"], errors="ignore").merge(
            act[["DriverId", "Finish", "FinishText", "Classified"]].rename(
                columns={"Finish": "ActualFinish", "FinishText": "ActualFinishText"}), on="DriverId", how="left")
        case = dict(RaceKey=rk, f=lp.rename(columns={"ActualFinish": "Finish", "ActualFinishText": "FinishText"})
                    .assign(Classified=lambda x: x["Classified"].fillna(False).astype(bool)))
        s = score(case, {k: lp[k].values for k in ["WinProb", "PodiumProb", "ExpFinish"]}, base)
        drv = pd.concat([drv[drv["RaceKey"] != rk], lp.assign(Source="pre-race log")], ignore_index=True)
        rac = pd.concat([rac[rac["RaceKey"] != rk],
                         pd.DataFrame([dict(race_row(rk, rk % 100, lp, s, "live", "pre-race log"), **json.loads(logp["Params"].iloc[0]))])], ignore_index=True)

    nxt, grid_known = predict_next(d, races, q, params, base)
    if nxt is not None:
        if grid_known and "--no-log" not in sys.argv:
            f, new = log_prediction(nxt, params)
            print(("logged " if new else "kept earlier log ") + str(f))
            logp = logged_predictions().get(int(nxt["RaceKey"].iloc[0]))
            if logp is not None:
                nxt = logp
        nxt = nxt.assign(Source="pre-race log" if grid_known else "pre-qualifying")
        drv = pd.concat([drv, nxt], ignore_index=True)
        rac = pd.concat([rac, pd.DataFrame([dict(race_row(int(nxt["RaceKey"].iloc[0]), int(nxt["RaceKey"].iloc[0]) % 100,
                                                          nxt, None, "live", nxt["Source"].iloc[0]), **params)])], ignore_index=True)

    lab = races.assign(RaceLabel=lambda x: x["RaceName"].str.replace(" Grand Prix", ""))[["RaceKey", "RaceLabel"]]
    drv = drv.merge(lab, on="RaceKey", how="left").sort_values(["RaceKey", "PredRank"])
    rac = rac.merge(lab, on="RaceKey", how="left").sort_values("RaceKey")
    keep_d = ["RaceKey", "RaceLabel", "DriverId", "DriverCode", "TeamKey", "Grid", "WinProb", "PodiumProb",
              "PointsProb", "ExpPoints", "ExpFinish", "PredRank", "ActualFinish", "ActualFinishText", "Source"]
    drv[keep_d].to_csv(PBI_DATA / "fact_prediction.csv", index=False)
    rac.to_csv(PBI_DATA / "fact_prediction_race.csv", index=False)

    fin = rac[rac["Status"] == "Final"]
    summ = {}
    for split in ["walk-forward", "live"]:
        x = fin[fin["Split"] == split]
        m = lambda c: x[c].mean() if len(x) else np.nan
        summ[split] = dict(Races=len(x), WinnerHitRate=m("WinnerHit"), PoleWinRate=m("PolesitterWon"),
                           AvgPodiumHits=m("PodiumHits"), AvgActualWinnerProb=m("ActualWinnerProb"),
                           WinLogLoss=m("WinLogLoss"), BaselineWinLogLoss=m("BaselineWinLogLoss"),
                           PodiumLogLoss=m("PodiumLogLoss"), BaselinePodiumLogLoss=m("BaselinePodiumLogLoss"),
                           PodiumBrier=m("PodiumBrier"), BaselinePodiumBrier=m("BaselinePodiumBrier"),
                           Spearman=m("Spearman"))
    model = pd.DataFrame([dict(Split=k, **v) for k, v in summ.items()])
    for k, v in params.items():
        model[k] = v
    model["ScoredRounds"] = f"{int(rac.loc[rac['Split'] == 'walk-forward', 'Round'].min())}-"                             f"{int(rac.loc[rac['Split'] == 'walk-forward', 'Round'].max())}"
    model.to_csv(PBI_DATA / "dim_prediction_model.csv", index=False)
    print(model.round(3).to_string(index=False))
    if nxt is not None:
        print(nxt.sort_values("PredRank")[["DriverCode", "Grid", "WinProb", "PodiumProb", "ExpPoints"]].head(10)
              .round(3).to_string(index=False))


if __name__ == "__main__":
    main()
