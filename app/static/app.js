"use strict";

/* ================================================================ helpers */
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  let body = null;
  try { body = await res.json(); } catch { /* empty body */ }
  if (!res.ok) throw new Error((body && body.detail) || `Request failed (${res.status})`);
  return body;
}
const postJSON = (path, data) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
});

// All times are shown in UK time: this is a UK landlord's system, wherever the browser is.
const UK_TZ = "Europe/London";
function fmt(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-GB", {
    weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: UK_TZ,
  });
}
function ukParts(date) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
    timeZone: UK_TZ, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date).map((x) => [x.type, x.value]));
  return p;
}
function ukOffsetMinutes(date) {
  const p = ukParts(date);
  const asUtc = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute);
  return Math.round((asUtc - Math.floor(date.getTime() / 60000) * 60000) / 60000);
}
// "YYYY-MM-DDTHH:MM" typed as UK wall-clock time -> ISO instant
function ukInputToISO(value) {
  const [d, t] = value.split("T");
  const [y, m, day] = d.split("-").map(Number);
  const [h, min] = t.split(":").map(Number);
  const guess = new Date(Date.UTC(y, m - 1, day, h, min));
  return new Date(guess.getTime() - ukOffsetMinutes(guess) * 60000).toISOString();
}
function ago(iso, nowIso) {
  const mins = Math.round((new Date(nowIso) - new Date(iso)) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const h = Math.round(mins / 60);
  if (h < 48) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}
function span(h) {
  const a = Math.abs(h);
  if (a >= 48) return `${Math.round(a / 24)} days`;
  if (a >= 1) return `${a < 10 ? a.toFixed(1) : Math.round(a)} h`;
  return `${Math.round(a * 60)} min`;
}
function slaLabel(sla) {
  switch (sla.state) {
    case "on_track": return `${span(sla.hours_left)} left`;
    case "at_risk": return `At risk · ${span(sla.hours_left)} left`;
    case "breached": return `Breached ${span(sla.hours_left)} ago`;
    case "met": return "Met";
    case "missed": return "Missed";
    default: return "";
  }
}
let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3200);
}

/* ================================================================ routing */
const VIEWS = ["tenant", "dashboard", "architecture"];
function route() {
  const v = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "tenant";
  $$(".view").forEach((s) => s.classList.toggle("active", s.id === `view-${v}`));
  $$(".tabs a").forEach((a) => a.classList.toggle("active", a.dataset.view === v));
  if (v === "dashboard") startDashboard(); else stopDashboard();
}
window.addEventListener("hashchange", route);

let META = null;
async function loadMeta() {
  try {
    const m = await api("/api/meta");
    META = m;
    const b = $("#engineBadge");
    b.textContent = m.engine.label;
    b.className = `engine ${m.engine.engine}`;
  } catch { /* badge stays as is */ }
}

/* ================================================================ tenant chat */
const chat = { step: null, data: {}, file: null, pendingFile: null, busy: false, run: 0 };
const chatLog = $("#chatLog");

function scrollChat() { chatLog.scrollTop = chatLog.scrollHeight; }
function botSay(html) {
  const d = document.createElement("div");
  d.className = "msg bot";
  d.innerHTML = html;
  chatLog.append(d);
  scrollChat();
  return d;
}
function userSay(text, file) {
  const d = document.createElement("div");
  d.className = "msg user";
  d.textContent = text || "";
  if (file) {
    if (file.type.startsWith("image/")) {
      const img = document.createElement("img");
      img.className = "thumb";
      img.alt = file.name;
      img.src = URL.createObjectURL(file);
      d.append(img);
    } else {
      const s = document.createElement("span");
      s.className = "file";
      s.textContent = `Attached: ${file.name}`;
      d.append(s);
    }
  }
  chatLog.append(d);
  scrollChat();
}
function typing(text) {
  const d = document.createElement("div");
  d.className = "msg bot";
  d.innerHTML = `<span class="typing"><span></span><span></span><span></span>${text ? `<em>${esc(text)}</em>` : ""}</span>`;
  chatLog.append(d);
  scrollChat();
  return d;
}
async function botTurn(html, delay = 500) {
  const t = typing();
  await sleep(delay);
  t.remove();
  return botSay(html);
}
function setChips(list) {
  const box = $("#chatChips");
  box.innerHTML = "";
  for (const chip of list) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = chip.label;
    b.onclick = () => (chip.action ? chip.action() : handle(chip.value ?? "", null, chip.label));
    box.append(b);
  }
}
const hasLetter = () => chat.file && !chat.file.type.startsWith("image/");
const letterChip = () => (hasLetter() ? [{ label: "It's in my letter" }] : []);

async function startChat() {
  chat.run += 1;
  chat.step = null;
  chat.data = {};
  chat.file = null;
  chat.busy = false;
  clearPendingFile();
  chatLog.innerHTML = "";
  setChips([]);
  await botTurn("Hello, I'm the Northbridge Homes repairs assistant. What needs fixing?\n\nYou can describe the problem, or attach a photo or a letter with the paperclip.", 300);
  chat.step = "issue";
}

async function handle(text, file, label) {
  if (chat.busy || !chat.step || ["submitting", "done"].includes(chat.step)) return;
  text = (text || "").trim();
  const shown = label || text;
  if (chat.step === "issue" && !text && !file) return;

  chat.busy = true;
  setChips([]);
  userSay(shown, file);
  if (file && !chat.file) chat.file = file;

  try {
    switch (chat.step) {
      case "issue":
        chat.data.description = text;
        if (!chat.file) {
          await botTurn("Thanks. A photo helps us send the right trade with the right parts. Can you attach one? Use the paperclip, or skip this step.");
          chat.step = "photo";
          setChips([{ label: "Skip" }]);
        } else {
          await askName();
        }
        break;
      case "photo":
        if (text && !label) chat.data.description = `${chat.data.description}\n${text}`.trim();
        await askName();
        break;
      case "name":
        chat.data.tenant_name = label ? "" : text;
        await botTurn("And the address of the property that needs the repair?");
        chat.step = "address";
        setChips(letterChip());
        break;
      case "address":
        chat.data.address = label ? "" : text;
        await botTurn("What's the best mobile number for text updates? (optional)");
        chat.step = "phone";
        setChips(hasLetter() ? letterChip() : [{ label: "Skip" }]);
        break;
      case "phone":
        chat.data.tenant_phone = label ? "" : text;
        chat.busy = false;
        await submitRequest();
        return;
      default:
        break;
    }
  } finally {
    chat.busy = false;
  }
}

async function askName() {
  await botTurn("Got it. What's your name?");
  chat.step = "name";
  setChips(letterChip());
}

async function submitRequest() {
  chat.step = "submitting";
  const run = chat.run;
  const t = typing(chat.file ? "Reading your message and attachment…" : "Checking this against our repairs policy…");
  const fd = new FormData();
  fd.append("description", chat.data.description || "");
  fd.append("tenant_name", chat.data.tenant_name || "");
  fd.append("address", chat.data.address || "");
  fd.append("tenant_phone", chat.data.tenant_phone || "");
  fd.append("channel", "web chat");
  if (chat.file) fd.append("file", chat.file, chat.file.name);
  try {
    const { case: c } = await api("/api/requests", { method: "POST", body: fd });
    if (run !== chat.run) return;
    t.remove();
    renderResult(c);
  } catch (e) {
    t.remove();
    botSay(`Sorry, something went wrong: ${esc(e.message)}`);
    setChips([{ label: "Start again", action: startChat }]);
  }
  chat.step = "done";
}

function renderResult(c) {
  let msg = esc(c.tenant_reply || "Thank you, I've logged your repair.");
  if (c.filled_from_attachment && c.filled_from_attachment.length) {
    const names = { tenant_name: "name", tenant_phone: "phone number", address: "address" };
    const src = chat.file && chat.file.type.startsWith("image/") ? "photo" : "letter";
    const parts = c.filled_from_attachment.map((f) => names[f]);
    const list = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts[0];
    msg += `\n\nI took your ${list} from your ${src}.`;
  }
  botSay(msg);

  const promise = {
    emergency: "We will attend within 24 hours to make it safe.",
    urgent: "We will attend within 3 days.",
    routine: "We will complete this within 28 days.",
  }[c.urgency];
  const card = document.createElement("div");
  card.className = `case-card ${c.urgency}`;
  card.innerHTML = `
    <div class="cc-ref">Your reference<strong>${esc(c.ref)}</strong></div>
    <dl>
      <dt>Problem</dt><dd>${esc(c.category_label)}</dd>
      <dt>Priority</dt><dd><span class="badge ${c.urgency}">${esc(c.urgency_label)}</span> ${promise}</dd>
      <dt>Target</dt><dd>${fmt(c.sla_due)}</dd>
      <dt>Handled by</dt><dd>${esc(c.team_name || "Repairs team")}${c.status === "queued" ? " (next available operative)" : ""}</dd>
    </dl>
    <button class="ghost small" type="button">Track this repair</button>`;
  card.querySelector("button").onclick = () => { $("#trackInput").value = c.ref; doTrack(c.ref); };
  chatLog.append(card);
  scrollChat();
  setChips([
    { label: "Report another repair", action: startChat },
    { label: "Open staff view", action: () => { location.hash = "dashboard"; setTimeout(() => openCase(c.id), 250); } },
  ]);
}

/* composer + attachments */
function clearPendingFile() {
  chat.pendingFile = null;
  $("#fileInput").value = "";
  const pill = $("#filePill");
  pill.hidden = true;
  pill.innerHTML = "";
}
$("#fileInput").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (!f) return;
  chat.pendingFile = f;
  const pill = $("#filePill");
  pill.innerHTML = `${esc(f.name)} <button type="button" aria-label="Remove attachment">×</button>`;
  pill.hidden = false;
  pill.querySelector("button").onclick = clearPendingFile;
  $("#chatInput").focus();
});
$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("#chatInput");
  const text = input.value;
  const file = chat.pendingFile;
  if (!text.trim() && !file) return;
  input.value = "";
  clearPendingFile();
  handle(text, file);
});
$("#chatRestart").addEventListener("click", startChat);

/* demo scenarios */
const LETTER = `Northbridge Homes Repairs Team

Name: Margaret Ellis
Address: 21 Hill View, Northbridge NB4 2DE
Phone: 07700 900789

Issue: Our boiler stopped working two days ago. There is no heating or hot water at all.
My husband is 84 and has a heart condition, and the house is very cold at night.

Thank you,
Margaret Ellis
`;

const SCENARIOS = [
  {
    title: "Ceiling leak near a light",
    hint: "Hazard spotting, vulnerable household, emergency SLA",
    description: "Water is pouring through my kitchen ceiling from the flat above and dripping near the light fitting. My 2-year-old daughter is at home with me.",
    name: "Priya Shah", address: "Flat 7, Elm Court, Northbridge NB2 4QT", phone: "07700 900321",
  },
  {
    title: "Mould in a child's bedroom",
    hint: "Damp and mould, Awaab's Law flag",
    description: "There is black mould spreading across my son's bedroom wall and ceiling. He is 4 and his asthma has been worse this month.",
    name: "Daniel Reid", address: "16 Brook Street, Northbridge NB1 8JN", phone: "07700 900456",
  },
  {
    title: "Tenant letter (document reading)",
    hint: "AI reads the letter and fills in name, address and phone",
    description: "Hello, please see my attached letter about our boiler.",
    letter: true,
  },
  {
    title: "Blocked toilet, plumbing team full",
    hint: "Capacity rule: full team sends urgent work to the contractor",
    description: "Our only toilet is blocked and won't flush. We've tried a plunger and it hasn't helped.",
    name: "Kevin Moore", address: "23 Station Road, Northbridge NB1 5HD", phone: "07700 900654",
  },
  {
    title: "Loose cupboard door",
    hint: "Simple routine job, 28-day target",
    description: "The kitchen cupboard door under the sink has come off its hinge.",
    name: "Tom Hayes", address: "Flat 2, Victoria House, Northbridge NB2 7RS", phone: "",
  },
];

function renderScenarios() {
  const box = $("#scenarios");
  box.innerHTML = "";
  SCENARIOS.forEach((s) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "scenario";
    b.innerHTML = `<strong>${esc(s.title)}</strong><span>${esc(s.hint)}</span>`;
    b.onclick = () => runScenario(s);
    box.append(b);
  });
}

async function typeAndSend(text, file, run) {
  if (run !== chat.run) throw new Error("cancelled");
  const input = $("#chatInput");
  input.value = "";
  for (const ch of text) {
    if (run !== chat.run) throw new Error("cancelled");
    input.value += ch;
    await sleep(12);
  }
  await sleep(150);
  input.value = "";
  await handle(text, file);
}
async function chip(label, run) {
  if (run !== chat.run) throw new Error("cancelled");
  await sleep(500);
  await handle("", null, label);
}

async function runScenario(s) {
  if (location.hash !== "#tenant" && location.hash !== "") location.hash = "tenant";
  await startChat();
  const run = chat.run;
  try {
    const file = s.letter ? new File([LETTER], "repair_letter.txt", { type: "text/plain" }) : null;
    await sleep(300);
    await typeAndSend(s.description, file, run);
    if (chat.step === "photo") await chip("Skip", run);
    if (s.letter) {
      await chip("It's in my letter", run);
      await chip("It's in my letter", run);
      await chip("It's in my letter", run);
    } else {
      await typeAndSend(s.name, null, run);
      await typeAndSend(s.address, null, run);
      if (s.phone) await typeAndSend(s.phone, null, run); else await chip("Skip", run);
    }
  } catch (e) {
    if (e.message !== "cancelled") throw e;
  }
}

/* tracking */
const TRACK_STAGES = [
  ["received", "Reported"],
  ["assigned", "Assigned to a repairs team"],
  ["scheduled", "Visit booked"],
  ["started", "Operative on site"],
  ["completed", "Repair completed"],
  ["closed", "Case closed"],
];
async function doTrack(ref) {
  const out = $("#trackResult");
  if (!ref.trim()) return;
  out.innerHTML = `<p class="muted">Looking up ${esc(ref)}…</p>`;
  try {
    const t = await api(`/api/track/${encodeURIComponent(ref.trim())}`);
    const seen = {};
    t.steps.forEach((s) => { if (!seen[s.kind]) seen[s.kind] = s.at; });
    const items = TRACK_STAGES.map(([kind, text]) => {
      let label = text;
      if (kind === "assigned" && !seen.assigned && seen.queued) label = "Waiting for the next available operative";
      const done = Boolean(seen[kind]);
      return `<li class="${done ? "done" : ""}">${esc(label)}${done ? `<small>${fmt(seen[kind])}</small>` : ""}</li>`;
    }).join("");
    out.innerHTML = `
      <div class="track-head"><strong>${esc(t.ref)}</strong><span class="badge ${t.urgency}">${esc(t.urgency_label)}</span></div>
      <div class="muted">${esc(t.category_label)} · ${esc(t.status_label)}</div>
      <div style="margin-top:6px">Target: <strong>${fmt(t.sla_due)}</strong>${t.appointment ? `<br>Appointment: <strong>${fmt(t.appointment)}</strong>` : ""}</div>
      <ol class="progress-steps">${items}</ol>`;
  } catch (e) {
    out.innerHTML = `<p class="error-text">${esc(e.message)}</p>`;
  }
}
$("#trackForm").addEventListener("submit", (e) => { e.preventDefault(); doTrack($("#trackInput").value); });

/* ================================================================ dashboard */
const dash = { timer: null, data: null, filter: "open", search: "", known: null };
const ACTIVE = ["queued", "assigned", "scheduled", "in_progress"];
const FILTERS = {
  open: (c) => ACTIVE.includes(c.status),
  emergency: (c) => ACTIVE.includes(c.status) && c.urgency === "emergency",
  at_risk: (c) => ACTIVE.includes(c.status) && c.sla.state === "at_risk",
  breached: (c) => ACTIVE.includes(c.status) && c.sla.state === "breached",
  queued: (c) => c.status === "queued",
  completed: (c) => c.status === "completed",
  all: () => true,
};

function startDashboard() {
  loadDashboard();
  if (!dash.timer) dash.timer = setInterval(loadDashboard, 4000);
}
function stopDashboard() {
  clearInterval(dash.timer);
  dash.timer = null;
}
async function loadDashboard() {
  try {
    const d = await api("/api/dashboard");
    const prev = dash.known;
    dash.data = d;
    dash.known = new Set(d.cases.map((c) => c.id));
    renderDashboard(prev);
  } catch (e) {
    console.error(e);
  }
}

function renderDashboard(prevKnown) {
  const d = dash.data;
  const k = d.kpis;

  const offsetH = (new Date(d.now) - Date.now()) / 3.6e6;
  $("#clockNow").textContent = fmt(d.now);
  $("#clockOffset").textContent = offsetH > 0.5 ? `fast-forwarded ${span(offsetH)}` : "";

  const tile = (label, value, sub, cls = "") =>
    `<div class="kpi ${cls}"><div class="label">${label}</div><div class="value">${value}</div><div class="sub">${sub}</div></div>`;
  $("#kpis").innerHTML = [
    tile("Open cases", k.open, `${k.queued} queued · ${k.awaiting_closure} awaiting closure`),
    tile("Emergencies open", k.emergency_open, "24-hour target", k.emergency_open ? "alert" : ""),
    tile("SLA at risk", k.at_risk, "75% or more of time used", k.at_risk ? "warn" : ""),
    tile("SLA breached", k.breached, k.sla_met_pct == null ? "escalated to manager" : `SLA met on ${k.sla_met_pct}% of finished jobs`, k.breached ? "alert" : ""),
    tile("Awaab's Law cases", k.awaabs_open, "Damp and mould hazards open"),
    tile("AI triage time", k.avg_triage_ms == null ? "—" : k.avg_triage_ms < 1000 ? `${k.avg_triage_ms} ms` : `${(k.avg_triage_ms / 1000).toFixed(1)}s`, `${k.ai_cases} new report${k.ai_cases === 1 ? "" : "s"} triaged and routed`),
  ].join("");

  $$("#filters button").forEach((b) => {
    const n = d.cases.filter(FILTERS[b.dataset.filter]).length;
    const base = b.dataset.label || (b.dataset.label = b.textContent);
    b.innerHTML = `${esc(base)}<span class="count">${n}</span>`;
    b.classList.toggle("on", b.dataset.filter === dash.filter);
  });

  const q = dash.search.toLowerCase();
  const rows = d.cases
    .filter(FILTERS[dash.filter])
    .filter((c) => !q || [c.ref, c.tenant_name, c.address, c.summary, c.category_label, c.team_name, c.operative_name]
      .some((v) => (v || "").toLowerCase().includes(q)))
    .sort((a, b) => {
      const ha = ACTIVE.includes(a.status) ? a.sla.hours_left : Infinity;
      const hb = ACTIVE.includes(b.status) ? b.sla.hours_left : Infinity;
      return ha - hb || new Date(b.created_at) - new Date(a.created_at);
    });

  $("#caseRows").innerHTML = rows.length ? rows.map((c) => {
    const fresh = prevKnown && !prevKnown.has(c.id);
    const flags = [
      c.vulnerable ? `<span class="badge flag">Vulnerable</span>` : "",
      c.awaabs_law ? `<span class="badge flag">Awaab's Law</span>` : "",
      ...c.hazards.slice(0, 2).map((h) => `<span class="badge neutral">${esc(h)}</span>`),
    ].join("");
    const esc2 = c.escalation_level === 2 ? `<span class="cell-sub" style="color:var(--emergency)">Escalated to manager</span>`
      : c.escalation_level === 1 ? `<span class="cell-sub" style="color:var(--urgent)">Supervisor alerted</span>` : "";
    return `<tr data-id="${c.id}" class="${fresh ? "fresh" : ""}">
      <td><span class="ref">${esc(c.ref)}</span><span class="cell-sub">${esc(c.channel)}</span></td>
      <td>${ago(c.created_at, d.now)}<span class="cell-sub">${fmt(c.created_at)}</span></td>
      <td class="problem"><span class="summary">${esc(c.summary || c.description)}</span>
        <span class="cell-sub">${esc(c.category_label)} · ${esc(c.tenant_name || "Name not given")}</span>
        ${flags ? `<div class="flags">${flags}</div>` : ""}</td>
      <td><span class="badge ${c.urgency}">${esc(c.urgency_label)}</span></td>
      <td>${esc(c.team_name || "—")} ${c.team_is_overflow ? `<span class="badge overflow">overflow</span>` : ""}
        <span class="cell-sub">${esc(c.operative_name || (c.status === "queued" ? "In team queue" : "—"))}</span></td>
      <td>${esc(c.status_label)}${esc2}</td>
      <td class="sla ${c.sla.state}"><span class="sla-label">${slaLabel(c.sla)}</span><div class="bar"><i style="width:${c.sla.pct}%"></i></div></td>
    </tr>`;
  }).join("") : `<tr><td colspan="7" class="empty">No cases match this view.</td></tr>`;

  $("#escalations").innerHTML = d.escalations.length ? d.escalations.slice(0, 8).map((c) => `
    <div class="esc" data-id="${c.id}">
      <span><span class="lvl l${c.escalation_level}">${c.escalation_level === 2 ? "Breached · Repairs Manager" : "At risk · Supervisor"}</span><br>
      <strong>${esc(c.ref)}</strong> ${esc(c.summary || "")}</span>
      <span class="badge ${c.urgency}">${esc(c.urgency_label)}</span>
      <small>${esc(c.team_name || "")} · ${slaLabel(c.sla)}</small>
    </div>`).join("") : `<p class="muted">No escalations. Every open case is on track.</p>`;

  $("#teams").innerHTML = d.teams.map((t) => {
    const pct = t.capacity ? Math.round((t.active / t.capacity) * 100) : 0;
    const cls = t.is_overflow ? "overflow" : pct >= 100 ? "full" : pct >= 75 ? "high" : "";
    const ops = t.operatives.map((o) => `${esc(o.name.split(" ")[0])} ${o.open_jobs}/${o.max_open}`).join(" · ");
    return `<div class="team ${cls}">
      <div class="team-head"><strong>${esc(t.name)}</strong><span>${t.active}/${t.capacity}${t.queued ? ` · <b style="color:var(--urgent)">${t.queued} queued</b>` : ""}</span></div>
      <div class="bar"><i style="width:${Math.min(pct, 100)}%"></i></div>
      <div class="ops">${ops}</div></div>`;
  }).join("");

  const cats = Object.entries(d.by_category).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...cats.map((c) => c[1]));
  $("#byCategory").innerHTML = cats.map(([name, n]) =>
    `<div class="catrow"><span>${esc(name)}</span><div class="bar"><i style="width:${(n / max) * 100}%"></i></div><b>${n}</b></div>`).join("");

  $("#feed").innerHTML = d.feed.map((e) => {
    const detail = e.detail.length > 130 ? `${e.detail.slice(0, 127)}…` : e.detail;
    return `<li class="k-${e.kind}"><span class="when">${ago(e.at, d.now)}</span> · <strong>${esc(e.ref)}</strong> ${esc(detail)}</li>`;
  }).join("");
}

$("#filters").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  dash.filter = b.dataset.filter;
  if (dash.data) renderDashboard(dash.known);
});
$("#caseSearch").addEventListener("input", (e) => {
  dash.search = e.target.value;
  if (dash.data) renderDashboard(dash.known);
});
$("#caseRows").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-id]");
  if (tr) openCase(Number(tr.dataset.id));
});
$("#escalations").addEventListener("click", (e) => {
  const el = e.target.closest("[data-id]");
  if (el) openCase(Number(el.dataset.id));
});

/* demo clock */
$$("[data-advance]").forEach((b) => b.addEventListener("click", async () => {
  const r = await postJSON("/api/demo/clock", { advance_hours: Number(b.dataset.advance) });
  toast(`Clock moved forward ${b.dataset.advance} hours. ${r.escalated} case${r.escalated === 1 ? "" : "s"} escalated.`);
  loadDashboard();
}));
$("#clockReset").addEventListener("click", async () => {
  await postJSON("/api/demo/clock", { reset: true });
  toast("Demo clock reset to real time.");
  loadDashboard();
});
$("#dataReset").addEventListener("click", async () => {
  if (!confirm("Reset the demo? This deletes every case created in the demo and reloads the sample data.")) return;
  await postJSON("/api/demo/reset", {});
  toast("Demo data reset.");
  closeDrawer();
  loadDashboard();
});

/* ================================================================ case drawer */
const FIELD_LABELS = {
  tenant_name: "Name", address: "Address", phone: "Phone", issue_details: "Issue",
  location_in_home: "Room", photo_observations: "In the photo",
};

async function openCase(id) {
  try {
    const c = await api(`/api/cases/${id}`);
    renderDrawer(c);
    $("#drawer").classList.add("open");
    $("#drawer").setAttribute("aria-hidden", "false");
    $("#scrim").hidden = false;
    $("#drawer").focus();
  } catch (e) {
    toast(e.message);
  }
}
function closeDrawer() {
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  $("#scrim").hidden = true;
}
$("#scrim").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

function defaultAppointment() {
  // Next day at 09:30 UK time, based on the demo clock.
  const base = dash.data ? new Date(dash.data.now) : new Date();
  const p = ukParts(new Date(base.getTime() + 24 * 3600 * 1000));
  return `${p.year}-${p.month}-${p.day}T09:30`;
}

function actionsHtml(c) {
  const dt = `<input type="datetime-local" id="apptInput" value="${defaultAppointment()}" aria-label="Appointment (UK time)" title="UK time">`;
  switch (c.status) {
    case "queued":
      return `<p class="muted" style="margin:0">Waiting for capacity in ${esc(c.team_name)}. It is assigned automatically as soon as a job in that team is completed.</p>`;
    case "assigned":
      return `<div class="actions">${dt}<button class="primary" data-act="schedule">Book visit</button>
        <button class="ghost" data-act="start">Start work</button></div>`;
    case "scheduled":
      return `<div class="actions"><button class="primary" data-act="start">Start work</button>${dt}
        <button class="ghost" data-act="schedule">Rebook</button></div>`;
    case "in_progress":
      return `<div class="actions"><input class="note" id="noteInput" placeholder="What was done? e.g. Replaced trap seal, tested for leaks">
        <button class="primary" data-act="complete">Mark complete</button></div>`;
    case "completed":
      return `<div class="actions"><button class="primary" data-act="close">Close case (tenant confirmed)</button></div>`;
    default:
      return `<p class="muted" style="margin:0">Case closed ${fmt(c.closed_at)}.</p>`;
  }
}

function overrideHtml(c) {
  if (!META || !["queued", "assigned", "scheduled"].includes(c.status)) return "";
  const urg = ["emergency", "urgent", "routine"].map((u) =>
    `<option value="${u}" ${u === c.urgency ? "selected" : ""}>${u[0].toUpperCase() + u.slice(1)}</option>`).join("");
  const cats = Object.entries(META.categories).map(([k, v]) =>
    `<option value="${k}" ${k === c.category ? "selected" : ""}>${esc(v)}</option>`).join("");
  return `<section class="d-sec"><h4>Override AI triage</h4>
    <div class="actions"><select id="ovUrg" aria-label="Priority">${urg}</select>
      <select id="ovCat" aria-label="Category">${cats}</select>
      <input class="note" id="ovNote" placeholder="Reason (optional)">
      <button class="ghost" data-act="retriage">Update</button></div></section>`;
}

function renderDrawer(c) {
  const ex = Object.entries(c.extracted || {}).filter(([, v]) => v);
  const isImage = c.attachment_type && c.attachment_type.startsWith("image/");
  const flags = [
    c.vulnerable ? `<span class="badge flag">Vulnerable household</span>` : "",
    c.awaabs_law ? `<span class="badge flag">Awaab's Law</span>` : "",
  ].join(" ");
  const escText = ["", "Supervisor alerted (SLA at risk)", "Escalated to Repairs Manager (SLA breached)"][c.escalation_level];

  $("#drawerBody").innerHTML = `
    <div class="d-head">
      <div class="row"><h2>${esc(c.ref)}</h2>
        <span class="badge ${c.urgency}">${esc(c.urgency_label)}</span>
        <span class="badge neutral">${esc(c.status_label)}</span>
        <button class="ghost small close" type="button" id="drawerClose">Close</button></div>
      <div class="muted" style="margin-top:4px">${esc(c.category_label)} · reported ${fmt(c.created_at)} via ${esc(c.channel)}</div>
    </div>
    <div class="d-body">
      <section class="d-sec"><h4>Tenant report</h4>
        <p class="quote">${esc(c.description)}</p>
        <dl class="kv">
          <dt>Tenant</dt><dd>${esc(c.tenant_name || "—")}</dd>
          <dt>Phone</dt><dd>${esc(c.tenant_phone || "—")}</dd>
          <dt>Address</dt><dd>${esc(c.address || "—")}</dd>
        </dl></section>

      <section class="d-sec"><h4>AI triage</h4>
        <div class="ai-box">
          <div><strong>${esc(c.category_label)}</strong> · <span class="badge ${c.urgency}">${esc(c.urgency_label)}</span> ${flags}</div>
          <p class="why">${esc(c.urgency_reason || "")}</p>
          ${c.hazards.length ? `<div class="flags">${c.hazards.map((h) => `<span class="badge neutral">${esc(h)}</span>`).join("")}</div>` : ""}
          ${c.vulnerability_note ? `<p class="why">${esc(c.vulnerability_note)}</p>` : ""}
          <p class="why"><strong>Job ticket:</strong> ${esc(c.summary || "")}</p>
          <p class="why" style="font-size:12.5px">Confidence <span class="conf"><i style="width:${Math.round((c.confidence || 0) * 100)}%"></i></span>
            ${Math.round((c.confidence || 0) * 100)}% · ${esc(c.engine || "")}${c.triage_ms ? ` · ${(c.triage_ms / 1000).toFixed(1)}s` : ""}</p>
        </div></section>

      ${(c.attachment_url || ex.length) ? `<section class="d-sec"><h4>Document processing</h4>
        ${c.attachment_url ? (isImage
          ? `<div class="attach-preview"><img src="${esc(c.attachment_url)}" alt="Tenant photo"></div>`
          : `<p><a href="${esc(c.attachment_url)}" target="_blank" rel="noopener">Open attachment</a></p>`) : ""}
        ${ex.length ? `<dl class="kv" style="margin-top:8px">${ex.map(([k, v]) => `<dt>${esc(FIELD_LABELS[k] || k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` : ""}
      </section>` : ""}

      <section class="d-sec"><h4>Routing and SLA</h4>
        <dl class="kv">
          <dt>Team</dt><dd>${esc(c.team_name || "—")} ${c.team_is_overflow ? `<span class="badge overflow">overflow</span>` : ""}</dd>
          <dt>Operative</dt><dd>${esc(c.operative_name || "Not yet assigned")}</dd>
          <dt>Routing rule</dt><dd>${esc(c.assignment_reason || "—")}</dd>
          <dt>Target</dt><dd>${fmt(c.sla_due)} <span class="sla ${c.sla.state}"><span class="sla-label">· ${slaLabel(c.sla)}</span></span></dd>
          ${c.appointment ? `<dt>Appointment</dt><dd>${fmt(c.appointment)}</dd>` : ""}
          ${escText ? `<dt>Escalation</dt><dd style="color:var(--emergency)">${escText}</dd>` : ""}
          ${c.resolution ? `<dt>Resolution</dt><dd>${esc(c.resolution)}</dd>` : ""}
        </dl></section>

      <section class="d-sec"><h4>Actions</h4>${actionsHtml(c)}</section>
      ${overrideHtml(c)}

      <section class="d-sec"><h4>Timeline</h4>
        <ol class="timeline">${c.events.map((e) => `<li class="k-${e.kind}">
          <div>${esc(e.detail)}</div><div class="t-meta">${fmt(e.at)} · ${esc(e.actor)}</div></li>`).join("")}</ol>
      </section>
    </div>`;

  $("#drawerClose").onclick = closeDrawer;
  $$("[data-act]", $("#drawerBody")).forEach((b) => b.addEventListener("click", async () => {
    const body = { action: b.dataset.act };
    if (body.action === "schedule") {
      const v = $("#apptInput").value;
      if (v) body.appointment = ukInputToISO(v);
    }
    if (body.action === "complete") body.note = ($("#noteInput") && $("#noteInput").value.trim()) || null;
    if (body.action === "retriage") {
      body.urgency = $("#ovUrg").value;
      body.category = $("#ovCat").value;
      body.note = $("#ovNote").value.trim() || null;
    }
    try {
      const updated = await postJSON(`/api/cases/${c.id}/action`, body);
      renderDrawer(updated);
      toast({ schedule: "Visit booked. Tenant notified by SMS.", start: "Work started.",
        complete: "Marked complete. Satisfaction text sent.", close: "Case closed.",
        retriage: "Triage updated. SLA and routing recalculated." }[body.action]);
      if (dash.timer) loadDashboard();
    } catch (e) {
      toast(e.message);
    }
  }));
}

/* ================================================================ init */
renderScenarios();
loadMeta();
route();
startChat();
