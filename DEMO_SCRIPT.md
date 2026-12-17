# Demo call script (15–20 minutes)

## Before the call

- [ ] Set the API key and start the app: `$env:ANTHROPIC_API_KEY = "sk-ant-..."` then `.\run.ps1`.
      The badge in the top-right corner must say **AI: Claude**.
- [ ] Do one full rehearsal, then on the dashboard click **Reset demo data** and **Reset clock**.
- [ ] Open two browser windows side by side: the tenant chat (`http://localhost:8765`) and the dashboard
      (`http://localhost:8765/#dashboard`). The dashboard refreshes every 4 seconds, so new cases appear live.
- [ ] Keep one real photo of a damp or mould patch ready on the desktop for the photo upload.
      (Use damp or mould, not a leak: the Plumbing team should still have its last slot for step 4.)
- [ ] Record the backup video during the rehearsal (Windows: `Win + Alt + R` with Xbox Game Bar, or OBS).
- [ ] Close other tabs and notifications. Zoom the browser to 110–125% so text is readable on screen share.

## 0–2 min · The problem and who it is for

- Councils and housing associations take a large share of tenant contact about repairs, much of it by phone.
- Every report has to be read, categorised, prioritised and routed by hand, while teams are already at capacity.
- Awaab's Law came into force for social landlords in October 2025, so damp, mould and other serious hazards
  now have legal investigation timescales. Missing one is a compliance risk, not only a service failure.
- This demo shows a repair going from a tenant's message to a routed, tracked case with no manual triage.

## 2–5 min · Architecture (tab: How it's built)

Walk through the five boxes from left to right:

1. **Tenant:** web chat, with a photo or a letter.
2. **Virtual agent:** guided questions and immediate safety advice.
3. **AI triage and document processing:** category, priority, hazards, vulnerability, Awaab's Law flag,
   and details read from the attachment. If the AI is unavailable, a rules engine takes over.
4. **Workflow engine:** capacity rule, contractor overflow, routine queue, SLA timers, SMS updates.
5. **Case management:** the case record, timeline, actions and the dashboard.

Point at the dark tags: each box has a direct Liberty equivalent.

## 5–13 min · Live flow

1. **Ceiling leak near a light** (scenario button). Point out the safety advice in the reply and the
   Emergency priority with a 24-hour target. Switch to the dashboard: the new row flashes at the top.
   Open it and show the AI triage panel (reason, hazard "water near electrics", vulnerable household,
   confidence) and the routing rule (least-loaded operative, and how full the team was).
2. **Real photo upload.** Click *Start again*, type a short description, attach your mould photo. In the case,
   show "Document processing → In the photo": what the AI saw.
3. **Tenant letter.** The tenant only says "see my letter". The AI reads it, fills in name, address and
   phone, spots the 84-year-old with a heart condition and raises it to Emergency.
4. **Blocked toilet, plumbing team full.** The Plumbing team is now at 8/8, so the urgent job goes to the
   framework contractor (overflow badge). Show the Team capacity panel.
5. **SLA escalation.** Click **+1 day** on the demo clock. Cases turn red and move into Escalations:
   supervisor at 75% of the target, Repairs Manager on breach.
6. **Close the loop.** Open a case: Book visit → Start work → Mark complete (type a note) → Close.
   Show the timeline, including the simulated SMS messages.
7. **Human in the loop.** On an open case, use *Override AI triage* to change the priority. The SLA target
   and routing are recalculated and the change is recorded in the timeline.
8. **Tenant tracking.** In the tenant view, type a reference into *Track a repair*.

## 13–16 min · How this becomes a Liberty build

Open the table under the diagram and go row by row:

- Virtual agent → Converse CX journey
- AI triage → Liberty AI step
- Document reading → intelligent document processing
- Routing, SLA and escalations → Liberty Create workflow and automation
- Case record and dashboard → Liberty Create low-code app

Key message: *"We built this in a few days with our own stack. After Liberty training, we will rebuild the
same flow on Liberty, and we would like to do that as a 2-week pilot on a real customer use case."*

## 16–20 min · Questions

| Likely question | Answer |
|---|---|
| What if the AI gets it wrong? | Staff can override priority and category; SLA and routing recalculate and the change is logged. Damp and mould can never be set below urgent. |
| What if the AI service is down? | The rules engine takes over automatically and the case records which engine was used. |
| How fast is triage? | Shown on the dashboard ("AI triage time"), per case in the drawer. |
| Where does the data go? | In the demo, the tenant text and attachment are sent to the AI model for triage only. On Liberty we would follow the platform's and the customer's data rules. |
| How long would a Liberty version take? | Propose the 2-week pilot after training, on one use case the customer picks. |

## If something breaks

- AI errors: set `$env:TRIAGE_ENGINE = "rules"`, restart with `.\run.ps1`, and carry on (no photo reading).
- Anything else: switch to the recorded video and narrate over it.
