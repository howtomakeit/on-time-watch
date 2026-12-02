# The watcher prompt

`check.py` is only the brain. The nervous system is your AI assistant,
running one small scheduled task every 5 minutes. Below is the exact
prompt to give it. It was written for Muse, but any assistant that can
(a) run scheduled tasks, (b) run a shell command, and (c) read your
phone's location can follow it — ChatGPT, Claude, or a local agent
framework. Replace the `<placeholders>` with your own values.

The contract the prompt enforces:

- **An `ALERT:` line is spoken verbatim.** Not summarized, not softened.
- **No `ALERT:` line means total silence.** No "all clear!" messages.
  A watcher that chats when nothing is wrong trains you to ignore it.
- **Location has a fallback chain:** live phone location → the
  `last_known` position stored in `state.json` → if neither exists,
  end quietly.

---

## The every-5-minutes task

Create a recurring scheduled task named **On-Time Watch**, every 5
minutes, with these instructions:

> **Leave-on-time check for <Your Name>. Every run:**
>
> 1. Get my current location from my phone (`<how your setup reads phone location — e.g. "the paired-phone location command">`).
> 2. If that fails (phone offline/asleep): read `<path to the repo>/state.json` and use its `last_known.lat` / `last_known.lng` as a fallback position. If there is no `last_known` either, end quietly.
> 3. Run: `python3 <path to the repo>/check.py <latitude> <longitude>` with the coordinates from step 1 or 2.
> 4. If the script's stdout contains a line starting with `ALERT:`, deliver the text after `ALERT:` to me as a chat message, **verbatim**. This is the requested nag — always deliver it.
> 5. If there is no `ALERT:` line, stay silent. No status messages, no summaries.
>
> **Notes:** the script manages its own state in `state.json` (nag stages per event, plus the `last_known` position). Lines starting with `NOTE:` on stderr are diagnostics — never relay them. If I reply "left" or "I've left" in chat, mark the active event acknowledged in the state file (set `"acknowledged": true` on the `active` record; for work mode set `"enroute": true` on the `work` record) so the nags stop.

That's it. Everything else — the traffic math, the stages, the
geofences — lives in `check.py`.

---

## Bonus one-off checks

The same ingredients (location + `check.py` + the Routes helpers)
support one-shot scheduled tasks. Three that earn their keep:

### 1. Morning arrival / clock-in confirmation

Schedule once, at `<07:00>` on a work day:

> Check where I am (phone location; fall back to `last_known` in `<path to the repo>/state.json`). Run `python3 <path to the repo>/check.py <lat> <lng>` and include any `ALERT:` line it prints. Then read the `work` record in `state.json`: tell me whether I'm inside the workplace geofence, what time the watcher first saw me arrive (`arrived_at`), and — if I'm there but there's no arrival recorded — remind me to clock in. If I'm not there yet, tell me where I am. A few lines, always send this one.

### 2. Evening drive-home report

Schedule once, at `<19:45>` on a work day:

> Check where I am (phone location; fall back to `last_known` in `state.json`). Run `python3 <path to the repo>/check.py <lat> <lng>` and include any `ALERT:` line (for example the clock-out check). Then compute the live-traffic drive time from my current location to home (`<home lat, lng>`) using the `drive_seconds` function in `<path to the repo>/check.py`, and tell me: where I am, the current drive time home, and what time I'd get home if I left now. A few lines, always send this one.

### 3. Next-day leave plan

Schedule once, the evening before (or early morning of) a day you
want planned — e.g. `<06:30>` on the day itself:

> Build my leave plan for today from my calendar and my location. Read today's events from the calendars in `<path to the repo>/config.json`. Get my current location (phone; fall back to `last_known`). For each event with a location, estimate the drive from where I am (or from the previous event) using the `drive_seconds` / `resolve_destination` helpers in `check.py`, apply the configured buffer, and send me the day in order: event, leave-by time, drive time. Remind me the On-Time Watch keeps running every 5 minutes and will nag live as each leave time approaches. If nothing today has a location, say that in one line.

---

## Tuning the assistant, not just the script

- **Verbatim means verbatim.** If your assistant paraphrases "Leave in
  10 minutes" into a friendly paragraph, the urgency leaks out. The
  script's wording is deliberately blunt.
- **Silence is a feature.** The only routine messages should be the
  one-off reports you explicitly scheduled (like the three above).
- **The acknowledgment matters.** Teach your assistant that "left",
  "on my way", or "I've left" from you means: update `state.json` as
  described in the prompt, and confirm with one short line — then go
  back to silence unless the ETA warning fires.
