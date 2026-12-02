# On-Time Watch

**An AI chief-of-staff that refuses to let you be late.**

Your calendar knows where you need to be. Your maps app knows how bad
traffic is right now. Your alarm clock knows neither. On-Time Watch
connects the three: every 5 minutes, an AI assistant checks where your
phone is, a small Python script does the leave-by math against
*live* traffic, and you get nagged — at exactly the right moment, in
plain words — only when it's actually time to move.

```
🚗 Leave in 20 minutes for Example General Hospital — 70 min drive
   with current traffic, arriving by 6:30. Reply "left" once you're
   on your way.
```

---

## Why this exists

If you have ADHD, you probably know **time blindness**: the future
doesn't feel real until it's an emergency. "Leave at 5:10" is an
abstraction. By the time it feels urgent, it *is* urgent.

The usual fixes fail for predictable reasons:

- **Alarms don't know traffic.** A 5:00 alarm is correct on a clear
  day and a lie on a bad one. After a few lies, you stop trusting it,
  then you stop hearing it.
- **"Just check the map before you leave"** is a task that has to be
  remembered at exactly the moment your brain is worst at remembering
  tasks.
- **Static buffers fail both ways.** Padding every trip by 30 minutes
  wastes your life on good days and still isn't enough on the worst
  ones.

What actually works is a *person* — a chief of staff who watches the
clock, watches the traffic, watches *you*, and says "go now." Most of
us can't hire that person. But an AI assistant plus 700 lines of
Python turns out to be a surprisingly good substitute.

### The morning it worked

On-Time Watch was built for a hospital tech with a 6:30 AM arrival
across a metro area, and it went fully live on December 1, 2026. The
next morning, December 2, it ran the whole play:

- **4:57 AM** — "Leave in 20 minutes — 70 min drive with current
  traffic, arriving by 6:30."
- **5:07 AM** — "Leave in 5 minutes — **73** min drive." Traffic had
  gotten *worse* between the two nags. A static alarm would never
  have known.
- He left on time. En route, the nags stopped — the watcher could see
  he'd moved, so it shut up, with one job left: warn him if the ETA
  slipped past 6:30. It didn't need to.

His feedback, verbatim, dictated from the car: *"I'd rather leave 10
minutes earlier than sit in serious traffic."* So the safety buffer
went from 5 minutes to **15** that morning — and 15 is the default in
this repo. If you're chronically late, that's the first knob to turn
*up*, not down. (See [Tuning](#tuning).)

---

## What it does

- **Live-traffic leave-by math.** Leave-by = event start − current
  drive time (Google Routes, traffic-aware) − your buffer. Recomputed
  every 5 minutes, so a worsening commute moves your leave time
  earlier automatically.
- **Staged nags.** 20 minutes, 10 minutes, 5 minutes, then a "you're
  late leaving, go now" — each stage fires **once**. No nag spam.
- **Work mode.** For a fixed workplace and a fixed be-there-by time:
  morning nags start at a configurable hour, tuned for shift workers
  who leave in the dark.
- **Arrival / clock-in confirmation.** When your phone enters the
  workplace geofence: "✅ At work — arrived 6:24 AM. Don't forget to
  clock in."
- **Clock-out check.** When you leave the workplace after noon:
  "🏁 You left at 8:32 PM — did you clock out?"
- **En-route suppression + ETA warning.** Once you've actually left,
  the leave-nags stop. If traffic deteriorates mid-drive, you get
  exactly one warning: "⚠️ You're on your way, but traffic has you
  arriving about 12 min late."
- **General calendar mode.** Any event with a location gets the same
  treatment — appointments, dinners, flights, kid pickup.
- **Bonus one-off checks** (templates in
  [watcher-prompt.md](watcher-prompt.md)): a morning arrival
  confirmation, an evening drive-home report ("leave now, home by
  9:05"), and a next-day leave plan that lays out tomorrow's
  leave-by times over coffee.

## How it works, step by step

The system is a loop that runs every 5 minutes. One pass:

1. **The assistant gets your location.** It asks your phone where it
   is. If the phone is asleep or offline, it falls back to
   `last_known` — the position stored in `state.json` from the last
   successful run. If there's no position at all, the run ends
   quietly. A watcher that guesses is worse than a watcher that
   waits.
2. **The assistant runs the brain:**
   `python3 check.py <latitude> <longitude>`.
3. **The script reads your calendar and its own memory.** The
   calendar (via ICS feeds) says what's next and where. `state.json`
   says what it has already told you — which nag stages fired, where
   you were when tracking started, whether you've arrived.
4. **It asks Google Routes for the drive time** from where you are to
   where you're going, with `TRAFFIC_AWARE` routing — the duration
   reflects traffic *now*, not the speed-limit fantasy.
5. **It does the one equation that matters:**
   `leave_by = start − drive_time − buffer`.
6. **Stage logic decides: silence or one line.** If leave-by is more
   than 20 minutes away — or this stage already fired — the script
   prints nothing. If a new stage boundary has been crossed, it
   prints exactly one line beginning with `ALERT:`.
7. **The assistant relays `ALERT:` text verbatim** as a chat message.
   Diagnostics go to stderr prefixed `NOTE:` and are never relayed.
   That's the whole contract: **`ALERT:` = speak, empty = silence,
   `NOTE:` = for the log.**
8. **You reply "left" — or the script sees you move.** Either way
   you're marked en route: nags stop, and the only thing that can
   still trigger a message is your ETA slipping past the start time.

`state.json` is the memory that makes this civilized. Without it, a
5-minute loop would repeat "leave in 10 minutes" six times. With it,
each stage fires once, arrival is confirmed once, and the clock-out
check asks once.

### Architecture

```
            every 5 min
 ┌─────────┐  location   ┌──────────────┐   run    ┌───────────┐
 │  Phone  │ ──────────► │ AI assistant │ ───────► │ check.py  │
 └─────────┘             │ (scheduled   │ ◄─────── │  (brain)  │
      ▲                  │  task)       │  ALERT:  └─────┬─────┘
      │ nag              └──────────────┘  or silence    │
      └──────────────────────────────────────┐          │
                                             │          ▼
                                    ┌────────┴───┐ ┌──────────────┐
                                    │ state.json │ │ Google Routes │
                                    │ (memory +  │ │ API (traffic) │
                                    │ last_known)│ └──────────────┘
                                    └────────────┘ ┌──────────────┐
                                                   │ Calendar ICS │
                                                   │ feeds        │
                                                   └──────────────┘
```

Three parts, each replaceable: the **assistant** (any scheduler +
chat + phone-location combo), the **script** (this repo), and the
**data feeds** (Google Routes for traffic, ICS for calendar).

## What you need

- **An AI assistant that can run scheduled tasks and read your
  phone's location** — this is the part people trip on; see
  [The location problem](#the-location-problem-honestly) for the
  options, including fully DIY ones.
- **A calendar** that can produce a secret ICS link (Google Calendar,
  Apple Calendar, and Outlook all can).
- **A Google Cloud account** for a Maps API key (next section).
- **Python 3.10+** — standard library only, nothing to `pip install`.
- **About 15 minutes.**

## Get a Google Maps API key, step by step

The script uses exactly one Google API: **Routes** (computeRoutes).

1. Go to [console.cloud.google.com](https://console.cloud.google.com)
   and sign in with any Google account.
2. Create a project: click the project picker at the top →
   **New Project** → name it anything (e.g. `on-time-watch`) →
   **Create**. Select it.
3. Enable the API: **APIs & Services → Library** → search
   **Routes API** → **Enable**.
4. Create the key: **APIs & Services → Credentials → Create
   Credentials → API key**. Copy the key somewhere safe for a moment.
5. **Restrict the key** (do this before you use it): click the key →
   under **API restrictions**, choose **Restrict key** and select
   only **Routes API**. Save. A leaked key that can only price routes
   is a nuisance; an unrestricted one is a wallet. (Application
   restrictions — IP addresses — are worth adding too if your watcher
   runs from a machine with a stable IP; if it runs from a laptop or
   a cloud VM that moves, API restriction alone is the pragmatic
   choice, combined with the budget alert below.)
6. **Billing:** Routes API requires a billing-enabled project.
   Google provides a monthly free usage allotment for Routes that
   comfortably covers one person's watcher — the script only calls
   the API inside active windows (a work morning is a few dozen
   calls, not thousands). Set a budget alert anyway: **Billing →
   Budgets & alerts → Create budget** for a few dollars, so a
   runaway loop can never surprise you.

## Setup, step by step

### 1. Clone and configure

```bash
git clone <this repo> on-time-watch
cd on-time-watch
cp config.example.json config.json
```

Now edit `config.json`. Every field:

| Field | What it is |
|---|---|
| `timezone` | Your IANA timezone, e.g. `"America/New_York"`. All "be there by" times are read in this zone. |
| `buffer_min` | Spare minutes subtracted from every leave-by time. **Start at 15.** See Tuning. |
| `scan_hours` | How far ahead general mode looks for the next located event. 4 is good. |
| `active_min` | General mode starts calling the traffic API when an event is within this many minutes. 100 keeps costs near zero. |
| `arrived_radius_m` | How close to a destination (metres) counts as "arrived." 250 suits a building; use more for a campus. |
| `left_radius_m` | Moving this far (metres) from where tracking started counts as "has left." 500 works for a house. |
| `ics_urls` | Your secret calendar feed links (next step). A list — home and work calendars can both go in. |
| `work_mode.enabled` | `true` if you have a fixed workplace + fixed arrival time. |
| `work_mode.event_title_contains` | A work shift is a calendar event whose title contains **all** these words (case-insensitive). Example: an event titled "Shift — Example General Hospital" matches `["shift", "hospital"]`. |
| `work_mode.lat` / `lng` | Workplace coordinates. (In the example config these are downtown-Boston example values for "Example General Hospital" — replace them. Find yours by right-clicking your workplace in Google Maps.) |
| `work_mode.label` | Name used in alerts: "Leave in 20 minutes for **Example General Hospital**…" |
| `work_mode.arrive_by` | `"06:30"` — the time you must be there, 24-hour local. |
| `work_mode.check_from` | `"03:30"` — morning checks start at this local time. Set it an hour or two before your earliest plausible leave time. |
| `work_mode.geofence_radius_m` | Inside this radius = at work (arrival/clock-in fires). 400 covers a big building + parking. |
| `work_mode.left_radius_m` | Beyond this after noon = you've left for the day (clock-out check fires). |

### 2. Install the API key

Pick **one**:

```bash
# Option A: a key file (recommended — works with any scheduler)
mkdir -p ~/.config/on-time-watch
printf '%s' 'YOUR_API_KEY' > ~/.config/on-time-watch/google_key
chmod 600 ~/.config/on-time-watch/google_key

# Option B: an environment variable, wherever your assistant runs
export GOOGLE_MAPS_API_KEY='YOUR_API_KEY'
```

The key lives **outside the repo**, always. `.gitignore` is set up so
`config.json` and `state.json` can't be committed by accident — keep
it that way.

### 3. Get your calendar's secret ICS link

- **Google Calendar:** Settings (gear) → **Settings** → under
  **Settings for my calendars**, pick your calendar → **Integrate
  calendar** → copy the **Secret address in iCal format**. Paste it
  into `ics_urls`.
- **Apple Calendar (iCloud):** calendar.google-style secret links
  aren't offered the same way; share the calendar to a private link
  from iCloud.com Calendar (Share Calendar → Public Calendar gives an
  ICS URL — treat it as secret even though it's called "public").
- **Outlook:** Settings → Calendar → Shared calendars → publish a
  calendar and copy the **ICS** link.

Treat these links like passwords: anyone who has one can read your
calendar. If one leaks, every calendar app lets you reset it.

### 4. Test it by hand

Stand wherever you are, get your coordinates from your maps app, and:

```bash
python3 check.py 41.77 -71.40
```

Most of the time the correct output is **nothing at all** — silence
means "no stage boundary crossed." That's success, not a bug. To see
it think out loud, temporarily set `buffer_min` huge (say 600) with a
located event a few hours out, and watch an `ALERT:` line appear;
then set it back. `state.json` will appear next to the script after
the first run — peek at it; it's just JSON, and deleting it simply
resets the watcher's memory.

### 5. Wire up your assistant

Open [watcher-prompt.md](watcher-prompt.md), copy the every-5-minutes
task into your assistant as a recurring scheduled task, fill in the
placeholders (your name, the repo path, how your setup reads phone
location), and you're live. The prompt also has the three bonus
one-off checks (arrival confirmation, drive-home report, next-day
leave plan) as ready-made templates.

## The location problem, honestly

Everything above is easy except one thing: **how does the assistant
know where your phone is?** There's no universal answer — it's the
one part of this system that depends on your stack. Options, from
least to most DIY:

- **Muse (the setup this was built on).** The phone is paired with
  the assistant, which can ask it for a location directly. The
  5-minute task does exactly that, with the `last_known` fallback
  when the phone doesn't answer. If you have Muse, this is a
  copy-paste build.
- **iOS Shortcuts.** iOS can run automations on a schedule or when
  you leave a place. A Shortcut can get your current location and
  POST it (a tiny webhook, a file in iCloud Drive, or a note your
  assistant reads). Your assistant's scheduled task then reads the
  latest posted position instead of asking the phone. Slightly stale
  (as fresh as your automation cadence), totally workable — and the
  `last_known` design means the script doesn't care where the
  coordinates came from.
- **Home Assistant.** If you run it, the companion app already tracks
  your phone's location, and Home Assistant exposes it via its API
  or can write it to a file/webhook. Have your assistant's task read
  the freshest position from there.
- **OwnTracks.** The open-source location logger (iOS/Android) can
  POST your position to an HTTP endpoint or MQTT broker as you move.
  Point it at anything your assistant can read.
- **Tasker (Android).** Tasker's location profiles can write your
  coordinates to a file or send them to a URL on an interval —
  same pattern: the assistant reads the latest fix, the script does
  the thinking.

The pattern to notice: **the script never talks to your phone.** It
takes two numbers as arguments. Anything that can supply two numbers
every few minutes can drive it.

## Tuning

- **`buffer_min` is the personality knob.** 15 is the default because
  the person this was built for said he'd rather be 10 minutes early
  than sit in traffic. Chronically late? Try 20. The buffer isn't
  padding for laziness — it's insurance against traffic getting
  worse *while* you drive, which it did on day two of this system's
  life (70 → 73 minutes).
- **Nag stages (20/10/5)** are in the code (`work_check` and the
  general-mode tail of `check.py`) and easy to change — add a
  30-minute "start getting ready" stage if mornings are your problem.
- **Geofences:** if arrival fires while you're still in the parking
  lot across the street, shrink `geofence_radius_m`; if GPS drift in
  a concrete building means it never fires, grow it.
- **`check_from` for shift workers:** set it before your earliest
  possible leave time, or the morning window logic will stay quiet.
  Night-shift? `arrive_by` past noon works too — the clock-out check
  keys off "after noon," so adjust that line in `work_check` if your
  day is flipped.
- **Make it MORE aggressive, not less.** Every instinct will tell you
  the nags are annoying. The annoyance is the mechanism. Tune the
  *timing* until you trust it; don't tune away the pressure.

## Privacy

- Your location history lives in one place: `state.json`, on your
  own machine, next to the script. It stores the current event's
  tracking record and your last known position — nothing is uploaded
  anywhere by this code.
- The only network calls are: your calendar's ICS feeds (from the
  provider you chose) and the Google Routes API, which receives an
  origin and a destination coordinate — the same thing your maps app
  sends when you ask for directions.
- Your API key lives outside the repo (`~/.config/on-time-watch/` or
  an environment variable), restricted to the Routes API, with a
  budget alert on the project.
- `.gitignore` excludes `config.json` (secret calendar links,
  workplace coordinates), `state.json`, and `.env`. If you fork this
  repo, **check before you push** anyway — `git status` should never
  show those files.

## Ideas and variations

- **School run mode:** work mode with the school as the "workplace"
  and the bell as `arrive_by` — plus a second event keyword set for
  pickup.
- **Flights:** a calendar event with the airport as location and the
  flight time as start gets you a traffic-aware leave-by; add your
  airport-arrival ritual to `buffer_min` (parking, security) — try
  90+.
- **Kid pickup / daycare:** late fees make this the highest-ROI
  deployment of the whole system.
- **Date night:** a located dinner reservation event means the nag
  arrives before the "we should go" negotiation starts.
- **Medication timing:** not driving, but the staged-nag + state
  pattern works for any "X minutes before" obligation — fork the
  stage logic, drop the traffic call.
- **Multiple workplaces:** duplicate the work-mode block per site and
  match on different title keywords.
- **A kinder voice:** the alert texts are plain strings in
  `check.py`. Rewrite them in the voice that works on *you* —
  some people need a drill sergeant, some need a friend.

## FAQ

**Does it cost money?**
Effectively no for one person. The Routes API has a monthly free
usage allotment that comfortably covers a personal watcher (calls
only happen inside active windows — a few dozen on a work morning),
and everything else is free/open. Set the budget alert and stop
thinking about it.

**What if my phone is off or dead?**
Then there's no fresh location, and the watcher falls back to your
last known position — and if that's stale, it mostly stays quiet
rather than nagging a ghost. It can't fix a dead phone; charge it by
the door, like the rest of us are supposed to.

**What if I just ignore the nags?**
Then you have an accurate record of exactly how late you chose to
be. The system escalates wording, not volume — the final stage is
honest ("You're late leaving. Go now."), and the arrival check will
still tell you the truth when you get there. What you do with the
truth is, regrettably, your department.

**Can I use Waze instead of Google?**
No — Waze offers no public API for live drive times. Google Routes
with `TRAFFIC_AWARE` is the feed. In practice its metro traffic
estimates are the same class of data.

**Does it work without work mode?**
Yes. Set `work_mode.enabled` to `false` and general mode watches
every located calendar event. Work mode is just the special case of
"same place, same time, most days" — with the clock-in/clock-out
checks added.

**My recurring event has a complicated rule and shows up wrong.**
Known limitation: the built-in ICS parser expands simple
DAILY/WEEKLY rules only. Monthly/yearly rules, BYDAY lists, and
exception dates are treated as one-offs. If your assistant platform
has a native calendar API, swap `fetch_calendar_events()` for it —
the function is marked `ADAPT THIS` in the code and the event shape
it must return is documented there.

**Why Python? Why not an app?**
Because the assistant you already talk to is the interface. No new
app to install, no new notification channel to mute. The script is
deliberately boring: standard library only, one file, state in JSON
you can read with your own eyes.

## Contributing

Issues and pull requests welcome — especially: richer ICS recurrence
support, more location-source recipes in the "location problem"
section, and alert-wording variants that worked on you. If you build
this and it gets you somewhere on time, that's the whole point; a
star and a story in an issue are the best thanks.

## License

MIT — see [LICENSE](LICENSE). Take it, fork it, be on time.
