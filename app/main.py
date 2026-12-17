"""FastAPI app: tenant intake, case API, dashboard data and demo controls."""
from __future__ import annotations

import base64
import logging
import mimetypes
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, triage, workflow

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
ALLOWED_TYPES = triage.IMAGE_TYPES | triage.TEXT_TYPES | {"application/pdf"}
EXT_TYPES = {".txt": "text/plain", ".md": "text/markdown", ".eml": "message/rfc822", ".pdf": "application/pdf",
             ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}

PUBLIC_EVENT_TEXT = {
    "received": "We received your report",
    "triaged": "Checked against our repairs policy",
    "assigned": "Assigned to a repairs team",
    "queued": "Waiting for the next available operative",
    "scheduled": "Visit booked",
    "started": "Operative on site",
    "completed": "Repair completed",
    "closed": "Case closed",
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="Housing Repairs Assistant API",
    version="1.0.0",
    description="Tenant repair intake, AI triage, capacity-based routing and SLA tracking (demo).",
    lifespan=lifespan,
)


DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "")


@app.middleware("http")
async def password_gate(request: Request, call_next):
    """Optional HTTP Basic auth for a public demo link (any username, password = DEMO_PASSWORD)."""
    if DEMO_PASSWORD and request.url.path != "/healthz":
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                ok = secrets.compare_digest(given, DEMO_PASSWORD)
            except (ValueError, UnicodeDecodeError):
                ok = False
        if not ok:
            return Response("Password required.", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Housing Repairs Assistant demo"'})
    return await call_next(request)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}


class ActionIn(BaseModel):
    action: str  # schedule | start | complete | close | retriage
    appointment: str | None = None
    note: str | None = None
    urgency: str | None = None
    category: str | None = None


class ClockIn(BaseModel):
    advance_hours: float = 0
    reset: bool = False


def _case_with_events(conn, case_id: int) -> dict:
    row = conn.execute(workflow.CASE_SELECT + " WHERE c.id=?", (case_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Case not found")
    case = workflow.case_dict(row, db.now(conn))
    case["events"] = [dict(e) for e in conn.execute(
        "SELECT * FROM events WHERE case_id=? ORDER BY at, id", (case_id,))]
    return case


# ---------------------------------------------------------------- tenant side

@app.get("/api/meta")
def meta():
    with db.get_conn() as conn:
        return {
            "engine": triage.engine_info(),
            "now": db.iso(db.now(conn)),
            "clock_offset_hours": db.clock_offset(conn),
            "categories": triage.CATEGORY_LABELS,
            "sla_hours": workflow.SLA_HOURS,
        }


@app.post("/api/requests", status_code=201)
def submit_request(
    description: str = Form(""),
    tenant_name: str = Form(""),
    tenant_phone: str = Form(""),
    address: str = Form(""),
    channel: str = Form("web chat"),
    file: UploadFile | None = File(None),
):
    """Tenant reports a repair. Runs AI triage, creates the case and routes it."""
    attachment = None
    if file is not None and file.filename:
        data = file.file.read()
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Attachment is larger than 8 MB.")
        suffix = Path(file.filename).suffix.lower()
        media_type = file.content_type if file.content_type in ALLOWED_TYPES else None
        media_type = media_type or EXT_TYPES.get(suffix) or mimetypes.guess_type(file.filename)[0]
        if media_type not in ALLOWED_TYPES:
            raise HTTPException(415, "Please attach a photo (JPG, PNG, WebP, GIF), a PDF or a text letter.")
        stored = f"{uuid.uuid4().hex[:12]}{suffix or ''}"
        (db.UPLOAD_DIR / stored).write_bytes(data)
        attachment = {"bytes": data, "media_type": media_type, "filename": file.filename, "stored_name": stored}

    if not description.strip() and attachment is None:
        raise HTTPException(422, "Please describe the problem or attach a photo or letter.")

    result = triage.triage(description, attachment)  # slow network call: done outside the write lock
    ex = result["extracted"]
    intake = {
        "tenant_name": tenant_name.strip() or ex.get("tenant_name") or None,
        "tenant_phone": tenant_phone.strip() or ex.get("phone") or None,
        "address": address.strip() or ex.get("address") or None,
        "description": description.strip() or ex.get("issue_details") or "See attachment.",
        "channel": channel or "web chat",
    }
    with db.write_lock, db.get_conn() as conn:
        case_id = workflow.create_case(conn, intake, result, attachment=attachment)
        case = _case_with_events(conn, case_id)
    case["filled_from_attachment"] = [
        field for field, form_value in (("tenant_name", tenant_name), ("tenant_phone", tenant_phone), ("address", address))
        if not form_value.strip() and case.get(field)
    ]
    return {"case": case}


@app.get("/api/track/{ref}")
def track(ref: str):
    """Tenant-facing status: no internal notes or operative workload."""
    with db.get_conn() as conn:
        row = conn.execute(workflow.CASE_SELECT + " WHERE upper(c.ref)=upper(?)", (ref.strip(),)).fetchone()
        if not row:
            raise HTTPException(404, "We couldn't find that reference. Please check and try again.")
        case = workflow.case_dict(row, db.now(conn))
        events = conn.execute("SELECT kind, at FROM events WHERE case_id=? ORDER BY at, id", (row["id"],)).fetchall()
    steps = [{"kind": e["kind"], "at": e["at"], "text": PUBLIC_EVENT_TEXT[e["kind"]]}
             for e in events if e["kind"] in PUBLIC_EVENT_TEXT]
    return {
        "ref": case["ref"], "status": case["status"], "status_label": case["status_label"],
        "category_label": case["category_label"], "urgency": case["urgency"], "urgency_label": case["urgency_label"],
        "summary": case["summary"], "sla_due": case["sla_due"], "appointment": case["appointment"],
        "team": case["team_name"], "steps": steps,
    }


# ---------------------------------------------------------------- staff side

@app.get("/api/dashboard")
def get_dashboard():
    with db.write_lock, db.get_conn() as conn:
        workflow.sweep_escalations(conn)
        return workflow.dashboard(conn)


@app.get("/api/cases/{case_id}")
def get_case(case_id: int):
    with db.get_conn() as conn:
        return _case_with_events(conn, case_id)


@app.post("/api/cases/{case_id}/action")
def case_action(case_id: int, body: ActionIn):
    with db.write_lock, db.get_conn() as conn:
        try:
            workflow.transition(conn, case_id, body.action, appointment=body.appointment, note=body.note,
                                urgency=body.urgency, category=body.category)
        except workflow.WorkflowError as exc:
            raise HTTPException(409, str(exc))
        workflow.sweep_escalations(conn)
        return _case_with_events(conn, case_id)


# ---------------------------------------------------------------- demo controls

@app.post("/api/demo/clock")
def demo_clock(body: ClockIn):
    """Fast-forward the demo clock so SLA warnings and escalations can be shown live."""
    with db.write_lock, db.get_conn() as conn:
        offset = 0.0 if body.reset else db.clock_offset(conn) + body.advance_hours
        db.set_clock_offset(conn, max(0.0, offset))
        changed = workflow.sweep_escalations(conn)
        return {"clock_offset_hours": db.clock_offset(conn), "now": db.iso(db.now(conn)), "escalated": changed}


@app.post("/api/demo/reset")
def demo_reset():
    db.init_db(reset=True)
    return {"ok": True}


db.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=db.UPLOAD_DIR), name="uploads")
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
