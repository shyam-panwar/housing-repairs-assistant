"""Case workflow: creation, capacity-based routing, SLA tracking, escalation and status changes."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from .db import iso, now, parse
from .triage import CATEGORY_LABELS, URGENCY_LABELS

SLA_HOURS = {"emergency": 24, "urgent": 72, "routine": 672}  # 24h, 3 days, 28 days
URGENCY_RANK = {"emergency": 0, "urgent": 1, "routine": 2}
AT_RISK_FRACTION = 0.75

CAPACITY_STATUSES = ("assigned", "scheduled", "in_progress")   # count against an operative
SLA_STATUSES = ("queued",) + CAPACITY_STATUSES                  # SLA clock is running
STATUS_LABELS = {
    "queued": "Queued (team at capacity)",
    "assigned": "Assigned",
    "scheduled": "Visit booked",
    "in_progress": "Work in progress",
    "completed": "Completed - awaiting tenant",
    "closed": "Closed",
}


class WorkflowError(ValueError):
    pass


def add_event(conn, case_id: int, at: datetime, kind: str, actor: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO events(case_id, at, kind, actor, detail) VALUES(?,?,?,?,?)",
        (case_id, iso(at), kind, actor, detail),
    )


try:
    from zoneinfo import ZoneInfo

    UK = ZoneInfo("Europe/London")
except Exception:  # tzdata missing: fall back to UTC (same as UK time in winter)
    from datetime import timezone as _tz

    UK = _tz.utc


def fmt_dt(dt: datetime) -> str:
    """Display times in UK time: this is a UK landlord's system."""
    return dt.astimezone(UK).strftime("%a %d %b, %H:%M")


# ---------------------------------------------------------------- creation

def create_case(conn, intake: dict, triage: dict, created_at: datetime | None = None,
                attachment: dict | None = None) -> int:
    created = created_at or now(conn)
    seq = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0] + 1
    ref = f"NB-{created.year}-{1040 + seq:04d}"
    sla_hours = SLA_HOURS[triage["urgency"]]
    due = created + timedelta(hours=sla_hours)

    cur = conn.execute(
        """INSERT INTO cases(ref, created_at, channel, tenant_name, tenant_phone, address, description,
               category, urgency, urgency_reason, hazards, vulnerable, vulnerability_note, awaabs_law,
               summary, tenant_reply, confidence, engine, extracted, attachment, attachment_type,
               status, sla_hours, sla_due, triage_ms)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            ref, iso(created), intake.get("channel", "web chat"), intake.get("tenant_name"),
            intake.get("tenant_phone"), intake.get("address"), intake["description"],
            triage["category"], triage["urgency"], triage.get("urgency_reason"),
            json.dumps(triage.get("hazards", [])), int(bool(triage.get("vulnerable"))),
            triage.get("vulnerability_note"), int(bool(triage.get("awaabs_law"))), triage.get("summary"),
            triage.get("tenant_reply"), triage.get("confidence"), triage.get("engine"),
            json.dumps(triage.get("extracted", {})),
            attachment["stored_name"] if attachment else None,
            attachment["media_type"] if attachment else None,
            "new", sla_hours, iso(due), triage.get("triage_ms"),
        ),
    )
    case_id = cur.lastrowid
    who = intake.get("tenant_name") or "Tenant"
    add_event(conn, case_id, created, "received", who, f"Repair reported via {intake.get('channel', 'web chat')}.")
    if attachment:
        add_event(conn, case_id, created, "document", "Document processing",
                  f"Attachment '{attachment['filename']}' read and details extracted.")
    flags = []
    if triage.get("vulnerable"):
        flags.append("vulnerable household")
    if triage.get("awaabs_law"):
        flags.append("Awaab's Law hazard")
    add_event(
        conn, case_id, created, "triaged", triage.get("engine") or "AI triage",
        f"{CATEGORY_LABELS[triage['category']]} · {URGENCY_LABELS[triage['urgency']]} "
        f"(target {sla_hours}h). {triage.get('urgency_reason') or ''}"
        + (f" Flags: {', '.join(flags)}." if flags else ""),
    )
    assign_case(conn, case_id, at=created)
    if triage["urgency"] == "emergency":
        add_event(conn, case_id, created, "notification", "System",
                  "Emergency alert sent to the on-call supervisor (SMS).")
    add_event(conn, case_id, created, "notification", "System",
              f"Confirmation SMS sent to tenant with reference {ref}.")
    return case_id


# ---------------------------------------------------------------- routing (capacity rule)

def team_for_category(conn, category: str):
    for team in conn.execute("SELECT * FROM teams WHERE is_overflow=0 ORDER BY id"):
        if category in json.loads(team["categories"]):
            return team
    return conn.execute("SELECT * FROM teams WHERE is_overflow=0 ORDER BY id DESC LIMIT 1").fetchone()


def operative_loads(conn, team_id: int) -> list[dict]:
    rows = conn.execute(
        f"""SELECT o.id, o.name, o.max_open,
                   (SELECT COUNT(*) FROM cases c WHERE c.operative_id=o.id
                      AND c.status IN ({','.join('?' * len(CAPACITY_STATUSES))})) AS open_jobs
            FROM operatives o WHERE o.team_id=? ORDER BY open_jobs, o.id""",
        (*CAPACITY_STATUSES, team_id),
    ).fetchall()
    return [dict(r) for r in rows]


def assign_case(conn, case_id: int, at: datetime | None = None) -> None:
    """Least-loaded operative in the right team; overflow or queue when the team is full.

    Rule: an operative may hold at most `max_open` active jobs. When the whole team is full,
    emergency and urgent jobs go to the framework contractor; routine jobs wait in the
    team queue and are picked up automatically as soon as a job in that team completes.
    """
    at = at or now(conn)
    case = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    team = team_for_category(conn, case["category"])
    loads = operative_loads(conn, team["id"])
    free = [o for o in loads if o["open_jobs"] < o["max_open"]]
    used = sum(o["open_jobs"] for o in loads)
    cap = sum(o["max_open"] for o in loads)

    if free:
        op = free[0]
        reason = (f"Least-loaded operative in {team['name']}: {op['name']} "
                  f"({op['open_jobs']}/{op['max_open']} active jobs). Team load {used}/{cap}.")
        _set_assignment(conn, case_id, team["id"], op["id"], reason, at)
        add_event(conn, case_id, at, "assigned", "Routing rules", f"Assigned to {op['name']}, {team['name']}. {reason}")
        return

    if case["urgency"] in ("emergency", "urgent"):
        overflow = conn.execute("SELECT * FROM teams WHERE is_overflow=1 LIMIT 1").fetchone()
        o_free = [o for o in operative_loads(conn, overflow["id"]) if o["open_jobs"] < o["max_open"]]
        if o_free:
            op = o_free[0]
            reason = (f"{team['name']} at capacity ({used}/{cap} active jobs); "
                      f"{case['urgency']} job routed to {overflow['name']}.")
            _set_assignment(conn, case_id, overflow["id"], op["id"], reason, at)
            add_event(conn, case_id, at, "assigned", "Routing rules", f"Assigned to {op['name']}. {reason}")
            return

    reason = (f"{team['name']} at capacity ({used}/{cap} active jobs). Routine job queued; it will be "
              f"assigned automatically when an operative frees up.")
    already_queued = case["status"] == "queued"
    conn.execute("UPDATE cases SET status='queued', team_id=?, assignment_reason=? WHERE id=?",
                 (team["id"], reason, case_id))
    if not already_queued:
        add_event(conn, case_id, at, "queued", "Routing rules", reason)


def _set_assignment(conn, case_id, team_id, op_id, reason, at):
    conn.execute(
        "UPDATE cases SET status='assigned', team_id=?, operative_id=?, assignment_reason=?, assigned_at=? WHERE id=?",
        (team_id, op_id, reason, iso(at), case_id),
    )


def pull_from_queue(conn, team_id: int, at: datetime) -> None:
    queued = conn.execute(
        "SELECT id, urgency, created_at FROM cases WHERE status='queued' AND team_id=?", (team_id,)
    ).fetchall()
    for row in sorted(queued, key=lambda r: (URGENCY_RANK[r["urgency"]], r["created_at"])):
        assign_case(conn, row["id"], at)
        if conn.execute("SELECT status FROM cases WHERE id=?", (row["id"],)).fetchone()["status"] == "queued":
            break  # still no capacity


# ---------------------------------------------------------------- status changes

def transition(conn, case_id: int, action: str, actor: str = "Repairs officer",
               appointment: str | None = None, note: str | None = None, at: datetime | None = None,
               urgency: str | None = None, category: str | None = None) -> None:
    at = at or now(conn)
    case = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not case:
        raise WorkflowError("Case not found")
    status = case["status"]
    op = conn.execute("SELECT name FROM operatives WHERE id=?", (case["operative_id"],)).fetchone()
    op_name = op["name"] if op else "the operative"

    if action == "schedule":
        if status not in ("assigned", "scheduled"):
            raise WorkflowError(f"Cannot book a visit while the case is '{status}'.")
        when = parse(appointment) if appointment else at + timedelta(hours=min(case["sla_hours"] * 0.5, 72))
        conn.execute("UPDATE cases SET status='scheduled', appointment=? WHERE id=?", (iso(when), case_id))
        add_event(conn, case_id, at, "scheduled", actor, f"Visit booked with {op_name} for {fmt_dt(when)}.")
        add_event(conn, case_id, at, "notification", "System", "Appointment SMS sent to tenant.")
    elif action == "start":
        if status not in ("assigned", "scheduled"):
            raise WorkflowError(f"Cannot start work while the case is '{status}'.")
        conn.execute("UPDATE cases SET status='in_progress' WHERE id=?", (case_id,))
        add_event(conn, case_id, at, "started", op_name, "Operative on site. Work started.")
    elif action == "complete":
        if status not in ("assigned", "scheduled", "in_progress"):
            raise WorkflowError(f"Cannot complete a case that is '{status}'.")
        text = note or "Repair completed."
        conn.execute("UPDATE cases SET status='completed', completed_at=?, resolution=? WHERE id=?",
                     (iso(at), text, case_id))
        met = at <= parse(case["sla_due"])
        add_event(conn, case_id, at, "completed", op_name,
                  f"{text} SLA {'met' if met else 'missed'}. Satisfaction text sent to tenant.")
        pull_from_queue(conn, case["team_id"], at)
    elif action == "retriage":
        # Human in the loop: staff can override the AI's priority or category.
        if status not in ("queued", "assigned", "scheduled"):
            raise WorkflowError("Priority and category can only be changed before work starts.")
        new_urg = urgency or case["urgency"]
        new_cat = category or case["category"]
        if new_urg not in SLA_HOURS or new_cat not in CATEGORY_LABELS:
            raise WorkflowError("Unknown priority or category.")
        changes = []
        if new_urg != case["urgency"]:
            due = parse(case["created_at"]) + timedelta(hours=SLA_HOURS[new_urg])
            conn.execute("UPDATE cases SET urgency=?, sla_hours=?, sla_due=?, escalation_level=0 WHERE id=?",
                         (new_urg, SLA_HOURS[new_urg], iso(due), case_id))
            changes.append(f"priority {URGENCY_LABELS[case['urgency']]} → {URGENCY_LABELS[new_urg]} "
                           f"(target now {fmt_dt(due)})")
        if new_cat != case["category"]:
            conn.execute("UPDATE cases SET category=?, operative_id=NULL, appointment=NULL, status='new' WHERE id=?",
                         (new_cat, case_id))
            changes.append(f"category {CATEGORY_LABELS[case['category']]} → {CATEGORY_LABELS[new_cat]}")
        if not changes:
            raise WorkflowError("Nothing changed.")
        add_event(conn, case_id, at, "retriaged", actor,
                  "AI triage overridden: " + "; ".join(changes) + (f". Reason: {note}" if note else "."))
        if new_cat != case["category"]:
            assign_case(conn, case_id, at)
            pull_from_queue(conn, case["team_id"], at)  # the old team may have freed a slot
    elif action == "close":
        if status != "completed":
            raise WorkflowError("Only completed cases can be closed.")
        conn.execute("UPDATE cases SET status='closed', closed_at=? WHERE id=?", (iso(at), case_id))
        add_event(conn, case_id, at, "closed", actor, note or "Tenant confirmed the repair is satisfactory. Case closed.")
    else:
        raise WorkflowError(f"Unknown action '{action}'.")


def apply_seed_status(conn, case_id: int, status: str, created: datetime) -> None:
    """Walk a seeded case to its final status with realistic timestamps."""
    case = conn.execute("SELECT sla_hours FROM cases WHERE id=?", (case_id,)).fetchone()
    sla = case["sla_hours"]
    if status in ("scheduled", "in_progress", "completed", "closed"):
        transition(conn, case_id, "schedule", at=created + timedelta(hours=min(2, sla * 0.05)),
                   appointment=iso(created + timedelta(hours=sla * 0.4)))
    if status in ("in_progress", "completed", "closed"):
        transition(conn, case_id, "start", at=created + timedelta(hours=sla * 0.4))
    if status in ("completed", "closed"):
        transition(conn, case_id, "complete", note="Repair completed and tested.",
                   at=created + timedelta(hours=sla * 0.6))
    if status == "closed":
        transition(conn, case_id, "close", at=created + timedelta(hours=sla * 0.7))


# ---------------------------------------------------------------- SLA + escalation

def sla_state(case, at: datetime) -> dict:
    created, due = parse(case["created_at"]), parse(case["sla_due"])
    total = (due - created).total_seconds()
    if case["status"] in ("completed", "closed"):
        done = parse(case["completed_at"]) or at
        return {"state": "met" if done <= due else "missed", "pct": min(100, round((done - created).total_seconds() / total * 100)),
                "hours_left": None}
    elapsed = (at - created).total_seconds()
    pct = round(elapsed / total * 100)
    hours_left = round((due - at).total_seconds() / 3600, 1)
    if at > due:
        state = "breached"
    elif elapsed >= total * AT_RISK_FRACTION:
        state = "at_risk"
    else:
        state = "on_track"
    return {"state": state, "pct": min(pct, 100), "hours_left": hours_left}


def sweep_escalations(conn) -> int:
    """Raise escalation levels for cases whose SLA is at risk (1) or breached (2)."""
    at = now(conn)
    changed = 0
    rows = conn.execute(
        f"SELECT c.*, t.name AS team_name FROM cases c LEFT JOIN teams t ON t.id=c.team_id "
        f"WHERE c.status IN ({','.join('?' * len(SLA_STATUSES))})", SLA_STATUSES
    ).fetchall()
    for c in rows:
        state = sla_state(c, at)["state"]
        created, due = parse(c["created_at"]), parse(c["sla_due"])
        level = c["escalation_level"]
        if state in ("at_risk", "breached") and level < 1:
            when = min(created + (due - created) * AT_RISK_FRACTION, at)
            add_event(conn, c["id"], when, "escalation", "SLA monitor",
                      f"SLA at risk: 75% of the {c['sla_hours']}h target used. "
                      f"{c['team_name'] or 'Team'} supervisor alerted.")
            level = 1
        if state == "breached" and level < 2:
            add_event(conn, c["id"], min(due, at), "escalation", "SLA monitor",
                      "SLA breached. Escalated to the Repairs Manager; tenant sent an apology and update.")
            level = 2
        if level != c["escalation_level"]:
            conn.execute("UPDATE cases SET escalation_level=? WHERE id=?", (level, c["id"]))
            changed += 1
    return changed


# ---------------------------------------------------------------- read models

CASE_SELECT = """SELECT c.*, t.name AS team_name, t.is_overflow AS team_is_overflow, o.name AS operative_name
                 FROM cases c LEFT JOIN teams t ON t.id=c.team_id LEFT JOIN operatives o ON o.id=c.operative_id"""


def case_dict(row, at: datetime) -> dict:
    d = dict(row)
    d["hazards"] = json.loads(d["hazards"] or "[]")
    d["extracted"] = json.loads(d["extracted"] or "{}")
    d["vulnerable"] = bool(d["vulnerable"])
    d["awaabs_law"] = bool(d["awaabs_law"])
    d["category_label"] = CATEGORY_LABELS.get(d["category"], d["category"])
    d["urgency_label"] = URGENCY_LABELS.get(d["urgency"], d["urgency"])
    d["status_label"] = STATUS_LABELS.get(d["status"], d["status"])
    d["sla"] = sla_state(row, at)
    d["attachment_url"] = f"/uploads/{d['attachment']}" if d.get("attachment") else None
    return d


def dashboard(conn) -> dict:
    at = now(conn)
    rows = conn.execute(CASE_SELECT + " ORDER BY c.created_at DESC").fetchall()
    cases = [case_dict(r, at) for r in rows]
    live = [c for c in cases if c["status"] in SLA_STATUSES]
    done = [c for c in cases if c["status"] in ("completed", "closed")]
    week_ago = at - timedelta(days=7)

    ai_cases = [c for c in cases if c["engine"] and c["engine"] != "seed data" and c["triage_ms"] is not None]
    kpis = {
        "open": len(live),
        "emergency_open": sum(1 for c in live if c["urgency"] == "emergency"),
        "at_risk": sum(1 for c in live if c["sla"]["state"] == "at_risk"),
        "breached": sum(1 for c in live if c["sla"]["state"] == "breached"),
        "queued": sum(1 for c in live if c["status"] == "queued"),
        "awaiting_closure": sum(1 for c in cases if c["status"] == "completed"),
        "closed_7d": sum(1 for c in cases if c["closed_at"] and parse(c["closed_at"]) >= week_ago),
        "sla_met_pct": round(100 * sum(1 for c in done if c["sla"]["state"] == "met") / len(done)) if done else None,
        "awaabs_open": sum(1 for c in live if c["awaabs_law"]),
        "avg_triage_ms": round(sum(c["triage_ms"] for c in ai_cases) / len(ai_cases)) if ai_cases else None,
        "ai_cases": len(ai_cases),
    }

    by_category = {}
    for c in live:
        by_category[c["category_label"]] = by_category.get(c["category_label"], 0) + 1

    teams = []
    for t in conn.execute("SELECT * FROM teams ORDER BY is_overflow, id").fetchall():
        loads = operative_loads(conn, t["id"])
        teams.append({
            "id": t["id"], "name": t["name"], "is_overflow": bool(t["is_overflow"]),
            "active": sum(o["open_jobs"] for o in loads), "capacity": sum(o["max_open"] for o in loads),
            "queued": sum(1 for c in live if c["team_id"] == t["id"] and c["status"] == "queued"),
            "operatives": sorted(loads, key=lambda o: o["id"]),
        })

    escalations = sorted(
        [c for c in live if c["escalation_level"] > 0],
        key=lambda c: (-c["escalation_level"], URGENCY_RANK[c["urgency"]], c["sla_due"]),
    )
    feed = conn.execute(
        "SELECT e.*, c.ref FROM events e JOIN cases c ON c.id=e.case_id ORDER BY e.at DESC, e.id DESC LIMIT 14"
    ).fetchall()

    return {
        "now": iso(at), "kpis": kpis, "by_category": by_category, "teams": teams,
        "escalations": escalations, "feed": [dict(f) for f in feed], "cases": cases,
    }
