"""Post random rows from wiki tables to Discord channels on a schedule.

Feeds are managed in the web panel (port 8080 in the container).
Console commands:
  python bot.py                     run the scheduler and the web panel
  python bot.py --list [URL]        show the tables on a page (default: first feed's page)
  python bot.py --now [FEED NAME]   post one entry right away (default: first feed)
"""

import sys
import threading

import feeds
import web
import wiki
from common import COMMIT, UPDATED, VERSION, WEB_PORT, env_flag, log


def _arg_after(flag):
    i = sys.argv.index(flag)
    return " ".join(sys.argv[i + 1:]).strip()


def _find_feed(name):
    all_feeds = feeds.load_config()["feeds"]
    if not all_feeds:
        sys.exit("There are no feeds yet - create one in the web panel first")
    if not name:
        return all_feeds[0]
    match = [f for f in all_feeds if f["name"].lower() == name.lower()] or \
            [f for f in all_feeds if name.lower() in f["name"].lower()]
    if not match:
        sys.exit(f"No feed called {name!r}. Feeds: {', '.join(f['name'] for f in all_feeds)}")
    return match[0]


def cli_list(page):
    if not page:
        page = _find_feed("")["wiki_page"]
    info = wiki.describe_tables(page)
    print(f"{info['title']}: {len(info['tables'])} data table(s)\n")
    for t in info["tables"]:
        desc = (f"{t['rows']} rows | columns: {', '.join(t['columns'])}\n      e.g. {t['sample'][0]!r}"
                if not t["error"] else f"(unreadable: {t['error']})")
        print(f"Table {t['index']}  {t['heading']}\n      {desc}\n")
    if info["groups"] or len(info["tables"]) > 1:
        print("Suggestions for the Tables setting:")
        for g in info["groups"]:
            print(f"  {g['from']}-{g['to']}   tables {g['from']} to {g['to']} have the same columns ({g['rows']} rows together)")
        if len(info["tables"]) > 1:
            print(f"  all    every table on the page ({info['total_rows']} rows together)")


def main():
    feeds.import_from_env()

    if "--list" in sys.argv:
        cli_list(_arg_after("--list"))
        return
    if "--now" in sys.argv:
        feeds.post_feed(_find_feed(_arg_after("--now")))
        return

    cfg = feeds.load_config()
    built = f", updated {UPDATED[:10]}, commit {COMMIT}" if UPDATED else ", local build"
    log(f"discord-daily-wiki v{VERSION}{built} - started with {len(cfg['feeds'])} feed(s)")
    for f in cfg["feeds"]:
        state = "paused" if not f.get("enabled", True) else feeds.describe_schedule(f)
        log(f"[{f['name']}] {state}")

    if env_flag("POST_ON_START"):
        log("POST_ON_START is on - posting one entry per active feed now (schedules are unaffected)")
        for f in cfg["feeds"]:
            if f.get("enabled", True):
                try:
                    feeds.post_feed(f)
                except Exception as e:
                    log(f"[{f['name']}] Startup post failed: {e}")

    threading.Thread(target=feeds.scheduler_loop, name="scheduler", daemon=True).start()
    web.serve(WEB_PORT)


if __name__ == "__main__":
    main()
