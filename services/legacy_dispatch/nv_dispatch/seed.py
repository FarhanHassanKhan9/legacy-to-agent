"""Deterministic seed data for the fictional Northvale Home Services dispatch system.

Every name, phone number and address here is invented. Phone numbers sit in
the 555 exchange that film and TV use for fictional numbers.
"""

from __future__ import annotations

import random
import sqlite3

BRANCHES = [
    # code, name, region, zip codes served
    ("AUS1", "AUSTIN NORTH", "CENTRAL", ["78727", "78728", "78729", "78750", "78758"]),
    ("AUS2", "AUSTIN SOUTH", "CENTRAL", ["78739", "78744", "78745", "78748", "78749"]),
    ("SAT1", "SAN ANTONIO", "CENTRAL", ["78201", "78209", "78216", "78230", "78240"]),
    ("WAC1", "WACO", "CENTRAL", ["76701", "76706", "76708", "76710", "76712"]),
    ("DAL1", "DALLAS", "NORTH", ["75201", "75204", "75206", "75214", "75230"]),
    ("DAL2", "PLANO", "NORTH", ["75023", "75024", "75025", "75074", "75093"]),
    ("FTW1", "FORT WORTH", "NORTH", ["76102", "76107", "76109", "76116", "76132"]),
    ("HOU1", "HOUSTON WEST", "GULF", ["77024", "77042", "77057", "77063", "77079"]),
    ("HOU2", "HOUSTON NORTH", "GULF", ["77014", "77066", "77068", "77070", "77090"]),
    ("CCX1", "CORPUS CHRISTI", "GULF", ["78404", "78411", "78412", "78413", "78414"]),
    ("ELP1", "EL PASO", "WEST", ["79902", "79912", "79922", "79932", "79936"]),
    ("LBK1", "LUBBOCK", "WEST", ["79407", "79410", "79413", "79416", "79424"]),
]

FIRST = ["JAMES", "MARIA", "ROBERT", "LINDA", "DAVID", "ANA", "MICHAEL", "SARAH", "JOSE",
         "KAREN", "DANIEL", "LAURA", "CARLOS", "EMILY", "KEVIN", "ROSA", "BRIAN", "NANCY"]
LAST = ["GARCIA", "SMITH", "JOHNSON", "MARTINEZ", "BROWN", "LOPEZ", "DAVIS", "WILSON",
        "HERNANDEZ", "MOORE", "TAYLOR", "ANDERSON", "THOMAS", "RAMIREZ", "WHITE", "CLARK"]
STREETS = ["OAK HOLLOW DR", "PECAN ST", "BLUEBONNET LN", "RANCH RD 12", "CEDAR BEND",
           "MESQUITE TRL", "LONGHORN BLVD", "RIVER BIRCH CT", "SAGE MEADOW", "WILLOW CREEK DR"]
SKILL_SETS = [("HVAC",), ("PLMB",), ("ELEC",), ("HVAC", "PLMB"), ("HVAC", "ELEC"), ("PLMB", "ELEC")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS BRANCH (BR_CD TEXT PRIMARY KEY, BR_NM TEXT, REGION TEXT, ONCALL_PHN TEXT);
CREATE TABLE IF NOT EXISTS ZIPMAP (ZIP TEXT PRIMARY KEY, BR_CD TEXT);
CREATE TABLE IF NOT EXISTS TECH (TECH_ID TEXT PRIMARY KEY, TNAME TEXT, BR_CD TEXT, SKILLS TEXT, ACTV TEXT);
CREATE TABLE IF NOT EXISTS CUST (CUST_ID TEXT PRIMARY KEY, CNAME TEXT, PHN TEXT, ADDR1 TEXT,
                                 CITY TEXT, ST TEXT, ZIP TEXT, CRT_DT TEXT);
CREATE TABLE IF NOT EXISTS JOB (JOB_NO TEXT PRIMARY KEY, CUST_ID TEXT, BR_CD TEXT, TECH_ID TEXT, DT TEXT,
                                WIN TEXT, SKILL TEXT, PROB_DESC TEXT, PRI TEXT, STAT TEXT,
                                EXT_REF TEXT, CRT_TS TEXT, CXL_RSN TEXT);
CREATE TABLE IF NOT EXISTS SEQ (NM TEXT PRIMARY KEY, VAL INTEGER);
"""


def seed(conn: sqlite3.Connection, seed_value: int = 42) -> None:
    """Create tables and load seed rows if the database is empty."""
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM BRANCH").fetchone()[0]:
        return

    rng = random.Random(seed_value)
    tech_no = 1000
    for i, (code, name, region, zips) in enumerate(BRANCHES):
        conn.execute("INSERT INTO BRANCH VALUES (?,?,?,?)", (code, name, region, f"512555{9000 + i:04d}"))
        for z in zips:
            conn.execute("INSERT INTO ZIPMAP VALUES (?,?)", (z, code))
        # Every branch gets one tech per trade so every service is bookable,
        # plus one multi-skilled tech.
        for skills in [("HVAC",), ("PLMB",), ("ELEC",), rng.choice(SKILL_SETS[3:])]:
            tech_no += 1
            tname = f"{rng.choice(LAST)}, {rng.choice(FIRST)[0]}"
            conn.execute("INSERT INTO TECH VALUES (?,?,?,?,?)",
                         (f"T{tech_no}", tname, code, ",".join(skills), "Y"))

    for n in range(1, 201):
        code, _, _, zips = BRANCHES[n % len(BRANCHES)]
        city = next(b[1] for b in BRANCHES if b[0] == code).split()[0]
        conn.execute(
            "INSERT INTO CUST VALUES (?,?,?,?,?,?,?,?)",
            (
                f"C{100000 + n}",
                f"{rng.choice(LAST)}, {rng.choice(FIRST)}",
                f"512555{n:04d}",
                f"{rng.randint(100, 9999)} {rng.choice(STREETS)}",
                city,
                "TX",
                rng.choice(zips),
                "20190301",
            ),
        )
    conn.execute("INSERT INTO SEQ VALUES ('JOB', 400000)")
    conn.execute("INSERT INTO SEQ VALUES ('CUST', 100500)")
    conn.commit()
