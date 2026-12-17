# Housing Repairs Assistant (demo)

A working demo of a council / housing association repairs service, built by S&S Global AI Solutions to show
the kind of solution we would build on Netcall Liberty.

1. A tenant reports a repair in a **web chat virtual agent** and can attach a photo or a letter.
2. **AI triage** sets the category and priority, spots hazards and vulnerable households, flags Awaab's Law
   damp and mould cases, and **reads the photo or document** to fill in missing details.
3. A **case** is created and **routed by a capacity rule** to the least-loaded operative in the right team.
   Full teams send emergency and urgent work to a framework contractor and queue routine work.
4. A **staff dashboard** shows open cases, SLA countdowns, escalations, team capacity and a live activity feed.
   Staff can book visits, start and complete work, close cases and override the AI's decision.

All names, addresses and phone numbers are fictional (07700 900xxx numbers are Ofcom's drama range).

## Run it

Windows PowerShell:

```powershell
.\run.ps1
```

The script creates a virtual environment on first run, installs `requirements.txt` and starts the server.
Then open:

- http://localhost:8765 – tenant chat
- http://localhost:8765/#dashboard – staff dashboard
- http://localhost:8765/#architecture – architecture and Liberty mapping
- http://localhost:8765/docs – interactive API documentation

### Live link (Render, free)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/shyam-panwar/housing-repairs-assistant)

1. Click the button and sign in to Render with GitHub.
2. Fill in the two optional values: `ANTHROPIC_API_KEY` (turns on Claude triage) and `DEMO_PASSWORD`
   (asks visitors for a password, any username). Set a password whenever the API key is set, so strangers
   can't spend your API credits.
3. Click **Deploy Blueprint**. After the build, the app is live at
   `https://housing-repairs-assistant.onrender.com` (Render adds a suffix if that name is taken).

The free plan sleeps after 15 minutes without visits; the first visit after that takes about a minute.
Data is reset to the sample cases whenever the service restarts. Open the link a few minutes before a call.

### AI engine

| Setting | Result |
|---|---|
| `ANTHROPIC_API_KEY` set | Claude triages each request and reads photos, PDFs and letters (model `claude-opus-5-5`, change with `CLAUDE_MODEL`). |
| No key | Offline rules engine: keyword scoring plus letter-field extraction. Photos are stored but not read. |
| `TRIAGE_ENGINE=rules` | Force the offline engine, for example as a backup during a demo. |

The badge in the top-right corner shows which engine is active. If a Claude call fails, the request falls
back to the rules engine automatically and the case records which engine was used.

The Claude call uses structured outputs (a JSON schema), so the response always has the expected fields,
and opts into server-side fallbacks (`fallbacks: "default"`) so a declined request is retried on a
fallback model in the same call.

## Business rules

| Priority | Target | Examples |
|---|---|---|
| Emergency | 24 hours (make safe) | Gas smell, water near electrics, sparking socket, property cannot be secured, no heating for a vulnerable household |
| Urgent | 3 days | Contained leaks, blocked drains, no hot water, damp and mould (never lower than urgent) |
| Routine | 28 days | Everything else |

- **Capacity rule:** each operative may hold a set number of active jobs. A new case goes to the
  least-loaded operative in the right team. When the team is full, emergency and urgent jobs go to the
  framework contractor; routine jobs are queued and assigned automatically as soon as a job in that team
  is completed.
- **SLA monitor:** at 75% of the target time the team supervisor is alerted (level 1). When the target is
  missed the case is escalated to the Repairs Manager (level 2).
- **Demo clock:** the dashboard can move time forward (+6 hours, +1 day) so escalations can be shown live.
  "Reset demo data" restores the sample cases.

## Project layout

```
app/
  main.py        FastAPI routes: intake, tracking, cases, dashboard, demo controls
  triage.py      Claude triage + offline rules engine
  workflow.py    case creation, capacity routing, SLA, escalation, status changes
  db.py          SQLite schema, demo clock, seed data
  static/        tenant chat, staff dashboard, architecture view (HTML, CSS, JS)
samples/         a sample tenant letter for the document-reading demo
tests/           end-to-end tests of the flow (offline engine, no network needed)
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The tests cover emergency triage, the capacity rule (overflow and queue), damp and mould handling, letter
extraction, SLA escalation with the demo clock, staff override of the AI, the optional demo password and
the full case lifecycle. GitHub Actions runs them on every push and pull request.

## Limits (it is a demo)

- No login or roles; SMS messages are simulated as timeline events.
- SQLite and a single server process. The Liberty build would use the platform's own data and workflow layer.
- Times are shown in UK time.
