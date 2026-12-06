"""Upcoming-race outlook: conditions, strategy, undercut, Monte Carlo per
scenario, championship odds and a grounded brief per team.

Reads the CSVs analytics.py wrote, plus lap data from the warehouse.
"""
import duckdb
import numpy as np
import pandas as pd
from scipy.stats import norm, spearmanr

from config import WAREHOUSE, PBI_DATA, CURRENT_SEASON, TEAMS

N_SIM = 20000
POINTS = np.array([25, 18, 15, 12, 10, 8, 6, 4, 2, 1] + [0] * 30)
FUEL_S_PER_LAP = 0.055
# ---- named assumptions (shown on the dashboard's assumptions panel) -------
MAX_STINT = {"SOFT": 22, "MEDIUM": 32, "HARD": 45}   # laps before a cliff risk
SC_STOP_DISCOUNT = 0.5                               # pit loss under SC = 50 %
UNDERCUT_SIGMA = 0.5                                 # s, lap-to-lap noise
RACE_NOISE_S = 6.0                                   # s, race-time noise per driver
QUALI_NOISE_PCT = 0.12                               # % of lap time
rng = np.random.default_rng(7)
SCENARIOS = ["Expected conditions", "Hot (+8°C track)", "Cool (-8°C track)", "Safety car", "Rain"]

con = duckdb.connect(str(WAREHOUSE), read_only=True)
rd = lambda n: pd.read_csv(PBI_DATA / f"{n}.csv")


def save(df, name):
    df.to_csv(PBI_DATA / f"{name}.csv", index=False, encoding="utf-8")
    print(f"{name:32s} {len(df):>8,d} rows")
    return df


# ------------------------------------------------------------ circuit model
def circuit_model(circuit_id, races, cond):
    hist = cond[cond["CircuitId"] == circuit_id].sort_values("RaceKey")
    keys = hist["RaceKey"].tolist()
    m = dict(CircuitId=circuit_id, HistRaces=len(keys))
    m["AirTempExp"], m["AirTempSD"] = hist["AirTemp"].mean(), hist["AirTemp"].std()
    m["TrackTempExp"], m["TrackTempSD"] = hist["TrackTemp"].mean(), hist["TrackTemp"].std()
    m["HumidityExp"] = hist["Humidity"].mean()
    m["WindExp"] = hist["WindSpeed"].mean()
    m["RainProb"] = (hist["RainShare"] > 0).mean() if len(hist) else np.nan
    m["SCProb"] = hist["HadSafetyCar"].mean() if len(hist) else 0.5
    jr = con.sql(f"""SELECT r.season, r.round, max(x.laps) laps FROM races r JOIN results x
                     USING(season, round) WHERE circuitId='{circuit_id}' GROUP BY 1,2 ORDER BY 1 DESC""").df()
    m["Laps"] = int(jr["laps"].iloc[0]) if len(jr) else 57
    m["PitLaneTime"] = hist["PitLaneTime"].median()
    # long-run SC probability from all results history isn't available; FastF1 years only
    if not keys:
        return m, None
    last = keys[-1]
    l = con.sql(f"SELECT * FROM laps WHERE Year*100+Round={last}").df()
    l["TrackStatus"] = l["TrackStatus"].astype(str).str.replace(r"\.0$", "", regex=True)
    med = l["LapTime_sec"].median()
    c = l[(l["LapNumber"] > 1) & l["PitInTime_sec"].isna() & l["PitOutTime_sec"].isna()
          & (l["TrackStatus"] == "1") & l["Compound"].isin(["SOFT", "MEDIUM", "HARD"])
          & (l["LapTime_sec"] < med * 1.07)].dropna(subset=["LapTime_sec", "TyreLife"]).copy()
    c["y"] = c["LapTime_sec"] + FUEL_S_PER_LAP * (c["LapNumber"] - 1)
    drivers = sorted(c["Driver"].unique())
    comps = [x for x in ["SOFT", "MEDIUM", "HARD"] if (c["Compound"] == x).sum() >= 15]
    X = [(c["Driver"] == d).astype(float) for d in drivers]
    X += [(c["Compound"] == k).astype(float) for k in comps if k != "HARD"]
    X += [(c["Compound"] == k).astype(float) * c["TyreLife"] for k in comps]
    X = np.column_stack(X)
    beta, *_ = np.linalg.lstsq(X, c["y"].values, rcond=None)
    resid = c["y"].values - X @ beta
    cov = np.linalg.pinv(X.T @ X) * resid.var()
    nd = len(drivers)
    off = {"HARD": 0.0}
    j = nd
    for k in comps:
        if k != "HARD":
            off[k] = beta[j]; j += 1
    deg, se = {}, {}
    for k in comps:
        deg[k], se[k] = beta[j], np.sqrt(cov[j, j]); j += 1
    # reject implausible fits (e.g. a compound only used for a few end-of-race fastest-lap runs)
    for k in list(deg):
        if k != "HARD" and not (-2.0 <= off.get(k, 0) <= 0.5) or not (0.005 <= deg[k] <= 0.25):
            off.pop(k, None); deg.pop(k); se.pop(k)
    if "HARD" not in deg:
        off.pop("HARD", None)
    # fill compounds not usable from last year (assumption, flagged)
    m["CompoundsObserved"] = ",".join(k for k in ["SOFT", "MEDIUM", "HARD"] if k in deg)
    if "HARD" not in deg and "MEDIUM" in deg:
        deg["HARD"], se["HARD"] = deg["MEDIUM"] * 0.7, 0.02
        off = {k: v - 0.0 for k, v in off.items()}
        off["HARD"] = 0.0
        off["MEDIUM"] = off.get("MEDIUM", -0.35)
    if "MEDIUM" not in off:
        off["MEDIUM"], deg["MEDIUM"], se["MEDIUM"] = -0.35, deg.get("HARD", 0.04) * 1.4, 0.02
    if "SOFT" not in off:
        off["SOFT"], deg["SOFT"], se["SOFT"] = off["MEDIUM"] - 0.4, deg["MEDIUM"] * 1.6, 0.03
    if "HARD" not in deg:
        deg["HARD"], se["HARD"] = deg["MEDIUM"] * 0.7, 0.02
    for k in ["SOFT", "MEDIUM", "HARD"]:
        m[f"Offset_{k}"], m[f"Deg_{k}"], m[f"DegSE_{k}"] = off[k], max(deg[k], 0.005), se[k]
    # pit loss = in-lap + out-lap minus two normal laps
    l = l.sort_values(["Driver", "LapNumber"])
    l["next"] = l.groupby("Driver")["LapTime_sec"].shift(-1)
    ref = c.groupby("Driver")["LapTime_sec"].median()
    pin = l[l["PitInTime_sec"].notna() & (l["TrackStatus"] == "1")]
    loss = (pin["LapTime_sec"] + pin["next"] - 2 * pin["Driver"].map(ref)).dropna()
    m["PitLoss"] = float(loss[(loss > 10) & (loss < 40)].median()) if len(loss) else 22.0
    m["BaseLap"] = float(c["LapTime_sec"].median())
    m["ModelYear"] = last // 100
    return m, l


# ------------------------------------------------------------ strategy
def stint_time(comp, n, m):
    return n * m[f"Offset_{comp}"] + m[f"Deg_{comp}"] * n * (n + 1) / 2


def strategies(m):
    N = m["Laps"]
    out = []
    seqs = [(a, b) for a in "SMH" for b in "SMH" if a != b]
    seqs += [(a, b, c) for a in "SMH" for b in "SMH" for c in "SMH" if len({a, b, c}) >= 2]
    full = {"S": "SOFT", "M": "MEDIUM", "H": "HARD"}
    for seq in seqs:
        comps = [full[x] for x in seq]
        best = None
        if len(seq) == 2:
            for p in range(8, N - 7):
                lens = [p, N - p]
                if any(L > MAX_STINT[c] for L, c in zip(lens, comps)):
                    continue
                t = sum(stint_time(c, L, m) for c, L in zip(comps, lens))
                if best is None or t < best[0]:
                    best = (t, [p])
        else:
            for p1 in range(8, N - 15):
                for p2 in range(p1 + 8, N - 7):
                    lens = [p1, p2 - p1, N - p2]
                    if any(L > MAX_STINT[c] for L, c in zip(lens, comps)):
                        continue
                    t = sum(stint_time(c, L, m) for c, L in zip(comps, lens))
                    if best is None or t < best[0]:
                        best = (t, [p1, p2])
        if best is None:
            continue
        out.append(dict(Strategy=f"{len(seq)-1}-stop " + "-".join(seq), Compounds="-".join(comps),
                        Stops=len(seq) - 1, PitLaps=best[1], DryTime=best[0] + (len(seq) - 1) * m["PitLoss"]))
    s = pd.DataFrame(out).sort_values("DryTime").head(10).reset_index(drop=True)
    # Monte Carlo: degradation uncertainty + safety-car timing
    sims = 4000
    res = np.zeros((sims, len(s)))
    sc_happens = rng.random(sims) < m["SCProb"]
    sc_lap = rng.integers(5, N - 5, sims)
    for i, row in s.iterrows():
        comps = row["Compounds"].split("-")
        bounds = [0] + row["PitLaps"] + [N]
        t = np.zeros(sims)
        for k, comp in enumerate(comps):
            L = bounds[k + 1] - bounds[k]
            d = np.maximum(rng.normal(m[f"Deg_{comp}"], m[f"DegSE_{comp}"] + 0.01, sims), 0)
            t += L * m[f"Offset_{comp}"] + d * L * (L + 1) / 2
        for p in row["PitLaps"]:
            under = sc_happens & (sc_lap <= p) & (p <= sc_lap + 3)
            t += np.where(under, m["PitLoss"] * SC_STOP_DISCOUNT, m["PitLoss"])
        res[:, i] = t
    best_mean = res.mean(axis=0).min()
    s["MeanDelta"] = res.mean(axis=0) - best_mean
    s["P10Delta"] = np.percentile(res, 10, axis=0) - best_mean
    s["P90Delta"] = np.percentile(res, 90, axis=0) - best_mean
    s["RankMaxAverage"] = s["MeanDelta"].rank(method="min")
    s["RankProtectWorstCase"] = s["P90Delta"].rank(method="min")
    s["PitLaps"] = s["PitLaps"].map(lambda x: ", ".join(map(str, x)))
    s["PitWindow"] = s["PitLaps"].map(lambda x: ", ".join(f"L{max(1,int(p)-3)}-L{int(p)+3}" for p in x.split(", ")))
    return s.drop(columns="DryTime")


def undercut(m):
    rows = []
    for age in range(8, 33, 4):
        for gap in np.arange(0.0, 4.01, 0.25):
            # lap n+1: attacker on fresh MEDIUMs vs rival's last lap on worn MEDIUMs.
            # Both cars pay the pit lane and a cold-tyre out-lap once, so those cancel.
            rival = m["Offset_MEDIUM"] + m["Deg_MEDIUM"] * age
            fresh = m["Offset_MEDIUM"] + m["Deg_MEDIUM"] * 1
            gain = rival - fresh
            rows.append(dict(RivalTyreAge=age, GapSec=round(gap, 2),
                             UndercutProb=float(norm.cdf((gain - gap) / UNDERCUT_SIGMA)),
                             ExpectedGainSec=gain))
    return pd.DataFrame(rows)


# ------------------------------------------------------------ race simulation
def driver_form():
    dr = rd("fact_driver_race")
    tr = rd("fact_team_race")
    last_rk = dr["RaceKey"].max()
    grid = dr[dr["RaceKey"] == last_rk][["DriverId", "DriverCode", "TeamKey"]].drop_duplicates("DriverId")
    recent = sorted(dr["RaceKey"].unique())[-6:]
    w = {rk: i + 1 for i, rk in enumerate(recent)}
    d = dr[dr["RaceKey"].isin(recent)].copy()
    d["w"] = d["RaceKey"].map(w)
    def wmean(g, col):
        g = g.dropna(subset=[col])
        return np.average(g[col], weights=g["w"]) if len(g) else np.nan
    f = d.groupby("DriverId").apply(lambda g: pd.Series(dict(
        Q=wmean(g, "QualiGapPct"), R=wmean(g, "DriverPaceGapPct"))), include_groups=False)
    grid = grid.merge(f, left_on="DriverId", right_index=True, how="left")
    t = tr[tr["RaceKey"].isin(recent)].groupby("TeamKey")[["QualiGapPct", "RacePaceGapPct"]].mean()
    grid["Q"] = grid["Q"].fillna(grid["TeamKey"].map(t["QualiGapPct"])).fillna(3.0)
    grid["R"] = grid["R"].fillna(grid["TeamKey"].map(t["RacePaceGapPct"])).fillna(3.0)
    season = dr.groupby("DriverId")["FinishText"].apply(lambda s: s.isin(["R", "N", "D", "E"]).mean())
    field_dnf = dr["FinishText"].isin(["R", "N", "D", "E"]).mean()
    grid["DNF"] = (0.5 * grid["DriverId"].map(season).fillna(field_dnf) + 0.5 * field_dnf).clip(0.02, 0.25)
    return grid.reset_index(drop=True)


def simulate(grid, m, adj, lam, noise=RACE_NOISE_S, dnf_mult=1.0, n=N_SIM):
    k = len(grid)
    qs = grid["Q"].values + adj * 0.8 + rng.normal(0, QUALI_NOISE_PCT, (n, k))
    grid_pos = qs.argsort(axis=1).argsort(axis=1) + 1
    race = m["Laps"] * m["BaseLap"] * (grid["R"].values + adj) / 100
    t = race + lam * grid_pos + rng.normal(0, noise, (n, k))
    dnf = rng.random((n, k)) < grid["DNF"].values * dnf_mult
    t = np.where(dnf, 1e9 + rng.random((n, k)), t)
    finish = t.argsort(axis=1).argsort(axis=1) + 1
    pts = np.where(dnf, 0, POINTS[finish - 1])
    return grid_pos, finish, pts, dnf


def calibrate_lambda(grid, m, rho_target):
    best = (9, 2.0)
    for lam in np.arange(0, 8.01, 0.5):
        gp, fin, _, dnf = simulate(grid, m, 0, lam, n=1500)
        rhos = [spearmanr(gp[i][~dnf[i]], fin[i][~dnf[i]])[0] for i in range(300)]
        err = abs(np.nanmean(rhos) - rho_target)
        if err < best[0]:
            best = (err, lam)
    return best[1]


def main():
    races = rd("dim_race")
    cond = rd("fact_race_conditions")
    prof = rd("fact_circuit_profile")
    tcond = rd("fact_team_conditions").set_index("TeamKey")
    aff = rd("fact_team_cluster_affinity")
    tr = rd("fact_team_race")
    up = races[races["Status"] == "Upcoming"].sort_values("RaceKey")
    grid = driver_form()
    conds, strat_all, uc_all, drv_out, team_out, odds_out = [], [], [], [], [], []

    # championship state
    cs = con.sql(f"""SELECT teamKey TeamKey, position, points, wins FROM constructor_standings
                     WHERE season={CURRENT_SEASON} AND afterRound=(SELECT max(afterRound)
                     FROM constructor_standings WHERE season={CURRENT_SEASON})""").df()
    ds = con.sql(f"""SELECT driverId, constructorId, position, points, wins FROM driver_standings
                     WHERE season={CURRENT_SEASON} AND afterRound=(SELECT max(afterRound)
                     FROM driver_standings WHERE season={CURRENT_SEASON})""").df()
    sched = pd.read_csv(sorted((PBI_DATA.parent.parent / "data" / "raw" / "sessions").glob("schedule_*.csv"))[-1])
    cur_up = up[up["Season"] == CURRENT_SEASON]
    sprint_rounds = set(sched[sched["EventFormat"].str.contains("sprint", na=False)]["RoundNumber"])
    max_drv = sum(25 + (8 if r in sprint_rounds else 0) for r in cur_up["Round"])
    max_con = sum(43 + (15 if r in sprint_rounds else 0) for r in cur_up["Round"])
    champ = []
    for typ, df, key, mx in [("Constructors", cs, "TeamKey", max_con), ("Drivers", ds, "driverId", max_drv)]:
        lead = df["points"].max()
        for _, r in df.iterrows():
            champ.append(dict(Championship=typ, Entity=r[key], TeamKey=r.get("TeamKey", None) if typ == "Constructors" else None,
                              Position=r["position"], Points=r["points"], Wins=r["wins"],
                              GapToLeader=lead - r["points"], MaxPointsAvailable=mx,
                              StillInContention=int(lead - r["points"] <= mx)))
    champ = pd.DataFrame(champ)

    for _, race in up.iterrows():
        m, _ = circuit_model(race["CircuitId"], races, cond)
        m["RaceKey"] = race["RaceKey"]
        cl = prof.set_index("CircuitId")["ClusterName"].get(race["CircuitId"], np.nan)
        m["ClusterName"] = cl
        if "BaseLap" not in m:            # no lap history: generic model
            m.update(BaseLap=90.0, PitLoss=22.0, ModelYear=None, CompoundsObserved="",
                     **{f"Offset_{k}": v for k, v in dict(SOFT=-0.7, MEDIUM=-0.35, HARD=0).items()},
                     **{f"Deg_{k}": v for k, v in dict(SOFT=0.08, MEDIUM=0.05, HARD=0.035).items()},
                     **{f"DegSE_{k}": 0.03 for k in ["SOFT", "MEDIUM", "HARD"]})
        # grid -> finish rank correlation at this circuit (2014+): how much quali matters
        res = con.sql(f"""SELECT x.grid, x.position FROM results x JOIN races r USING(season, round)
                          WHERE r.circuitId='{race['CircuitId']}' AND x.season>=2014 AND x.grid>0
                          AND regexp_matches(x.positionText, '^[0-9]+$')""").df()
        m["GridFinishRho"] = float(spearmanr(res["grid"], res["position"])[0]) if len(res) > 30 else 0.6
        lam = calibrate_lambda(grid, m, m["GridFinishRho"])
        m["TrafficSecPerGridSlot"] = lam
        conds.append(m)
        s = strategies(m); s.insert(0, "RaceKey", race["RaceKey"]); strat_all.append(s)
        u = undercut(m); u.insert(0, "RaceKey", race["RaceKey"]); uc_all.append(u)

        season_temp = tr.groupby("TeamKey")["TrackTemp"].mean()
        texp = m["TrackTempExp"] if pd.notna(m["TrackTempExp"]) else season_temp.mean()
        sens = grid["TeamKey"].map(tcond["TempSensitivityPctPer10C"]).fillna(0).values
        wet = grid["TeamKey"].map(tcond["WetDeltaPct"]).fillna(0).values
        a = aff[aff["ClusterName"] == cl].set_index("TeamKey")["DeltaVsTeamAvg"]
        affinity = 0.5 * grid["TeamKey"].map(a).fillna(0).values      # shrink: few races per cluster
        base_dT = (texp - grid["TeamKey"].map(season_temp).fillna(season_temp.mean()).values) / 10
        scen = {
            "Expected conditions": dict(adj=affinity + sens * base_dT),
            "Hot (+8°C track)":    dict(adj=affinity + sens * (base_dT + 0.8)),
            "Cool (-8°C track)":   dict(adj=affinity + sens * (base_dT - 0.8)),
            "Safety car":          dict(adj=affinity + sens * base_dT, noise=RACE_NOISE_S * 1.8, lam=lam * 0.6),
            "Rain":                dict(adj=affinity + wet, noise=RACE_NOISE_S * 2.2, dnf_mult=1.6),
        }
        for sname, sp in scen.items():
            gp, fin, pts, dnf = simulate(grid, m, sp["adj"], sp.get("lam", lam), sp.get("noise", RACE_NOISE_S),
                                         sp.get("dnf_mult", 1.0))
            d = grid[["DriverId", "DriverCode", "TeamKey"]].copy()
            d["RaceKey"], d["Scenario"] = race["RaceKey"], sname
            d["ExpGrid"] = gp.mean(0); d["PoleProb"] = (gp == 1).mean(0)
            d["WinProb"] = (fin == 1).mean(0); d["PodiumProb"] = (fin <= 3).mean(0)
            d["Top10Prob"] = ((fin <= 10) & ~dnf).mean(0); d["DNFProb"] = dnf.mean(0)
            d["ExpPoints"] = pts.mean(0)
            d["MeanFinish"] = np.nanmean(np.where(dnf, np.nan, fin), axis=0)
            drv_out.append(d)
            for t in grid["TeamKey"].unique():
                idx = np.where(grid["TeamKey"].values == t)[0]
                tp = pts[:, idx].sum(1)
                best = fin[:, idx].min(1)
                team_out.append(dict(RaceKey=race["RaceKey"], Scenario=sname, TeamKey=t,
                                     ExpPoints=tp.mean(), P10Points=np.percentile(tp, 10),
                                     P90Points=np.percentile(tp, 90), WinProb=(best == 1).mean(),
                                     PodiumProb=(best <= 3).mean(), PointsProb=(tp > 0).mean(),
                                     DoublePointsProb=((fin[:, idx] <= 10) & ~dnf[:, idx]).all(1).mean(),
                                     ExpBestFinish=best.mean(), PaceAdjPct=float(sp["adj"][idx].mean())))
            # constructors' championship final-position odds (only for the next race of this season)
            if sname == "Expected conditions" and race["Season"] == CURRENT_SEASON and race["RaceKey"] == cur_up["RaceKey"].min() and len(cur_up) == 1:
                teams = cs["TeamKey"].tolist()
                base = cs.set_index("TeamKey")
                tot = np.column_stack([base.loc[t, "points"] + pts[:, np.where(grid["TeamKey"].values == t)[0]].sum(1) for t in teams])
                wins = np.column_stack([base.loc[t, "wins"] + (fin[:, np.where(grid["TeamKey"].values == t)[0]].min(1) == 1) for t in teams])
                score = tot * 1000 + wins + rng.random(tot.shape) * 1e-3          # countback on wins
                final_pos = (-score).argsort(1).argsort(1) + 1
                for j, t in enumerate(teams):
                    for p in range(1, len(teams) + 1):
                        pr = (final_pos[:, j] == p).mean()
                        if pr > 0:
                            odds_out.append(dict(TeamKey=t, FinalPosition=p, Probability=pr,
                                                 CurrentPosition=base.loc[t, "position"]))

    # small dimensions so slicers on the outlook pages stay clean
    save(up[["RaceKey", "Season", "Round", "RaceName", "RaceLabel", "CircuitId", "CircuitName",
             "Country", "RaceDate", "DaysToRace"]], "dim_upcoming_race")
    save(pd.DataFrame({"Scenario": SCENARIOS, "ScenarioOrder": range(1, len(SCENARIOS) + 1)}), "dim_scenario")
    tch = rd("fact_team_circuit")
    nxt = up[["RaceKey", "CircuitId"]].merge(tch, on="CircuitId")
    save(nxt, "fact_next_circuit_history")
    dnames = rd("dim_driver").set_index("DriverId")["DriverName"]
    champ["EntityName"] = np.where(champ["Championship"] == "Constructors",
                                   champ["Entity"].map(lambda x: TEAMS.get(x, (x,))[0]),
                                   champ["Entity"].map(dnames))
    drv_team = ds.set_index("driverId")["constructorId"].map(
        lambda c: next((k for k, v in __import__("config").LINEAGE.items() if c in v), None))
    champ.loc[champ["Championship"] == "Drivers", "TeamKey"] = champ["Entity"].map(drv_team)
    cond_df = save(pd.DataFrame(conds), "fact_upcoming_conditions")
    save(pd.concat(strat_all), "fact_strategy")
    save(pd.concat(uc_all), "fact_undercut")
    drv = save(pd.concat(drv_out), "fact_driver_outlook")
    team = save(pd.DataFrame(team_out), "fact_team_outlook")
    odds = save(pd.DataFrame(odds_out), "fact_championship_odds")
    save(champ, "fact_championship")
    briefs(team, cond_df, pd.concat(strat_all), tcond, champ, odds, grid)


def briefs(team, cond, strat, tcond, champ, odds, grid):
    """Grounded text: every number below comes from a table on the dashboard."""
    kpi = rd("fact_team_kpi").set_index("TeamKey")
    rows = []
    for (rk, t), g in team.groupby(["RaceKey", "TeamKey"]):
        c = cond[cond["RaceKey"] == rk].iloc[0]
        b = g.set_index("Scenario")
        e = b.loc["Expected conditions"]
        best_s = b["ExpPoints"].idxmax(); worst_s = b["ExpPoints"].idxmin()
        st = strat[strat["RaceKey"] == rk]
        s_avg = st.sort_values("RankMaxAverage").iloc[0]
        s_safe = st.sort_values("RankProtectWorstCase").iloc[0]
        lines = [f"Expected {e['ExpPoints']:.1f} pts (P10 {e['P10Points']:.0f} / P90 {e['P90Points']:.0f}); "
                 f"podium {e['PodiumProb']:.0%}, both cars in points {e['DoublePointsProb']:.0%}."]
        lines.append(f"Best case: {best_s} ({b.loc[best_s,'ExpPoints']:.1f} pts). "
                     f"Worst case: {worst_s} ({b.loc[worst_s,'ExpPoints']:.1f} pts).")
        rho = c["GridFinishRho"]
        if rho > 0.65:
            lines.append(f"Qualifying is the lever: grid-to-finish correlation here is {rho:.2f}, so track position decides the race.")
        else:
            lines.append(f"Race pace matters more than grid here (grid-to-finish correlation {rho:.2f}); prioritise long-run set-up.")
        lines.append(f"Strategy: {s_avg['Strategy']} (pit {s_avg['PitWindow']}) maximises the average; "
                     f"{s_safe['Strategy']} protects the worst case.")
        if t in tcond.index and pd.notna(tcond.loc[t, "TempSensitivityPctPer10C"]) and pd.notna(c["TrackTempExp"]):
            s = tcond.loc[t, "TempSensitivityPctPer10C"]
            lines.append(f"Expected track {c['TrackTempExp']:.0f}°C; team pace shifts {s:+.2f}% per +10°C "
                         f"({'cooler helps' if s > 0 else 'heat helps'}).")
        if t in kpi.index and kpi.loc[t, "ReliabilityPct"] < 88:
            lines.append(f"Reliability risk: {kpi.loc[t,'ReliabilityPct']:.0f}% finish rate this season - protect the car.")
        cc = champ[(champ["Championship"] == "Constructors") & (champ["Entity"] == t)]
        if len(cc):
            pos = int(cc["Position"].iloc[0])
            near = champ[(champ["Championship"] == "Constructors") &
                         ((champ["Points"] - cc["Points"].iloc[0]).abs() <= cc["MaxPointsAvailable"].iloc[0]) &
                         (champ["Entity"] != t)]
            if len(near):
                o = odds[(odds["TeamKey"] == t) & (odds["FinalPosition"] == pos)]["Probability"].sum() if len(odds) else np.nan
                rivals = ", ".join(TEAMS.get(x, (x,))[0] for x in near["Entity"])
                lines.append(f"Championship: P{pos}, live fight with {rivals}; chance to hold P{pos}: {o:.0%}.")
        rows.append(dict(RaceKey=rk, TeamKey=t, Brief="\n".join(lines),
                         Headline=lines[0], StrategyCall=lines[3], KeyLever=lines[2]))
    save(pd.DataFrame(rows), "fact_team_brief")


if __name__ == "__main__":
    main()
