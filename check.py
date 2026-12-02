#!/usr/bin/env python3
"""On-Time Watch — the brain of a leave-on-time nagging system.

Usage:
    python3 check.py <latitude> <longitude>

Your AI assistant runs this every few minutes with your phone's current
coordinates. The script:

  1. reads your calendar (ICS feeds listed in config.json),
  2. asks Google Routes for the *live-traffic* drive time,
  3. does the leave-by math:  leave_by = start - drive_time - buffer,
  4. compares "now" against that leave-by time, and
  5. prints either NOTHING (you're fine, stay silent) or a single line
     starting with "ALERT: " — the exact text your assistant should
     relay to you, verbatim.

That print contract is the whole interface:

  * stdout, line starts with "ALERT:"  -> say it to the human, word for word.
  * stdout empty                       -> say nothing at all.
  * stderr, lines start with "NOTE:"   -> diagnostics for whoever is
                                          debugging; never read aloud.

The script remembers what it has already said in state.json (next to this
file), so each nag fires once per stage instead of every 5 minutes.
state.json also stores last_known — the most recent coordinates it was
run with. If your phone is asleep/offline and can't report a location,
your assistant should read last_known out of state.json and pass those
coordinates instead. (The fallback is the CALLER's job; this script just
records every position it sees.)

There are two modes:

  * Work mode — for a fixed workplace and a fixed "be there by" time
    (e.g. a hospital shift). Morning leave-by nags, an arrival /
    clock-in confirmation when you enter the workplace geofence, and a
    clock-out check when you leave again after noon.
  * General mode — the next calendar event that has a location gets the
    same treatment: staged leave-by nags based on live traffic.

Everything personal lives in config.json (same folder as this script).
Nothing personal is hard-coded here. See README.md for the full story
and setup walkthrough.
"""

import json
import math
import os
import sys
import urllib.request
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

# ----------------------------------------------------------------------
# Paths and configuration
# ----------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
STATE_PATH = os.path.join(HERE, "state.json")

# The Google Maps API key does NOT live in the repo. Either set the
# GOOGLE_MAPS_API_KEY environment variable, or put the key (and nothing
# else) in this file with permissions 600:
KEY_PATH = os.path.expanduser("~/.config/on-time-watch/google_key")

# Defaults — every one of these can be overridden in config.json.
DEFAULTS = {
    "timezone": "America/New_York",  # your local timezone (IANA name)
    "buffer_min": 15,       # spare minutes baked into every leave-by time.
                            # 15, not 5: see "Tuning" in README.md.
    "scan_hours": 4,        # how far ahead to look for the next event
    "active_min": 100,      # start traffic checks when an event is this close
    "arrived_radius_m": 250,  # within this of a destination = arrived
    "left_radius_m": 500,     # moved this far from origin = you have left
    "ics_urls": [],           # secret ICS feed links from your calendar app
    "work_mode": {
        "enabled": False,
        # A calendar event counts as a work shift when its title contains
        # ALL of these words (case-insensitive), e.g. "Shift — Hospital".
        "event_title_contains": ["shift", "hospital"],
        "lat": 0.0, "lng": 0.0,        # workplace coordinates
        "label": "work",               # used in alert texts ("...for work")
        "arrive_by": "06:30",          # be there by this local time
        "check_from": "03:30",         # start morning checks at this time
        "geofence_radius_m": 400,      # inside this = at the workplace
        "left_radius_m": 1000,         # beyond this after noon = left for the day
    },
}


def load_config():
    """Read config.json, filling any gaps from DEFAULTS."""
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    try:
        with open(CONFIG_PATH) as f:
            user = json.load(f)
    except FileNotFoundError:
        log("no config.json found; using defaults (work mode off, no calendars)")
        return cfg
    except Exception as e:
        log("config.json unreadable:", e)
        return cfg
    for k, v in user.items():
        if k == "work_mode" and isinstance(v, dict):
            cfg["work_mode"].update(v)
        else:
            cfg[k] = v
    return cfg


CONFIG = load_config()
TZ = ZoneInfo(CONFIG["timezone"])
WORK = CONFIG["work_mode"]


def log(*a):
    """Diagnostics go to stderr with a NOTE: prefix — never spoken aloud."""
    print("NOTE:", *a, file=sys.stderr)


# ----------------------------------------------------------------------
# Small helpers: state file, API key, distance math
# ----------------------------------------------------------------------

def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(s):
    # Write to a temp file then rename, so a crash mid-write can't
    # corrupt the state your next run depends on.
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, STATE_PATH)


def get_key():
    """API key from the environment, else from the key file.
    (The deployment this was extracted from keeps the key in a
    credential vault and injects it per-request instead — same idea:
    the key never lives in the repo.)"""
    env = os.environ.get("GOOGLE_MAPS_API_KEY")
    if env:
        return env.strip()
    try:
        with open(KEY_PATH) as f:
            return f.read().strip()
    except Exception:
        return None


def have_auth():
    return bool(get_key())


def haversine_m(lat1, lon1, lat2, lon2):
    """Straight-line distance in metres between two coordinates."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def fmt_min(secs):
    return str(int(round(secs / 60)))


def parse_hhmm(s):
    """'06:30' -> (6, 30)."""
    h, m = s.split(":")
    return int(h), int(m)


def hhmm_label(s):
    """'06:30' -> '6:30' (for alert text)."""
    h, m = parse_hhmm(s)
    return f"{h}:{m:02d}"


# ----------------------------------------------------------------------
# Google Routes API: live-traffic drive times
# ----------------------------------------------------------------------

def route(origin, destination):
    """One Routes API call. origin/destination are request fragments.
    Returns (duration_secs, distance_m, end_latlng_or_None).

    routingPreference TRAFFIC_AWARE is the important bit: the duration
    reflects traffic *right now*, not the free-flow fantasy time."""
    body = json.dumps({
        "origin": origin,
        "destination": destination,
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
        "units": "METRIC",
        # Depart "in 90 seconds" — Routes wants a future departure time
        # for traffic-aware routing.
        "departureTime": (datetime.now(timezone.utc)
                          + timedelta(seconds=90)).isoformat(),
    }).encode()
    req = urllib.request.Request(
        "https://routes.googleapis.com/directions/v2:computeRoutes",
        data=body,
        headers={"Content-Type": "application/json",
                 "X-Goog-FieldMask": "routes.duration,routes.distanceMeters,"
                                     "routes.legs.endLocation",
                 "X-Goog-Api-Key": get_key() or ""})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.load(r)
    rte = (d.get("routes") or [None])[0]
    if not rte:
        raise RuntimeError("no route: " + json.dumps(d)[:200])
    dur = rte["duration"]
    secs = int(dur.rstrip("s")) if isinstance(dur, str) else int(dur.get("seconds", 0))
    end_ll = None
    legs = rte.get("legs") or []
    if legs:
        ll = (legs[0].get("endLocation") or {}).get("latLng") or {}
        if "latitude" in ll:
            end_ll = (ll["latitude"], ll["longitude"])
    return secs, rte.get("distanceMeters", 0), end_ll


def resolve_destination(olat, olng, address):
    """Turn a free-text calendar location ("Example General Hospital,
    Boston MA") into coordinates. Trick: Routes resolves a text address
    as a destination and reports where it landed — so one call gives us
    both the geocode AND a first drive-time estimate."""
    origin = {"location": {"latLng": {"latitude": olat, "longitude": olng}}}
    secs, _dist, end_ll = route(origin, {"address": address})
    if not end_ll:
        raise RuntimeError("routes returned no end location")
    return end_ll[0], end_ll[1]


def drive_seconds(olat, olng, dlat, dlng):
    """Live-traffic drive time in seconds between two coordinates."""
    origin = {"location": {"latLng": {"latitude": olat, "longitude": olng}}}
    destination = {"location": {"latLng": {"latitude": dlat, "longitude": dlng}}}
    secs, dist_m, _ = route(origin, destination)
    return secs, dist_m


# ----------------------------------------------------------------------
# Calendar: ICS feeds
# ----------------------------------------------------------------------
# >>> ADAPT THIS SECTION <<<
# This is the one part of the script that is deliberately simple.
# Almost every calendar app (Google, Apple, Outlook) can give you a
# "secret" ICS link — a URL that serves your calendar as an .ics file.
# Put those links in config.json as "ics_urls" and the compact parser
# below reads them with nothing but the Python standard library.
#
# It understands: one-off events, and recurring events with simple
# RRULEs (FREQ=DAILY or FREQ=WEEKLY, with INTERVAL / COUNT / UNTIL).
# It does NOT understand BYDAY lists, EXDATE exceptions, or monthly /
# yearly rules — a recurring event with a fancy rule is treated as a
# one-off. If your assistant platform offers a native calendar API,
# replace fetch_calendar_events() with that and keep the event dict
# shape: {"id", "title", "location", "start" (aware datetime),
#         "rrule" (dict or None), "all_day" (bool)}.

def _ics_unescape(s):
    return (s.replace("\\n", "\n").replace("\\,", ",")
             .replace("\\;", ";").replace("\\\\", "\\"))


def _parse_ics_dt(value, params):
    """Parse an ICS date/time value.
    Trailing 'Z' means UTC. A TZID parameter names the zone. Anything
    else ('floating' time) is read in the config timezone. Date-only
    values are all-day events and come back at local midnight.
    Returns (aware_datetime, is_all_day)."""
    value = value.strip()
    if len(value) == 8:  # YYYYMMDD
        d = datetime.strptime(value, "%Y%m%d")
        return d.replace(tzinfo=TZ), True
    is_utc = value.endswith("Z")
    dt = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    if is_utc:
        return dt.replace(tzinfo=timezone.utc), False
    zone = TZ
    tzid = (params or {}).get("TZID")
    if tzid:
        try:
            zone = ZoneInfo(tzid)
        except Exception:
            zone = TZ
    return dt.replace(tzinfo=zone), False


def _parse_ics(text):
    """Split an .ics file into a list of raw VEVENT property dicts.
    Handles line unfolding (continuation lines start with a space)."""
    raw = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = []
    for ln in raw:
        if ln[:1] in (" ", "\t") and lines:
            lines[-1] += ln[1:]
        else:
            lines.append(ln)
    events, cur = [], None
    for ln in lines:
        if ln == "BEGIN:VEVENT":
            cur = {}
        elif ln == "END:VEVENT" and cur is not None:
            events.append(cur)
            cur = None
        elif cur is not None and ":" in ln:
            head, value = ln.split(":", 1)
            parts = head.split(";")
            params = {}
            for p in parts[1:]:
                if "=" in p:
                    k, v = p.split("=", 1)
                    params[k.upper()] = v.strip('"')
            cur.setdefault(parts[0].upper(), []).append((params, value))
    return events


def _parse_rrule(value):
    out = {}
    for part in value.strip().split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().upper()] = v.strip()
    return out


def _build_event(raw):
    """Convert one raw VEVENT into our event dict (or None to skip)."""
    if not raw.get("DTSTART"):
        return None
    status = (raw.get("STATUS", [({}, "")])[0][1] or "").upper()
    if status == "CANCELLED":
        return None
    params, value = raw["DTSTART"][0]
    try:
        start, all_day = _parse_ics_dt(value, params)
    except Exception:
        return None
    title = _ics_unescape(raw.get("SUMMARY", [({}, "(no title)")])[0][1]).strip()
    location = _ics_unescape(raw.get("LOCATION", [({}, "")])[0][1]).strip()
    uid = raw.get("UID", [({}, title)])[0][1]
    rrule = _parse_rrule(raw["RRULE"][0][1]) if raw.get("RRULE") else None
    return {"id": uid, "title": title or "(no title)", "location": location,
            "start": start, "rrule": rrule, "all_day": all_day}


def expand_event(ev, win_start, win_end):
    """Yield the occurrence start times (aware datetimes) of an event
    that fall inside [win_start, win_end] — one for a one-off event,
    several for a DAILY/WEEKLY recurring one."""
    start = ev["start"]
    rrule = ev.get("rrule")
    if not rrule or rrule.get("FREQ") not in ("DAILY", "WEEKLY"):
        if win_start <= start <= win_end:
            yield start
        return
    try:
        interval = max(1, int(rrule.get("INTERVAL", "1")))
    except Exception:
        interval = 1
    step = timedelta(days=interval if rrule["FREQ"] == "DAILY" else 7 * interval)
    count = None
    if rrule.get("COUNT"):
        try:
            count = int(rrule["COUNT"])
        except Exception:
            count = None
    until = None
    if rrule.get("UNTIL"):
        try:
            until, _ = _parse_ics_dt(rrule["UNTIL"], {})
            if len(rrule["UNTIL"]) == 8:  # date-only UNTIL: include that day
                until = until + timedelta(days=1) - timedelta(seconds=1)
        except Exception:
            until = None
    # Fast-forward close to the window so a series that started years
    # ago doesn't make us step through thousands of occurrences.
    idx = 0
    occ = start
    if occ < win_start:
        jumps = int((win_start - occ) / step)
        if jumps:
            idx = jumps
            occ = start + step * jumps
    while True:
        if count is not None and idx >= count:
            return
        if until is not None and occ > until:
            return
        if occ > win_end:
            return
        if occ >= win_start:
            yield occ
        idx += 1
        occ += step


def fetch_calendar_events():
    """Download every ICS feed in the config and parse its events."""
    out = []
    for url in CONFIG.get("ics_urls", []):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "on-time-watch/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                text = r.read().decode("utf-8", "replace")
        except Exception as e:
            log("ICS fetch failed:", str(e)[:120])
            continue
        for raw in _parse_ics(text):
            ev = _build_event(raw)
            if ev:
                out.append(ev)
    return out


def upcoming_events(events, now):
    """Occurrences with a location, starting within the scan window,
    soonest first. (Events without a location can't be driven to, so
    general mode ignores them.)"""
    win_end = now + timedelta(hours=CONFIG["scan_hours"])
    found = []
    for ev in events:
        if ev["all_day"] or not ev["location"]:
            continue
        for occ in expand_event(ev, now, win_end):
            found.append({"id": f"{ev['id']}@{occ.isoformat()}",
                          "title": ev["title"], "location": ev["location"],
                          "start": occ.isoformat()})
    seen, uniq = set(), []
    for e in sorted(found, key=lambda x: x["start"]):
        if e["id"] not in seen:
            seen.add(e["id"])
            uniq.append(e)
    return uniq


# ----------------------------------------------------------------------
# Work mode: a fixed workplace and a fixed "be there by" time
# ----------------------------------------------------------------------

def work_event_today(events, now):
    """Find today's work-shift event: its title must contain ALL of the
    words in work_mode.event_title_contains (case-insensitive)."""
    local = now.astimezone(TZ)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1) - timedelta(seconds=1)
    keys = [k.lower() for k in WORK["event_title_contains"]]
    for ev in events:
        title = (ev["title"] or "").lower()
        if not all(k in title for k in keys):
            continue
        for _occ in expand_event(ev, day_start.astimezone(timezone.utc),
                                 day_end.astimezone(timezone.utc)):
            return {"id": ev["id"], "title": ev["title"],
                    "date": day_start.date().isoformat()}
    return None


def fmt_local(dt_utc):
    return dt_utc.astimezone(TZ).strftime("%-I:%M %p")


def work_check(olat, olng, now, state, events):
    """One pass of work mode. In order:
      1. arrival inside the geofence  -> clock-in confirmation (once)
      2. gone again after noon        -> clock-out check (once)
      3. en route (left home)         -> stop nagging; warn once if the
                                         live ETA slips past arrive-by
      4. still home in the morning    -> staged leave-by nags 20/10/5/late
    """
    local = now.astimezone(TZ)
    work = state.get("work")
    if work and work.get("date") != local.date().isoformat():
        work = None
        state.pop("work", None)
    if work is None:
        ev = work_event_today(events, now)
        if not ev:
            return
        work = {"date": ev["date"], "title": ev["title"], "stage": "none",
                "arrived_at": None, "clockin_sent": False,
                "left_at": None, "clockout_sent": False,
                "origin_lat": olat, "origin_lng": olng, "drive_secs": None,
                "enroute": False, "eta_warned": False}
        state["work"] = work

    label = WORK["label"]
    arrive_label = hhmm_label(WORK["arrive_by"])
    ah, am = parse_hhmm(WORK["arrive_by"])
    dist_work = haversine_m(olat, olng, WORK["lat"], WORK["lng"])
    arrive_by = local.replace(hour=ah, minute=am, second=0, microsecond=0)
    arrive_by_utc = arrive_by.astimezone(timezone.utc)

    # --- 1. arrival / clock-in ---
    if not work["arrived_at"] and dist_work < WORK["geofence_radius_m"]:
        work["arrived_at"] = now.isoformat()
        t = fmt_local(now)
        if now > arrive_by_utc:
            print(f"ALERT: ✅ At {label} — arrived {t}, after the "
                  f"{arrive_label} target. Don’t forget to clock in.")
        else:
            print(f"ALERT: ✅ At {label} — arrived {t}. "
                  f"Don’t forget to clock in.")
        work["clockin_sent"] = True
        return

    # --- 2. departure / clock-out ---
    if work["arrived_at"] and not work["clockout_sent"]:
        if local.hour >= 12 and dist_work > WORK["left_radius_m"]:
            work["left_at"] = now.isoformat()
            work["clockout_sent"] = True
            print(f"ALERT: 🏁 You left {label} at {fmt_local(now)} "
                  f"— did you clock out?")
        return

    if work["arrived_at"]:
        return

    # --- 3. en route: he has left home; stop the leave-nags, warn once
    # if live traffic pushes his ETA past the arrival target ---
    if not work.get("enroute"):
        if haversine_m(olat, olng, work["origin_lat"], work["origin_lng"]) \
                > WORK["left_radius_m"]:
            work["enroute"] = True
    if work.get("enroute"):
        try:
            secs, _d = drive_seconds(olat, olng, WORK["lat"], WORK["lng"])
            work["drive_secs"] = secs
        except Exception:
            secs = work.get("drive_secs")
        if secs and not work.get("eta_warned"):
            eta = now + timedelta(seconds=secs)
            late_min = (eta - arrive_by_utc).total_seconds() / 60
            if late_min > 0:
                work["eta_warned"] = True
                print(f"ALERT: ⚠️ You’re on your way, but traffic has you "
                      f"reaching {label} about {int(late_min)} min after "
                      f"{arrive_label}.")
        return

    # --- 4. morning leave-by nags ---
    ch, cm = parse_hhmm(WORK["check_from"])
    check_from_h = ch + cm / 60
    hours_local = local.hour + local.minute / 60
    if hours_local < check_from_h or now > arrive_by_utc + timedelta(hours=3):
        # Outside the morning window — but flag once if the target
        # passed and he never arrived.
        if now > arrive_by_utc and work["stage"] != "missed":
            work["stage"] = "missed"
            print(f"ALERT: 🔴 It’s past {arrive_label} and you haven’t "
                  f"reached {label} yet — {int(dist_work)} m away as of now.")
        return

    try:
        secs, _d = drive_seconds(olat, olng, WORK["lat"], WORK["lng"])
        work["drive_secs"] = secs
    except Exception as e:
        log("work routes failed:", str(e)[:120])
        secs = work.get("drive_secs")
        if not secs:
            return
    leave_by = arrive_by_utc - timedelta(seconds=secs) \
        - timedelta(minutes=CONFIG["buffer_min"])
    mins_to_leave = (leave_by - now).total_seconds() / 60
    stage = work.get("stage", "none")
    drive_min = fmt_min(secs)

    if mins_to_leave <= 0:
        if stage != "late":
            work["stage"] = "late"
            print(f"ALERT: 🔴 You’re late leaving for {label} — "
                  f"{drive_min} min drive with current traffic and a "
                  f"{arrive_label} arrival. Go now!")
        else:
            print(f"ALERT: 🔴 Still haven’t left for {label} — "
                  f"{drive_min} min drive. Reply \"left\" when you’re on your way.")
    elif mins_to_leave <= 5 and stage in ("none", "20", "10"):
        work["stage"] = "5"
        print(f"ALERT: ⏰ Leave in 5 minutes for {label} — "
              f"{drive_min} min drive, arriving by {arrive_label}.")
    elif mins_to_leave <= 10 and stage in ("none", "20"):
        work["stage"] = "10"
        print(f"ALERT: ⏰ Leave in 10 minutes for {label} — "
              f"{drive_min} min drive, arriving by {arrive_label}.")
    elif mins_to_leave <= 20 and stage == "none":
        work["stage"] = "20"
        print(f"ALERT: 🚗 Leave in 20 minutes for {label} — "
              f"{drive_min} min drive with current traffic, arriving by "
              f"{arrive_label}. Reply \"left\" once you’re on your way.")


# ----------------------------------------------------------------------
# Main: work mode first, then the next general calendar event
# ----------------------------------------------------------------------

def main():
    if len(sys.argv) != 3:
        print("NOTE: usage: check.py <lat> <lng>")
        return
    olat, olng = float(sys.argv[1]), float(sys.argv[2])
    now = datetime.now(timezone.utc)
    state = load_state()
    # Record where we just saw him — the caller's fallback for the
    # next run, if the phone can't report then.
    state["last_known"] = {"lat": olat, "lng": olng, "at": now.isoformat()}

    # One calendar fetch feeds both modes.
    events = []
    if CONFIG.get("ics_urls"):
        try:
            events = fetch_calendar_events()
        except Exception as e:
            log("calendar fetch failed:", e)

    if WORK.get("enabled"):
        try:
            work_check(olat, olng, now, state, events)
        except Exception as e:
            log("work check failed:", e)
    save_state(state)

    # ---------------- general mode ----------------
    active = state.get("active")
    nxt = None
    upcoming = upcoming_events(events, now)
    if upcoming:
        nxt = upcoming[0]

    if not nxt:
        if active:
            state.pop("active", None)
        save_state(state)
        return  # nothing coming up

    # New event -> (re)initialise its tracking record. "origin" is where
    # he was when we first saw this event; movement away from it is how
    # we know he has left.
    if not active or active.get("id") != nxt["id"]:
        active = {"id": nxt["id"], "title": nxt["title"],
                  "start": nxt["start"], "location": nxt["location"],
                  "stage": "none", "acknowledged": False,
                  "origin_lat": olat, "origin_lng": olng,
                  "dest_lat": None, "dest_lng": None,
                  "drive_secs": None, "late_warned": False}
        state["active"] = active
        save_state(state)

    start = datetime.fromisoformat(active["start"])
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)

    # Resolve the destination address to coordinates, once per event.
    if active.get("dest_lat") is None:
        if not have_auth():
            log("no API key yet; cannot resolve destination")
            save_state(state)
            return
        try:
            dlat, dlng = resolve_destination(olat, olng, active["location"])
            active["dest_lat"], active["dest_lng"] = dlat, dlng
        except Exception as e:
            log("destination resolve failed:", e)
            save_state(state)
            return

    dlat, dlng = active["dest_lat"], active["dest_lng"]

    # Arrived? Then this event is done — quietly.
    if haversine_m(olat, olng, dlat, dlng) < CONFIG["arrived_radius_m"]:
        state.pop("active", None)
        save_state(state)
        print(f"NOTE: arrived at {active['title']}")
        return

    mins_to_start = (start - now).total_seconds() / 60
    if mins_to_start > CONFIG["active_min"]:
        save_state(state)
        return  # too far out; the 5-minute loop will catch it later

    if not have_auth():
        log("no API key yet; cannot check traffic")
        save_state(state)
        return

    # Live drive time. If the API call fails, fall back to the last
    # estimate we stored rather than going blind.
    try:
        secs, dist_m = drive_seconds(olat, olng, dlat, dlng)
        active["drive_secs"] = secs
        active["drive_at"] = now.isoformat()
    except Exception as e:
        log("routes failed:", str(e)[:120])
        secs = active.get("drive_secs")
        if not secs:
            save_state(state)
            return

    # The whole point of the system, in one line:
    leave_by = start - timedelta(seconds=secs) \
        - timedelta(minutes=CONFIG["buffer_min"])
    mins_to_leave = (leave_by - now).total_seconds() / 60
    stage = active.get("stage", "none")
    title = active["title"]
    drive_min = fmt_min(secs)

    def alert(text):
        print("ALERT:", text)

    # Has he left already? (Moved away from where this event found him,
    # or told the assistant "left", which sets acknowledged.)
    if not active.get("acknowledged") and stage in ("none", "20", "10", "5"):
        if haversine_m(olat, olng, active["origin_lat"], active["origin_lng"]) \
                > CONFIG["left_radius_m"]:
            active["acknowledged"] = True
            stage = "enroute"
            active["stage"] = stage

    if stage == "enroute" or active.get("acknowledged"):
        # En route: shut up — unless traffic now says he'll be late.
        eta_late_min = (now + timedelta(seconds=secs) - start).total_seconds() / 60
        if eta_late_min > 0 and not active.get("late_warned"):
            active["late_warned"] = True
            alert(f"⚠️ Running about {int(eta_late_min)} min late for \"{title}\" "
                  f"with current traffic.")
        save_state(state)
        return

    # Staged nags: 20, then 10, then 5, then late. Each fires once —
    # the stage stored in state.json is what stops the repeats.
    if mins_to_leave <= 0:
        if stage != "late":
            active["stage"] = "late"
            alert(f"🔴 You're now late to leave for \"{title}\" — "
                  f"{drive_min} min drive with current traffic. Go now!")
        else:
            alert(f"🔴 Still haven't left for \"{title}\" — "
                  f"{drive_min} min drive. Reply \"left\" when you're on your way.")
    elif mins_to_leave <= 5 and stage in ("none", "20", "10"):
        active["stage"] = "5"
        alert(f"⏰ Leave in 5 minutes for \"{title}\" — "
              f"{drive_min} min drive with current traffic.")
    elif mins_to_leave <= 10 and stage in ("none", "20"):
        active["stage"] = "10"
        alert(f"⏰ Leave in 10 minutes for \"{title}\" — "
              f"{drive_min} min drive with current traffic.")
    elif mins_to_leave <= 20 and stage == "none":
        active["stage"] = "20"
        alert(f"🚗 Leave in 20 minutes for \"{title}\" — "
              f"{drive_min} min drive with current traffic. "
              f"Reply \"left\" once you're on your way.")
    save_state(state)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"NOTE: check failed: {e}")
