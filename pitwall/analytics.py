"""Analytics + data mining over the warehouse -> star-schema CSVs for Power BI.

Every number the dashboard shows is produced here or in outlook.py, so it can
be traced back to a query. Assumptions are named constants, not hidden.
"""
import duckdb
import numpy as np
import pandas as pd
from sklearn.cluster import KMeans

from config import (WAREHOUSE, PBI_DATA, TEAMS, LINEAGE, CURRENT_SEASON, car_image)

FUEL_S_PER_LAP = 0.055      # ASSUMED fuel burn effect (not published by FIA)
DRY = ["SOFT", "MEDIUM", "HARD"]
TODAY = pd.Timestamp.today().normalize()

con = duckdb.connect(str(WAREHOUSE), read_only=True)
q = lambda sql: con.sql(sql).df()


def save(df, name):
    df.to_csv(PBI_DATA / f"{name}.csv", index=False, encoding="utf-8")
    print(f"{name:32s} {len(df):>8,d} rows")
    return df


def race_key(season, rnd):
    return season * 100 + rnd


# ---------------------------------------------------------------- dimensions
def era(y):
    if y < 1961: return "1950-60 Front-engine"
    if y < 1966: return "1961-65 1.5L"
    if y < 1977: return "1966-76 3.0L / DFV"
    if y < 1989: return "1977-88 Ground effect & Turbo"
    if y < 2006: return "1989-2005 V10 / V12"
    if y < 2014: return "2006-13 V8"
    if y < 2022: return "2014-21 Hybrid V6"
    if y < 2026: return "2022-25 Ground effect"
    return "2026+ New regulations"


def build_dims():
    races = q("SELECT r.*, c.circuitName, c.locality, c.country FROM races r LEFT JOIN circuits c USING(circuitId)")
    races["RaceKey"] = race_key(races["season"], races["round"])
    races["RaceDate"] = pd.to_datetime(races["date"])
    races["Status"] = np.where(races["RaceDate"] < TODAY, "Completed", "Upcoming")
    # a race in the future is upcoming; today's race stays upcoming until results land
    done = set(q("SELECT DISTINCT season*100+round k FROM results")["k"])
    races.loc[(races["RaceDate"] >= TODAY) & ~races["RaceKey"].isin(done), "Status"] = "Upcoming"
    races.loc[(races["RaceDate"] >= TODAY) & races["RaceKey"].isin(done), "Status"] = "Completed"
    races["DaysToRace"] = (races["RaceDate"] - TODAY).dt.days.where(races["Status"] == "Upcoming")
    races["Era"] = races["season"].map(era)
    races["RaceLabel"] = races["season"].astype(str) + " R" + races["round"].astype(str).str.zfill(2) + " " + races["raceName"]
    dim_race = races.rename(columns=dict(season="Season", round="Round", raceName="RaceName",
                                         circuitId="CircuitId", circuitName="CircuitName",
                                         locality="Locality", country="Country"))[
        ["RaceKey", "Season", "Round", "RaceName", "RaceLabel", "CircuitId", "CircuitName", "Locality",
         "Country", "RaceDate", "Status", "DaysToRace", "Era"]].sort_values("RaceKey")
    save(dim_race, "dim_race")

    circ = q("SELECT * FROM circuits").rename(columns=dict(
        circuitId="CircuitId", circuitName="CircuitName", locality="Locality", country="Country", lat="Lat", lon="Lon"))
    names = q("SELECT DISTINCT constructorId, constructorName FROM results")
    first = q("SELECT teamKey, MIN(season) s FROM results WHERE teamKey IS NOT NULL GROUP BY 1").set_index("teamKey")["s"]
    team = []
    for k, (nm, col) in TEAMS.items():
        anc = [names.set_index("constructorId")["constructorName"].get(a, a) for a in LINEAGE[k]]
        anc = [a for a, cid in zip(anc, LINEAGE[k]) if cid in set(names["constructorId"])] or [nm]
        team.append(dict(TeamKey=k, TeamName=nm, TeamColor=col, Lineage=" > ".join(dict.fromkeys(anc)),
                         FirstSeason=int(first.get(k, CURRENT_SEASON)), CarImageUrl=car_image(k)))
    save(pd.DataFrame(team).sort_values("TeamName"), "dim_team")

    drv = q(f"""SELECT driverId DriverId, any_value(code) Code, any_value(driverName) DriverName,
                any_value(driverNationality) Nationality, any_value(dob) DOB,
                arg_max(teamKey, season*100+round) LatestTeamKey, max(season) LastSeason,
                count(*) Starts FROM results GROUP BY 1""")
    drv["OnCurrentGrid"] = (drv["LastSeason"] == CURRENT_SEASON).astype(int)
    save(drv, "dim_driver")
    seasons = pd.DataFrame({"Season": sorted(races["season"].unique())})
    seasons["Era"] = seasons["Season"].map(era)
    save(seasons, "dim_season")
    return dim_race, circ


# ---------------------------------------------------------------- history
def build_history():
    r = q("SELECT * FROM results")
    r["RaceKey"] = race_key(r["season"], r["round"])
    r["IsClassified"] = r["positionText"].str.isdigit().astype(int)
    r["IsWin"] = (r["positionText"] == "1").astype(int)
    r["IsPodium"] = (r["IsClassified"].eq(1) & (r["position"] <= 3)).astype(int)
    r["IsPole"] = (r["grid"] == 1).astype(int)          # grid P1 = pole proxy (penalties aside)
    r["IsFrontRow"] = r["grid"].between(1, 2).astype(int)
    r["IsDNF"] = r["positionText"].isin(["R", "N", "D", "E"]).astype(int)
    r["IsStart"] = (~r["positionText"].isin(["W", "F"])).astype(int)
    r["IsPointsFinish"] = (r["points"] > 0).astype(int)
    r["PositionsGained"] = np.where((r["grid"] > 0) & (r["IsClassified"] == 1), r["grid"] - r["position"], np.nan)
    r["IsFastestLap"] = (r["fastestLapRank"] == 1).astype(int)
    fact = r.rename(columns=dict(season="Season", driverId="DriverId", constructorId="ConstructorId",
                                 constructorName="ConstructorName", teamKey="TeamKey", grid="Grid",
                                 position="Position", positionText="PositionText", points="Points",
                                 laps="Laps", status="Status"))[
        ["RaceKey", "Season", "DriverId", "ConstructorId", "ConstructorName", "TeamKey", "Grid", "Position",
         "PositionText", "Points", "Laps", "Status", "IsClassified", "IsWin", "IsPodium", "IsPole",
         "IsFrontRow", "IsDNF", "IsStart", "IsPointsFinish", "PositionsGained", "IsFastestLap"]]
    save(fact, "fact_results")

    # lineage team x season
    cs = q("""SELECT s.* FROM constructor_standings s JOIN (SELECT season, max(afterRound) m
              FROM constructor_standings GROUP BY 1) f ON s.season=f.season AND s.afterRound=f.m""")
    ds = q("""SELECT s.* FROM driver_standings s JOIN (SELECT season, max(afterRound) m
              FROM driver_standings GROUP BY 1) f ON s.season=f.season AND s.afterRound=f.m""")
    lin = fact[fact["TeamKey"].notna()]
    agg = lin.groupby(["TeamKey", "Season"]).agg(
        EntrantName=("ConstructorName", lambda s: " / ".join(dict.fromkeys(s))),
        Races=("RaceKey", "nunique"), Starts=("IsStart", "sum"), Points=("Points", "sum"),
        Wins=("IsWin", "sum"), Podiums=("IsPodium", "sum"), Poles=("IsPole", "sum"),
        DNFs=("IsDNF", "sum"), BestFinish=("Position", lambda s: s[lin.loc[s.index, "IsClassified"] == 1].min()),
        FastestLaps=("IsFastestLap", "sum")).reset_index()
    cs["TeamKey"] = cs["teamKey"]
    best = cs.dropna(subset=["TeamKey"]).groupby(["TeamKey", "season"])["position"].min().rename("ChampionshipPos")
    agg = agg.merge(best, left_on=["TeamKey", "Season"], right_index=True, how="left")
    agg["ConstructorsTitle"] = (agg["ChampionshipPos"] == 1).astype(int)
    champs = ds[ds["position"] == 1][["season", "driverId", "teamKey"]]
    dt = champs.dropna(subset=["teamKey"]).groupby(["teamKey", "season"]).size().rename("DriversTitle")
    agg = agg.merge(dt, left_on=["TeamKey", "Season"], right_index=True, how="left").fillna({"DriversTitle": 0})
    agg["Era"] = agg["Season"].map(era)
    save(agg, "fact_team_season")

    champs = champs.rename(columns=dict(season="Season", driverId="DriverId", teamKey="TeamKey"))
    save(champs, "fact_driver_champions")

    # team x circuit all-time record
    rc = q("SELECT season*100+round RaceKey, circuitId FROM races")
    tc = lin.merge(rc, on="RaceKey")
    tch = tc.groupby(["TeamKey", "circuitId"]).agg(
        Races=("RaceKey", "nunique"), Wins=("IsWin", "sum"), Podiums=("IsPodium", "sum"),
        Poles=("IsPole", "sum"), Points=("Points", "sum"), DNFs=("IsDNF", "sum"),
        AvgFinish=("Position", lambda s: s[tc.loc[s.index, "IsClassified"] == 1].mean()),
        BestFinish=("Position", lambda s: s[tc.loc[s.index, "IsClassified"] == 1].min()),
        LastWin=("Season", lambda s: s[tc.loc[s.index, "IsWin"] == 1].max())).reset_index()
    # modern-era (2014+) record at the circuit: more relevant than 1960s
    mod = tc[tc["Season"] >= 2014].groupby(["TeamKey", "circuitId"]).agg(
        ModernAvgFinish=("Position", lambda s: s[tc.loc[s.index, "IsClassified"] == 1].mean()),
        ModernPodiums=("IsPodium", "sum"), ModernRaces=("RaceKey", "nunique")).reset_index()
    tch = tch.merge(mod, on=["TeamKey", "circuitId"], how="left").rename(columns={"circuitId": "CircuitId"})
    save(tch, "fact_team_circuit")

    # grid -> finish conversion (data mining: empirical transition matrix)
    g = fact[(fact["Grid"].between(1, 20)) & (fact["Season"] >= 2014)].copy()
    g["Period"] = np.select([g["Season"] < 2022, g["Season"] < 2026], ["2014-21 Hybrid", "2022-25 Ground effect"], "2026")
    g["Outcome"] = np.select(
        [g["IsWin"] == 1, g["IsPodium"] == 1, g["IsPointsFinish"] == 1, g["IsClassified"] == 1],
        ["1 Win", "2 Podium (P2-3)", "3 Points (P4-10)", "4 No points"], "5 DNF")
    conv = g.groupby(["Period", "Grid", "Outcome"]).size().rename("N").reset_index()
    conv["Probability"] = conv["N"] / conv.groupby(["Period", "Grid"])["N"].transform("sum")
    save(conv, "fact_grid_conversion")
    return fact


# ---------------------------------------------------------------- laps / 2026
def load_laps():
    l = q("SELECT * FROM laps")
    l["TrackStatus"] = l["TrackStatus"].astype(str).str.replace(r"\.0$", "", regex=True)
    l["RaceKey"] = race_key(l["Year"], l["Round"])
    l = l[l["LapTime_sec"].notna() | l["PitInTime_sec"].notna()]
    med = l.groupby("RaceKey")["LapTime_sec"].transform("median")
    l["IsClean"] = ((l["LapNumber"] > 1) & l["PitInTime_sec"].isna() & l["PitOutTime_sec"].isna()
                    & (l["TrackStatus"] == "1") & (l["IsAccurate"] == True)
                    & l["Compound"].isin(DRY) & (l["LapTime_sec"] < med * 1.07)).astype(int)
    l["FuelCorrLap"] = l["LapTime_sec"] + FUEL_S_PER_LAP * (l["LapNumber"] - 1)
    return l


def tyre_deg(l):
    """Within-stint OLS of fuel-corrected lap time on tyre age, per race/team/compound."""
    c = l[l["IsClean"] == 1].copy()
    key = ["RaceKey", "Driver", "Stint"]
    c["n_st"] = c.groupby(key)["LapNumber"].transform("count")
    c = c[c["n_st"] >= 5]
    c["y"] = c["FuelCorrLap"] - c.groupby(key)["FuelCorrLap"].transform("mean")
    c["x"] = c["TyreLife"] - c.groupby(key)["TyreLife"].transform("mean")
    c = c[c["y"].abs() < 2.5]
    rows = []
    for (rk, team, comp), g in c.groupby(["RaceKey", "teamKey", "Compound"]):
        sxx = (g["x"] ** 2).sum()
        if len(g) < 10 or sxx <= 0:
            continue
        b = (g["x"] * g["y"]).sum() / sxx
        res = g["y"] - b * g["x"]
        se = np.sqrt((res ** 2).sum() / (len(g) - 1) / sxx)
        r2 = 1 - (res ** 2).sum() / max((g["y"] ** 2).sum(), 1e-9)
        rows.append(dict(RaceKey=rk, TeamKey=team, Compound=comp, DegPerLap=b, SE=se,
                         CI_Low=b - 1.96 * se, CI_High=b + 1.96 * se, R2=r2, Laps=len(g),
                         Stints=g.groupby(["Driver", "Stint"]).ngroups))
    d = pd.DataFrame(rows)
    save(d, "fact_tyre_deg_race")
    cur = d[d["RaceKey"] // 100 == CURRENT_SEASON]
    s = cur.groupby(["TeamKey", "Compound"]).agg(
        DegPerLap=("DegPerLap", "median"), Mean=("DegPerLap", "mean"), Sd=("DegPerLap", "std"),
        Races=("RaceKey", "nunique"), Laps=("Laps", "sum"), MedianR2=("R2", "median")).reset_index()
    s["CI_Low"] = s["Mean"] - 1.96 * s["Sd"] / np.sqrt(s["Races"])
    s["CI_High"] = s["Mean"] + 1.96 * s["Sd"] / np.sqrt(s["Races"])
    field = cur.groupby("Compound")["DegPerLap"].median()
    s["VsFieldPct"] = (s["DegPerLap"] / s["Compound"].map(field) - 1) * 100
    save(s, "fact_tyre_deg_season")
    return d


def race_conditions(l):
    w = q("SELECT * FROM weather WHERE Session='R'")
    w["RaceKey"] = race_key(w["Year"], w["Round"])
    wa = w.groupby("RaceKey").agg(AirTemp=("AirTemp", "mean"), TrackTemp=("TrackTemp", "mean"),
                                  TrackTempMax=("TrackTemp", "max"), Humidity=("Humidity", "mean"),
                                  WindSpeed=("WindSpeed", "mean"),
                                  RainShare=("Rainfall", lambda s: s.astype(str).str.lower().eq("true").mean()))
    ls = l.groupby("RaceKey").agg(
        Laps=("LapNumber", "max"),
        SCLapShare=("TrackStatus", lambda s: s.str.contains("4").mean()),
        VSCLapShare=("TrackStatus", lambda s: s.str.contains("6|7").mean()),
        WetLapShare=("Compound", lambda s: s.isin(["INTERMEDIATE", "WET"]).mean()),
        TopSpeed=("SpeedST", lambda s: s.quantile(0.9)),
        TrapSpeedMean=("SpeedI2", "median"),
        MedianLap=("LapTime_sec", "median"))
    # pit lane time: PitOut(lap n+1) - PitIn(lap n) for the same driver
    p = l.sort_values(["RaceKey", "Driver", "LapNumber"]).copy()
    p["NextOut"] = p.groupby(["RaceKey", "Driver"])["PitOutTime_sec"].shift(-1)
    p["NextCompound"] = p.groupby(["RaceKey", "Driver"])["Compound"].shift(-1)
    stops = p[p["PitInTime_sec"].notna() & p["NextOut"].notna()].copy()
    stops["PitLaneTime"] = stops["NextOut"] - stops["PitInTime_sec"]
    stops = stops[stops["PitLaneTime"].between(10, 60)]
    save(stops.rename(columns={"Driver": "DriverCode", "teamKey": "TeamKey", "LapNumber": "Lap",
                               "Compound": "CompoundFrom", "NextCompound": "CompoundTo"})[
        ["RaceKey", "DriverCode", "TeamKey", "Lap", "PitLaneTime", "CompoundFrom", "CompoundTo"]], "fact_pitstops")
    ls["PitLaneTime"] = stops.groupby("RaceKey")["PitLaneTime"].median()
    # overtaking proxy: on-track position changes per driver-lap (pit laps excluded)
    o = l.sort_values(["RaceKey", "Driver", "LapNumber"]).copy()
    o["dPos"] = o.groupby(["RaceKey", "Driver"])["Position"].diff().abs()
    o = o[(o["IsClean"] == 1)]
    ls["PosChangesPerLap"] = o.groupby("RaceKey")["dPos"].mean()
    cond = wa.join(ls, how="outer").reset_index()
    cond["HadSafetyCar"] = (cond["SCLapShare"] > 0).astype(int)
    cond["IsWet"] = ((cond["WetLapShare"] > 0.10) | (cond["RainShare"] > 0.10)).astype(int)
    return cond, stops


def circuit_clusters(cond, deg):
    """Data mining: k-means on circuit fingerprints (z-scored within season)."""
    d = cond.copy()
    soft = deg[deg["Compound"].isin(["SOFT", "MEDIUM"])].groupby("RaceKey")["DegPerLap"].median()
    d["Deg"] = d["RaceKey"].map(soft)
    d["Season"] = d["RaceKey"] // 100
    feats = ["TopSpeed", "TrapSpeedMean", "PitLaneTime", "PosChangesPerLap", "Deg", "SCLapShare", "TrackTemp"]
    d = d.dropna(subset=feats[:4])
    for f in feats:
        d[f] = d[f].fillna(d.groupby("Season")[f].transform("median"))
        d["z_" + f] = d.groupby("Season")[f].transform(lambda s: (s - s.mean()) / (s.std() or 1))
    rc = q("SELECT season*100+round RaceKey, circuitId CircuitId FROM races")
    d = d.merge(rc, on="RaceKey")
    zf = ["z_" + f for f in feats]
    prof = d.groupby("CircuitId")[zf + feats].mean().reset_index()
    km = KMeans(n_clusters=4, n_init=25, random_state=0).fit(prof[zf])
    prof["Cluster"] = km.labels_
    cen = pd.DataFrame(km.cluster_centers_, columns=zf)
    words = {"TopSpeed": ("High top speed", "Low top speed"),
             "TrapSpeedMean": ("Fast flowing", "Slow corners"),
             "PitLaneTime": ("Long pit loss", "Short pit loss"),
             "PosChangesPerLap": ("Overtaking-friendly", "Hard to overtake"),
             "Deg": ("High tyre wear", "Low tyre wear"),
             "SCLapShare": ("Safety-car prone", "Few safety cars"),
             "TrackTemp": ("Hot track", "Cool track")}
    names = {}
    for i, row in cen.iterrows():
        top = row.abs().sort_values(ascending=False).index[:2]
        names[int(i)] = " · ".join(words[z[2:]][0 if row[z] > 0 else 1] for z in top)
    prof["ClusterName"] = prof["Cluster"].map(names)
    save(prof, "fact_circuit_profile")
    d = d.merge(prof[["CircuitId", "ClusterName"]], on="CircuitId")
    out = d[["RaceKey", "CircuitId", "ClusterName", "AirTemp", "TrackTemp", "TrackTempMax", "Humidity",
             "WindSpeed", "RainShare", "Laps", "SCLapShare", "VSCLapShare", "WetLapShare", "TopSpeed",
             "PitLaneTime", "PosChangesPerLap", "Deg", "HadSafetyCar", "IsWet"]]
    # keep races that failed clustering inputs too
    miss = cond[~cond["RaceKey"].isin(out["RaceKey"])].merge(rc, on="RaceKey", how="left")
    out = pd.concat([out, miss.merge(prof[["CircuitId", "ClusterName"]], on="CircuitId", how="left")],
                    ignore_index=True)[out.columns]
    save(out, "fact_race_conditions")
    return prof, out


def team_form(l, cond):
    cur = l[(l["Year"] == CURRENT_SEASON) & (l["IsClean"] == 1)]
    tm = cur.groupby(["RaceKey", "teamKey"])["FuelCorrLap"].median().rename("TeamMedLap").reset_index()
    tm["RacePaceGapPct"] = (tm["TeamMedLap"] / tm.groupby("RaceKey")["TeamMedLap"].transform("min") - 1) * 100
    dm = cur.groupby(["RaceKey", "Driver", "teamKey"])["FuelCorrLap"].median().rename("DrvMedLap").reset_index()
    dm = dm.merge(tm.groupby("RaceKey")["TeamMedLap"].min().rename("Best"), on="RaceKey")
    dm["DriverPaceGapPct"] = (dm["DrvMedLap"] / dm["Best"] - 1) * 100
    spd = l[l["Year"] == CURRENT_SEASON].groupby(["RaceKey", "teamKey"])["SpeedST"].quantile(0.9).rename("TopSpeed")

    qc = q(f"SELECT * FROM quali_current WHERE season={CURRENT_SEASON}")
    for c in ["Q1", "Q2", "Q3"]:
        qc[c + "s"] = pd.to_timedelta("00:0" + qc[c].fillna("").where(qc[c].fillna("").str.count(":") == 1, ""),
                                      errors="coerce").dt.total_seconds()
    qc["Best"] = qc[["Q3s", "Q2s", "Q1s"]].min(axis=1)
    qc["RaceKey"] = race_key(qc["season"], qc["round"])
    qc["QualiGapPct"] = (qc["Best"] / qc.groupby("RaceKey")["Best"].transform("min") - 1) * 100
    tq = qc.groupby(["RaceKey", "teamKey"]).agg(QualiGapPct=("QualiGapPct", "min"),
                                               BestQualiPos=("position", "min")).reset_index()

    res = q(f"SELECT * FROM results WHERE season={CURRENT_SEASON}")
    res["RaceKey"] = race_key(res["season"], res["round"])
    res["cls"] = res["positionText"].str.isdigit()
    tr = res.groupby(["RaceKey", "teamKey"]).agg(
        Points=("points", "sum"), BestFinish=("position", lambda s: s[res.loc[s.index, "cls"]].min()),
        AvgFinish=("position", lambda s: s[res.loc[s.index, "cls"]].mean()), AvgGrid=("grid", "mean"),
        DNFs=("positionText", lambda s: s.isin(["R", "N", "D", "E"]).sum())).reset_index()
    sp = q(f"SELECT season*100+round RaceKey, teamKey, sum(points) SprintPoints FROM sprint WHERE season={CURRENT_SEASON} GROUP BY 1,2") \
        if "sprint" in con.sql("SHOW TABLES").df()["name"].values else pd.DataFrame(columns=["RaceKey", "teamKey", "SprintPoints"])
    tr = tr.merge(sp, on=["RaceKey", "teamKey"], how="left").fillna({"SprintPoints": 0})
    tr["WeekendPoints"] = tr["Points"] + tr["SprintPoints"]
    tr = tr.sort_values("RaceKey")
    tr["CumPoints"] = tr.groupby("teamKey")["WeekendPoints"].cumsum()
    tr["ChampPosAfter"] = tr.groupby("RaceKey")["CumPoints"].rank(ascending=False, method="min")
    f = tr.merge(tq, on=["RaceKey", "teamKey"], how="left").merge(tm, on=["RaceKey", "teamKey"], how="left") \
          .merge(spd.reset_index(), on=["RaceKey", "teamKey"], how="left")
    f = f.merge(cond[["RaceKey", "TrackTemp", "IsWet", "HadSafetyCar", "ClusterName"]], on="RaceKey", how="left")
    f["RacePaceRank"] = f.groupby("RaceKey")["RacePaceGapPct"].rank()
    f["QualiPaceRank"] = f.groupby("RaceKey")["QualiGapPct"].rank()
    save(f.rename(columns={"teamKey": "TeamKey"}), "fact_team_race")

    # driver-level race facts
    res["Grid"] = res["grid"]
    dr = res.rename(columns={"driverId": "DriverId", "teamKey": "TeamKey", "code": "DriverCode",
                             "points": "Points", "position": "Finish", "positionText": "FinishText"})
    dr = dr.merge(qc[["RaceKey", "driverId", "position", "QualiGapPct"]].rename(
        columns={"driverId": "DriverId", "position": "QualiPos"}), on=["RaceKey", "DriverId"], how="left")
    dr = dr.merge(dm.rename(columns={"Driver": "DriverCode"})[["RaceKey", "DriverCode", "DriverPaceGapPct"]],
                  on=["RaceKey", "DriverCode"], how="left")
    spd_d = q(f"SELECT season*100+round RaceKey, driverId DriverId, points SprintPoints FROM sprint WHERE season={CURRENT_SEASON}")
    dr = dr.merge(spd_d, on=["RaceKey", "DriverId"], how="left").fillna({"SprintPoints": 0})
    dr["WeekendPoints"] = dr["Points"] + dr["SprintPoints"]
    dr = dr.sort_values("RaceKey")
    dr["CumPoints"] = dr.groupby("DriverId")["WeekendPoints"].cumsum()
    save(dr[["RaceKey", "DriverId", "DriverCode", "TeamKey", "Grid", "QualiPos", "QualiGapPct", "Finish",
             "FinishText", "Points", "SprintPoints", "WeekendPoints", "CumPoints", "DriverPaceGapPct", "status"]].rename(columns={"status": "Status"}),
         "fact_driver_race")
    return f, dm, qc, res


def team_conditions(f, prof):
    """How each team's pace responds to conditions (2026, data-mined)."""
    rows = []
    for t, g in f.groupby("teamKey"):
        dry = g[(g["IsWet"] == 0) & g["RacePaceGapPct"].notna() & g["TrackTemp"].notna()]
        slope = np.polyfit(dry["TrackTemp"], dry["RacePaceGapPct"], 1)[0] * 10 if len(dry) >= 5 else np.nan
        wet = g[g["IsWet"] == 1]["RacePaceGapPct"].mean() - dry["RacePaceGapPct"].mean() if (g["IsWet"] == 1).any() else np.nan
        base = g["RacePaceGapPct"].mean()
        sc = g.groupby("HadSafetyCar")["WeekendPoints"].mean()
        rows.append(dict(
            TeamKey=t, AvgRacePaceGapPct=base, AvgQualiGapPct=g["QualiGapPct"].mean(),
            TempSensitivityPctPer10C=slope, WetDeltaPct=wet,
            SCPointsDelta=sc.get(1, np.nan) - sc.get(0, np.nan),
            QualiVsRaceRankDelta=(g["QualiPaceRank"] - g["RacePaceRank"]).mean()))
    tc = pd.DataFrame(rows)
    aff = f.groupby(["teamKey", "ClusterName"]).agg(RacePaceGapPct=("RacePaceGapPct", "mean"),
                                                    Points=("WeekendPoints", "mean"),
                                                    Races=("RaceKey", "nunique")).reset_index()
    aff["DeltaVsTeamAvg"] = aff["RacePaceGapPct"] - aff["teamKey"].map(tc.set_index("TeamKey")["AvgRacePaceGapPct"])
    save(aff.rename(columns={"teamKey": "TeamKey"}), "fact_team_cluster_affinity")

    def verdict(r):
        notes = []
        if pd.notna(r["TempSensitivityPctPer10C"]):
            notes.append(("Stronger in cooler conditions" if r["TempSensitivityPctPer10C"] > 0.05 else
                          "Stronger in hot conditions" if r["TempSensitivityPctPer10C"] < -0.05 else
                          "Temperature-neutral"))
        if pd.notna(r["WetDeltaPct"]):
            notes.append("Gains in the wet" if r["WetDeltaPct"] < -0.1 else "Loses in the wet" if r["WetDeltaPct"] > 0.1 else "Wet-neutral")
        notes.append("Qualifying car (race pace drops)" if r["QualiVsRaceRankDelta"] < -0.75 else
                     "Race car (better on Sunday)" if r["QualiVsRaceRankDelta"] > 0.75 else "Balanced quali/race")
        return "; ".join(notes)
    tc["ConditionProfile"] = tc.apply(verdict, axis=1)
    save(tc, "fact_team_conditions")
    return tc, aff


def team_kpis(f, res, stops):
    k = f.groupby("teamKey").agg(
        Points=("WeekendPoints", "sum"), Races=("RaceKey", "nunique"),
        AvgQualiGapPct=("QualiGapPct", "mean"), AvgRacePaceGapPct=("RacePaceGapPct", "mean"),
        DNFs=("DNFs", "sum"), BestFinish=("BestFinish", "min")).reset_index()
    rr = res.copy()
    rr["cls"] = rr["positionText"].str.isdigit()
    k2 = rr.groupby("teamKey").agg(
        Wins=("positionText", lambda s: (s == "1").sum()),
        Podiums=("position", lambda s: ((s <= 3) & rr.loc[s.index, "cls"]).sum()),
        Poles=("grid", lambda s: (s == 1).sum()), FrontRows=("grid", lambda s: s.between(1, 2).sum()),
        PointsFinishes=("points", lambda s: (s > 0).sum()), Entries=("driverId", "count"),
        AvgGrid=("grid", lambda s: s[s > 0].mean()),
        AvgFinish=("position", lambda s: s[rr.loc[s.index, "cls"]].mean())).reset_index()
    k = k.merge(k2, on="teamKey")
    k["PositionsGainedPerRace"] = k["AvgGrid"] - k["AvgFinish"]
    k["ReliabilityPct"] = (1 - k["DNFs"] / k["Entries"]) * 100
    k["PointsFinishRatePct"] = k["PointsFinishes"] / k["Entries"] * 100
    ordered = f.sort_values("RaceKey")
    last5 = ordered.groupby("teamKey").tail(5).groupby("teamKey")["WeekendPoints"].mean()
    first5 = ordered.groupby("teamKey").head(5).groupby("teamKey")["WeekendPoints"].mean()
    k["PointsPerRaceLast5"] = k["teamKey"].map(last5)
    k["PointsPerRaceFirst5"] = k["teamKey"].map(first5)
    k["DevelopmentTrend"] = k["PointsPerRaceLast5"] - k["PointsPerRaceFirst5"]
    pace5 = ordered.groupby("teamKey").tail(5).groupby("teamKey")["RacePaceGapPct"].mean()
    k["RacePaceGapLast5Pct"] = k["teamKey"].map(pace5)
    cur_st = stops[stops["RaceKey"] // 100 == CURRENT_SEASON]
    field = cur_st.groupby("RaceKey")["PitLaneTime"].median()
    cur_st = cur_st.assign(Delta=cur_st["PitLaneTime"] - cur_st["RaceKey"].map(field))
    k["PitLaneDeltaVsField"] = k["teamKey"].map(cur_st.groupby("teamKey")["Delta"].median())
    k["PitStops"] = k["teamKey"].map(cur_st.groupby("teamKey").size())
    off = q(f"""SELECT teamKey, position FROM constructor_standings WHERE season={CURRENT_SEASON}
               AND afterRound=(SELECT max(afterRound) FROM constructor_standings WHERE season={CURRENT_SEASON})""")
    k["ChampionshipPos"] = k["teamKey"].map(off.set_index("teamKey")["position"])
    k = k.sort_values("ChampionshipPos")
    k["GapToAhead"] = k["Points"].shift(1) - k["Points"]
    k["GapToBehind"] = k["Points"] - k["Points"].shift(-1)
    save(k.rename(columns={"teamKey": "TeamKey"}), "fact_team_kpi")


def teammate_h2h(res, qc):
    rows = []
    for (rk, t), g in res.groupby(["RaceKey", "teamKey"]):
        if len(g) != 2:
            continue
        a, b = g.sort_values("driverId").to_dict("records")
        def finish_key(x):
            return x["position"] if str(x["positionText"]).isdigit() else 99
        qa = qc[(qc["RaceKey"] == rk) & (qc["driverId"] == a["driverId"])]["position"]
        qb = qc[(qc["RaceKey"] == rk) & (qc["driverId"] == b["driverId"])]["position"]
        rows.append(dict(RaceKey=rk, TeamKey=t, DriverA=a["driverId"], DriverB=b["driverId"],
                         RaceA=int(finish_key(a) < finish_key(b)), RaceB=int(finish_key(b) < finish_key(a)),
                         QualiA=int(len(qa) and len(qb) and qa.iloc[0] < qb.iloc[0]),
                         QualiB=int(len(qa) and len(qb) and qb.iloc[0] < qa.iloc[0]),
                         PointsA=a["points"], PointsB=b["points"]))
    h = pd.DataFrame(rows)
    # pairs change during a season; summarise per pair
    s = h.groupby(["TeamKey", "DriverA", "DriverB"]).sum(numeric_only=True).drop(columns="RaceKey").reset_index()
    s["Races"] = h.groupby(["TeamKey", "DriverA", "DriverB"]).size().values
    save(s, "fact_teammate_h2h")


def laps_out(l):
    keep = l[l["Year"] >= CURRENT_SEASON - 1]
    save(keep.rename(columns={"Driver": "DriverCode", "teamKey": "TeamKey", "LapTime_sec": "LapTime",
                              "Sector1Time_sec": "S1", "Sector2Time_sec": "S2", "Sector3Time_sec": "S3"})[
        ["RaceKey", "DriverCode", "TeamKey", "LapNumber", "LapTime", "FuelCorrLap", "S1", "S2", "S3",
         "Compound", "TyreLife", "Stint", "Position", "TrackStatus", "IsClean", "SpeedST"]], "fact_laps")


def corner_loss():
    """Corner-by-corner time loss vs the fastest team at the next circuit (quali telemetry).

    Speed traces are resampled onto a common 10 m grid; time = integral of dx/v.
    Zones run from the midpoint between corners, so zone losses sum to the lap gap.
    """
    tabs = set(con.sql("SHOW TABLES").df()["name"])
    if not {"telemetry", "corners"} <= tabs:
        return
    tel, cor = q("SELECT * FROM telemetry"), q("SELECT * FROM corners")
    last = tel["Year"].max()
    tel, cor = tel[tel["Year"] == last], cor[cor["Year"] == last].sort_values("Distance")
    # distance comes from integrated speed (drifts a few %); rescale each lap to a common length
    L = tel.groupby("Team")["Distance"].max().median()
    tel["Distance"] = tel["Distance"] / tel.groupby("Team")["Distance"].transform("max") * L
    grid = np.arange(0, L + 0.01, 10.0)
    rows, trace = [], []
    for team, g in tel.groupby("Team"):
        g = g.sort_values("Distance").drop_duplicates("Distance")
        v = np.interp(grid, g["Distance"], g["Speed"]) / 3.6
        thr = np.interp(grid, g["Distance"], g["Throttle"])
        # real timestamps: t(d) by interpolation, then pinned to the official lap time
        t = np.interp(grid, g["Distance"], g["Time"])
        t = (t - t[0]) * g["LapTime_sec"].iloc[0] / (g["Time"].max() - t[0])
        rows.append(dict(Team=team, Driver=g["Driver"].iloc[0], t=t, LapTime=g["LapTime_sec"].iloc[0]))
        trace.append(pd.DataFrame(dict(Team=team, TeamKey=g["teamKey"].iloc[0], Driver=g["Driver"].iloc[0],
                                       Distance=grid, Speed=v * 3.6, Throttle=thr)))
    trace = pd.concat(trace)
    save(trace.iloc[::2], "fact_speed_trace")
    best = min(rows, key=lambda r: r["t"][-1])
    cd = cor["Distance"].values
    edges = np.concatenate([[0], (cd[:-1] + cd[1:]) / 2, [grid[-1]]])
    out = []
    for r in rows:
        delta = r["t"] - best["t"]
        for i, n in enumerate(cor["Number"].astype(int).astype(str) + cor["Letter"].fillna("").astype(str)):
            a, b = np.searchsorted(grid, edges[i]), min(np.searchsorted(grid, edges[i + 1]), len(grid) - 1)
            out.append(dict(Team=r["Team"], Driver=r["Driver"], Corner="T" + n, CornerOrder=i + 1,
                            ZoneStart=edges[i], ZoneEnd=edges[i + 1], TimeLoss=delta[b] - delta[a],
                            Reference=best["Team"]))
    o = pd.DataFrame(out)
    o["TeamKey"] = o["Team"].map(__import__("config").FASTF1_TEAM)
    check = o.groupby("Team")["TimeLoss"].sum()
    gap = pd.Series({r["Team"]: r["t"][-1] - best["t"][-1] for r in rows})
    official = pd.Series({r["Team"]: r["LapTime"] - best["LapTime"] for r in rows})
    print(f"  corner-loss check vs OFFICIAL lap gaps: max |sum(zones) - official gap| = "
          f"{(check - official).abs().max():.3f} s (gate: < 0.2 s)")
    o["OfficialGap"] = o["Team"].map(official)
    save(o, "fact_corner_loss")
    save(cor.rename(columns={"Number": "CornerNumber"})[["CornerNumber", "Letter", "Distance", "X", "Y", "Angle"]],
         "fact_corners")


NAT_ISO = {"British": "gb", "American": "us", "Italian": "it", "French": "fr", "German": "de",
           "Brazilian": "br", "Argentine": "ar", "Swiss": "ch", "South African": "za", "Belgian": "be",
           "Japanese": "jp", "Dutch": "nl", "Australian": "au", "Austrian": "at", "Spanish": "es",
           "Canadian": "ca", "New Zealander": "nz", "Swedish": "se", "Finnish": "fi", "Mexican": "mx",
           "Russian": "ru", "Irish": "ie", "Danish": "dk", "Uruguayan": "uy", "Portuguese": "pt",
           "Rhodesian": "zw", "East German": "de", "Venezuelan": "ve", "Monegasque": "mc", "Colombian": "co",
           "Indian": "in", "Thai": "th", "Indonesian": "id", "Czech": "cz", "Polish": "pl", "Hungarian": "hu",
           "Liechtensteiner": "li", "Chilean": "cl", "Malaysian": "my", "Chinese": "cn", "Argentinian": "ar"}


def flag(nat):
    iso = NAT_ISO.get(nat)
    return f"https://flagcdn.com/w40/{iso}.png" if iso else None


def drivers_out(fact):
    """All-time driver careers, DNF reasons, head-to-head pickers (Drivers page)."""
    r = fact
    names = q("SELECT driverId, any_value(driverName) n, any_value(driverNationality) nat FROM results GROUP BY 1")
    fin = q("""SELECT s.season, s.driverId, s.position, s.points FROM driver_standings s JOIN (SELECT season,
               max(afterRound) m FROM driver_standings GROUP BY 1) f ON s.season=f.season AND s.afterRound=f.m""")
    lead = fin[fin["position"] == 1].set_index("season")
    second = fin[fin["position"] == 2].set_index("season")["points"]
    # current-season leader only counts once the title is mathematically decided (max 25 + 8 per weekend left)
    left = len(q(f"SELECT 1 FROM races WHERE season={CURRENT_SEASON} AND CAST(date AS DATE) > current_date")) * 33
    ok = [y for y in lead.index if y < CURRENT_SEASON or lead.loc[y, "points"] - second.get(y, 0) > left]
    champs = lead.loc[ok].groupby("driverId").size().rename("t").reset_index()
    c = r.groupby("DriverId").agg(Races=("IsStart", "sum"), Wins=("IsWin", "sum"), Podiums=("IsPodium", "sum"),
                                  Poles=("IsPole", "sum"), Points=("Points", "sum"), DNFs=("IsDNF", "sum"),
                                  FirstSeason=("Season", "min"), LastSeason=("Season", "max")).reset_index()
    c = c.merge(names, left_on="DriverId", right_on="driverId").drop(columns="driverId")
    c = c.rename(columns={"n": "DriverName", "nat": "Nationality"})
    c["Titles"] = c["DriverId"].map(champs.set_index("driverId")["t"]).fillna(0).astype(int)
    c["Defeats"] = c["Races"] - c["Wins"]
    c["Career"] = c["FirstSeason"].astype(str) + " - " + c["LastSeason"].astype(str)
    c["FlagUrl"] = c["Nationality"].map(flag)
    hs = q("SELECT DriverId, arg_max(HeadshotUrl, Year*100+Round) h FROM session_results GROUP BY 1")
    big = hs.set_index("DriverId")["h"].str.replace("/1col/", "/4col/", regex=False)
    c["HeadshotUrl"] = c["DriverId"].map(big)
    # current grid: one row per driver of the latest race, with photo and season numbers
    last = q(f"""SELECT driverId DriverId, code Code, number Number, teamKey TeamKey FROM results
                 WHERE season={CURRENT_SEASON} AND round=(SELECT max(round) FROM results WHERE season={CURRENT_SEASON})""")
    cur = r[r["Season"] == CURRENT_SEASON].groupby("DriverId").agg(
        SeasonWins=("IsWin", "sum"), SeasonPodiums=("IsPodium", "sum")).reset_index()
    ds = q(f"""SELECT driverId DriverId, position ChampPos, points SeasonPoints FROM driver_standings
               WHERE season={CURRENT_SEASON} AND afterRound=(SELECT max(afterRound) FROM driver_standings WHERE season={CURRENT_SEASON})""")
    g = last.merge(cur, on="DriverId", how="left").merge(ds, on="DriverId", how="left")
    g["DriverName"] = g["DriverId"].map(names.set_index("driverId")["n"])
    g["HeadshotUrl"] = g["DriverId"].map(big)
    g["Label"] = "#" + g["Number"].astype(str) + "  " + g["DriverName"] + "  |  P" + g["ChampPos"].astype("Int64").astype(str)
    save(g, "fact_current_drivers")
    c["Active"] = (c["LastSeason"] == CURRENT_SEASON).astype(int)
    save(c, "fact_driver_career")
    save(pd.DataFrame({"Metric": ["Wins", "Races", "Pole positions", "Podiums"], "MetricOrder": [1, 2, 3, 4]}),
         "dim_metric")
    for side in ("a", "b"):
        save(c[c["Races"] > 0][["DriverId", "DriverName", "Nationality", "FlagUrl", "HeadshotUrl", "Career"]]
             .rename(columns=lambda x: f"{x}_{side.upper()}" if x != "DriverId" else "DriverId")
             .rename(columns={"DriverId": f"DriverId_{side.upper()}"}), f"dim_driver_{side}")
    d = r[r["IsDNF"] == 1].copy()
    d["Reason"] = d["Status"].replace({"Spun off": "Spun off", "Retired": "Retired (unspecified)"})
    out = d.groupby(["TeamKey", "Reason"], dropna=False).size().rename("Count").reset_index()
    save(out, "fact_dnf_reasons")


def main():
    corner_loss()
    dim_race, circ = build_dims()
    drivers_out(build_history())
    l = load_laps()
    deg = tyre_deg(l)
    cond, stops = race_conditions(l)
    prof, cond = circuit_clusters(cond, deg)
    circ = circ.merge(prof[["CircuitId", "ClusterName"]], on="CircuitId", how="left")
    save(circ, "dim_circuit")
    f, dm, qc, res = team_form(l, cond)
    team_conditions(f, prof)
    team_kpis(f, res, stops)
    teammate_h2h(res, qc)
    laps_out(l)


if __name__ == "__main__":
    main()
