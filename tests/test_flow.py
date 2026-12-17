"""End-to-end checks of the repair flow using the offline rules engine (no network needed)."""
import os

os.environ["TRIAGE_ENGINE"] = "rules"

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    with TestClient(app) as c:
        yield c


def report(client, description, **extra):
    data = {"description": description, "tenant_name": "Test Tenant", "address": "1 Test Street", **extra}
    r = client.post("/api/requests", data=data)
    assert r.status_code == 201, r.text
    return r.json()["case"]


def test_seed_dashboard_has_sla_states(client):
    d = client.get("/api/dashboard").json()
    assert d["kpis"]["open"] > 20
    assert d["kpis"]["breached"] >= 2
    assert d["kpis"]["at_risk"] >= 2
    plumbing = next(t for t in d["teams"] if t["name"] == "Plumbing & Drainage")
    assert (plumbing["active"], plumbing["capacity"]) == (7, 8)


def test_emergency_leak_near_electrics(client):
    case = report(client, "Water is pouring through my kitchen ceiling and dripping near the light fitting. My 2-year-old is home.")
    assert case["category"] == "plumbing"
    assert case["urgency"] == "emergency"
    assert case["vulnerable"] is True
    assert "Water near electrics" in case["hazards"]
    assert case["status"] == "assigned" and case["team_name"] == "Plumbing & Drainage"
    assert case["sla_hours"] == 24


def test_capacity_rule_overflow_and_queue(client):
    report(client, "Burst pipe in the bathroom, water flooding the floor.")        # takes last plumbing slot
    urgent = report(client, "Toilet is blocked and won't flush.")                    # team full -> contractor
    assert urgent["team_is_overflow"] == 1
    routine = report(client, "Kitchen tap drips slowly.")                            # team full -> queue
    assert routine["status"] == "queued"

    # Completing a plumbing job frees a slot and the queued job is assigned automatically.
    d = client.get("/api/dashboard").json()
    busy = next(c for c in d["cases"] if c["team_name"] == "Plumbing & Drainage" and c["status"] == "in_progress")
    r = client.post(f"/api/cases/{busy['id']}/action", json={"action": "complete", "note": "Drain cleared."})
    assert r.status_code == 200
    assert client.get(f"/api/cases/{routine['id']}").json()["status"] == "assigned"


def test_damp_mould_is_awaabs_law_and_urgent(client):
    case = report(client, "Black mould on my son's bedroom wall, he has asthma.")
    assert case["category"] == "damp_mould"
    assert case["urgency"] == "urgent"
    assert case["awaabs_law"] is True
    assert case["team_name"] == "Damp & Mould Taskforce"


def test_letter_extraction_fills_missing_fields(client):
    letter = b"Name: Margaret Ellis\nAddress: 21 Hill View, Northbridge NB4 2DE\nPhone: 07700 900789\n" \
             b"Issue: Boiler stopped, no heating or hot water. My husband is 84.\n"
    r = client.post("/api/requests", data={"description": "Please see my letter."},
                    files={"file": ("letter.txt", letter, "text/plain")})
    case = r.json()["case"]
    assert case["tenant_name"] == "Margaret Ellis"
    assert case["address"].startswith("21 Hill View")
    assert case["category"] == "heating_hot_water"
    assert case["urgency"] == "emergency"
    assert set(case["filled_from_attachment"]) == {"tenant_name", "tenant_phone", "address"}


def test_sla_escalation_with_demo_clock(client):
    case = report(client, "Front door lock is broken, I cannot secure the flat.")
    assert case["urgency"] == "emergency"
    client.post("/api/demo/clock", json={"advance_hours": 20})
    assert client.get(f"/api/cases/{case['id']}").json()["escalation_level"] == 1
    client.post("/api/demo/clock", json={"advance_hours": 6})
    c = client.get(f"/api/cases/{case['id']}").json()
    assert c["escalation_level"] == 2 and c["sla"]["state"] == "breached"


def test_staff_can_override_ai_triage(client):
    case = report(client, "Hallway light keeps flickering.")
    assert case["urgency"] == "routine" and case["team_name"] == "Electrical"
    r = client.post(f"/api/cases/{case['id']}/action",
                    json={"action": "retriage", "urgency": "urgent", "category": "damp_mould",
                          "note": "Water stain around the light fitting"})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["urgency"] == "urgent" and c["sla_hours"] == 72
    assert c["team_name"] == "Damp & Mould Taskforce" and c["status"] == "assigned"
    assert any(e["kind"] == "retriaged" for e in c["events"])


def test_optional_demo_password(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "DEMO_PASSWORD", "letmein")
    assert client.get("/healthz").status_code == 200            # health check stays open for the host
    assert client.get("/api/meta").status_code == 401
    assert client.get("/api/meta", auth=("demo", "wrong")).status_code == 401
    assert client.get("/api/meta", auth=("demo", "letmein")).status_code == 200


def test_full_lifecycle_and_tracking(client):
    case = report(client, "Kitchen cupboard door has come off its hinge.")
    cid = case["id"]
    for action in ("schedule", "start", "complete", "close"):
        r = client.post(f"/api/cases/{cid}/action", json={"action": action})
        assert r.status_code == 200, r.text
    t = client.get(f"/api/track/{case['ref']}").json()
    assert t["status"] == "closed"
    assert [s["kind"] for s in t["steps"]][-1] == "closed"
    # invalid transition is rejected
    assert client.post(f"/api/cases/{cid}/action", json={"action": "start"}).status_code == 409
