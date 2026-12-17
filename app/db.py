"""SQLite storage, demo clock and seed data for the Housing Repairs Assistant."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "repairs.db"

# One writer at a time keeps case references and capacity counts consistent.
write_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    categories  TEXT NOT NULL,          -- JSON list of triage categories
    is_overflow INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS operatives (
    id       INTEGER PRIMARY KEY,
    team_id  INTEGER NOT NULL REFERENCES teams(id),
    name     TEXT NOT NULL,
    max_open INTEGER NOT NULL           -- capacity rule: max active jobs
);
CREATE TABLE IF NOT EXISTS cases (
    id                 INTEGER PRIMARY KEY,
    ref                TEXT UNIQUE NOT NULL,
    created_at         TEXT NOT NULL,
    channel            TEXT NOT NULL,
    tenant_name        TEXT,
    tenant_phone       TEXT,
    address            TEXT,
    description        TEXT NOT NULL,
    category           TEXT NOT NULL,
    urgency            TEXT NOT NULL,
    urgency_reason     TEXT,
    hazards            TEXT,            -- JSON list
    vulnerable         INTEGER NOT NULL DEFAULT 0,
    vulnerability_note TEXT,
    awaabs_law         INTEGER NOT NULL DEFAULT 0,
    summary            TEXT,
    tenant_reply       TEXT,
    confidence         REAL,
    engine             TEXT,
    extracted          TEXT,            -- JSON object
    attachment         TEXT,
    attachment_type    TEXT,
    team_id            INTEGER REFERENCES teams(id),
    operative_id       INTEGER REFERENCES operatives(id),
    assignment_reason  TEXT,
    status             TEXT NOT NULL,
    sla_hours          INTEGER NOT NULL,
    sla_due            TEXT NOT NULL,
    escalation_level   INTEGER NOT NULL DEFAULT 0,
    appointment        TEXT,
    resolution         TEXT,
    assigned_at        TEXT,
    completed_at       TEXT,
    closed_at          TEXT,
    triage_ms          INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    at      TEXT NOT NULL,
    kind    TEXT NOT NULL,
    actor   TEXT NOT NULL,
    detail  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(status);
CREATE INDEX IF NOT EXISTS idx_events_case ON events(case_id);
"""


@contextmanager
def get_conn():
    DATA_DIR.mkdir(exist_ok=True)
    UPLOAD_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------- time helpers

def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse(ts: str | None) -> datetime | None:
    return datetime.fromisoformat(ts) if ts else None


def clock_offset(conn) -> float:
    row = conn.execute("SELECT value FROM settings WHERE key='clock_offset_hours'").fetchone()
    return float(row["value"]) if row else 0.0


def now(conn) -> datetime:
    """Real UTC time plus the demo clock offset (lets a demo fast-forward SLAs)."""
    return datetime.now(timezone.utc) + timedelta(hours=clock_offset(conn))


def set_clock_offset(conn, hours: float) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES('clock_offset_hours', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(hours),),
    )


# ---------------------------------------------------------------- reference data

TEAMS = [
    # name, categories, overflow?, operatives [(name, max_open)]
    ("Plumbing & Drainage", ["plumbing"], 0, [("Jamal Hussain", 4), ("Claire Owens", 4)]),
    ("Electrical", ["electrical"], 0, [("Priya Nair", 3), ("Tom Fletcher", 3)]),
    ("Heating & Hot Water", ["heating_hot_water"], 0, [("Gareth Lloyd", 3), ("Aisha Bello", 3)]),
    ("Damp & Mould Taskforce", ["damp_mould"], 0, [("Sofia Marques", 3), ("Dan Whitaker", 3)]),
    (
        "General Building",
        ["roofing_structural", "doors_windows_security", "kitchen_bathroom", "communal_areas", "other"],
        0,
        [("Lee Carter", 3), ("Megan Shaw", 3), ("Ravi Kapoor", 3)],
    ),
    ("Pest Control", ["pest_control"], 0, [("Nina Kowalski", 2)]),
    ("Framework Contractor (overflow)", [], 1, [("Contractor crew A", 20), ("Contractor crew B", 20)]),
]

# hours_ago, tenant, address, description, category, urgency, final status, vulnerable, awaabs_law
SEED_CASES = [
    (420, "Joan Peters", "12 Mill Lane, Northbridge NB1 2AA", "Burst pipe under the stairs, water everywhere.", "plumbing", "emergency", "closed", 0, 0),
    (300, "Kwame Mensah", "Flat 3, Elm Court, Northbridge NB2 4QT", "Bathroom hot tap has been dripping constantly for weeks.", "plumbing", "routine", "assigned", 0, 0),
    (260, "Harriet Cole", "Flat 9, Elm Court, Northbridge NB2 4QT", "No power to any upstairs sockets since last night.", "electrical", "emergency", "closed", 0, 0),
    (210, "Oliver Grant", "44 Station Road, Northbridge NB1 5HD", "Kitchen sink draining very slowly and gurgling.", "plumbing", "routine", "scheduled", 0, 0),
    (200, "Fatima Rahman", "7 Orchard Close, Northbridge NB3 1LP", "Kitchen cupboard door hanging off its hinge.", "kitchen_bathroom", "routine", "assigned", 0, 0),
    (160, "Sam Doyle", "Flat 1, Victoria House, Northbridge NB2 7RS", "Bathroom floor tiles lifting near the bath.", "kitchen_bathroom", "routine", "completed", 0, 0),
    (150, "Irene Walsh", "22 Brook Street, Northbridge NB1 8JN", "Bedroom radiator stays cold at the top.", "heating_hot_water", "routine", "scheduled", 0, 0),
    (120, "Marek Nowak", "5 Hill View, Northbridge NB4 2DE", "Toilet cistern keeps running and won't stop filling.", "plumbing", "routine", "assigned", 0, 0),
    (100, "Grace Okafor", "Flat 6, Victoria House, Northbridge NB2 7RS", "Bathroom extractor fan has stopped working.", "electrical", "routine", "scheduled", 0, 0),
    (100, "Peter Lam", "31 Church Walk, Northbridge NB3 6TY", "Musty smell and damp in the under-stairs cupboard.", "damp_mould", "routine", "assigned", 0, 0),
    (90, "Leah Brennan", "Flat 12, Elm Court, Northbridge NB2 4QT", "Condensation and black mould spreading on the bathroom ceiling.", "damp_mould", "urgent", "assigned", 0, 1),
    (80, "Andrew Price", "18 Mill Lane, Northbridge NB1 2AA", "Outside drain blocked and overflowing by the back door.", "plumbing", "urgent", "in_progress", 0, 0),
    (70, "Rosa Delgado", "9 Orchard Close, Northbridge NB3 1LP", "Mouse droppings in the kitchen cupboards.", "pest_control", "routine", "assigned", 0, 0),
    (65, "Communal report", "Victoria House stairwell, Northbridge NB2 7RS", "Stair handrail in the communal stairwell is loose.", "communal_areas", "urgent", "assigned", 0, 0),
    (60, "Ben Turner", "40 Station Road, Northbridge NB1 5HD", "Leak under the bathroom sink, water pooling on the floor.", "plumbing", "urgent", "scheduled", 0, 0),
    (60, "Chloe Adams", "3 Hill View, Northbridge NB4 2DE", "Heating thermostat display is blank.", "heating_hot_water", "routine", "assigned", 0, 0),
    (55, "Yusuf Ali", "Flat 2, Elm Court, Northbridge NB2 4QT", "Mould on the kitchen ceiling above the cooker.", "damp_mould", "urgent", "in_progress", 0, 1),
    (40, "Emma Collins", "14 Brook Street, Northbridge NB1 8JN", "Black mould on the bedroom wall around the window. My son has asthma.", "damp_mould", "urgent", "scheduled", 1, 1),
    (40, "Hugo Martin", "27 Church Walk, Northbridge NB3 6TY", "Hallway ceiling light keeps flickering.", "electrical", "routine", "assigned", 0, 0),
    (30, "Aaliyah Brown", "Flat 8, Victoria House, Northbridge NB2 7RS", "No hot water from the kitchen tap, heating works fine.", "heating_hot_water", "urgent", "assigned", 0, 0),
    (30, "Neil Foster", "6 Hill View, Northbridge NB4 2DE", "Washing machine valve leaking slowly.", "plumbing", "routine", "assigned", 0, 0),
    (30, "Sara Ahmed", "11 Orchard Close, Northbridge NB3 1LP", "Bedroom window handle snapped and the window won't close fully.", "doors_windows_security", "urgent", "scheduled", 0, 0),
    (20, "Tariq Khan", "Flat 4, Elm Court, Northbridge NB2 4QT", "Shower tray cracked and leaking into the flat below.", "plumbing", "urgent", "assigned", 0, 0),
    (20, "Mary O'Neill", "19 Mill Lane, Northbridge NB1 2AA", "Living room socket sparks when I plug anything in.", "electrical", "emergency", "assigned", 1, 0),
    (20, "Jack Evans", "2 Brook Street, Northbridge NB1 8JN", "Damp patch on the living room wall after heavy rain.", "damp_mould", "urgent", "assigned", 0, 1),
    (15, "Linda Hughes", "35 Station Road, Northbridge NB1 5HD", "Roof tile has slipped and there is a small damp patch in the loft.", "roofing_structural", "urgent", "assigned", 0, 0),
    (10, "Arthur Bell (82)", "8 Church Walk, Northbridge NB3 6TY", "Boiler showing error F28, no heating or hot water. I am 82 and live alone.", "heating_hot_water", "emergency", "in_progress", 1, 0),
    (6, "Zara Hussein", "Flat 10, Victoria House, Northbridge NB2 7RS", "Front door lock is broken and I cannot secure the flat.", "doors_windows_security", "emergency", "assigned", 0, 0),
]

SEED_PHONES = ["07700 900{:03d}".format(n) for n in range(101, 200)]


def init_db(reset: bool = False) -> None:
    """Create tables; seed reference data and demo cases when empty (or on reset)."""
    with write_lock:
        if reset and DB_PATH.exists():
            DB_PATH.unlink()
            for f in UPLOAD_DIR.glob("*"):
                if f.is_file():
                    f.unlink()
        with get_conn() as conn:
            conn.executescript(SCHEMA)
            if conn.execute("SELECT COUNT(*) FROM teams").fetchone()[0] == 0:
                _seed(conn)


def _seed(conn) -> None:
    from . import workflow  # local import to avoid a cycle

    set_clock_offset(conn, 0)
    for name, cats, overflow, ops in TEAMS:
        cur = conn.execute(
            "INSERT INTO teams(name, categories, is_overflow) VALUES(?,?,?)",
            (name, json.dumps(cats), overflow),
        )
        for op_name, max_open in ops:
            conn.execute(
                "INSERT INTO operatives(team_id, name, max_open) VALUES(?,?,?)",
                (cur.lastrowid, op_name, max_open),
            )

    real_now = now(conn)
    for i, (hours_ago, tenant, address, desc, cat, urg, status, vulnerable, awaab) in enumerate(
        sorted(SEED_CASES, key=lambda s: -s[0])
    ):
        created = real_now - timedelta(hours=hours_ago)
        triage = {
            "category": cat,
            "urgency": urg,
            "urgency_reason": "Seeded historic case.",
            "hazards": [],
            "vulnerable": bool(vulnerable),
            "vulnerability_note": "Vulnerable household recorded." if vulnerable else "",
            "awaabs_law": bool(awaab),
            "summary": desc,
            "tenant_reply": "",
            "confidence": 0.9,
            "engine": "seed data",
            "extracted": {},
            "triage_ms": 0,
        }
        intake = {
            "tenant_name": tenant,
            "tenant_phone": SEED_PHONES[i],
            "address": address,
            "description": desc,
            "channel": "phone" if i % 3 == 0 else "web chat",
        }
        case_id = workflow.create_case(conn, intake, triage, created_at=created, attachment=None)
        workflow.apply_seed_status(conn, case_id, status, created)
    workflow.sweep_escalations(conn)
