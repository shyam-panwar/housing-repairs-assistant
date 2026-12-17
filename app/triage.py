"""AI triage: classify a repair request, set urgency, and read photos/documents.

Two engines:
  * Claude (default when credentials are available): one structured-output call that
    reads the tenant's text plus any photo, PDF or letter.
  * Rules (offline fallback): keyword scoring, so the demo still works without a network.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger("triage")

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
ENGINE_SETTING = os.environ.get("TRIAGE_ENGINE", "auto").lower()  # auto | claude | rules

CATEGORY_LABELS = {
    "plumbing": "Plumbing & leaks",
    "electrical": "Electrical",
    "heating_hot_water": "Heating & hot water",
    "damp_mould": "Damp & mould",
    "roofing_structural": "Roofing & structural",
    "doors_windows_security": "Doors, windows & security",
    "kitchen_bathroom": "Kitchen & bathroom fittings",
    "pest_control": "Pest control",
    "communal_areas": "Communal areas",
    "other": "Other",
}
URGENCY_LABELS = {"emergency": "Emergency", "urgent": "Urgent", "routine": "Routine"}

IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
TEXT_TYPES = {"text/plain", "text/markdown", "text/csv", "message/rfc822"}

EXTRACTED_FIELDS = ["tenant_name", "address", "phone", "issue_details", "location_in_home", "photo_observations"]

SYSTEM_PROMPT = """You are the repairs triage assistant for Northbridge Homes, a UK social housing landlord.
A tenant has reported a repair through the web chat. Read their message and any attached photo or
document, then classify the job so it can be routed to the right trade team.

Priority definitions (the landlord's repairs policy):
- emergency: immediate risk to health, safety or security, or serious damage to the building
  (e.g. gas smell, water near electrics, sparking sockets, uncontrolled leaks, no heating or hot water
  for a vulnerable household, property cannot be secured). Attend within 24 hours to make safe.
- urgent: significantly affects daily living or could get worse quickly (e.g. contained leaks,
  blocked drains, no hot water, broken windows that still lock, damp and mould). Within 3 days.
- routine: everything else. Within 28 days.

Damp and mould: set awaabs_law to true for any damp or mould hazard, or any other hazard that poses a
significant risk to the tenant's health, so the case follows Awaab's Law investigation timescales.
Damp and mould is never lower than urgent.

Vulnerability: set vulnerable to true when the household includes young children, older people,
pregnancy, disability or a health condition that the problem could worsen, and explain briefly.

extracted: copy details found in an attached document or visible in a photo. Use an empty string for
anything not present; never invent names, addresses or phone numbers. photo_observations should
describe what the photo actually shows that matters for the repair.

summary: one line for the operative's job ticket, in plain English.
tenant_reply: 1-3 short, warm sentences to the tenant acknowledging the problem and giving any
immediate safety advice (for a gas smell: leave the property and call the National Gas Emergency
Service on 0800 111 999). Do not promise a date or give a reference number; the system adds those.
confidence: your confidence in the category and priority, from 0 to 1."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": list(CATEGORY_LABELS)},
        "urgency": {"type": "string", "enum": list(URGENCY_LABELS)},
        "urgency_reason": {"type": "string"},
        "hazards": {"type": "array", "items": {"type": "string"}},
        "vulnerable": {"type": "boolean"},
        "vulnerability_note": {"type": "string"},
        "awaabs_law": {"type": "boolean"},
        "summary": {"type": "string"},
        "tenant_reply": {"type": "string"},
        "confidence": {"type": "number"},
        "extracted": {
            "type": "object",
            "properties": {f: {"type": "string"} for f in EXTRACTED_FIELDS},
            "required": EXTRACTED_FIELDS,
            "additionalProperties": False,
        },
    },
    "required": [
        "category", "urgency", "urgency_reason", "hazards", "vulnerable", "vulnerability_note",
        "awaabs_law", "summary", "tenant_reply", "confidence", "extracted",
    ],
    "additionalProperties": False,
}


class TriageError(RuntimeError):
    pass


# ---------------------------------------------------------------- engine selection

def claude_configured() -> bool:
    if ENGINE_SETTING == "rules":
        return False
    if ENGINE_SETTING == "claude":
        return True
    env_creds = any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"))
    profile_on_disk = (Path.home() / ".config" / "anthropic").exists()
    return env_creds or profile_on_disk


def engine_info() -> dict:
    if claude_configured():
        return {"engine": "claude", "label": f"AI: Claude ({MODEL})", "model": MODEL}
    return {"engine": "rules", "label": "AI offline: rules engine", "model": None}


_client = None


def _get_client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic(timeout=90.0, max_retries=1)
    return _client


# ---------------------------------------------------------------- public entry point

def triage(description: str, attachment: dict | None) -> dict:
    """Return a triage dict. attachment = {"bytes", "media_type", "filename"} or None."""
    started = time.perf_counter()
    result = None
    if claude_configured():
        try:
            result = _claude_triage(description, attachment)
        except Exception as exc:  # network, credentials, refusal, bad output
            if ENGINE_SETTING == "claude":
                raise
            log.warning("Claude triage failed, using rules engine: %s", exc)
            result = _rules_triage(description, attachment)
            result["engine"] = f"rules engine (AI unavailable: {type(exc).__name__})"
    else:
        result = _rules_triage(description, attachment)
    result["triage_ms"] = int((time.perf_counter() - started) * 1000)
    return _normalise(result)


def _normalise(r: dict) -> dict:
    if r.get("category") not in CATEGORY_LABELS:
        r["category"] = "other"
    if r.get("urgency") not in URGENCY_LABELS:
        r["urgency"] = "routine"
    if r["category"] == "damp_mould":
        r["awaabs_law"] = True
        if r["urgency"] == "routine":
            r["urgency"] = "urgent"
            r["urgency_reason"] = (r.get("urgency_reason") or "") + " Raised to urgent: damp and mould policy."
    try:
        r["confidence"] = max(0.0, min(1.0, float(r.get("confidence", 0.5))))
    except (TypeError, ValueError):
        r["confidence"] = 0.5
    ex = r.get("extracted") or {}
    r["extracted"] = {k: (ex.get(k) or "").strip() for k in EXTRACTED_FIELDS}
    r["hazards"] = [h for h in (r.get("hazards") or []) if h]
    return r


# ---------------------------------------------------------------- Claude engine

def _attachment_blocks(attachment: dict | None) -> list[dict]:
    if not attachment:
        return []
    mt = attachment["media_type"]
    data = attachment["bytes"]
    name = attachment.get("filename") or "attachment"
    if mt in IMAGE_TYPES:
        return [{
            "type": "image",
            "source": {"type": "base64", "media_type": mt, "data": base64.standard_b64encode(data).decode()},
        }]
    if mt == "application/pdf":
        return [{
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": base64.standard_b64encode(data).decode()},
        }]
    text = data.decode("utf-8", errors="replace")
    return [{"type": "text", "text": f"<attached_document filename=\"{name}\">\n{text}\n</attached_document>"}]


def _claude_triage(description: str, attachment: dict | None) -> dict:
    import anthropic

    client = _get_client()
    content = _attachment_blocks(attachment)
    content.append({
        "type": "text",
        "text": f"<tenant_message>\n{description.strip() or '(no message - see attachment)'}\n</tenant_message>",
    })
    request = dict(
        model=MODEL,
        max_tokens=8000,
        system=SYSTEM_PROMPT,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        messages=[{"role": "user", "content": content}],
    )
    try:
        # Server-side fallback re-runs a declined request on a fallback model in the same call.
        response = client.beta.messages.create(
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", **request
        )
    except anthropic.BadRequestError as exc:
        log.info("Fallbacks not accepted (%s); retrying without them", exc.message)
        response = client.messages.create(**request)

    if response.stop_reason == "refusal":
        raise TriageError("model declined the request")
    if response.stop_reason == "max_tokens":
        raise TriageError("response was cut off")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise TriageError("no text in response")
    data = json.loads(text)
    data["engine"] = f"Claude ({response.model})"
    return data


# ---------------------------------------------------------------- rules engine (offline)

KEYWORDS = {
    "plumbing": ["leak", "leaking", "water", "pipe", "drip", "dripping", "tap", "toilet", "sink", "drain",
                 "blocked", "flood", "overflow", "overflowing", "cistern", "shower", "burst", "pouring"],
    "electrical": ["socket", "spark", "sparks", "sparking", "electric", "electrics", "electricity", "power",
                   "fuse", "wiring", "wire", "switch", "tripping", "extractor fan", "flickering", "light switch"],
    "heating_hot_water": ["boiler", "heating", "radiator", "hot water", "thermostat", "gas"],
    "damp_mould": ["mould", "mold", "damp", "condensation", "musty"],
    "roofing_structural": ["roof", "tile", "gutter", "chimney", "subsidence", "crack in the wall", "ceiling collapse"],
    "doors_windows_security": ["door", "lock", "window", "glass", "key", "handle", "secure"],
    "kitchen_bathroom": ["cupboard", "worktop", "kitchen unit", "bath", "tiles", "sealant", "hinge"],
    "pest_control": ["mice", "mouse", "rat", "rats", "cockroach", "bed bugs", "wasps", "droppings", "pest"],
    "communal_areas": ["communal", "stairwell", "lift", "corridor", "bin store", "entrance hall"],
}
EMERGENCY_TERMS = ["gas", "smell of gas", "spark", "sparks", "sparking", "exposed wire", "burst", "flood",
                   "flooding", "pouring", "no power", "no electricity", "no water", "sewage", "cannot secure",
                   "can't secure", "can't lock", "cannot lock", "lock is broken", "ceiling collapse", "fire",
                   "smoke", "carbon monoxide", "electric shock"]
URGENT_TERMS = ["leak", "leaking", "mould", "mold", "damp", "no hot water", "blocked", "broken window",
                "won't close", "loose", "not flushing", "cracked", "slipped", "no heating", "overflowing"]
VULNERABLE_TERMS = ["baby", "toddler", "child", "children", "son", "daughter", "kids", "elderly", "pregnant",
                    "disabled", "disability", "asthma", "wheelchair", "oxygen", "live alone", "carer",
                    "heart condition", "dementia", "medical condition"]


def _has(text: str, term: str) -> bool:
    return re.search(r"\b" + re.escape(term) + r"\b", text) is not None


def _rules_triage(description: str, attachment: dict | None) -> dict:
    doc_text = ""
    extracted = {k: "" for k in EXTRACTED_FIELDS}
    if attachment and attachment["media_type"] not in IMAGE_TYPES and attachment["media_type"] != "application/pdf":
        doc_text = attachment["bytes"].decode("utf-8", errors="replace")
        extracted.update(_extract_from_letter(doc_text))
    elif attachment:
        extracted["photo_observations"] = "Attachment stored. Reading photos and PDFs needs the AI engine."

    text = f"{description}\n{doc_text}".lower()

    scores = {}
    for cat, terms in KEYWORDS.items():
        scores[cat] = sum((3 if " " in t else 1) for t in terms if _has(text, t))
    category = max(scores, key=lambda c: scores[c]) if any(scores.values()) else "other"

    vulnerable = any(_has(text, t) for t in VULNERABLE_TERMS) or re.search(
        r"\b(is|am|i'm|aged|age)\s+(7|8|9)\d\b|\b\d{1,2}[- ]year[- ]old\b", text) is not None

    hazards = []
    if _has(text, "gas"):
        hazards.append("Possible gas leak")
    if any(_has(text, w) for w in ("water", "leak", "leaking", "dripping", "pouring")) and any(
            _has(text, w) for w in ("light", "socket", "electrics", "electric", "light fitting", "switch")):
        hazards.append("Water near electrics")
    if any(_has(text, w) for w in ("spark", "sparks", "sparking", "exposed wire", "smoke")):
        hazards.append("Electrical fire risk")
    if any(_has(text, w) for w in ("mould", "mold")):
        hazards.append("Mould spores: respiratory health risk")
    if any(_has(text, w) for w in ("cannot secure", "can't secure", "can't lock", "cannot lock", "lock is broken")):
        hazards.append("Property cannot be secured")

    matched_emergency = [t for t in EMERGENCY_TERMS if _has(text, t)]
    matched_urgent = [t for t in URGENT_TERMS if _has(text, t)]
    if matched_emergency or "Water near electrics" in hazards:
        urgency = "emergency"
        reason = "Emergency keywords: " + ", ".join(matched_emergency or ["water near electrics"])
    elif category == "heating_hot_water" and vulnerable and (_has(text, "no heating") or _has(text, "no hot water")):
        urgency, reason = "emergency", "No heating or hot water for a vulnerable household."
    elif matched_urgent:
        urgency, reason = "urgent", "Urgent keywords: " + ", ".join(matched_urgent)
    else:
        urgency, reason = "routine", "No safety or urgency indicators found."

    issue = extracted.get("issue_details") or description.strip() or "Repair request"
    return {
        "category": category,
        "urgency": urgency,
        "urgency_reason": reason,
        "hazards": hazards,
        "vulnerable": bool(vulnerable),
        "vulnerability_note": "Possible vulnerable household (keywords in report)." if vulnerable else "",
        "awaabs_law": category == "damp_mould",
        "summary": issue[:140],
        "tenant_reply": _rules_reply(category, hazards),
        "confidence": 0.6 if scores.get(category) else 0.3,
        "extracted": extracted,
        "engine": "rules engine (offline)",
    }


def _rules_reply(category: str, hazards: list[str]) -> str:
    advice = []
    if "Possible gas leak" in hazards:
        advice.append("If you can smell gas, please leave the property now and call the National Gas "
                      "Emergency Service on 0800 111 999.")
    if "Water near electrics" in hazards:
        advice.append("Please keep away from the wet area and, if it is safe, switch the electricity off "
                      "at the consumer unit.")
    if "Electrical fire risk" in hazards:
        advice.append("Please stop using that socket or appliance and switch it off at the consumer unit "
                      "if it is safe to do so.")
    if "Mould spores: respiratory health risk" in hazards:
        advice.append("Until we visit, keep the room ventilated and avoid drying clothes indoors.")
    lead = f"Thank you for reporting this. I've logged it as a {CATEGORY_LABELS[category].lower()} repair."
    return " ".join([lead] + advice)


def _extract_from_letter(text: str) -> dict:
    out = {}
    patterns = {
        "tenant_name": r"^\s*(?:tenant\s*name|name|from)\s*[:\-]\s*(.+)$",
        "address": r"^\s*(?:address|property)\s*[:\-]\s*(.+)$",
        "phone": r"^\s*(?:phone|tel|telephone|mobile)\s*[:\-]\s*(.+)$",
        "issue_details": r"^\s*(?:issue|problem|repair|details)\s*[:\-]\s*(.+)$",
        "location_in_home": r"^\s*(?:room|location)\s*[:\-]\s*(.+)$",
    }
    for field, pat in patterns.items():
        m = re.search(pat, text, flags=re.IGNORECASE | re.MULTILINE)
        if m:
            out[field] = m.group(1).strip()
    return out
