"""Raw JSON/CSV -> tidy tables in DuckDB (data/pitwall.duckdb).

Tables: circuits, races, results, sprint, constructor_standings,
driver_standings, quali_current, laps, weather, session_results.
Re-running replaces every table, so row counts stay stable (stage-2 gate).
"""
import glob
import json

import duckdb
import pandas as pd

from config import JOLPICA_RAW, SESSIONS_RAW, WAREHOUSE, ANCESTOR_TO_TEAM, FASTF1_TEAM


def pages(prefix):
    for f in sorted(glob.glob(str(JOLPICA_RAW / f"{prefix}_*.json"))):
        yield json.loads(open(f, encoding="utf-8").read())


def jolpica_tables():
    circuits = [
        dict(circuitId=c["circuitId"], circuitName=c["circuitName"],
             locality=c["Location"]["locality"], country=c["Location"]["country"],
             lat=float(c["Location"]["lat"]), lon=float(c["Location"]["long"]))
        for p in pages("circuits") for c in p["CircuitTable"]["Circuits"]]

    races, results, sprint, quali = [], [], [], []
    files = sorted(glob.glob(str(JOLPICA_RAW / "[12][0-9][0-9][0-9]_*.json")))
    for f in files:
        name = f.replace("\\", "/").rsplit("/", 1)[1]
        kind = name.split("_")[1]
        p = json.loads(open(f, encoding="utf-8").read())
        if kind == "races":
            for r in p["RaceTable"]["Races"]:
                races.append(dict(season=int(r["season"]), round=int(r["round"]),
                                  raceName=r["raceName"], circuitId=r["Circuit"]["circuitId"],
                                  date=r["date"], time=r.get("time")))
        elif kind in ("results", "sprint"):
            key = "Results" if kind == "results" else "SprintResults"
            for r in p["RaceTable"]["Races"]:
                for x in r.get(key, []):
                    d, c = x["Driver"], x["Constructor"]
                    row = dict(
                        season=int(r["season"]), round=int(r["round"]),
                        driverId=d["driverId"], code=d.get("code"),
                        driverName=f'{d["givenName"]} {d["familyName"]}',
                        driverNationality=d.get("nationality"), dob=d.get("dateOfBirth"),
                        constructorId=c["constructorId"], constructorName=c["name"],
                        constructorNationality=c.get("nationality"),
                        number=x.get("number"), grid=int(x.get("grid") or 0),
                        position=int(x["position"]), positionText=x["positionText"],
                        points=float(x["points"]), laps=int(x.get("laps") or 0),
                        status=x.get("status"),
                        fastestLapRank=int(x["FastestLap"]["rank"]) if x.get("FastestLap", {}).get("rank") else None,
                        timeMillis=int(x["Time"]["millis"]) if x.get("Time", {}).get("millis") else None)
                    (results if kind == "results" else sprint).append(row)
        elif kind == "qualifying":
            for r in p["RaceTable"]["Races"]:
                for x in r.get("QualifyingResults", []):
                    quali.append(dict(season=int(r["season"]), round=int(r["round"]),
                                      driverId=x["Driver"]["driverId"],
                                      constructorId=x["Constructor"]["constructorId"],
                                      position=int(x["position"]),
                                      Q1=x.get("Q1"), Q2=x.get("Q2"), Q3=x.get("Q3")))

    cs, ds = [], []
    for f in files:
        name = f.replace("\\", "/").rsplit("/", 1)[1]
        kind = name.split("_")[1]
        if kind not in ("constructorstandings", "driverstandings"):
            continue
        p = json.loads(open(f, encoding="utf-8").read())
        for sl in p["StandingsTable"]["StandingsLists"]:
            season, rnd = int(sl["season"]), int(sl["round"])
            for x in sl.get("ConstructorStandings", []):
                cs.append(dict(season=season, afterRound=rnd,
                               constructorId=x["Constructor"]["constructorId"],
                               position=int(x["position"]) if x.get("position") else None,
                               points=float(x["points"]), wins=int(x["wins"])))
            for x in sl.get("DriverStandings", []):
                cons = x.get("Constructors") or [{}]
                ds.append(dict(season=season, afterRound=rnd, driverId=x["Driver"]["driverId"],
                               constructorId=cons[-1].get("constructorId"),
                               position=int(x["position"]) if x.get("position") else None,
                               points=float(x["points"]), wins=int(x["wins"])))

    out = {k: pd.DataFrame(v) for k, v in dict(
        circuits=circuits, races=races, results=results, sprint=sprint, quali_current=quali,
        constructor_standings=cs, driver_standings=ds).items()}
    out["circuits"] = out["circuits"].drop_duplicates("circuitId")
    out["races"] = out["races"].drop_duplicates(["season", "round"])
    out["results"] = out["results"].drop_duplicates(["season", "round", "driverId", "constructorId", "number"])
    for k in ("results", "sprint", "constructor_standings", "driver_standings", "quali_current"):
        if len(out[k]) and "constructorId" in out[k]:
            out[k]["teamKey"] = out[k]["constructorId"].map(ANCESTOR_TO_TEAM)
    return out


def session_tables():
    out = {}
    for kind in ("laps", "weather", "results", "telemetry", "corners"):
        fs = sorted(glob.glob(str(SESSIONS_RAW / f"*_{kind}.csv")))
        if not fs:
            continue
        df = pd.concat([pd.read_csv(f, low_memory=False) for f in fs], ignore_index=True)
        team_col = "Team" if "Team" in df else ("TeamName" if "TeamName" in df else None)
        if team_col:
            df["teamKey"] = df[team_col].map(FASTF1_TEAM)
        out["session_" + kind if kind == "results" else kind] = df
    return out


def main():
    tables = {**jolpica_tables(), **session_tables()}
    con = duckdb.connect(str(WAREHOUSE))
    for name, df in tables.items():
        if df.empty:
            print(f"{name:24s}  (no data yet)")
            continue
        con.register("tmp", df)
        con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM tmp")
        con.unregister("tmp")
        print(f"{name:24s} {len(df):>8,d} rows")
    con.close()


if __name__ == "__main__":
    main()
