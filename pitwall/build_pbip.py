"""Generate the PitWall Power BI project (PBIP: TMDL semantic model + PBIR report).

Open powerbi/PitWall.pbip in Power BI Desktop. Column types are inferred from
the CSVs, so re-running after the pipeline keeps model and data in sync.
"""
import json
import shutil
import uuid

import pandas as pd

from config import ROOT, PBI_DATA, CURRENT_SEASON

PBI = ROOT / "powerbi"
NAME = "PitWall"
SM = PBI / f"{NAME}.SemanticModel"
RP = PBI / f"{NAME}.Report"
SCHEMA = "https://developer.microsoft.com/json-schemas/fabric"


def gid(seed):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"pitwall/{seed}"))


def q(name):
    """TMDL object name quoting."""
    return name if name.replace("_", "").isalnum() else "'" + name.replace("'", "''") + "'"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def wjson(path, obj):
    write(path, json.dumps(obj, indent=2, ensure_ascii=False))


# =========================================================== semantic model
DATE_COLS = {"RaceDate", "DOB"}
TEXT_KEYS = {"TeamKey", "DriverId", "CircuitId", "ConstructorId"}


def infer(df, col):
    s = df[col]
    if col in DATE_COLS:
        return "dateTime", "type date", "dd mmm yyyy"
    if col in TEXT_KEYS or s.dtype == object:
        return "string", "type text", None
    if pd.api.types.is_bool_dtype(s):
        return "boolean", "type logical", None
    if pd.api.types.is_integer_dtype(s):
        return "int64", "Int64.Type", "0"
    return "double", "type number", "#,0.00"


def table_tmdl(tname, df):
    cols, types = [], []
    for c in df.columns:
        dt, mt, fmt = infer(df, c)
        types.append(f'{{"{c}", {mt}}}')
        lines = [f"\tcolumn {q(c)}", f"\t\tdataType: {dt}"]
        if fmt:
            lines.append(f"\t\tformatString: {fmt}")
        if "Url" in c:
            lines.append("\t\tdataCategory: ImageUrl")
        lines += [f"\t\tlineageTag: {gid(tname + '.' + c)}", "\t\tsummarizeBy: none",
                  f"\t\tsourceColumn: {c}", "", "\t\tannotation SummarizationSetBy = User", ""]
        cols.append("\n".join(lines))
    m = [
        "let",
        f'    Source = Csv.Document(File.Contents(DataFolder & "{tname}.csv"), [Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),',
        "    Promoted = Table.PromoteHeaders(Source, [PromoteAllScalars=true]),",
        f'    Typed = Table.TransformColumnTypes(Promoted, {{{", ".join(types)}}}, "en-US")',
        "in",
        "    Typed"]
    part = "\n".join(["\tpartition " + q(tname) + " = m", "\t\tmode: import", "\t\tsource ="]
                     + ["\t\t\t\t" + x for x in m])
    return (f"table {q(tname)}\n\tlineageTag: {gid(tname)}\n\n" + "\n".join(cols) + "\n"
            + part + "\n\n\tannotation PBI_ResultType = Table\n\n")


# (table, column) -> (dimension table, column)
RELS = []
for f in ["fact_results", "fact_team_season", "fact_team_circuit", "fact_tyre_deg_race",
          "fact_tyre_deg_season", "fact_pitstops", "fact_team_race", "fact_driver_race",
          "fact_team_cluster_affinity", "fact_team_conditions", "fact_team_kpi", "fact_teammate_h2h",
          "fact_laps", "fact_team_outlook", "fact_driver_outlook", "fact_championship_odds",
          "fact_team_brief", "fact_driver_champions", "fact_next_circuit_history",
          "fact_corner_loss", "fact_speed_trace", "fact_dnf_reasons", "fact_current_drivers"]:
    RELS.append((f, "TeamKey", "dim_team", "TeamKey"))
for f in ["fact_results", "fact_tyre_deg_race", "fact_pitstops", "fact_race_conditions",
          "fact_team_race", "fact_driver_race", "fact_laps"]:
    RELS.append((f, "RaceKey", "dim_race", "RaceKey"))
for f in ["fact_upcoming_conditions", "fact_strategy", "fact_undercut", "fact_driver_outlook",
          "fact_team_outlook", "fact_team_brief", "fact_next_circuit_history"]:
    RELS.append((f, "RaceKey", "dim_upcoming_race", "RaceKey"))
for f in ["fact_results", "fact_driver_race", "fact_driver_champions"]:
    RELS.append((f, "DriverId", "dim_driver", "DriverId"))
RELS += [("fact_team_season", "Season", "dim_season", "Season"),
         ("fact_results", "Season", "dim_season", "Season"),
         ("fact_driver_champions", "Season", "dim_season", "Season"),
         ("dim_race", "CircuitId", "dim_circuit", "CircuitId"),
         ("fact_team_circuit", "CircuitId", "dim_circuit", "CircuitId"),
         ("fact_circuit_profile", "CircuitId", "dim_circuit", "CircuitId"),
         ("fact_team_outlook", "Scenario", "dim_scenario", "Scenario"),
         ("fact_driver_outlook", "Scenario", "dim_scenario", "Scenario")]

M = "_Measures"
ONE = "HASONEVALUE(dim_team[TeamKey])"
MEASURES = [
    # ---- selection / labels
    ("Selected Team", 'SELECTEDVALUE(dim_team[TeamName], "Select a team  >")', None, "Labels"),
    ("Team Lineage", 'SELECTEDVALUE(dim_team[Lineage], "Pick a team to see its lineage")', None, "Labels"),
    ("Next Race", 'VAR k = MIN(dim_upcoming_race[RaceKey]) RETURN LOOKUPVALUE(dim_upcoming_race[RaceLabel], dim_upcoming_race[RaceKey], k)', None, "Labels"),
    ("Days To Next Race", 'MIN(dim_upcoming_race[DaysToRace])', "0", "Labels"),
    ("Team Brief", f'IF({ONE}, CONCATENATEX(fact_team_brief, fact_team_brief[Brief], UNICHAR(10)), "Select a team to get the pit-wall brief.")', None, "Labels"),
    # ---- 2026 season KPIs
    ("Season Points", f"IF({ONE}, SUM(fact_team_kpi[Points]))", "0", "Season"),
    ("Championship Position", f'IF({ONE}, "P" & FORMAT(MIN(fact_team_kpi[ChampionshipPos]), "0"), "-")', None, "Season"),
    ("Wins", f"IF({ONE}, SUM(fact_team_kpi[Wins]))", "0", "Season"),
    ("Podiums", f"IF({ONE}, SUM(fact_team_kpi[Podiums]))", "0", "Season"),
    ("Poles", f"IF({ONE}, SUM(fact_team_kpi[Poles]))", "0", "Season"),
    ("Reliability %", f"IF({ONE}, AVERAGE(fact_team_kpi[ReliabilityPct]) / 100)", "0.0%", "Season"),
    ("Points Finish Rate", f"IF({ONE}, AVERAGE(fact_team_kpi[PointsFinishRatePct]) / 100)", "0%", "Season"),
    ("Avg Quali Gap %", "AVERAGE(fact_team_kpi[AvgQualiGapPct]) / 100", "0.00%", "Season"),
    ("Avg Race Pace Gap %", "AVERAGE(fact_team_kpi[AvgRacePaceGapPct]) / 100", "0.00%", "Season"),
    ("Race Pace Gap Last 5", "AVERAGE(fact_team_kpi[RacePaceGapLast5Pct]) / 100", "0.00%", "Season"),
    ("Development Trend (pts/race)", f"IF({ONE}, AVERAGE(fact_team_kpi[DevelopmentTrend]))", "+0.0;-0.0;0.0", "Season"),
    ("Gap To Car Ahead", f"IF({ONE}, AVERAGE(fact_team_kpi[GapToAhead]))", "0", "Season"),
    ("Gap To Car Behind", f"IF({ONE}, AVERAGE(fact_team_kpi[GapToBehind]))", "0", "Season"),
    ("Pit Lane Delta vs Field (s)", f"IF({ONE}, AVERAGE(fact_team_kpi[PitLaneDeltaVsField]))", "+0.00;-0.00;0.00", "Season"),
    ("Positions Gained / Race", "AVERAGE(fact_team_kpi[PositionsGainedPerRace])", "+0.0;-0.0;0.0", "Season"),
    ("Avg Grid", "AVERAGE(fact_team_kpi[AvgGrid])", "0.0", "Season"),
    ("Avg Finish", "AVERAGE(fact_team_kpi[AvgFinish])", "0.0", "Season"),
    # ---- race by race
    ("Race Points", "SUM(fact_team_race[WeekendPoints])", "0", "Race"),
    ("Cumulative Points", "MAX(fact_team_race[CumPoints])", "0", "Race"),
    ("Race Pace Gap %", "AVERAGE(fact_team_race[RacePaceGapPct]) / 100", "0.00%", "Race"),
    ("Quali Gap %", "AVERAGE(fact_team_race[QualiGapPct]) / 100", "0.00%", "Race"),
    ("Best Finish", "MIN(fact_team_race[BestFinish])", "0", "Race"),
    ("Top Speed (km/h)", "AVERAGE(fact_team_race[TopSpeed])", "0", "Race"),
    ("Track Temp (C)", f"CALCULATE(AVERAGE(fact_race_conditions[TrackTemp]), KEEPFILTERS(dim_race[Season] = {CURRENT_SEASON}))", "0.0", "Race"),
    ("Driver Points", "SUM(fact_driver_race[WeekendPoints])", "0", "Race"),
    ("Driver Cumulative Points", "MAX(fact_driver_race[CumPoints])", "0", "Race"),
    ("Pit Lane Time (s)", f"CALCULATE(MEDIAN(fact_pitstops[PitLaneTime]), KEEPFILTERS(dim_race[Season] = {CURRENT_SEASON}))", "0.00", "Race"),
    ("Pit Stops", f"CALCULATE(COUNTROWS(fact_pitstops), KEEPFILTERS(dim_race[Season] = {CURRENT_SEASON}))", "0", "Race"),
    ("Lap Time (s)", f"CALCULATE(AVERAGE(fact_laps[LapTime]), KEEPFILTERS(dim_race[Season] = {CURRENT_SEASON}))", "0.000", "Race"),
    # ---- tyres
    ("Deg s/lap", "AVERAGE(fact_tyre_deg_season[DegPerLap])", "0.000", "Tyres"),
    ("Deg CI Low", "AVERAGE(fact_tyre_deg_season[CI_Low])", "0.000", "Tyres"),
    ("Deg CI High", "AVERAGE(fact_tyre_deg_season[CI_High])", "0.000", "Tyres"),
    ("Deg vs Field %", "AVERAGE(fact_tyre_deg_season[VsFieldPct]) / 100", "+0%;-0%;0%", "Tyres"),
    ("Field Deg s/lap", 'CALCULATE(MEDIAN(fact_tyre_deg_season[DegPerLap]), REMOVEFILTERS(dim_team))', "0.000", "Tyres"),
    ("Deg R2 (median)", "MEDIAN(fact_tyre_deg_season[MedianR2])", "0.00", "Tyres"),
    # ---- history (lineage)
    ("All-time Wins", "SUM(fact_team_season[Wins])", "#,0", "History"),
    ("All-time Podiums", "SUM(fact_team_season[Podiums])", "#,0", "History"),
    ("All-time Poles", "SUM(fact_team_season[Poles])", "#,0", "History"),
    ("All-time Points", "SUM(fact_team_season[Points])", "#,0", "History"),
    ("Race Entries", "SUM(fact_team_season[Races])", "#,0", "History"),
    ("Constructors Titles", "SUM(fact_team_season[ConstructorsTitle])", "0", "History"),
    ("Drivers Titles", "SUM(fact_team_season[DriversTitle])", "0", "History"),
    ("Seasons", "DISTINCTCOUNT(fact_team_season[Season])", "0", "History"),
    ("Win Rate", "DIVIDE([All-time Wins], [Race Entries])", "0.0%", "History"),
    ("Best Championship", 'VAR b = MIN(fact_team_season[ChampionshipPos]) RETURN IF(ISBLANK(b), "-", "P" & b)', None, "History"),
    ("Championship Pos (season)", "MIN(fact_team_season[ChampionshipPos])", "0", "History"),
    ("DNF Rate (history)", "DIVIDE(SUM(fact_team_season[DNFs]), SUM(fact_team_season[Starts]))", "0%", "History"),
    ("Circuit Wins", "SUM(fact_team_circuit[Wins])", "0", "History"),
    ("Circuit Podiums", "SUM(fact_team_circuit[Podiums])", "0", "History"),
    ("Circuit Avg Finish (2014+)", "AVERAGE(fact_team_circuit[ModernAvgFinish])", "0.0", "History"),
    # ---- conditions / mining
    ("Temp Sensitivity (%/10C)", "AVERAGE(fact_team_conditions[TempSensitivityPctPer10C]) / 100", "+0.00%;-0.00%;0.00%", "Conditions"),
    ("Wet Delta %", "AVERAGE(fact_team_conditions[WetDeltaPct]) / 100", "+0.00%;-0.00%;0.00%", "Conditions"),
    ("Condition Profile", f'IF({ONE}, SELECTEDVALUE(fact_team_conditions[ConditionProfile]), "Select a team")', None, "Conditions"),
    ("Cluster Pace Delta %", "AVERAGE(fact_team_cluster_affinity[DeltaVsTeamAvg]) / 100", "+0.00%;-0.00%;0.00%", "Conditions"),
    ("Conversion Probability", "SUM(fact_grid_conversion[Probability])", "0%", "Mining"),
    ("Circuits", "DISTINCTCOUNT(fact_circuit_profile[CircuitId])", "0", "Mining"),
    # ---- next race
    ("Exp Air Temp (C)", "AVERAGE(fact_upcoming_conditions[AirTempExp])", "0.0", "Next race"),
    ("Exp Track Temp (C)", "AVERAGE(fact_upcoming_conditions[TrackTempExp])", "0.0", "Next race"),
    ("Rain Probability", "AVERAGE(fact_upcoming_conditions[RainProb])", "0%", "Next race"),
    ("Safety Car Probability", "AVERAGE(fact_upcoming_conditions[SCProb])", "0%", "Next race"),
    ("Pit Loss (s)", "AVERAGE(fact_upcoming_conditions[PitLoss])", "0.0", "Next race"),
    ("Race Laps", "MAX(fact_upcoming_conditions[Laps])", "0", "Next race"),
    ("Grid-Finish Correlation", "AVERAGE(fact_upcoming_conditions[GridFinishRho])", "0.00", "Next race"),
    ("Exp Points", "SUM(fact_team_outlook[ExpPoints])", "0.0", "Next race"),
    ("P10 Points", "SUM(fact_team_outlook[P10Points])", "0", "Next race"),
    ("P90 Points", "SUM(fact_team_outlook[P90Points])", "0", "Next race"),
    ("Win Probability", "AVERAGE(fact_team_outlook[WinProb])", "0%", "Next race"),
    ("Podium Probability", "AVERAGE(fact_team_outlook[PodiumProb])", "0%", "Next race"),
    ("Points Probability", "AVERAGE(fact_team_outlook[PointsProb])", "0%", "Next race"),
    ("Double Points Probability", "AVERAGE(fact_team_outlook[DoublePointsProb])", "0%", "Next race"),
    ("Exp Best Finish", "AVERAGE(fact_team_outlook[ExpBestFinish])", "0.0", "Next race"),
    ("Driver Exp Points", "SUM(fact_driver_outlook[ExpPoints])", "0.0", "Next race"),
    ("Driver Win Prob", "AVERAGE(fact_driver_outlook[WinProb])", "0%", "Next race"),
    ("Driver Podium Prob", "AVERAGE(fact_driver_outlook[PodiumProb])", "0%", "Next race"),
    ("Driver Top10 Prob", "AVERAGE(fact_driver_outlook[Top10Prob])", "0%", "Next race"),
    ("Driver Exp Grid", "AVERAGE(fact_driver_outlook[ExpGrid])", "0.0", "Next race"),
    ("Strategy Mean Delta (s)", "AVERAGE(fact_strategy[MeanDelta])", "+0.0;-0.0;0.0", "Strategy"),
    ("Strategy P90 Delta (s)", "AVERAGE(fact_strategy[P90Delta])", "+0.0;-0.0;0.0", "Strategy"),
    ("Strategy P10 Delta (s)", "AVERAGE(fact_strategy[P10Delta])", "+0.0;-0.0;0.0", "Strategy"),
    ("Undercut Probability", "AVERAGE(fact_undercut[UndercutProb])", "0%", "Strategy"),
    ("Best Strategy (avg)", 'MAXX(TOPN(1, fact_strategy, fact_strategy[MeanDelta], ASC), fact_strategy[Strategy])', None, "Strategy"),
    ("Best Strategy (worst case)", 'MAXX(TOPN(1, fact_strategy, fact_strategy[P90Delta], ASC), fact_strategy[Strategy])', None, "Strategy"),
    # ---- championship
    ("Title Odds", "SUM(fact_championship_odds[Probability])", "0%", "Championship"),
    ("Hold Position Probability", f"IF({ONE}, CALCULATE(SUM(fact_championship_odds[Probability]), FILTER(fact_championship_odds, fact_championship_odds[FinalPosition] = fact_championship_odds[CurrentPosition])))", "0%", "Championship"),
    ("Standing Points", "SUM(fact_championship[Points])", "0", "Championship"),
    ("Gap To Leader", "SUM(fact_championship[GapToLeader])", "0", "Championship"),
]


SCEN_DEFAULT = ("IF(HASONEVALUE(dim_scenario[Scenario]), {e}, "
                "CALCULATE({e}, dim_scenario[Scenario] = \"Expected conditions\"))")
TEAM_OUTLOOK = {"Exp Points", "P10 Points", "P90 Points", "Win Probability", "Podium Probability",
                "Points Probability", "Double Points Probability", "Exp Best Finish"}
DRIVER_OUTLOOK = {"Driver Exp Points", "Driver Win Prob", "Driver Podium Prob", "Driver Top10 Prob", "Driver Exp Grid"}


def wrap(name, expr):
    if name in TEAM_OUTLOOK:
        return f"IF({ONE} || ISINSCOPE(dim_team[TeamName]), " + SCEN_DEFAULT.format(e=expr) + ")"
    if name in DRIVER_OUTLOOK:
        return SCEN_DEFAULT.format(e=expr)
    return expr


def measures_tmdl():
    out = [f"table {q(M)}", f"\tlineageTag: {gid(M)}", ""]
    for name, expr, fmt, folder in MEASURES:
        out.append(f"\tmeasure {q(name)} = {wrap(name, expr)}")
        if fmt:
            out.append(f'\t\tformatString: {fmt}')
        out += [f"\t\tdisplayFolder: {folder}", f"\t\tlineageTag: {gid('m.' + name)}", ""]
    out += ["\tcolumn Dummy", "\t\tdataType: string", "\t\tisHidden", f"\t\tlineageTag: {gid(M + '.Dummy')}",
            "\t\tsummarizeBy: none", "\t\tsourceColumn: Dummy", "",
            "\t\tannotation SummarizationSetBy = Automatic", "",
            f"\tpartition {q(M)} = m", "\t\tmode: import", "\t\tsource =",
            "\t\t\t\tlet", "\t\t\t\t    Source = #table(type table [Dummy = text], {})",
            "\t\t\t\tin", "\t\t\t\t    Source", "", "\tannotation PBI_ResultType = Table", ""]
    return "\n".join(out)


def build_model():
    if SM.exists():
        shutil.rmtree(SM)
    d = SM / "definition"
    tables = {}
    for f in sorted(PBI_DATA.glob("*.csv")):
        tables[f.stem] = pd.read_csv(f, low_memory=False)
    for t, df in tables.items():
        write(d / "tables" / f"{t}.tmdl", table_tmdl(t, df))
    write(d / "tables" / f"{M}.tmdl", measures_tmdl())
    rels = []
    for ft, fc, tt, tc in RELS:
        if ft in tables and tt in tables and fc in tables[ft] and tc in tables[tt]:
            rels.append(f"relationship {gid('r.' + ft + fc + tt)}\n\tfromColumn: {ft}.{fc}\n\ttoColumn: {tt}.{tc}\n")
    write(d / "relationships.tmdl", "\n".join(rels))
    folder = str(PBI_DATA).rstrip("\\/") + "\\"
    write(d / "expressions.tmdl",
          f'expression DataFolder = "{folder}" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]\n'
          f"\tlineageTag: {gid('DataFolder')}\n\n\tannotation PBI_ResultType = Text\n")
    order = json.dumps(["DataFolder"] + list(tables) + [M])
    write(d / "model.tmdl",
          "model Model\n\tculture: en-US\n\tdefaultPowerBIDataSourceVersion: powerBI_V3\n"
          "\tsourceQueryCulture: en-US\n\tdataAccessOptions\n\t\tlegacyRedirects\n\t\treturnErrorValuesAsNull\n\n"
          f"annotation PBI_QueryOrder = {order}\n\nannotation __PBI_TimeIntelligenceEnabled = 0\n\n"
          + "".join(f"ref table {q(t)}\n" for t in list(tables) + [M]))
    write(d / "database.tmdl", "database\n\tcompatibilityLevel: 1600\n")
    wjson(SM / "definition.pbism", {"$schema": f"{SCHEMA}/item/semanticModel/definitionProperties/1.0.0/schema.json",
                                    "version": "4.0", "settings": {}})
    wjson(SM / ".platform", {"$schema": f"{SCHEMA}/gitIntegration/platformProperties/2.0.0/schema.json",
                             "metadata": {"type": "SemanticModel", "displayName": NAME},
                             "config": {"version": "2.0", "logicalId": gid("sm")}})
    print(f"semantic model: {len(tables)} tables, {len(rels)} relationships, {len(MEASURES)} measures")
    return tables


# =========================================================== report (PBIR)
VC = f"{SCHEMA}/item/report/definition/visualContainer/2.4.0/schema.json"
# light canvas, white panels, dark header, red accents (reference style)
# dark glassmorphism: near-black wallpaper with red glow, translucent white "glass" panels, red accents
BG, PANEL, RED, WHITE, GREY = "#07070A", "#FFFFFF", "#E10600", "#F4F4F6", "#A9A9B3"
DARK, LIGHT, HAIR = "#000000", "#FFFFFF", "#3B3B46"
GLASS = 92          # panel transparency %: white at 8 % over the dark wallpaper reads as frosted glass
WALLPAPER = "pitwall_bg.png"
NAV_Y, NAV_H, OFFSET = 62, 30, 40


def lit(v):
    if isinstance(v, bool):
        return {"expr": {"Literal": {"Value": "true" if v else "false"}}}
    if isinstance(v, (int, float)):
        return {"expr": {"Literal": {"Value": f"{v}D"}}}
    return {"expr": {"Literal": {"Value": "'" + str(v).replace("'", "''") + "'"}}}


def color(hexv):
    return {"solid": {"color": lit(hexv)}}


def field(ref):
    """'[Measure]' or 'table.Column'."""
    if ref.startswith("["):
        name = ref[1:-1]
        return {"Measure": {"Expression": {"SourceRef": {"Entity": M}}, "Property": name}}, f"{M}.{name}", name
    t, c = ref.split(".", 1)
    return {"Column": {"Expression": {"SourceRef": {"Entity": t}}, "Property": c}}, f"{t}.{c}", c


def proj(ref, display=None):
    f, qr, native = field(ref)
    p = {"field": f, "queryRef": qr, "nativeQueryRef": native}
    if display:
        p["displayName"] = display
    return p


class Page:
    def __init__(self, name, display):
        self.name, self.display, self.visuals, self.noflt, self.fixed = name, display, [], [], set()
        self.z = 0

    def add(self, vtype, x, y, w, h, roles=None, title=None, objects=None, sort=None,
            ignore_slicer=False, extra=None, ignore_from=None):
        self.z += 1
        vname = f"{self.name}_v{self.z:02d}"
        visual = {"visualType": vtype}
        if roles:
            qs = {}
            for role, refs in roles.items():
                refs = refs if isinstance(refs, list) else [refs]
                qs[role] = {"projections": [proj(*r) if isinstance(r, tuple) else proj(r) for r in refs]}
            visual["query"] = {"queryState": qs}
            if sort:
                f, _, _ = field(sort[0])
                visual["query"]["sortDefinition"] = {"sort": [{"field": f, "direction": sort[1]}],
                                                     "isDefaultSort": False}
        if objects:
            visual["objects"] = objects
        vco = {"background": [{"properties": {"show": lit(True), "color": color(PANEL), "transparency": lit(GLASS)}}],
               "border": [{"properties": {"show": lit(True), "color": color(HAIR), "radius": lit(10)}}],
               "padding": [{"properties": {"top": lit(6), "bottom": lit(6), "left": lit(8), "right": lit(8)}}]}
        if title:
            vco["title"] = [{"properties": {"show": lit(True), "text": lit(title), "fontColor": color(GREY),
                                            "fontSize": lit(10), "bold": lit(True)}}]
        else:
            vco["title"] = [{"properties": {"show": lit(False)}}]
        visual["visualContainerObjects"] = vco
        visual["drillFilterOtherVisuals"] = True
        if extra:
            visual.update(extra)
        self.visuals.append({"$schema": VC, "name": vname,
                             "position": {"x": x, "y": y, "z": self.z * 1000, "width": w, "height": h,
                                          "tabOrder": self.z * 1000},
                             "visual": visual})
        if ignore_slicer:
            self.noflt.append(("TEAM", vname))
        for src in ignore_from or []:
            self.noflt.append((src, vname))
        return vname

    # ---------- helpers
    def text(self, x, y, w, h, runs, bg=None):
        paras = []
        for line in runs:
            line = line if isinstance(line, list) else [line]
            paras.append({"textRuns": [{"value": t, "textStyle": {"fontSize": f"{s}pt", "fontWeight": "bold" if b else "normal",
                                                                    "color": c, "fontFamily": "Segoe UI"}}
                                       for (t, s, b, c) in line]})
        v = self.add("textbox", x, y, w, h, objects={"general": [{"properties": {"paragraphs": paras}}]})
        vis = self.visuals[-1]["visual"]
        vis["visualContainerObjects"]["background"] = [{"properties": {"show": lit(bg is not None),
                                                                       "color": color(bg or PANEL)}}]
        vis["visualContainerObjects"]["border"] = [{"properties": {"show": lit(False)}}]
        return v

    def card(self, x, y, w, h, measure, label, accent=LIGHT):
        """Black KPI tile with a red border."""
        v = self.add("card", x, y, w, h, roles={"Values": [(f"[{measure}]", label)]},
                     objects={"labels": [{"properties": {"color": color(accent), "fontSize": lit(22)}}],
                              "categoryLabels": [{"properties": {"show": lit(True), "color": color("#C9C9CF"),
                                                                 "fontSize": lit(9)}}]})
        vco = self.visuals[-1]["visual"]["visualContainerObjects"]
        vco["background"] = [{"properties": {"show": lit(True), "color": color(DARK), "transparency": lit(35)}}]
        vco["border"] = [{"properties": {"show": lit(True), "color": color(RED), "radius": lit(12)}}]
        return v

    def gauge(self, x, y, w, h, measure, maxm, title, fill=RED):
        return self.add("gauge", x, y, w, h, roles={"Y": f"[{measure}]", "MaxValue": f"[{maxm}]"}, title=title,
                        objects={"dataPoint": [{"properties": {"fill": color(fill), "target": color(DARK)}}],
                                 "calloutValue": [{"properties": {"color": color(WHITE)}}]})

    def nav(self, pages):
        """Dark navigation strip with one button per page (active page in red)."""
        self.fixed.add(self.add("shape", 0, NAV_Y - 2, 1280, NAV_H + 6,
                                objects={"shape": [{"properties": {"tileShape": lit("rectangle")}}],
                                         "fill": [{"properties": {"fillColor": color(DARK), "transparency": lit(55)}}],
                                         "outline": [{"properties": {"show": lit(False)}}]}))
        self._plain()
        w = 1260 / len(pages)
        for i, pg in enumerate(pages):
            on = pg.name == self.name
            v = self.add("actionButton", round(10 + i * w), NAV_Y, round(w - 4), NAV_H,
                         objects={"icon": [{"properties": {"shapeType": lit("blank")}, "selector": {"id": "default"}}],
                                  "text": [{"properties": {"show": lit(True), "text": lit(pg.short),
                                                           "fontColor": color(LIGHT if on else "#B4B4BC"),
                                                           "fontSize": lit(9), "bold": lit(on)},
                                            "selector": {"id": "default"}}],
                                  "fill": [{"properties": {"show": lit(True), "fillColor": color(RED if on else DARK),
                                                           "transparency": lit(0 if on else 100)}, "selector": {"id": "default"}}],
                                  "outline": [{"properties": {"show": lit(False)}, "selector": {"id": "default"}}]})
            vco = self.visuals[-1]["visual"]["visualContainerObjects"]
            vco["background"] = [{"properties": {"show": lit(False)}}]
            vco["border"] = [{"properties": {"show": lit(False)}}]
            vco["visualLink"] = [{"properties": {"show": lit(True), "type": lit("PageNavigation"),
                                                 "navigationSection": lit(pg.name)}}]
            self.visuals[-1]["howCreated"] = "InsertVisualButton"
            self.fixed.add(v)

    def _plain(self):
        vco = self.visuals[-1]["visual"]["visualContainerObjects"]
        vco["background"] = [{"properties": {"show": lit(False)}}]
        vco["border"] = [{"properties": {"show": lit(False)}}]

    def slicer(self, x, y, w, h, col, title, sync=None, single=True, mode="Dropdown"):
        extra = {"syncGroup": {"groupName": sync, "fieldChanges": True, "filterChanges": True}} if sync else None
        return self.add("slicer", x, y, w, h, roles={"Values": [col]}, title=title,
                        objects={"data": [{"properties": {"mode": lit(mode)}}],
                                 "selection": [{"properties": {"singleSelect": lit(single)}}],
                                 "items": [{"properties": {"fontColor": color(WHITE), "background": color("#16161D")}}],
                                 "general": [{"properties": {"orientation": lit(1 if mode == "Basic" else 0)}}]},
                        extra=extra)

    def header(self, title, subtitle, short=None):
        self.short = short or self.display
        self.fixed.add(self.add("shape", 0, 0, 1280, 60, objects={
            "shape": [{"properties": {"tileShape": lit("rectangle")}}],
            "fill": [{"properties": {"fillColor": color(DARK), "transparency": lit(30)}}],
            "outline": [{"properties": {"show": lit(False)}}]}))
        self._plain()
        self.fixed.add(self.text(10, 4, 1000, 52, [[("PIT", 22, True, RED), ("WALL", 22, True, LIGHT),
                                                    ("    " + title, 15, True, LIGHT),
                                                    ("    " + subtitle, 10, False, "#B4B4BC")]]))
        # team picker on every page, kept in sync
        self.team_slicer = self.slicer(1040, 8, 230, 46, "dim_team.TeamName", None, sync="TeamSync")
        self.fixed.add(self.team_slicer)

    def json(self):
        for v in self.visuals:                     # make room for the navigation strip
            if v["name"] not in self.fixed and not v.get("_shifted"):
                v["position"]["y"] += OFFSET
                v["_shifted"] = True
        for v in self.visuals:
            v.pop("_shifted", None)
        page = {"$schema": f"{SCHEMA}/item/report/definition/page/2.0.0/schema.json",
                "name": self.name, "displayName": self.display, "displayOption": "FitToPage",
                "height": 720 + OFFSET, "width": 1280,
                "objects": {"background": [{"properties": {
                    "color": color(BG), "transparency": lit(0),
                    "image": {"image": {"name": lit(WALLPAPER),
                                        "url": {"expr": {"ResourcePackageItem": {"PackageName": "RegisteredResources",
                                                                                 "PackageType": 1, "ItemName": WALLPAPER}}},
                                        "scaling": lit("Fill")}}}}],
                            "outspace": [{"properties": {"color": color(BG)}}]}}
        if self.noflt:
            page["visualInteractions"] = [{"source": self.team_slicer if s == "TEAM" else s, "target": t,
                                           "type": "NoFilter"} for s, t in self.noflt]
        return page


def kpi_row(p, y, items, x0=10, w_total=1260, h=78):
    w = (w_total - 8 * (len(items) - 1)) / len(items)
    for i, (m, label) in enumerate(items):
        p.card(round(x0 + i * (w + 8)), y, round(w), h, m, label, accent=RED if i == 0 else LIGHT)


def build_pages():
    pages = []

    # 1 ---------------------------------------------------------------- overview
    p = Page("p01_overview", "Team Overview")
    p.header("TEAM OVERVIEW", "pick a team top-right", "Team")
    p.add("multiRowCard", 10, 66, 300, 150, roles={"Values": [("[Selected Team]", "Team"), ("[Championship Position]", "Constructors"),
                                                              ("[Team Lineage]", "Lineage")]},
          objects={"dataLabels": [{"properties": {"color": color(WHITE), "fontSize": lit(16)}}],
                   "categoryLabels": [{"properties": {"color": color(GREY)}}]})
    p.add("tableEx", 318, 66, 560, 150, roles={"Values": [("dim_team.CarImageUrl", " ")]}, title="2026 car",
          objects={"columnHeaders": [{"properties": {"show": lit(False)}}],
                   "grid": [{"properties": {"imageHeight": lit(118), "gridHorizontal": lit(False)}}]})
    p.add("tableEx", 886, 66, 384, 150, roles={"Values": [("fact_current_drivers.HeadshotUrl", " "), ("fact_current_drivers.Label", "Driver"),
                                                          ("fact_current_drivers.SeasonPoints", "Pts"), ("fact_current_drivers.SeasonWins", "Wins")]},
          title="Race drivers", objects={"grid": [{"properties": {"imageHeight": lit(52)}}]})
    kpi_row(p, 224, [("Season Points", "Points"), ("Wins", "Wins"), ("Podiums", "Podiums"), ("Poles", "Poles"),
                     ("Reliability %", "Finish rate"), ("Gap To Car Ahead", "Pts to car ahead"),
                     ("Gap To Car Behind", "Pts to car behind")], h=70)
    p.add("lineChart", 10, 302, 760, 210, roles={"Category": "dim_race.Round", "Y": "[Cumulative Points]",
                                                 "Series": "dim_team.TeamName"},
          title="Championship race - cumulative points (all teams)", ignore_slicer=True,
          sort=("dim_race.Round", "Ascending"))
    p.add("tableEx", 778, 302, 492, 210, roles={"Values": ["fact_team_kpi.ChampionshipPos", "dim_team.TeamName",
                                                           "fact_team_kpi.Points", "fact_team_kpi.Wins",
                                                           "fact_team_kpi.Podiums", "fact_team_kpi.GapToAhead"]},
          title="Constructors' standings", ignore_slicer=True, sort=("fact_team_kpi.ChampionshipPos", "Ascending"))
    p.add("clusteredColumnChart", 10, 520, 760, 190, roles={"Category": "dim_race.Round", "Y": "[Race Points]"},
          title="Points per race weekend (selected team)", sort=("dim_race.Round", "Ascending"))
    kpi_row(p, 520, [("Avg Quali Gap %", "Quali gap to pole"), ("Avg Race Pace Gap %", "Race pace gap"),
                     ("Development Trend (pts/race)", "Development trend")], x0=778, w_total=492, h=62)
    kpi_row(p, 588, [("Positions Gained / Race", "Places gained/race"), ("Pit Lane Delta vs Field (s)", "Pit lane vs field (s)"),
                     ("Points Finish Rate", "Points finish rate")], x0=778, w_total=492, h=62)
    p.add("tableEx", 778, 656, 492, 54, roles={"Values": ["fact_teammate_h2h.DriverA", "fact_teammate_h2h.QualiA",
                                                          "fact_teammate_h2h.QualiB", "fact_teammate_h2h.RaceA",
                                                          "fact_teammate_h2h.RaceB", "fact_teammate_h2h.DriverB"]},
          title="Teammate head-to-head (quali / race)")
    pages.append(p)

    # 2 ---------------------------------------------------------------- history
    p = Page("p02_history", "Team History")
    p.header("TEAM HISTORY", "1950 - today, full lineage", "History")
    kpi_row(p, 66, [("Constructors Titles", "Constructors' titles"), ("Drivers Titles", "Drivers' titles"),
                    ("All-time Wins", "Wins"), ("All-time Podiums", "Podiums"), ("All-time Poles", "Poles*"),
                    ("Race Entries", "Race entries"), ("Win Rate", "Win rate"), ("Best Championship", "Best finish")])
    p.add("clusteredColumnChart", 10, 152, 820, 270, roles={"Category": "dim_season.Season",
                                                            "Y": ["[All-time Wins]", "[All-time Podiums]"]},
          title="Wins and podiums by season", sort=("dim_season.Season", "Ascending"))
    p.add("lineChart", 10, 430, 820, 280, roles={"Category": "dim_season.Season", "Y": "[Championship Pos (season)]"},
          title="Constructors' championship position by season (lower is better)", sort=("dim_season.Season", "Ascending"))
    p.add("clusteredBarChart", 838, 152, 432, 270, roles={"Category": "fact_dnf_reasons.Reason", "Y": "[DNF Count]"},
          title="Why the team's cars did not finish (all-time)", sort=("[DNF Count]", "Descending"))
    p.add("tableEx", 838, 430, 432, 280, roles={"Values": ["dim_circuit.CircuitName", "[Circuit Wins]",
                                                           "[Circuit Podiums]", "[Circuit Avg Finish (2014+)]"]},
          title="Best circuits all-time", sort=("[Circuit Wins]", "Descending"))
    pages.append(p)

    # 3 ---------------------------------------------------------------- pace & tyres
    p = Page("p03_pace", "Pace & Tyres")
    p.header("PACE & TYRES", short="Pace & Tyres", subtitle= "where the lap time goes - qualifying vs race pace, degradation with error bars")
    p.add("lineChart", 10, 66, 830, 250, roles={"Category": "dim_race.Round", "Y": ["[Quali Gap %]", "[Race Pace Gap %]"]},
          title="Gap to the fastest car, race by race (lower is better)", sort=("dim_race.Round", "Ascending"))
    p.add("scatterChart", 848, 66, 422, 250, roles={"Category": "dim_team.TeamName", "X": "[Avg Quali Gap %]",
                                                    "Y": "[Avg Race Pace Gap %]"},
          title="Quali vs race pace - every team", ignore_slicer=True)
    p.add("clusteredColumnChart", 10, 324, 520, 240, roles={"Category": "fact_tyre_deg_season.Compound",
                                                            "Y": ["[Deg s/lap]", "[Deg CI Low]", "[Deg CI High]", "[Field Deg s/lap]"]},
          title="Tyre degradation s/lap (team, 95% CI, field median)")
    kpi_row(p, 324, [("Deg vs Field %", "Deg vs field"), ("Deg R2 (median)", "Fit R2 (median)")], x0=538, w_total=302, h=72)
    kpi_row(p, 404, [("Pit Lane Delta vs Field (s)", "Pit lane vs field"), ("Race Pace Gap Last 5", "Pace gap, last 5")],
            x0=538, w_total=302, h=72)
    p.text(538, 484, 302, 80, [[("Degradation is inferred from fuel-corrected lap-time decay inside each stint "
                                 "(0.055 s/lap fuel effect assumed). Tyre temperatures are not public.", 8, False, GREY)]])
    p.add("tableEx", 848, 324, 422, 386, roles={"Values": ["dim_race.Round", "dim_race.RaceName", "[Quali Gap %]",
                                                           "[Race Pace Gap %]", "[Top Speed (km/h)]", "[Race Points]"]},
          title="Race log", sort=("dim_race.Round", "Ascending"))
    p.add("clusteredColumnChart", 10, 572, 830, 138, roles={"Category": "dim_race.Round", "Y": "[Pit Lane Time (s)]"},
          title="Median pit-lane time per race (s)", sort=("dim_race.Round", "Ascending"))
    pages.append(p)

    # 4 ---------------------------------------------------------------- conditions
    p = Page("p04_conditions", "Conditions & Track Fit")
    p.header("CONDITIONS & TRACK FIT", short="Conditions", subtitle= "how the car responds to temperature, rain and circuit type (data-mined)")
    p.add("card", 10, 66, 1260, 60, roles={"Values": [("[Condition Profile]", "Condition profile")]},
          objects={"labels": [{"properties": {"color": color(WHITE), "fontSize": lit(16)}}],
                   "categoryLabels": [{"properties": {"show": lit(True), "color": color(GREY)}}]})
    kpi_row(p, 134, [("Temp Sensitivity (%/10C)", "Pace change per +10C track"), ("Wet Delta %", "Wet vs dry pace"),
                     ("Avg Race Pace Gap %", "Season race-pace gap")])
    p.add("clusteredBarChart", 10, 220, 620, 240, roles={"Category": "fact_team_cluster_affinity.ClusterName",
                                                         "Y": "[Cluster Pace Delta %]"},
          title="Pace vs team average by circuit type (negative = stronger)")
    p.add("scatterChart", 638, 220, 632, 240, roles={"Category": "dim_race.RaceLabel", "X": "[Track Temp (C)]",
                                                     "Y": "[Race Pace Gap %]"},
          title="Track temperature vs race-pace gap (each dot = a race)")
    p.add("tableEx", 10, 468, 620, 242, roles={"Values": ["dim_team.TeamName", "fact_team_conditions.ConditionProfile",
                                                          "fact_team_conditions.TempSensitivityPctPer10C",
                                                          "fact_team_conditions.WetDeltaPct"]},
          title="Every team's condition profile", ignore_slicer=True)
    p.add("tableEx", 638, 468, 632, 242, roles={"Values": ["dim_circuit.CircuitName", "fact_circuit_profile.ClusterName",
                                                           "fact_circuit_profile.TopSpeed", "fact_circuit_profile.PosChangesPerLap",
                                                           "fact_circuit_profile.PitLaneTime"]},
          title="Circuit clusters (k-means on lap-level fingerprints)", ignore_slicer=True,
          sort=("fact_circuit_profile.ClusterName", "Ascending"))
    pages.append(p)

    # 5 ---------------------------------------------------------------- next race
    p = Page("p05_next", "Next Race Outlook")
    p.header("NEXT RACE", short="Next Race", subtitle= "expected conditions, scenarios and what the team should do")
    p.add("card", 10, 66, 560, 66, roles={"Values": [("[Next Race]", "Upcoming")]},
          objects={"labels": [{"properties": {"color": color(WHITE), "fontSize": lit(18)}}],
                   "categoryLabels": [{"properties": {"show": lit(True), "color": color(GREY)}}]})
    scen_sl = p.slicer(578, 66, 330, 66, "dim_scenario.Scenario", "Scenario", single=True)
    p.slicer(916, 66, 354, 66, "dim_upcoming_race.RaceLabel", "Race", single=True)
    p.gauge(10, 140, 200, 150, "Rain Probability", "Gauge Max 1", "Rain chance", fill="#2a78d6")
    p.gauge(218, 140, 200, 150, "Safety Car Probability", "Gauge Max 1", "Safety car chance", fill="#eda100")
    p.gauge(426, 140, 200, 150, "Exp Track Temp (C)", "Gauge Max 60", "Track temp (C)", fill=RED)
    p.gauge(634, 140, 200, 150, "Podium Probability", "Gauge Max 1", "Podium chance (team)", fill="#1baf7a")
    kpi_row(p, 140, [("Days To Next Race", "Days to go"), ("Exp Air Temp (C)", "Air temp (C)")], x0=842, w_total=428, h=71)
    kpi_row(p, 219, [("Pit Loss (s)", "Pit loss (s)"), ("Grid-Finish Correlation", "Grid > finish corr.")], x0=842, w_total=428, h=71)
    kpi_row(p, 298, [("Exp Points", "Expected points"), ("Win Probability", "Win"), ("Points Probability", "Score points"),
                     ("Double Points Probability", "Both cars score"), ("Exp Best Finish", "Exp. best finish")], h=64)
    p.add("tableEx", 10, 370, 620, 186, roles={"Values": ["[Team Brief]"]}, title="Pit-wall brief (grounded in the numbers)",
          objects={"values": [{"properties": {"wordWrap": lit(True), "fontColorPrimary": color(WHITE)}}],
                   "columnHeaders": [{"properties": {"show": lit(False)}}]})
    p.add("clusteredBarChart", 638, 370, 632, 186, roles={"Category": "dim_scenario.Scenario", "Y": ["[Exp Points]", "[P90 Points]"]},
          title="Expected points by scenario (P90 = upside)", sort=("dim_scenario.Scenario", "Ascending"),
          ignore_from=[scen_sl])
    p.add("tableEx", 10, 564, 620, 146, roles={"Values": ["fact_driver_outlook.DriverCode", "[Driver Exp Grid]",
                                                          "[Driver Win Prob]", "[Driver Podium Prob]", "[Driver Top10 Prob]",
                                                          "[Driver Exp Points]"]},
          title="Drivers - Monte Carlo (20,000 races)", objects={"grid": [{"properties": {"imageHeight": lit(34)}}]})
    p.add("tableEx", 638, 564, 632, 146, roles={"Values": ["fact_next_circuit_history.Races", "fact_next_circuit_history.Wins",
                                                           "fact_next_circuit_history.Podiums", "fact_next_circuit_history.BestFinish",
                                                           "fact_next_circuit_history.ModernAvgFinish", "fact_next_circuit_history.LastWin"]},
          title="Team record at this circuit (lineage, all-time)")
    pages.append(p)

    # 6 ---------------------------------------------------------------- strategy
    p = Page("p06_strategy", "Strategy Room")
    p.header("STRATEGY ROOM", short="Strategy", subtitle= "pit windows with uncertainty - maximise the average or protect the worst case")
    p.slicer(10, 66, 300, 60, "dim_upcoming_race.RaceLabel", "Race", single=True)
    kpi_row(p, 66, [("Best Strategy (avg)", "Best on average"), ("Best Strategy (worst case)", "Safest (P90)"),
                    ("Pit Loss (s)", "Pit loss (s)"), ("Safety Car Probability", "Safety car chance")],
            x0=318, w_total=952, h=60)
    p.add("tableEx", 10, 134, 700, 300, roles={"Values": ["fact_strategy.Strategy", "fact_strategy.PitLaps", "fact_strategy.PitWindow",
                                                          "fact_strategy.MeanDelta", "fact_strategy.P10Delta",
                                                          "fact_strategy.P90Delta", "fact_strategy.RankMaxAverage",
                                                          "fact_strategy.RankProtectWorstCase"]},
          title="Strategy table (seconds vs best average, Monte Carlo 4,000 runs)", ignore_slicer=True,
          sort=("fact_strategy.MeanDelta", "Ascending"))
    p.add("clusteredBarChart", 718, 134, 552, 300, roles={"Category": "fact_strategy.Strategy",
                                                          "Y": ["[Strategy P10 Delta (s)]", "[Strategy Mean Delta (s)]", "[Strategy P90 Delta (s)]"]},
          title="Outcome spread per strategy (P10 / mean / P90)", ignore_slicer=True,
          sort=("[Strategy Mean Delta (s)]", "Ascending"))
    p.add("lineChart", 10, 442, 820, 268, roles={"Category": "fact_undercut.GapSec", "Y": "[Undercut Probability]",
                                                 "Series": "fact_undercut.RivalTyreAge"},
          title="Undercut success probability vs gap to car ahead (by rival tyre age)", ignore_slicer=True,
          sort=("fact_undercut.GapSec", "Ascending"))
    p.text(838, 442, 432, 268, [
        [("How to read this", 12, True, WHITE)],
        [("Risk profile A - maximise the average: take the top row of the strategy table.", 9, False, GREY)],
        [("Risk profile B - protect the worst case: take the strategy with the smallest P90 delta. "
          "Use it when defending a championship position.", 9, False, GREY)],
        [("Undercut: if the curve is above 50% at your gap, pit first.", 9, False, GREY)],
        [("Assumptions: degradation and compound offsets fitted on last year's race at this circuit; "
          "pit stop under safety car costs 50%; max stint S22/M32/H45 laps.", 8, False, GREY)]])
    pages.append(p)

    # 7 ---------------------------------------------------------------- championship
    p = Page("p07_championship", "Championship")
    p.header("CHAMPIONSHIP", short="Championship", subtitle= "standings, what is still mathematically open, and final-position odds")
    kpi_row(p, 66, [("Championship Position", "Current position"), ("Hold Position Probability", "Chance to hold position"),
                    ("Gap To Car Ahead", "Pts to car ahead"), ("Gap To Car Behind", "Pts to car behind")])
    p.add("pivotTable", 10, 152, 620, 300, roles={"Rows": "dim_team.TeamName", "Columns": "fact_championship_odds.FinalPosition",
                                                  "Values": "[Title Odds]"},
          title="Constructors' final-position probability (Monte Carlo)", ignore_slicer=True)
    p.add("tableEx", 638, 152, 632, 300, roles={"Values": ["fact_championship.Championship", "fact_championship.Position",
                                                           "fact_championship.EntityName", "fact_championship.Points",
                                                           "fact_championship.GapToLeader", "fact_championship.StillInContention"]},
          title="Standings (1 = still mathematically in contention)", ignore_slicer=True,
          sort=("fact_championship.Position", "Ascending"))
    p.add("lineChart", 10, 460, 1260, 250, roles={"Category": "dim_race.Round", "Y": "[Driver Cumulative Points]",
                                                  "Series": "dim_driver.Code"},
          title="Drivers - cumulative points (selected team's drivers)", sort=("dim_race.Round", "Ascending"))
    pages.append(p)

    # 8 ---------------------------------------------------------------- data mining lab
    p = Page("p08_mining", "Data Mining Lab")
    p.header("DATA MINING LAB", short="Data Mining", subtitle= "patterns mined from 75+ seasons and every 2025-26 lap")
    p.slicer(10, 66, 300, 60, "fact_grid_conversion.Period", "Era", single=True, mode="Dropdown")
    p.add("pivotTable", 10, 134, 620, 576, roles={"Rows": "fact_grid_conversion.Grid", "Columns": "fact_grid_conversion.Outcome",
                                                  "Values": "[Conversion Probability]"},
          title="Grid slot > race outcome probability", ignore_slicer=True)
    p.add("scatterChart", 638, 66, 632, 320, roles={"Category": "fact_circuit_profile.CircuitId", "X": "[Circuit TopSpeed]",
                                                    "Y": "[Circuit Overtaking]", "Series": "fact_circuit_profile.ClusterName"},
          title="Circuit fingerprints: top speed vs overtaking (colour = k-means cluster)", ignore_slicer=True)
    p.add("clusteredBarChart", 638, 394, 632, 316, roles={"Category": "dim_team.TeamName", "Y": ["[Constructors Titles]", "[Drivers Titles]"]},
          title="Titles by current team lineage", ignore_slicer=True, sort=("[Constructors Titles]", "Descending"))
    pages.append(p)

    # 9 ---------------------------------------------------------------- circuit lap-time lab
    p = Page("p09_laptime", "Where The Lap Time Goes")
    p.header("WHERE THE LAP TIME GOES", short="Lap Time", subtitle= "next circuit, fastest qualifying lap per team last year - time lost corner by corner")
    kpi_row(p, 66, [("Lap Gap To Fastest (s)", "Lap gap to fastest"), ("Worst Corner", "Biggest loss"),
                    ("Worst Corner Loss (s)", "Loss there (s)"), ("Reference Team", "Reference (fastest)")])
    p.add("clusteredColumnChart", 10, 152, 620, 300, roles={"Category": "fact_corner_loss.Corner", "Y": "[Corner Time Loss (s)]"},
          title="Time lost per corner zone vs fastest team (s)", sort=("fact_corner_loss.CornerOrder", "Ascending"))
    p.add("pivotTable", 638, 152, 632, 300, roles={"Rows": "fact_corner_loss.Team", "Columns": "fact_corner_loss.Corner",
                                                   "Values": "[Corner Time Loss (s)]"},
          title="All teams - corner loss matrix (s)", ignore_slicer=True)
    p.add("lineChart", 10, 460, 1260, 250, roles={"Category": "fact_speed_trace.Distance", "Y": "[Trace Speed (km/h)]",
                                                  "Series": "fact_speed_trace.Team"},
          title="Speed vs distance - selected team (km/h)", sort=("fact_speed_trace.Distance", "Ascending"))
    pages.append(p)

    # 10 --------------------------------------------------------------- drivers (reference layout)
    p = Page("p10_drivers", "Drivers")
    p.header("DRIVERS", "every driver since 1950 - rank, compare, see why cars stop", "Drivers")
    met = p.slicer(10, 66, 440, 44, "dim_metric.Metric", None, single=True, mode="Basic")
    p.add("tableEx", 10, 118, 440, 592, roles={"Values": [("fact_driver_career.FlagUrl", " "), ("fact_driver_career.DriverName", "Driver"),
                                                          ("fact_driver_career.Nationality", "Nationality"),
                                                          ("[Driver Metric]", "Value"), ("[Metric Share]", "%")]},
          title="All-time ranking", ignore_slicer=True, sort=("[Driver Metric]", "Descending"))
    p.card(458, 66, 176, 80, "Number Of Drivers", "No. of drivers")
    p.card(642, 66, 176, 80, "Metric Total", "Total (selected metric)", accent=RED)
    p.add("clusteredBarChart", 458, 154, 360, 270, roles={"Category": "fact_driver_career.Nationality", "Y": "[Driver Metric]"},
          title="Where great drivers come from - by nationality", ignore_slicer=True, sort=("[Driver Metric]", "Descending"))
    p.add("clusteredBarChart", 458, 432, 360, 278, roles={"Category": "fact_dnf_reasons.Reason", "Y": "[DNF Count]"},
          title="Top reasons cars do not finish (all-time)", ignore_slicer=True, sort=("[DNF Count]", "Descending"))
    p.slicer(826, 66, 214, 44, "dim_driver_a.DriverName_A", None, single=True)
    p.slicer(1056, 66, 214, 44, "dim_driver_b.DriverName_B", None, single=True)
    p.add("tableEx", 826, 118, 214, 120, roles={"Values": [("dim_driver_a.HeadshotUrl_A", " "), ("dim_driver_a.FlagUrl_A", " "),
                                                           ("dim_driver_a.Nationality_A", " ")]},
          objects={"columnHeaders": [{"properties": {"show": lit(False)}}]})
    p.add("tableEx", 1056, 118, 214, 120, roles={"Values": [("dim_driver_b.HeadshotUrl_B", " "), ("dim_driver_b.FlagUrl_B", " "),
                                                            ("dim_driver_b.Nationality_B", " ")]},
          objects={"columnHeaders": [{"properties": {"show": lit(False)}}]})
    p.text(1040, 150, 16, 60, [[("X", 20, True, RED)]])
    ha = ["A Career", "A Races", "A Wins", "A Poles", "A Podiums", "A Titles"]
    for i, side in enumerate(["A", "B"]):
        p.add("multiRowCard", 826 + i * 230, 246, 214, 312,
              roles={"Values": [(f"[{m.replace('A ', side + ' ', 1)}]", m[2:]) for m in ha]},
              title=f"Driver {side}", objects={"dataLabels": [{"properties": {"color": color(WHITE), "fontSize": lit(14)}}],
                                              "categoryLabels": [{"properties": {"color": color(GREY)}}]})
    p.add("tableEx", 826, 566, 444, 144, roles={"Values": [("fact_driver_career.DriverName", "Driver"), ("fact_driver_career.Races", "Races"),
                                                           ("fact_driver_career.Wins", "Wins"), ("fact_driver_career.Defeats", "Defeats")]},
          title="Driver | races | wins | defeats", ignore_slicer=True, sort=("fact_driver_career.Races", "Descending"))
    pages.append(p)

    # 11 --------------------------------------------------------------- notes
    p = Page("p11_notes", "Method & Limits")
    p.header("METHOD & LIMITS", short="Method", subtitle= "what this dashboard claims, and what it does not")
    p.text(10, 70, 625, 640, [
        [("Data", 13, True, WHITE)],
        [("Results 1950-today: Jolpica (Ergast) API. Lap timing, tyres and weather: FastF1 (2025-26 races "
          "plus the next circuit's history). Every visual traces to a CSV in powerbi/data.", 9, False, GREY)],
        [("Not in any public source", 13, True, WHITE)],
        [("Tyre temperature & pressure, fuel load, brake pressure, ERS deployment and set-up. Degradation is inferred "
          "from lap-time decay, never measured. Fuel effect is an assumed 0.055 s/lap.", 9, False, GREY)],
        [("Lineage", 13, True, WHITE)],
        [("History follows the entry, e.g. Alpine = Toleman > Benetton > Renault > Lotus F1 > Alpine. "
          "'Poles' before 2026 use grid P1 as a proxy (penalties can shift it).", 9, False, GREY)]])
    p.text(645, 70, 625, 640, [
        [("Models", 13, True, WHITE)],
        [("Degradation: within-stint OLS of fuel-corrected lap time on tyre age, per team, compound and race. "
          "Linear - no tyre cliff, no track evolution.", 9, False, GREY)],
        [("Circuit clusters: k-means (k=4) on top speed, trap speed, pit loss, overtaking rate, degradation, "
          "safety-car share and track temperature, z-scored within season.", 9, False, GREY)],
        [("Race outlook: 20,000 simulated races per scenario from recency-weighted quali and race pace, "
          "circuit-type affinity, temperature/wet sensitivity and reliability. Overtaking difficulty is "
          "calibrated so simulated grid-to-finish correlation matches the circuit's 2014+ history.", 9, False, GREY)],
        [("What we do not claim", 13, True, WHITE)],
        [("Accuracy comparable to a real F1 team, or the ability to predict a race result. Probabilities are "
          "decision aids with explicit uncertainty.", 9, False, GREY)]])
    pages.append(p)
    return pages


THEME = {
    "name": "PitWall Dark Glass",
    "dataColors": ["#E10600", "#F4F4F6", "#7A7A86", "#FF4D4D", "#B30500", "#FF8A80", "#5C0000", "#C9C9CF",
                   "#27F4D2", "#3671C6", "#FF8000", "#229971"],
    "background": "#121218", "foreground": WHITE, "tableAccent": RED,
    "good": "#27F4D2", "neutral": "#C9A227", "bad": "#E10600",
    "textClasses": {"label": {"color": WHITE, "fontFace": "Segoe UI"},
                    "title": {"color": WHITE, "fontFace": "Segoe UI Semibold"},
                    "header": {"color": WHITE, "fontFace": "Segoe UI Semibold"},
                    "callout": {"color": WHITE, "fontFace": "Segoe UI Semibold"}},
    "visualStyles": {"*": {"*": {
        "background": [{"color": {"solid": {"color": PANEL}}, "transparency": GLASS}],
        "border": [{"show": True, "color": {"solid": {"color": HAIR}}, "radius": 12}],
        "title": [{"fontColor": {"solid": {"color": GREY}}}],
        "categoryAxis": [{"labelColor": {"solid": {"color": GREY}}, "gridlineShow": False}],
        "valueAxis": [{"labelColor": {"solid": {"color": GREY}}, "gridlineColor": {"solid": {"color": "#2A2A33"}}}],
        "legend": [{"labelColor": {"solid": {"color": GREY}}}],
        "labels": [{"color": {"solid": {"color": WHITE}}}],
        "columnHeaders": [{"fontColor": {"solid": {"color": LIGHT}}, "backColor": {"solid": {"color": "#1A0002"}}}],
        "values": [{"fontColorPrimary": {"solid": {"color": WHITE}}, "backColorPrimary": {"solid": {"color": "#111117"}},
                    "fontColorSecondary": {"solid": {"color": WHITE}}, "backColorSecondary": {"solid": {"color": "#18181F"}}}],
        "grid": [{"gridHorizontalColor": {"solid": {"color": "#2A2A33"}}, "gridVerticalColor": {"solid": {"color": "#2A2A33"}},
                  "imageHeight": 34}]}},
        "page": {"*": {"background": [{"color": {"solid": {"color": BG}}, "transparency": 0}]}}},
}


def make_wallpaper(path, w=1280, h=760):
    """Near-black backdrop with blurred red glows and faint speed lines (generated, no external art)."""
    from PIL import Image, ImageDraw, ImageFilter
    img = Image.new("RGB", (w, h), (7, 7, 10))
    glow = Image.new("RGB", (w, h), (0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse((-260, -320, 520, 360), fill=(150, 8, 4))
    g.ellipse((860, 420, 1560, 1060), fill=(120, 4, 2))
    g.ellipse((520, 220, 900, 520), fill=(40, 2, 2))
    glow = glow.filter(ImageFilter.GaussianBlur(170))
    img = Image.blend(img, glow, 0.85)
    lines = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(lines)
    for i in range(-h, w, 46):
        d.line([(i, h), (i + h * 0.9, 0)], fill=(255, 255, 255, 7), width=1)
    img = Image.alpha_composite(img.convert("RGBA"), lines).convert("RGB")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, optimize=True)


def build_report():
    if RP.exists():
        shutil.rmtree(RP)
    d = RP / "definition"
    wjson(RP / "definition.pbir", {"$schema": f"{SCHEMA}/item/report/definitionProperties/2.0.0/schema.json",
                                   "version": "4.0", "datasetReference": {"byPath": {"path": f"../{NAME}.SemanticModel"}}})
    wjson(RP / ".platform", {"$schema": f"{SCHEMA}/gitIntegration/platformProperties/2.0.0/schema.json",
                             "metadata": {"type": "Report", "displayName": NAME},
                             "config": {"version": "2.0", "logicalId": gid("report")}})
    wjson(d / "version.json", {"$schema": f"{SCHEMA}/item/report/definition/versionMetadata/1.0.0/schema.json",
                               "version": "2.0.0"})
    wjson(RP / "StaticResources" / "RegisteredResources" / "PitWallTheme.json", THEME)
    make_wallpaper(RP / "StaticResources" / "RegisteredResources" / WALLPAPER)
    wjson(d / "report.json", {
        "$schema": f"{SCHEMA}/item/report/definition/report/3.0.0/schema.json",
        "themeCollection": {"customTheme": {"name": "PitWallTheme.json", "reportVersionAtImport": {
            "visual": "1.8.0", "report": "2.0.0", "page": "1.3.0"}, "type": "RegisteredResources"}},
        "resourcePackages": [{"name": "RegisteredResources", "type": "RegisteredResources",
                              "items": [{"name": "PitWallTheme.json", "path": "PitWallTheme.json", "type": "CustomTheme"},
                                        {"name": WALLPAPER, "path": WALLPAPER, "type": "Image"}]}],
        "settings": {"useStylableVisualContainerHeader": True, "defaultDrillFilterOtherVisuals": True,
                     "allowChangeFilterTypes": True, "useEnhancedTooltips": True}})
    pages = build_pages()
    for p in pages:
        p.nav(pages)
    wjson(d / "pages" / "pages.json", {"$schema": f"{SCHEMA}/item/report/definition/pagesMetadata/1.0.0/schema.json",
                                       "pageOrder": [p.name for p in pages], "activePageName": pages[0].name})
    n = 0
    for p in pages:
        wjson(d / "pages" / p.name / "page.json", p.json())
        for v in p.visuals:
            wjson(d / "pages" / p.name / "visuals" / v["name"] / "visual.json", v)
            n += 1
    wjson(PBI / f"{NAME}.pbip", {"$schema": f"{SCHEMA}/pbip/pbipProperties/1.0.0/schema.json",
                                 "version": "1.0", "artifacts": [{"report": {"path": f"{NAME}.Report"}}],
                                 "settings": {"enableAutoRecovery": True}})
    write(PBI / ".gitignore", "**/.pbi/localSettings.json\n**/.pbi/cache.abf\n")
    print(f"report: {len(pages)} pages, {n} visuals")
    return pages


def _h2h(side, col, agg="SUM"):
    t = f"dim_driver_{side.lower()}"
    return (f"IF(HASONEVALUE({t}[DriverId_{side}]), CALCULATE({agg}(fact_driver_career[{col}]), "
            f"TREATAS(VALUES({t}[DriverId_{side}]), fact_driver_career[DriverId])))")


MEASURES += [("Driver Metric", 'VAR m = SELECTEDVALUE(dim_metric[Metric], "Wins") VAR v = SWITCH(m, "Races", SUM(fact_driver_career[Races]), '
              '"Pole positions", SUM(fact_driver_career[Poles]), "Podiums", SUM(fact_driver_career[Podiums]), SUM(fact_driver_career[Wins])) '
              'RETURN IF(v = 0, BLANK(), v)', "#,0", "Drivers"),
             ("Metric Share", "DIVIDE([Driver Metric], CALCULATE([Driver Metric], REMOVEFILTERS(fact_driver_career)))", "0.00%", "Drivers"),
             ("Metric Total", "CALCULATE([Driver Metric], REMOVEFILTERS(fact_driver_career))", "#,0", "Drivers"),
             ("Number Of Drivers", "DISTINCTCOUNT(fact_driver_career[DriverId])", "#,0", "Drivers"),
             ("Active Drivers", "SUM(fact_driver_career[Active])", "0", "Drivers"),
             ("DNF Count", "SUM(fact_dnf_reasons[Count])", "#,0", "Drivers"),
             ("Gauge Max 1", "1", "0%", "Next race"), ("Gauge Max 60", "60", "0", "Next race")]
for side in "AB":
    MEASURES += [(f"{side} Career", f'IF(HASONEVALUE(dim_driver_{side.lower()}[DriverId_{side}]), SELECTEDVALUE(dim_driver_{side.lower()}[Career_{side}]), "Pick a driver")', None, "Head to head"),
                 (f"{side} Races", _h2h(side, "Races"), "0", "Head to head"),
                 (f"{side} Wins", _h2h(side, "Wins"), "0", "Head to head"),
                 (f"{side} Poles", _h2h(side, "Poles"), "0", "Head to head"),
                 (f"{side} Podiums", _h2h(side, "Podiums"), "0", "Head to head"),
                 (f"{side} Titles", _h2h(side, "Titles"), "0", "Head to head")]

# measures used only by the mining / circuit pages
MEASURES += [("Corner Time Loss (s)", "SUM(fact_corner_loss[TimeLoss])", "+0.000;-0.000;0.000", "Circuit"),
             ("Lap Gap To Fastest (s)", f"IF({ONE}, MAX(fact_corner_loss[OfficialGap]))", "+0.000;-0.000;0.000", "Circuit"),
             ("Worst Corner", f'IF({ONE}, MAXX(TOPN(1, fact_corner_loss, fact_corner_loss[TimeLoss], DESC), fact_corner_loss[Corner]), "-")', None, "Circuit"),
             ("Worst Corner Loss (s)", f"IF({ONE}, MAX(fact_corner_loss[TimeLoss]))", "0.000", "Circuit"),
             ("Reference Team", "MAX(fact_corner_loss[Reference])", None, "Circuit"),
             ("Trace Speed (km/h)", "AVERAGE(fact_speed_trace[Speed])", "0", "Circuit"),
             ("Circuit TopSpeed", "AVERAGE(fact_circuit_profile[TopSpeed])", "0", "Mining"),
             ("Circuit Overtaking", "AVERAGE(fact_circuit_profile[PosChangesPerLap])", "0.000", "Mining")]


def check_refs(tables, pages):
    """Fail loudly if a visual points at a column or measure that doesn't exist."""
    mnames = {m[0] for m in MEASURES}
    bad = []
    for p in pages:
        for v in p.visuals:
            for role in v["visual"].get("query", {}).get("queryState", {}).values():
                for pr in role["projections"]:
                    f = pr["field"]
                    if "Measure" in f:
                        if f["Measure"]["Property"] not in mnames:
                            bad.append((p.name, "measure", f["Measure"]["Property"]))
                    else:
                        t, c = f["Column"]["Expression"]["SourceRef"]["Entity"], f["Column"]["Property"]
                        if t not in tables or c not in tables[t].columns:
                            bad.append((p.name, "column", f"{t}.{c}"))
    for ft, fc, tt, tc in RELS:
        if ft in tables and fc in tables[ft]:
            a, b = infer(tables[ft], fc)[0], infer(tables[tt], tc)[0]
            if a != b or tables[tt][tc].duplicated().any() or tables[tt][tc].isna().any():
                bad.append(("relationship", f"{ft}.{fc} ({a}) -> {tt}.{tc} ({b})"))
    if bad:
        raise SystemExit(f"Broken field references: {bad}")
    print("all visual field references resolve")


if __name__ == "__main__":
    tables = build_model()
    pages = build_report()
    check_refs(tables, pages)
