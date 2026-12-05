"""Building the Discord embed and sending it to webhooks."""

import time

import requests

from common import log


def trunc(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


def color_to_int(color):
    """'#fec857' -> 16697431. Falls back to Discord blue."""
    try:
        return int(str(color).lstrip("#"), 16)
    except ValueError:
        return 3447003


def row_title(row, title_column=""):
    vals = row["values"]
    if title_column and vals.get(title_column):
        return vals[title_column]
    headers = row.get("headers") or list(vals)
    return vals.get(headers[0]) or next(iter(vals.values()), "")


def build_payload(row, page_title, feed):
    vals = row["values"]
    headers = row.get("headers") or list(vals)
    title_col = feed.get("title_column") if feed.get("title_column") in vals else headers[0]
    shown = [c for c in feed.get("columns") or [] if c in vals] or headers
    embed = {
        "title": trunc(vals.get(title_col) or "(untitled)", 256),
        "color": color_to_int(feed.get("color", "#3498db")),
        "fields": [
            {"name": trunc(h, 256), "value": trunc(vals[h], 1024), "inline": len(vals[h]) < 40}
            for h in shown if h != title_col and vals.get(h)
        ][:25],
        "footer": {"text": trunc(f"From Wikipedia: {page_title}", 2048)},
    }
    if row.get("link"):
        embed["url"] = row["link"]
    if row.get("image"):
        embed["thumbnail"] = {"url": row["image"]}
    payload = {"embeds": [embed]}
    if feed.get("message_prefix"):
        payload["content"] = trunc(feed["message_prefix"], 2000)
    return payload


def send_to_webhook(url, payload):
    for _ in range(5):
        r = requests.post(url, json=payload, timeout=30)
        if r.status_code == 429:
            try:
                wait = float(r.json().get("retry_after", 5))
            except ValueError:
                wait = 5
            log(f"Discord rate limited us, waiting {wait}s")
            time.sleep(min(wait, 60))
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Discord returned {r.status_code}: {r.text[:300]}")
        return
    raise RuntimeError("Discord kept rate limiting; giving up for now")


def webhook_label(i, count):
    return "Webhook" if count == 1 else f"Webhook {i + 1}"


def send_to_all(urls, payload):
    """Send to every webhook. Returns (number that succeeded, list of failure
    messages). Channels that got the post are never retried, so nobody sees a
    duplicate; the caller only retries when every channel failed."""
    ok, failed = 0, []
    for i, url in enumerate(urls):
        try:
            send_to_webhook(url, payload)
            ok += 1
        except (requests.RequestException, RuntimeError) as e:
            failed.append(f"{webhook_label(i, len(urls))}: {e}")
    return ok, failed


def check_webhook(url):
    """Ask Discord which channel a webhook posts to, without posting anything."""
    try:
        r = requests.get(url, timeout=30)
    except requests.RequestException as e:
        return {"ok": False, "error": f"Couldn't reach Discord ({e.__class__.__name__})"}
    if r.status_code == 200:
        try:
            d = r.json()
        except ValueError:
            return {"ok": False, "error": "That URL answered, but not like a Discord webhook"}
        return {"ok": True, "name": d.get("name"), "channel_id": d.get("channel_id"),
                "guild_id": d.get("guild_id")}
    if r.status_code in (401, 404):
        return {"ok": False, "error": "Discord doesn't recognise this webhook - it was mistyped or deleted"}
    return {"ok": False, "error": f"Discord returned {r.status_code}"}
