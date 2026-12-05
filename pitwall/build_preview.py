"""Write powerbi/preview/data.js: everything the HTML preview of all 11 dashboard pages needs.

The preview is a browser mock-up of the Power BI report built from the same CSVs in powerbi/data.
Run after analytics.py and outlook.py:  python pitwall/build_preview.py
"""
import json

import pandas as pd

from config import PBI_DATA, ROOT

OUT = ROOT / "powerbi" / "preview" / "data.js"


def _np(o):
    if hasattr(o, "item"):
        v = o.item()
        return None if isinstance(v, float) and v != v else v
    raise TypeError(type(o))


def dump(o):
    return json.dumps(o, ensure_ascii=False, default=_np).replace("NaN", "null")


def rd(name):
    return pd.read_csv(PBI_DATA / f"{name}.csv")


def r(x, n=2):
    return None if pd.isna(x) else round(float(x), n)


def recs(df, cols=None, n=3):
    df = df[cols] if cols else df
    out = []
    for row in df.itertuples(index=False):
        out.append({c: (r(v, n) if isinstance(v, float) else (int(v) if hasattr(v, "item") and not isinstance(v, str) else v))
                    for c, v in zip(df.columns, row)})
    return out


def main():
    team = rd("dim_team")
    kpi = rd("fact_team_kpi").set_index("TeamKey")
    tr = rd("fact_team_race")
    races = rd("dim_race")
    up = rd("dim_upcoming_race").iloc[0]
    rk = int(up.RaceKey)
    outlook = rd("fact_team_outlook")
    brief = rd("fact_team_brief")
    cur = rd("fact_current_drivers")
    season = rd("fact_team_season")
    dnf = rd("fact_dnf_reasons")
    cond = rd("fact_team_conditions").set_index("TeamKey")
    aff = rd("fact_team_cluster_affinity")
    deg = rd("fact_tyre_deg_season")
    circ_hist = rd("fact_next_circuit_history").set_index("TeamKey")
    h2h = rd("fact_teammate_h2h")
    corner = rd("fact_corner_loss")
    trace = rd("fact_speed_trace")
    odds = rd("fact_championship_odds")

    done = tr.RaceKey.drop_duplicates().sort_values().tolist()
    labels = races.set_index("RaceKey").RaceLabel.to_dict()

    T = {}
    for t in team.itertuples():
        k = t.TeamKey
        q = kpi.loc[k]
        mine = tr[tr.TeamKey == k].sort_values("RaceKey")
        exp = outlook[(outlook.TeamKey == k) & (outlook.Scenario == "Expected conditions")]
        sc = outlook[outlook.TeamKey == k][["Scenario", "ExpPoints", "P10Points", "P90Points", "WinProb", "PodiumProb", "PointsProb"]]
        b = brief[brief.TeamKey == k]
        s = season[season.TeamKey == k].sort_values("Season")
        d = dnf[dnf.TeamKey == k].sort_values("Count", ascending=False).head(8)
        dg = deg[deg.TeamKey == k]
        c = cond.loc[k] if k in cond.index else None
        ch = circ_hist.loc[k] if k in circ_hist.index else None
        cl = corner[corner.TeamKey == k].sort_values("CornerOrder")
        st = trace[trace.TeamKey == k]
        od = odds[odds.TeamKey == k].sort_values("FinalPosition")
        T[k] = {
            "n": t.TeamName, "c": t.TeamColor, "lin": t.Lineage.replace(" > ", " > "), "car": t.CarImageUrl,
            "first": int(t.FirstSeason),
            "pos": int(q.ChampionshipPos), "pts": int(q.Points), "w": int(q.Wins), "pod": int(q.Podiums),
            "pol": int(q.Poles), "rel": r(q.ReliabilityPct, 1), "qg": r(q.AvgQualiGapPct), "rg": r(q.AvgRacePaceGapPct),
            "ahead": r(q.GapToAhead, 0), "behind": r(q.GapToBehind, 0), "trend": r(q.DevelopmentTrend),
            "pgain": r(q.PositionsGainedPerRace), "pitd": r(q.PitLaneDeltaVsField), "avgGrid": r(q.AvgGrid, 1),
            "avgFin": r(q.AvgFinish, 1),
            "cum": [r(x, 0) for x in mine.CumPoints],
            "racePace": [r(x) for x in mine.RacePaceGapPct], "qualiGap": [r(x) for x in mine.QualiGapPct],
            "rpts": [r(x, 0) for x in mine.WeekendPoints],
            "drv": [{"n": x.DriverName, "num": int(x.Number), "img": x.HeadshotUrl, "p": int(x.SeasonPoints),
                     "pos": int(x.ChampPos), "w": int(x.SeasonWins), "id": x.DriverId}
                    for x in cur[cur.TeamKey == k].sort_values("DriverName").itertuples()],
            "ep": r(exp.ExpPoints.iloc[0], 1) if len(exp) else 0,
            "pp": round(100 * exp.PodiumProb.iloc[0]) if len(exp) else 0,
            "wp": round(100 * exp.WinProb.iloc[0]) if len(exp) else 0,
            "ptp": round(100 * exp.PointsProb.iloc[0]) if len(exp) else 0,
            "dpp": round(100 * exp.DoublePointsProb.iloc[0]) if len(exp) else 0,
            "scen": recs(sc),
            "brief": b.Brief.iloc[0] if len(b) else "",
            "hist": {"seasons": s.Season.tolist(), "points": [r(x, 1) for x in s.Points],
                     "pos": [None if pd.isna(x) else int(x) for x in s.ChampionshipPos],
                     "wins": s.Wins.astype(int).tolist(), "names": s.EntrantName.tolist(),
                     "titlesC": int(s.ConstructorsTitle.sum()), "titlesD": int(s.DriversTitle.sum()),
                     "starts": int(s.Races.sum()), "winsT": int(s.Wins.sum()), "podT": int(s.Podiums.sum()),
                     "polT": int(s.Poles.sum())},
            "dnf": recs(d, ["Reason", "Count"]),
            "deg": recs(dg, ["Compound", "DegPerLap", "CI_Low", "CI_High", "VsFieldPct", "Races"], 4),
            "cond": None if c is None else {"temp": r(c.TempSensitivityPctPer10C), "wet": r(c.WetDeltaPct),
                                            "sc": r(c.SCPointsDelta), "qr": r(c.QualiVsRaceRankDelta),
                                            "profile": c.ConditionProfile},
            "aff": recs(aff[aff.TeamKey == k], ["ClusterName", "RacePaceGapPct", "Points", "Races", "DeltaVsTeamAvg"]),
            "circ": None if ch is None else {kk: (r(v) if isinstance(v, float) else v) for kk, v in ch.items()},
            "h2h": recs(h2h[h2h.TeamKey == k].sort_values("Races", ascending=False).drop(columns="TeamKey"), n=0),
            "corner": recs(cl, ["Corner", "TimeLoss", "Driver", "Reference", "OfficialGap"]),
            "trace": {"d": st.Distance.round(0).tolist(), "v": st.Speed.round(1).tolist(),
                      "drv": st.Driver.iloc[0] if len(st) else None},
            "odds": recs(od, ["FinalPosition", "Probability"]),
        }

    ref = trace[trace.Team == corner.Reference.iloc[0]] if len(corner) else trace.iloc[:0]
    uc = rd("fact_upcoming_conditions").iloc[0]
    careers = rd("fact_driver_career")
    top = careers[(careers.Active == 1) | (careers.Titles > 0)] if "Active" in careers else careers
    G = {
        "rounds": [labels.get(x, str(x)) for x in done],
        "next": {"name": up.RaceName, "label": up.RaceLabel, "circuit": up.CircuitName, "country": up.Country,
                 "date": str(up.RaceDate)[:10], "days": int(up.DaysToRace), "cluster": uc.ClusterName,
                 "air": r(uc.AirTempExp, 1), "track": r(uc.TrackTempExp, 1), "hum": r(uc.HumidityExp, 0),
                 "rain": r(100 * uc.RainProb, 0), "sc": r(100 * uc.SCProb, 0), "laps": int(uc.Laps),
                 "pitloss": r(uc.PitLoss, 1), "rho": r(uc.GridFinishRho)},
        "strategy": recs(rd("fact_strategy").sort_values("RankMaxAverage"),
                         ["Strategy", "Stops", "PitWindow", "MeanDelta", "P10Delta", "P90Delta", "RankMaxAverage",
                          "RankProtectWorstCase"]),
        "undercut": recs(rd("fact_undercut"), ["RivalTyreAge", "GapSec", "UndercutProb"]),
        "champ": recs(rd("fact_championship"), ["Championship", "EntityName", "TeamKey", "Position", "Points",
                                                "Wins", "GapToLeader", "StillInContention"]),
        "grid": recs(rd("fact_grid_conversion")),
        "circuits": recs(rd("fact_circuit_profile").merge(rd("dim_circuit")[["CircuitId", "CircuitName"]], on="CircuitId"),
                         ["CircuitName", "TopSpeed", "PosChangesPerLap", "Deg", "TrackTemp", "ClusterName"]),
        "refTrace": {"team": corner.Reference.iloc[0] if len(corner) else None,
                     "d": ref.Distance.round(0).tolist(), "v": ref.Speed.round(1).tolist()},
        "drivers": recs(top.sort_values("Wins", ascending=False),
                        ["DriverId", "DriverName", "Nationality", "Races", "Wins", "Podiums", "Poles", "Points",
                         "Titles", "DNFs", "FirstSeason", "LastSeason", "FlagUrl", "HeadshotUrl", "Active"]),
    }
    # prediction vs result (pitwall/predict.py)
    if (PBI_DATA / "fact_prediction_race.csv").exists():
        pr = rd("fact_prediction_race")
        pd_ = rd("fact_prediction")
        pm = rd("dim_prediction_model")
        G["pred"] = {
            "races": recs(pr, [c for c in ["RaceKey", "Round", "RaceLabel", "Split", "Source", "Status", "PredWinner",
                                           "PredWinnerProb", "PredPodium", "Polesitter", "ActualWinner",
                                           "ActualWinnerProb", "ActualWinnerPredRank", "ActualPodium", "WinnerHit",
                                           "PodiumHits", "PolesitterWon", "WinLogLoss", "BaselineWinLogLoss",
                                           "PodiumBrier", "BaselinePodiumBrier", "Spearman"] if c in pr.columns]),
            "drivers": recs(pd_, ["RaceKey", "DriverCode", "TeamKey", "Grid", "WinProb", "PodiumProb", "ExpFinish",
                                  "PredRank", "ActualFinish", "ActualFinishText", "Source"]),
            "model": recs(pm),
        }
    OUT.write_text("const DATA=" + dump(T) + ";\nconst G=" + dump(G) + ";\n", encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB): {len(T)} teams, {len(G['rounds'])} rounds, "
          f"{len(G['drivers'])} drivers")


if __name__ == "__main__":
    main()
