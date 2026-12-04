"""Post one random row from a Wikipedia table to a Discord channel each day.

Configuration is all environment variables (see README.md).
Run `python bot.py --now` to post one entry immediately (handy for testing).
"""

import hashlib
import json
import os
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------- config
# One or more webhook URLs, separated by commas, spaces or new lines
WEBHOOK_URLS = list(dict.fromkeys(
    u for u in re.split(r"[\s,;]+", os.environ.get("DISCORD_WEBHOOK_URL", "")) if u))
WIKI_PAGE = os.environ.get("WIKI_PAGE", "").strip()
TABLE_INDEX = os.environ.get("TABLE_INDEX", "0").strip() or "0"  # "0", "0-25", "0,2,5" or "all"
POST_TIME = os.environ.get("POST_TIME", "09:00").strip()
TZ = ZoneInfo(os.environ.get("TZ", "UTC"))
TITLE_COLUMN = os.environ.get("TITLE_COLUMN", "").strip()
COLUMNS = [c.strip() for c in os.environ.get("COLUMNS", "").split(",") if c.strip()]
MESSAGE_PREFIX = os.environ.get("MESSAGE_PREFIX", "").strip()
EMBED_COLOR = int(os.environ.get("EMBED_COLOR", "3447003"))  # Discord blue
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
POST_ON_START = os.environ.get("POST_ON_START", "true").strip().lower() in ("1", "true", "yes", "on")
STATE_FILE = DATA_DIR / "state.json"

USER_AGENT = "discord-daily-wiki/1.0 (self-hosted Discord bot)"
CHECK_EVERY_SECONDS = 30
RETRY_DELAY_SECONDS = 600


def log(msg):
    print(f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S %Z}] {msg}", flush=True)


# ---------------------------------------------------------------- wikipedia
def resolve_page(page):
    """Accept a wiki page URL (Wikipedia, Fandom, any MediaWiki site) or a bare
    Wikipedia title. Returns (site_base, title)."""
    if not page.startswith("http"):
        return "https://en.wikipedia.org", page
    u = urlparse(page)
    host = u.netloc.replace(".m.wikipedia.org", ".wikipedia.org")  # mobile links
    title = ""
    if "/wiki/" in u.path:
        title = u.path.split("/wiki/", 1)[1]
    else:  # e.g. /w/index.php?title=Some_Page
        title = dict(p.split("=", 1) for p in u.query.split("&") if "=" in p).get("title", "")
        if not title:  # other layouts, e.g. /title/Some_Page or /Some_Page
            parts = [p for p in u.path.split("/") if p]
            title = "/".join(parts[1:]) if len(parts) > 1 else (parts[0] if parts else "")
    title = unquote(title).replace("_", " ").strip()
    if not title:
        raise ValueError(f"Couldn't find a page title in {page!r}")
    return f"{u.scheme}://{host}", title


def fetch_page_html(page):
    base, title = resolve_page(page)
    params = {"action": "parse", "page": title, "prop": "text",
              "format": "json", "formatversion": "2", "redirects": "1"}
    last_err = None
    # Wikipedia keeps its API at /w/api.php; Fandom and many others use /api.php
    for api in (f"{base}/w/api.php", f"{base}/api.php"):
        try:
            r = requests.get(api, params=params, headers={"User-Agent": USER_AGENT}, timeout=30)
            if r.status_code == 404:
                last_err = f"{api} returned 404"
                continue
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            last_err = f"{api}: {e}"
            continue
        if "error" in data:
            raise RuntimeError(f"Wiki API error: {data['error'].get('info')}")
        text = data["parse"]["text"]
        if isinstance(text, dict):  # older MediaWiki versions
            text = text.get("*", "")
        return base, data["parse"]["title"], text
    raise RuntimeError(f"Couldn't reach a MediaWiki API for {page!r} ({last_err})")


# Data tables on Wikipedia use "wikitable"; Fandom uses "article-table"/"fandom-table".
DATA_TABLE_SELECTOR = "table.wikitable, table.article-table, table.fandom-table, table.sortable"
SKIP_TABLE_CLASSES = {"infobox", "navbox", "metadata", "ambox", "mbox", "sidebar", "vertical-navbox", "toc"}


def find_tables(soup):
    tables = soup.select(DATA_TABLE_SELECTOR)
    if tables:
        return tables
    # Fallback for wikis that don't tag their tables: any non-layout table with a header row
    return [t for t in soup.find_all("table")
            if not SKIP_TABLE_CLASSES & set(t.get("class", []))
            and t.find("th") and len(t.find_all("tr")) > 2
            and not t.find_parent("table")]


def clean_cell(cell):
    """Visible text of a cell, without footnote markers or hidden sort keys."""
    for junk in cell.select("sup.reference, style, .sortkey, .reference, [style*='display:none']"):
        junk.decompose()
    text = cell.get_text(" ", strip=True)
    text = re.sub(r"\[\s*(\d+|[a-z]|citation needed|note \d+)\s*\]", "", text)
    text = re.sub(r"\s+([,.;:)%])", r"\1", text)
    text = re.sub(r"([(])\s+", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def table_to_grid(table):
    """Expand rowspan/colspan into a rectangular grid of (cell_tag, is_header)."""
    grid, pending = [], {}  # pending[(row, col)] = cell carried down by rowspan
    rows = table.find_all("tr")
    for r, tr in enumerate(rows):
        row, c = [], 0
        cells = tr.find_all(["th", "td"], recursive=False)
        it = iter(cells)
        while True:
            if (r, c) in pending:
                row.append(pending.pop((r, c)))
                c += 1
                continue
            cell = next(it, None)
            if cell is None:
                break
            span_c = int(re.sub(r"\D", "", cell.get("colspan", "1")) or 1)
            span_r = int(re.sub(r"\D", "", cell.get("rowspan", "1")) or 1)
            entry = (cell, cell.name == "th")
            for dc in range(span_c):
                row.append(entry)
                for dr in range(1, span_r):
                    pending[(r + dr, c + dc)] = entry
            c += span_c
        # leftover rowspans past the last real cell
        while (r, c) in pending:
            row.append(pending.pop((r, c)))
            c += 1
        grid.append(row)
    return grid


def select_tables(spec, count):
    """Turn a TABLE_INDEX value like "3", "0-25", "0,2,5" or "all" into table numbers."""
    spec = spec.strip().lower()
    if spec == "all":
        return list(range(count))
    picked = []
    for part in re.split(r"\s*,\s*", spec):
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part) or re.fullmatch(r"(\d+)", part)
        if not m:
            raise RuntimeError(f"TABLE_INDEX={spec!r} isn't valid - use a number, a range like 0-25, "
                               "a list like 0,2,5, or all")
        lo = int(m.group(1))
        hi = int(m.group(2)) if m.lastindex == 2 else lo
        if hi >= count:
            raise RuntimeError(f"TABLE_INDEX={spec!r} asks for table {hi} but the page only has "
                               f"{count} data table(s) (numbered 0-{count - 1}) - run `python bot.py --list`")
        picked += [i for i in range(min(lo, hi), max(lo, hi) + 1) if i not in picked]
    return picked


def extract_rows(html, base_url, table_spec):
    """Rows from every selected table, pooled together. Each row remembers its
    own table's column headers. Returns (headers of the first table, rows)."""
    soup = BeautifulSoup(html, "html.parser")
    tables = find_tables(soup)
    if not tables:
        raise RuntimeError("No data tables found on that page")
    indexes = select_tables(str(table_spec), len(tables))
    all_rows, first_headers, problems = [], None, []
    for i in indexes:
        try:
            headers, rows = parse_table(tables[i], base_url)
        except RuntimeError as e:
            if len(indexes) == 1:
                raise
            problems.append(f"table {i}: {e}")
            continue
        first_headers = first_headers or headers
        all_rows += rows
    if problems:
        log(f"Skipped {len(problems)} table(s) with no readable rows ({'; '.join(problems)[:300]})")
    if not all_rows:
        raise RuntimeError("None of the selected tables had readable rows")
    return first_headers, all_rows


def parse_table(table, base_url):
    grid = table_to_grid(table)

    # Header = last all-<th> row before the data starts (handles 2-row headers)
    headers, data_start = None, 0
    for i, row in enumerate(grid):
        if row and all(is_th for _, is_th in row):
            headers, data_start = [clean_cell(cell.__copy__()) for cell, _ in row], i + 1
        elif headers is not None:
            break
    if headers is None:
        headers = [f"Column {i + 1}" for i in range(max(len(r) for r in grid))]
    headers = [h or f"Column {i + 1}" for i, h in enumerate(headers)]

    rows = []
    for row in grid[data_start:]:
        if not any(not is_th for _, is_th in row):
            continue  # a sub-header row in the middle of the table
        values, link, image = {}, None, None
        for i, (cell, _) in enumerate(row):
            name = headers[i] if i < len(headers) else f"Column {i + 1}"
            if name in values:
                continue
            if link is None:
                a = cell.find("a", href=re.compile(r"^/wiki/[^:]+$"))
                if a and (not TITLE_COLUMN or name == TITLE_COLUMN):
                    link = base_url + a["href"]
            if image is None:
                img = cell.find("img")
                if img and img.get("src") and int(img.get("width", "0") or 0) >= 40:
                    src = img["src"]
                    image = "https:" + src if src.startswith("//") else src
            values[name] = clean_cell(cell.__copy__())
        if any(values.values()):
            rows.append({"values": values, "link": link, "image": image, "headers": headers})
    if not rows:
        raise RuntimeError("Table was found but no data rows could be read from it")
    return headers, rows


def content_hash(row):
    return hashlib.sha1(json.dumps(row["values"], sort_keys=True).encode()).hexdigest()[:16]


def row_identity(row):
    """What makes a row 'the same entry' even after its other cells are edited:
    its title cell plus the article it links to."""
    vals = row["values"]
    title = vals.get(TITLE_COLUMN) if TITLE_COLUMN in vals else next(iter(vals.values()), "")
    return f"{title}|{row['link'] or ''}"


def assign_keys(rows):
    """Give every row a stable key. Rows that share a title/link (e.g. a grouped
    first column) fall back to a hash of their full contents so they stay distinct."""
    ids = [row_identity(r) for r in rows]
    counts = {i: ids.count(i) for i in ids}
    for row, ident in zip(rows, ids):
        row["key"] = ident if counts[ident] == 1 else f"{ident}#{content_hash(row)}"


# ---------------------------------------------------------------- state
def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_FILE)


def pick_row(rows, state):
    """Random row that hasn't been posted yet; starts over once all are used.
    Rows added to the page since last time join the current cycle; rows that
    were removed are forgotten."""
    source = WIKI_PAGE
    if str(state.get("source", "")).split("#")[0] != source:  # older versions stored "page#table"
        state.clear()
        state["key_version"] = 2
    state["source"] = source
    assign_keys(rows)
    current = {r["key"] for r in rows}
    posted = set(state.get("posted", []))

    if state.get("key_version") != 2:  # state written by the first version (content hashes)
        old_to_new = {content_hash(r): r["key"] for r in rows}
        posted = {old_to_new[k] for k in posted if k in old_to_new}
        state["known"] = sorted(current)
        state["key_version"] = 2

    known = set(state.get("known", current))
    added = current - known
    if added:
        log(f"{len(added)} new entr{'y' if len(added) == 1 else 'ies'} on the page since last check")
    removed = known - current
    if removed:
        log(f"{len(removed)} entr{'y' if len(removed) == 1 else 'ies'} no longer on the page")
    state["known"] = sorted(current)

    posted &= current  # forget rows that disappeared from the table
    candidates = [r for r in rows if r["key"] not in posted]
    if not candidates:
        log(f"All {len(rows)} entries have been posted - starting a new cycle")
        posted.clear()
        state["cycle"] = state.get("cycle", 1) + 1
        candidates = [r for r in rows if r["key"] != state.get("last_key")] or rows
    choice = random.choice(candidates)
    posted.add(choice["key"])
    state["posted"] = sorted(posted)
    state["last_key"] = choice["key"]
    return choice, len(current - posted)


# ---------------------------------------------------------------- discord
def trunc(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


def build_payload(headers, row, page_title, page_url):
    vals = row["values"]
    headers = row.get("headers") or headers
    title_col = TITLE_COLUMN if TITLE_COLUMN in vals else headers[0]
    shown = COLUMNS or headers
    embed = {
        "title": trunc(vals.get(title_col) or "(untitled)", 256),
        "color": EMBED_COLOR,
        "fields": [
            {"name": trunc(h, 256), "value": trunc(vals[h], 1024), "inline": len(vals[h]) < 40}
            for h in shown if h != title_col and vals.get(h)
        ][:25],
        "footer": {"text": trunc(f"From Wikipedia: {page_title}", 2048)},
    }
    if row["link"]:
        embed["url"] = row["link"]
    if row["image"]:
        embed["thumbnail"] = {"url": row["image"]}
    payload = {"embeds": [embed]}
    if MESSAGE_PREFIX:
        payload["content"] = trunc(MESSAGE_PREFIX, 2000)
    return payload


def send_to_webhook(url, payload):
    for _ in range(5):
        r = requests.post(url, json=payload, timeout=30)
        if r.status_code == 429:
            wait = float(r.json().get("retry_after", 5))
            log(f"Discord rate limited us, waiting {wait}s")
            time.sleep(wait)
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Discord returned {r.status_code}: {r.text[:300]}")
        return
    raise RuntimeError("Discord kept rate limiting; giving up for now")


def webhook_label(i):
    return "Webhook" if len(WEBHOOK_URLS) == 1 else f"Webhook {i + 1}"


def send_to_discord(payload):
    """Send to every webhook. Succeeds if at least one channel got the post;
    channels that already got it aren't retried, so nobody sees a duplicate."""
    ok, failed = 0, []
    for i, url in enumerate(WEBHOOK_URLS):
        try:
            send_to_webhook(url, payload)
            ok += 1
        except (requests.RequestException, RuntimeError) as e:
            failed.append(f"{webhook_label(i)}: {e}")
    for f in failed:
        log(f"Post failed for {f}")
    if not ok:
        raise RuntimeError("no webhook accepted the post")
    return ok


# ---------------------------------------------------------------- main
def check_webhooks():
    """Log which channel each webhook posts to, or why it doesn't work."""
    for i, url in enumerate(WEBHOOK_URLS):
        label = webhook_label(i)
        try:
            r = requests.get(url, timeout=30)
        except requests.RequestException as e:
            log(f"{label} check: couldn't reach Discord ({e})")
            continue
        if r.status_code == 200:
            d = r.json()
            log(f"{label} OK: posting as {d.get('name')!r} to channel ID {d.get('channel_id')}")
        elif r.status_code in (401, 404):
            log(f"{label} check FAILED: Discord doesn't recognise this URL - it was mistyped "
                "or the webhook was deleted. Copy it again from Server Settings > Integrations > Webhooks.")
        else:
            log(f"{label} check: Discord returned {r.status_code}: {r.text[:200]}")


def post_once(counts_as_daily=True):
    base, page_title, html = fetch_page_html(WIKI_PAGE)
    headers, rows = extract_rows(html, base, TABLE_INDEX)
    state = load_state()
    row, left = pick_row(rows, state)
    page_url = f"{base}/wiki/{page_title.replace(' ', '_')}"
    sent_to = send_to_discord(build_payload(headers, row, page_title, page_url))
    if counts_as_daily:
        state["last_post_date"] = datetime.now(TZ).date().isoformat()
    save_state(state)
    first = row["values"].get(TITLE_COLUMN) or next(iter(row["values"].values()))
    channels = f" to {sent_to} of {len(WEBHOOK_URLS)} channels" if len(WEBHOOK_URLS) > 1 else ""
    log(f"Posted{channels}: {first!r} (cycle {state.get('cycle', 1)}: {left} of {len(rows)} entries left)")


def list_tables():
    """Print every data table on WIKI_PAGE so you can pick a TABLE_INDEX."""
    base, page_title, html = fetch_page_html(WIKI_PAGE)
    tables = find_tables(BeautifulSoup(html, "html.parser"))
    print(f"{page_title}: {len(tables)} data table(s)\n")
    header_sets, total = [], 0
    for i, t in enumerate(tables):
        cap = t.find("caption")
        heading = t.find_previous(["h2", "h3", "h4"])
        try:
            headers, rows = parse_table(t, base)
            sample = next(iter(rows[0]["values"].values()), "")
            desc = f"{len(rows)} rows | columns: {', '.join(headers)}\n      e.g. {sample!r}"
            header_sets.append((tuple(headers), len(rows)))
            total += len(rows)
        except RuntimeError as e:
            desc = f"(unreadable: {e})"
            header_sets.append((None, 0))
        where = clean_cell(cap.__copy__()) if cap else (clean_cell(heading.__copy__()) if heading else "")
        print(f"TABLE_INDEX={i}  {where}\n      {desc}\n")

    # Suggest ranges for runs of tables with the same columns (e.g. one table per letter)
    runs, start = [], 0
    for i in range(1, len(header_sets) + 1):
        if i == len(header_sets) or header_sets[i][0] != header_sets[start][0]:
            if header_sets[start][0] and i - start > 1:
                runs.append((start, i - 1, sum(n for _, n in header_sets[start:i])))
            start = i
    if runs or len(tables) > 1:
        print("Suggestions:")
        for lo, hi, n in runs:
            print(f"  TABLE_INDEX={lo}-{hi}   tables {lo} to {hi} have the same columns ({n} rows together)")
        if len(tables) > 1:
            print(f"  TABLE_INDEX=all    every table on the page ({total} rows together)")
        print("  You can also list tables, e.g. TABLE_INDEX=0,2,5")


def main():
    if not WIKI_PAGE:
        sys.exit("WIKI_PAGE must be set")
    if "--list" in sys.argv:
        list_tables()
        return
    if not WEBHOOK_URLS:
        sys.exit("DISCORD_WEBHOOK_URL must be set")
    try:
        hour, minute = (int(x) for x in POST_TIME.split(":"))
    except ValueError:
        sys.exit(f"POST_TIME must look like HH:MM, got {POST_TIME!r}")

    if "--now" in sys.argv:
        post_once(counts_as_daily=False)
        return

    log(f"Started. Posting daily at {POST_TIME} {TZ.key} from {WIKI_PAGE} (table {TABLE_INDEX})")
    check_webhooks()
    if POST_ON_START:
        log("POST_ON_START is on - posting one entry now (the scheduled daily post still happens)")
        try:
            post_once(counts_as_daily=False)
        except Exception as e:
            log(f"Startup post failed: {e}")
    next_attempt = 0.0
    while True:
        now = datetime.now(TZ)
        due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        already = load_state().get("last_post_date") == now.date().isoformat()
        if now >= due and not already and time.time() >= next_attempt:
            try:
                post_once()
            except Exception as e:  # keep the container alive; retry later today
                log(f"Post failed: {e} - retrying in {RETRY_DELAY_SECONDS // 60} min")
                next_attempt = time.time() + RETRY_DELAY_SECONDS
        time.sleep(CHECK_EVERY_SECONDS)


if __name__ == "__main__":
    main()
