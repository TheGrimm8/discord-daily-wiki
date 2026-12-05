# discord-daily-wiki

Posts random rows from wiki tables (Wikipedia, Fandom and other MediaWiki wikis) to Discord channels on a schedule. Everything is managed from a small web panel:

- **Feeds:** each feed is one wiki list with its own Discord channels, schedule and look. Run as many as you like.
- **Table picker:** paste a page link to see its tables with sample rows, then tick the ones to use. It also spots lists split into A, B, C… sections.
- **Custom schedules:** for example weekdays at 08:30 and 18:00, plus weekends at 12:00.
- **Buttons** to post now, test webhooks, and pause or resume a feed.

Every row gets posted once, in random order, before any repeats. Rows added to the wiki later join the current round.

## 1. Create a Discord webhook

In your server: **Server Settings → Integrations → Webhooks → New Webhook**. Pick the channel, then **Copy Webhook URL**. Make one webhook per channel you want to post in. Treat these URLs like passwords: anyone who has one can post in that channel.

## 2. Install on Unraid

The image is built automatically by GitHub Actions and published at `ghcr.io/thegrimm8/discord-daily-wiki:latest`.

**New install, using the template:**

1. Open the Unraid terminal (the `>_` icon at the top right) and download the template:
   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/my-discord-daily-wiki.xml https://raw.githubusercontent.com/TheGrimm8/discord-daily-wiki/main/unraid-template.xml
   ```
2. Go to **Docker → Add Container** and pick **discord-daily-wiki** from the **Template** dropdown, under **User templates**.
3. Set a **Web panel password** and your **Timezone** (e.g. `America/Los_Angeles`), then click **Apply**.

**Without the template:** go to **Docker → Add Container** and set:
- **Repository:** `ghcr.io/thegrimm8/discord-daily-wiki:latest`
- **Port:** container `8080` → host `8765` (or any free port)
- **Path:** container `/data` → host `/mnt/user/appdata/discord-daily-wiki`
- **Variables:** `WEB_PASSWORD`, plus `TZ` (your timezone)

**Upgrading from version 1** (the settings-only version): don't download the template again. Unraid keeps your container settings in that same file, so downloading it would wipe them. Instead, click the container → **Edit**, then:
1. **Add another Path, Port, Variable… → Port:** container port `8080`, host port `8765`.
2. **Add another Path, Port, Variable… → Variable:** key `WEB_PASSWORD`, value of your choice.
3. Turn on **Advanced View** (top right) and set **WebUI** to `http://[IP]:[PORT:8080]/`.
4. Click **Apply**.

On its first start, version 2 turns your old settings (page, tables, webhooks, time, colour…) into a feed called "Daily wiki" and keeps its progress, so nothing repeats. After that, the old variables are ignored and the web panel is in charge. You can remove them from the container whenever you like.

## 3. Open the web panel

On the Docker tab, click the container icon → **WebUI**, or go to `http://<your-server>:8765`. Log in with your `WEB_PASSWORD`. If you didn't set one, the container log shows a generated password at startup.

## Container settings

| Variable | Default | Notes |
|---|---|---|
| `WEB_PASSWORD` | generated | Password for the web panel. Changing it logs everyone out |
| `TZ` | `UTC` | Timezone that schedule times use, e.g. `America/Los_Angeles`. Daylight saving is handled automatically |
| `WEB_PORT` | `8080` | Port the panel listens on inside the container. You normally only change the host side of the port mapping |
| `POST_ON_START` | `false` | If `true`, every active feed posts one entry when the container starts (an extra post, schedules aren't affected) |

Everything else (pages, tables, webhooks, schedules, colours) is set per feed in the web panel and saved in `/data/config.json`.

## How posting works

- **Schedules:** each time in a feed's schedule posts one entry. If the container was off at a scheduled time, it posts when it comes back up that day, once, even if it missed several times.
- **New or edited feeds:** a new feed, an edited schedule or a resumed feed starts from now. Times already passed today are skipped, so nothing posts by surprise.
- **Post now:** an extra post that doesn't affect the schedule.
- **Rounds:** every row is posted once in random order, then a new round starts. The first post of a new round is never the previous post again.
- **Wiki edits:** the page is read fresh before every post. New rows join the current round. Edited rows keep their place (a row is recognised by its title and the article it links to). Removed rows are dropped.
- **Several webhooks:** every channel gets the same entry. If some channels fail, the failures are shown on the feed but not retried, so channels that already got the post never see a duplicate. If every channel fails, the bot retries every 10 minutes.
- **Problems** (a broken webhook, a page that can't be read…) are shown in red on the feed card and in the container log.

## Console commands

Run these from the container's **Console** on the Docker tab:

```bash
python bot.py --list https://en.wikipedia.org/wiki/List_of_birds   # show a page's tables
python bot.py --now "Feed name"                                      # post one entry from a feed now
```

## Files in /data

- `config.json`: your feeds.
- `state/<feed id>.json`: each feed's progress. Delete one to restart that feed's round.
- `web_password.txt`: the generated panel password (only if `WEB_PASSWORD` isn't set).
- `secret_key`: signs login cookies. Delete it to log everyone out.
