"""Feeds (a wiki list + webhooks + schedules), their saved progress, and the
scheduler that posts them.

/data/config.json      the feeds, edited from the web panel
/data/state/<id>.json  per-feed progress: which rows were posted, last post, ...
"""

import hashlib
import json
import os
import random
import re
import secrets
import threading
import time
from datetime import datetime, timedelta

import wiki
from common import DATA_DIR, TZ, log, now
from poster import build_payload, row_title, send_to_all

CONFIG_FILE = DATA_DIR / "config.json"
STATE_DIR = DATA_DIR / "state"
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
CHECK_EVERY_SECONDS = 30
RETRY_DELAY_SECONDS = 600

config_lock = threading.RLock()
_feed_locks = {}
_retry_at = {}  # feed id -> timestamp before which a failed post isn't retried


def feed_lock(feed_id):
    with config_lock:
        return _feed_locks.setdefault(feed_id, threading.Lock())


# ---------------------------------------------------------------- storage
def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def load_config():
    try:
        cfg = json.loads(CONFIG_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        cfg = {}
    cfg.setdefault("feeds", [])
    return cfg


def save_config(cfg):
    with config_lock:
        _write_json(CONFIG_FILE, cfg)


def get_feed(feed_id):
    return next((f for f in load_config()["feeds"] if f["id"] == feed_id), None)


def state_path(feed_id):
    return STATE_DIR / f"{feed_id}.json"


def load_state(feed_id):
    try:
        return json.loads(state_path(feed_id).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(feed_id, state):
    _write_json(state_path(feed_id), state)


# ---------------------------------------------------------------- validation
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def normalise_time(t):
    m = TIME_RE.match(str(t).strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def validate_feed(data, existing_id=None):
    """Clean up a feed submitted by the web panel. Returns (feed, errors)."""
    errors = {}
    name = str(data.get("name", "")).strip()[:100]
    if not name:
        errors["name"] = "Give the feed a name"

    page = str(data.get("wiki_page", "")).strip()
    if not page:
        errors["wiki_page"] = "Paste a link to the wiki page"
    else:
        try:
            wiki.resolve_page(page)
        except ValueError as e:
            errors["wiki_page"] = str(e)

    tables = str(data.get("tables", "0")).strip().lower() or "0"
    if tables != "all" and not re.fullmatch(r"\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*", tables):
        errors["tables"] = "Use a number, a range like 0-25, a list like 0,2,5, or all"

    webhooks = []
    for u in data.get("webhooks") or []:
        u = str(u).strip()
        if u and u not in webhooks:
            webhooks.append(u)
    if not webhooks:
        errors["webhooks"] = "Add at least one Discord webhook URL"
    elif any(not re.match(r"^https?://\S+$", u) for u in webhooks):
        errors["webhooks"] = "Each webhook should be a full URL starting with https://"

    schedules = []
    for s in data.get("schedules") or []:
        days = sorted({int(d) for d in s.get("days", []) if str(d).isdigit() and 0 <= int(d) <= 6})
        times = sorted({t for t in (normalise_time(x) for x in s.get("times", [])) if t})
        if days and times:
            schedules.append({"days": days, "times": times})
        elif days or times or s.get("times"):
            errors["schedules"] = "Every schedule needs at least one day and one valid time"
    if not schedules and "schedules" not in errors:
        errors["schedules"] = "Add at least one schedule (days and a time)"

    color = str(data.get("color", "#3498db")).strip()
    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", color):
        errors["color"] = "Colour should look like #fec857"
    color = "#" + color.lstrip("#").lower()

    feed = {
        "id": existing_id or secrets.token_hex(4),
        "name": name,
        "enabled": bool(data.get("enabled", True)),
        "wiki_page": page,
        "tables": re.sub(r"\s+", "", tables),
        "webhooks": webhooks,
        "schedules": schedules,
        "color": color,
        "title_column": str(data.get("title_column", "")).strip(),
        "columns": [str(c).strip() for c in data.get("columns") or [] if str(c).strip()],
        "message_prefix": str(data.get("message_prefix", "")).strip()[:2000],
    }
    return feed, errors


# ---------------------------------------------------------------- schedules
def slots_on(feed, day):
    """Times (HH:MM) the feed posts on a given date."""
    wd = day.weekday()
    return sorted({t for s in feed.get("schedules", []) if wd in s["days"] for t in s["times"]})


def slot_datetime(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ)


def due_slots(feed, state, at=None):
    """Today's slots whose time has passed and that haven't been posted."""
    at = at or now()
    fired = set(state.get("fired", []))
    return [f"{at.date().isoformat()}T{t}" for t in slots_on(feed, at.date())
            if slot_datetime(at.date(), t) <= at and f"{at.date().isoformat()}T{t}" not in fired]


def mark_passed_slots(feed, state, at=None):
    """Treat today's already-passed slots as done, so a new, edited or resumed
    feed starts from now instead of immediately catching up."""
    at = at or now()
    fired = set(state.get("fired", []))
    fired |= {f"{at.date().isoformat()}T{t}" for t in slots_on(feed, at.date())
              if slot_datetime(at.date(), t) <= at}
    state["fired"] = _prune_fired(fired, at)


def _prune_fired(fired, at):
    keep_from = (at.date() - timedelta(days=1)).isoformat()
    return sorted(f for f in fired if f[:10] >= keep_from)


def next_run(feed, at=None):
    """Next time this feed will post, or None if it has no schedule."""
    at = at or now()
    state = load_state(feed["id"])
    if due_slots(feed, state, at):
        return at
    for offset in range(0, 8):
        day = (at + timedelta(days=offset)).date()
        for t in slots_on(feed, day):
            dt = slot_datetime(day, t)
            if dt > at:
                return dt
    return None


def describe_schedule(feed):
    parts = []
    for s in feed.get("schedules", []):
        days = s["days"]
        if days == list(range(7)):
            d = "Every day"
        elif days == list(range(5)):
            d = "Weekdays"
        elif days == [5, 6]:
            d = "Weekends"
        else:
            d = ", ".join(DAY_NAMES[i] for i in days)
        parts.append(f"{d} at {', '.join(s['times'])}")
    return "; ".join(parts)


# ---------------------------------------------------------------- picking rows
def content_hash(row):
    return hashlib.sha1(json.dumps(row["values"], sort_keys=True).encode()).hexdigest()[:16]


def row_identity(row, title_column=""):
    """What makes a row 'the same entry' even after its other cells are edited:
    its title cell plus the article it links to."""
    vals = row["values"]
    title = vals.get(title_column) if title_column in vals else next(iter(vals.values()), "")
    return f"{title}|{row.get('link') or ''}"


def assign_keys(rows, title_column=""):
    """Give every row a stable key. Rows that share a title/link (e.g. a grouped
    first column) fall back to a hash of their full contents so they stay distinct."""
    ids = [row_identity(r, title_column) for r in rows]
    counts = {i: ids.count(i) for i in ids}
    for row, ident in zip(rows, ids):
        row["key"] = ident if counts[ident] == 1 else f"{ident}#{content_hash(row)}"


KEY_VERSION = 3  # bump when the way rows are identified changes


def pick_row(rows, state, source, title_column="", name="feed"):
    """Random row that hasn't been posted yet; starts over once all are used.
    Rows added to the page join the current cycle; removed rows are forgotten."""
    if str(state.get("source", "")).split("#")[0] != source:  # different page: start over
        for k in ("posted", "known", "last_key", "cycle"):
            state.pop(k, None)
        state["key_version"] = KEY_VERSION
    state["source"] = source
    assign_keys(rows, title_column)
    current = {r["key"] for r in rows}
    posted = set(state.get("posted", []))

    version = state.get("key_version", 1)
    if version == 1:  # state written by the very first version (content hashes)
        old_to_new = {content_hash(r): r["key"] for r in rows}
        posted = {old_to_new[k] for k in posted if k in old_to_new}
        state["last_key"] = old_to_new.get(state.get("last_key"))
    elif version == 2:  # keys made before links came only from the title cell
        by_title = {}
        for k in current:
            by_title.setdefault(k.split("|", 1)[0], []).append(k)

        def remap(old):
            if old in current:
                return old
            same_title = by_title.get(str(old).split("|", 1)[0], [])
            return same_title[0] if len(same_title) == 1 else None

        posted = {m for m in (remap(k) for k in posted) if m}
        state["last_key"] = remap(state.get("last_key"))
    if version != KEY_VERSION:
        state["known"] = sorted(current)
        state["key_version"] = KEY_VERSION

    known = set(state.get("known", current))
    if current - known:
        n = len(current - known)
        log(f"[{name}] {n} new entr{'y' if n == 1 else 'ies'} on the page since last check")
    if known - current:
        n = len(known - current)
        log(f"[{name}] {n} entr{'y' if n == 1 else 'ies'} no longer on the page")
    state["known"] = sorted(current)

    posted &= current
    candidates = [r for r in rows if r["key"] not in posted]
    if not candidates:
        log(f"[{name}] All {len(rows)} entries have been posted - starting a new cycle")
        posted.clear()
        state["cycle"] = state.get("cycle", 1) + 1
        candidates = [r for r in rows if r["key"] != state.get("last_key")] or rows
    choice = random.choice(candidates)
    posted.add(choice["key"])
    state["posted"] = sorted(posted)
    state["last_key"] = choice["key"]
    return choice, len(current - posted)


# ---------------------------------------------------------------- posting
def post_feed(feed, slots=None):
    """Fetch the page, pick an entry and post it to every webhook.
    `slots` are the scheduled slots this post covers (None = a manual post).
    Returns a summary dict; raises if nothing could be posted."""
    name = feed["name"]
    with feed_lock(feed["id"]):
        state = load_state(feed["id"])
        try:
            base, page_title, html = wiki.fetch_page_html(feed["wiki_page"])
            _, rows = wiki.extract_rows(html, base, feed.get("tables", "0"), feed.get("title_column", ""))
            row, left = pick_row(rows, state, feed["wiki_page"], feed.get("title_column", ""), name)
            ok, failed = send_to_all(feed["webhooks"], build_payload(row, page_title, feed))
            for f in failed:
                log(f"[{name}] Post failed for {f}")
            if not ok:
                raise RuntimeError("no webhook accepted the post" + (f" ({failed[0]})" if failed else ""))
        except Exception as e:
            fresh = load_state(feed["id"])  # don't save a half-updated pick
            fresh["last_error"] = {"at": now().isoformat(), "message": str(e)[:500]}
            save_state(feed["id"], fresh)
            raise

        title = row_title(row, feed.get("title_column", ""))
        if slots:
            state["fired"] = _prune_fired(set(state.get("fired", [])) | set(slots), now())
        state["last_post"] = {"at": now().isoformat(), "title": title, "link": row.get("link"),
                              "sent": ok, "channels": len(feed["webhooks"]),
                              "manual": not slots, "failures": failed}
        if failed:  # some channels got it, some didn't - keep the problem visible
            state["last_error"] = {"at": now().isoformat(), "message": "; ".join(failed)[:500]}
        else:
            state.pop("last_error", None)
        state["left"], state["total"] = left, len(rows)
        save_state(feed["id"], state)
        channels = f" to {ok} of {len(feed['webhooks'])} channels" if len(feed["webhooks"]) > 1 else ""
        log(f"[{name}] Posted{channels}: {title!r} (cycle {state.get('cycle', 1)}: {left} of {len(rows)} entries left)")
        return {"title": title, "link": row.get("link"), "sent": ok,
                "channels": len(feed["webhooks"]), "left": left, "total": len(rows),
                "failures": failed}


def scheduler_tick(at=None):
    at = at or now()
    for feed in load_config()["feeds"]:
        if not feed.get("enabled", True):
            continue
        slots = due_slots(feed, load_state(feed["id"]), at)
        if not slots or time.time() < _retry_at.get(feed["id"], 0):
            continue
        try:
            post_feed(feed, slots)
            _retry_at.pop(feed["id"], None)
        except Exception as e:
            log(f"[{feed['name']}] Post failed: {e} - retrying in {RETRY_DELAY_SECONDS // 60} min")
            _retry_at[feed["id"]] = time.time() + RETRY_DELAY_SECONDS


def scheduler_loop():
    while True:
        try:
            scheduler_tick()
        except Exception as e:  # never let the scheduler thread die
            log(f"Scheduler error: {e}")
        time.sleep(CHECK_EVERY_SECONDS)


# ---------------------------------------------------------------- feed changes
def save_feed(feed, is_new):
    """Store a validated feed. New/edited/resumed feeds start from now."""
    with config_lock:
        cfg = load_config()
        old = next((f for f in cfg["feeds"] if f["id"] == feed["id"]), None)
        if old is None and not is_new:
            raise KeyError(feed["id"])
        if old is not None:
            cfg["feeds"] = [feed if f["id"] == feed["id"] else f for f in cfg["feeds"]]
        else:
            cfg["feeds"].append(feed)
        save_config(cfg)
    with feed_lock(feed["id"]):
        state = load_state(feed["id"])
        if old is None or old.get("schedules") != feed["schedules"] or not old.get("enabled", True):
            mark_passed_slots(feed, state)
        save_state(feed["id"], state)
    _retry_at.pop(feed["id"], None)
    return feed


def set_enabled(feed_id, enabled):
    feed = get_feed(feed_id)
    if not feed:
        raise KeyError(feed_id)
    was = feed.get("enabled", True)
    feed["enabled"] = enabled
    with config_lock:
        cfg = load_config()
        cfg["feeds"] = [feed if f["id"] == feed_id else f for f in cfg["feeds"]]
        save_config(cfg)
    if enabled and not was:
        with feed_lock(feed_id):
            state = load_state(feed_id)
            mark_passed_slots(feed, state)
            save_state(feed_id, state)
    log(f"[{feed['name']}] {'Resumed' if enabled else 'Paused'}")
    return feed


def delete_feed(feed_id):
    with config_lock:
        cfg = load_config()
        feed = next((f for f in cfg["feeds"] if f["id"] == feed_id), None)
        if not feed:
            raise KeyError(feed_id)
        cfg["feeds"] = [f for f in cfg["feeds"] if f["id"] != feed_id]
        save_config(cfg)
    try:
        state_path(feed_id).unlink()
    except FileNotFoundError:
        pass
    log(f"[{feed['name']}] Deleted")


def feed_status(feed):
    state = load_state(feed["id"])
    nxt = next_run(feed) if feed.get("enabled", True) else None
    return {
        "next_run": nxt.isoformat() if nxt else None,
        "schedule_text": describe_schedule(feed),
        "last_post": state.get("last_post"),
        "last_error": state.get("last_error"),
        "cycle": state.get("cycle", 1),
        "left": state.get("left"),
        "total": state.get("total"),
        "retrying": time.time() < _retry_at.get(feed["id"], 0),
    }


# ---------------------------------------------------------------- first run
def import_from_env():
    """First start of version 2: turn the old container variables (and the old
    /data/state.json progress) into the first feed, so nothing is lost."""
    if CONFIG_FILE.exists():
        return
    cfg = {"feeds": []}
    page = os.environ.get("WIKI_PAGE", "").strip()
    hooks = [u for u in re.split(r"[\s,;]+", os.environ.get("DISCORD_WEBHOOK_URL", "")) if u]
    if page and hooks:
        try:
            color = "#%06x" % int(os.environ.get("EMBED_COLOR", "3447003") or 3447003)
        except ValueError:
            color = "#3498db"
        feed, errors = validate_feed({
            "name": "Daily wiki",
            "wiki_page": page,
            "tables": os.environ.get("TABLE_INDEX", "0"),
            "webhooks": hooks,
            "schedules": [{"days": list(range(7)), "times": [os.environ.get("POST_TIME", "09:00")]}],
            "color": color,
            "title_column": os.environ.get("TITLE_COLUMN", ""),
            "columns": [c for c in os.environ.get("COLUMNS", "").split(",")],
            "message_prefix": os.environ.get("MESSAGE_PREFIX", ""),
        })
        if errors:
            log(f"Couldn't import the container settings as a feed: {errors}")
        else:
            cfg["feeds"].append(feed)
            old_state_file = DATA_DIR / "state.json"
            state = {}
            if old_state_file.exists():
                try:
                    state = json.loads(old_state_file.read_text())
                except json.JSONDecodeError:
                    state = {}
                old_state_file.rename(DATA_DIR / "state.json.v1-backup")
            # Today's post already went out (or there's no history): start from now
            # instead of catching up. If it was missed today, v1 would have caught up too.
            if not state or state.get("last_post_date") == now().date().isoformat():
                mark_passed_slots(feed, state)
            state.pop("last_post_date", None)
            save_state(feed["id"], state)
            log(f"Imported your container settings as the feed '{feed['name']}'. "
                "From now on, manage feeds in the web panel - the old variables are ignored.")
    save_config(cfg)
