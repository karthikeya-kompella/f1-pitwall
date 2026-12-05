"""Shared paths and constants for the PitWall pipeline."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # f1_qatar_2026/
DATA = ROOT / "data"
RAW = DATA / "raw"
JOLPICA_RAW = RAW / "jolpica"
SESSIONS_RAW = RAW / "sessions"
CACHE = ROOT / "f1cache"
WAREHOUSE = DATA / "pitwall.duckdb"
PBI_DATA = ROOT / "powerbi" / "data"                    # CSVs Power BI reads

CURRENT_SEASON = 2026
FIRST_SEASON = 1950

for p in (RAW, JOLPICA_RAW, SESSIONS_RAW, PBI_DATA):
    p.mkdir(parents=True, exist_ok=True)

# Constructor lineage: every historical constructorId that is an ancestor of a
# team on the current grid, so "team history" spans renames.
LINEAGE = {
    "mclaren":      ["mclaren"],
    "ferrari":      ["ferrari"],
    "williams":     ["williams"],
    "mercedes":     ["tyrrell", "bar", "honda", "brawn", "mercedes"],
    "red_bull":     ["stewart", "jaguar", "red_bull"],
    "aston_martin": ["jordan", "mf1", "spyker_mf1", "spyker", "force_india",
                     "racing_point", "aston_martin"],
    "alpine":       ["toleman", "benetton", "renault", "lotus_f1", "alpine"],
    "rb":           ["minardi", "toro_rosso", "alphatauri", "rb"],
    "audi":         ["sauber", "bmw_sauber", "alfa", "audi"],
    "haas":         ["haas"],
    "cadillac":     ["cadillac"],
}
ANCESTOR_TO_TEAM = {a: t for t, ancestors in LINEAGE.items() for a in ancestors}

TEAMS = {
    "mclaren":      ("McLaren",       "#FF8000"),
    "ferrari":      ("Ferrari",       "#E8002D"),
    "mercedes":     ("Mercedes",      "#27F4D2"),
    "red_bull":     ("Red Bull",      "#3671C6"),
    "aston_martin": ("Aston Martin",  "#229971"),
    "alpine":       ("Alpine",        "#0093CC"),
    "williams":     ("Williams",      "#64C4FF"),
    "rb":           ("Racing Bulls",  "#6692FF"),
    "audi":         ("Audi",          "#BB0A30"),
    "haas":         ("Haas",          "#B6BABD"),
    "cadillac":     ("Cadillac",      "#C9A227"),
}

FASTF1_TEAM = {
    "McLaren": "mclaren", "Ferrari": "ferrari", "Mercedes": "mercedes",
    "Red Bull Racing": "red_bull", "Red Bull": "red_bull",
    "Aston Martin": "aston_martin", "Alpine": "alpine", "Williams": "williams",
    "Racing Bulls": "rb", "RB": "rb", "Audi": "audi", "Kick Sauber": "audi",
    "Haas F1 Team": "haas", "Haas": "haas", "Cadillac": "cadillac",
    "AlphaTauri": "rb", "Alfa Romeo": "audi", "Alfa Romeo Racing": "audi",
    "Alpine F1 Team": "alpine", "Cadillac F1 Team": "cadillac",
}

# official 2026 car renders on formula1.com (verified to load; slug per team)
CAR_SLUG = {"mclaren": "mclaren", "ferrari": "ferrari", "mercedes": "mercedes", "red_bull": "redbullracing",
            "aston_martin": "astonmartin", "alpine": "alpine", "williams": "williams", "rb": "racingbulls",
            "audi": "audi", "haas": "haas", "cadillac": "cadillac"}


def car_image(team_key, season=CURRENT_SEASON):
    slug = CAR_SLUG.get(team_key)
    if not slug:
        return None
    return (f"https://media.formula1.com/image/upload/c_lfill,w_1200/q_auto/v1740000000/common/f1/"
            f"{season}/{slug}/{season}{slug}carright.png")
