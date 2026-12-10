"""NV-DISPATCH v3.2: a stand-in for the dispatch system Northvale has run since 2011.

It is deliberately unpleasant, the way real field-service systems are:

* XML responses, HTTP 200 even on errors, status carried in a <STATUS> element
* cryptic upper-case field names, YYYYMMDD dates, window codes W1/W2/W3
* "LAST, FIRST" names, 30-char name limit, problem text truncated to 60 chars
* no idempotency: posting the same booking twice creates two jobs
* configurable chaos: latency, random 503s, hung requests, and "ghost commits"
  (the job is written to the database, then the response fails)

The gateway service exists to hide all of this from the voice agent.
"""

from __future__ import annotations

import asyncio
import os
import random
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import FastAPI, Form, Request
from fastapi.responses import Response

from .seed import seed

WINDOWS = {"W1": ("0800", "1200"), "W2": ("1200", "1600"), "W3": ("1600", "2000")}


@dataclass
class Chaos:
    latency_ms_min: int = 0
    latency_ms_max: int = 0
    fail_rate: float = 0.0      # plain HTTP 503, nothing written
    hang_rate: float = 0.0      # request hangs for hang_seconds
    hang_seconds: float = 30.0
    ghost_rate: float = 0.0     # BookJob commits, then returns 503
    seed: int | None = None
    rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)

    @classmethod
    def from_env(cls) -> "Chaos":
        return cls(
            latency_ms_min=int(os.getenv("DSP_LATENCY_MS_MIN", "150")),
            latency_ms_max=int(os.getenv("DSP_LATENCY_MS_MAX", "900")),
            fail_rate=float(os.getenv("DSP_FAIL_RATE", "0.05")),
            hang_rate=float(os.getenv("DSP_HANG_RATE", "0.01")),
            ghost_rate=float(os.getenv("DSP_GHOST_RATE", "0.03")),
        )


class Db:
    """Thread-safe wrapper around a single SQLite connection (legacy systems are not async)."""

    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            seed(self.conn)

    def query(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def next_id(self, name: str) -> int:
        with self.lock:
            self.conn.execute("UPDATE SEQ SET VAL = VAL + 1 WHERE NM = ?", (name,))
            return self.conn.execute("SELECT VAL FROM SEQ WHERE NM = ?", (name,)).fetchone()[0]

    def write(self, sql: str, args: tuple = ()) -> None:
        with self.lock:
            self.conn.execute(sql, args)
            self.conn.commit()


def xml(status: str, body: str = "") -> Response:
    payload = f'<?xml version="1.0" encoding="ISO-8859-1"?>\n<DSPRESP><STATUS>{status}</STATUS>{body}</DSPRESP>'
    return Response(content=payload.encode("latin-1", "replace"), media_type="text/xml")


def rec(tag: str, row: sqlite3.Row | dict) -> str:
    items = dict(row).items()
    return f"<{tag}>" + "".join(f"<{k}>{escape(str(v or ''))}</{k}>" for k, v in items) + f"</{tag}>"


def create_app(db_path: str | None = None, chaos: Chaos | None = None, api_key: str | None = None) -> FastAPI:
    db = Db(db_path or os.getenv("DSP_DB_PATH", "/data/dispatch.db"))
    chaos = chaos or Chaos.from_env()
    key = api_key or os.getenv("DSP_API_KEY", "NV-DSP-7731")
    app = FastAPI(title="NV-DISPATCH v3.2 (legacy)", docs_url=None, redoc_url=None)
    app.state.db = db
    app.state.chaos = chaos

    @app.middleware("http")
    async def legacy_behaviour(request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        if request.headers.get("X-DSP-KEY") != key:
            return xml("ERR-01 AUTH FAILED")
        if chaos.latency_ms_max:
            low = min(chaos.latency_ms_min, chaos.latency_ms_max)
            await asyncio.sleep(chaos.rng.randint(low, chaos.latency_ms_max) / 1000)
        roll = chaos.rng.random()
        if roll < chaos.hang_rate:
            await asyncio.sleep(chaos.hang_seconds)
        elif roll < chaos.hang_rate + chaos.fail_rate:
            return Response("Service Unavailable", status_code=503)
        return await call_next(request)

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/DSP/GetCustByPhone")
    def get_cust_by_phone(PHN: str = "") -> Response:
        phn = "".join(c for c in PHN if c.isdigit())[-10:]
        rows = db.query("SELECT * FROM CUST WHERE PHN = ?", (phn,))
        if not rows:
            return xml("ERR-20 NOT FOUND")
        return xml("OK", "".join(rec("CUSTREC", r) for r in rows))

    @app.post("/DSP/AddCust")
    def add_cust(
        CNAME: str = Form(...), PHN: str = Form(...), ADDR1: str = Form(""),
        CITY: str = Form(""), ST: str = Form("TX"), ZIP: str = Form(""),
    ) -> Response:
        phn = "".join(c for c in PHN if c.isdigit())[-10:]
        if len(phn) != 10:
            return xml("ERR-11 BAD PHN")
        cust_id = f"C{db.next_id('CUST')}"
        db.write(
            "INSERT INTO CUST VALUES (?,?,?,?,?,?,?,?)",
            (cust_id, CNAME.upper()[:30], phn, ADDR1.upper()[:40], CITY.upper()[:20], ST.upper()[:2],
             ZIP[:5], date.today().strftime("%Y%m%d")),
        )
        return xml("OK", f"<CUST_ID>{cust_id}</CUST_ID>")

    @app.get("/DSP/GetBranchByZip")
    def get_branch_by_zip(ZIP: str = "") -> Response:
        rows = db.query(
            "SELECT B.* FROM ZIPMAP Z JOIN BRANCH B ON B.BR_CD = Z.BR_CD WHERE Z.ZIP = ?", (ZIP[:5],)
        )
        if not rows:
            return xml("ERR-40 OUT OF AREA")
        return xml("OK", rec("BRREC", rows[0]))

    @app.get("/DSP/GetSlots")
    def get_slots(BR_CD: str = "", DT: str = "", SKILL: str = "") -> Response:
        try:
            day = datetime.strptime(DT, "%Y%m%d").date()
        except ValueError:
            return xml("ERR-12 BAD DT")
        if day.weekday() == 6:
            return xml("OK", "<SLOTS/>")  # closed Sundays
        wins = ["W1"] if day.weekday() == 5 else list(WINDOWS)
        techs = db.query(
            "SELECT TECH_ID FROM TECH WHERE BR_CD = ? AND ACTV = 'Y' AND (',' || SKILLS || ',') LIKE ?",
            (BR_CD, f"%,{SKILL},%"),
        )
        booked = {
            (r["TECH_ID"], r["WIN"])
            for r in db.query("SELECT TECH_ID, WIN FROM JOB WHERE DT = ? AND STAT <> 'X'", (DT,))
        }
        slots = [
            {"TECH_ID": t["TECH_ID"], "DT": DT, "WIN": w, "WIN_ST": WINDOWS[w][0], "WIN_END": WINDOWS[w][1]}
            for t in techs for w in wins if (t["TECH_ID"], w) not in booked
        ]
        return xml("OK", "<SLOTS>" + "".join(rec("SLOT", s) for s in slots) + "</SLOTS>")

    @app.post("/DSP/BookJob")
    def book_job(
        CUST_ID: str = Form(...), BR_CD: str = Form(...), TECH_ID: str = Form(...), DT: str = Form(...),
        WIN: str = Form(...), SKILL: str = Form(...), PROB_DESC: str = Form(""), PRI: str = Form("3"),
        EXT_REF: str = Form(""),
    ) -> Response:
        if WIN not in WINDOWS:
            return xml("ERR-13 BAD WIN")
        if not db.query("SELECT 1 FROM CUST WHERE CUST_ID = ?", (CUST_ID,)):
            return xml("ERR-21 NO CUST")
        tech = db.query("SELECT SKILLS, BR_CD FROM TECH WHERE TECH_ID = ?", (TECH_ID,))
        if not tech or tech[0]["BR_CD"] != BR_CD or SKILL not in tech[0]["SKILLS"].split(","):
            return xml("ERR-32 TECH MISMATCH")
        taken = db.query(
            "SELECT 1 FROM JOB WHERE TECH_ID = ? AND DT = ? AND WIN = ? AND STAT <> 'X'", (TECH_ID, DT, WIN)
        )
        if taken:
            return xml("ERR-31 SLOT TAKEN")
        job_no = f"J{db.next_id('JOB')}"
        db.write(
            "INSERT INTO JOB VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_no, CUST_ID, BR_CD, TECH_ID, DT, WIN, SKILL, PROB_DESC.upper()[:60], PRI, "O",
             EXT_REF[:40], datetime.now().strftime("%Y%m%d%H%M%S"), None),
        )
        if chaos.rng.random() < chaos.ghost_rate:
            # The classic: the row is committed, but the caller never hears about it.
            return Response("Service Unavailable", status_code=503)
        return xml("OK", f"<JOB_NO>{job_no}</JOB_NO>")

    @app.get("/DSP/GetJob")
    def get_job(JOB_NO: str = "") -> Response:
        rows = db.query("SELECT * FROM JOB WHERE JOB_NO = ?", (JOB_NO,))
        return xml("OK", rec("JOBREC", rows[0])) if rows else xml("ERR-20 NOT FOUND")

    @app.get("/DSP/GetJobsByCust")
    def get_jobs_by_cust(CUST_ID: str = "", OPEN_ONLY: str = "Y") -> Response:
        sql = "SELECT * FROM JOB WHERE CUST_ID = ?" + (" AND STAT = 'O'" if OPEN_ONLY == "Y" else "")
        rows = db.query(sql + " ORDER BY DT, WIN", (CUST_ID,))
        return xml("OK", "".join(rec("JOBREC", r) for r in rows)) if rows else xml("ERR-20 NOT FOUND")

    @app.get("/DSP/GetJobByRef")
    def get_job_by_ref(EXT_REF: str = "") -> Response:
        if not EXT_REF:
            return xml("ERR-14 NO REF")
        rows = db.query("SELECT * FROM JOB WHERE EXT_REF = ?", (EXT_REF[:40],))
        return xml("OK", "".join(rec("JOBREC", r) for r in rows)) if rows else xml("ERR-20 NOT FOUND")

    @app.post("/DSP/CxlJob")
    def cancel_job(JOB_NO: str = Form(...), RSN: str = Form("")) -> Response:
        rows = db.query("SELECT STAT FROM JOB WHERE JOB_NO = ?", (JOB_NO,))
        if not rows:
            return xml("ERR-20 NOT FOUND")
        if rows[0]["STAT"] == "X":
            return xml("ERR-33 ALREADY CXL")
        db.write("UPDATE JOB SET STAT = 'X', CXL_RSN = ? WHERE JOB_NO = ?", (RSN.upper()[:60], JOB_NO))
        return xml("OK")

    @app.get("/DSP/OnCall")
    def on_call(BR_CD: str = "") -> Response:
        rows = db.query("SELECT BR_CD, BR_NM, ONCALL_PHN FROM BRANCH WHERE BR_CD = ?", (BR_CD,))
        return xml("OK", rec("ONCALL", rows[0])) if rows else xml("ERR-20 NOT FOUND")

    return app

