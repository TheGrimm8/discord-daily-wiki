# discord-daily-wiki

Once a day, picks a random row from a table on a Wikipedia page and posts it to a Discord channel as an embed. It cycles through every row before repeating any.

## 1. Create a Discord webhook

In your server: **Server Settings → Integrations → Webhooks → New Webhook**. Pick the channel, give it a name and avatar if you like, then **Copy Webhook URL**. Treat that URL like a password, because anyone who has it can post to the channel.

## 2. Install on Unraid

The image is built automatically by GitHub Actions every time this repo changes, and published at `ghcr.io/thegrimm8/discord-daily-wiki:latest`.

**Option A: template (easiest)**

1. Open a terminal on Unraid (the `>_` icon at the top right) and download the template into Unraid's user templates folder:
   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/my-discord-daily-wiki.xml https://raw.githubusercontent.com/TheGrimm8/discord-daily-wiki/main/unraid-template.xml
   ```
2. Go to **Docker → Add Container**. Pick **discord-daily-wiki** from the **Template** dropdown (under **User templates**).
3. Paste your webhook URL, set the wiki page, time and timezone, then click **Apply**.

**Option B: no template**

Go to **Docker → Add Container**, set **Repository** to `ghcr.io/thegrimm8/discord-daily-wiki:latest`, add a path mapping from container `/data` to `/mnt/user/appdata/discord-daily-wiki`, and add a variable for each setting in the table below.

**Option C: Docker Compose Manager plugin**

Use the included `docker-compose.yml` after filling in your settings.

**Updates:** push a change to this repo, wait for the Actions build to finish (a couple of minutes), then click **Check for Updates** on the Docker tab and apply the update.

## 3. Pick the table and test it

List every table on your page with its `TABLE_INDEX`, its section heading, its columns and a sample row. If several tables share the same columns (a list split into A, B, C… sections, for example), it suggests the range that covers them all:

```bash
docker exec discord-daily-wiki python bot.py --list
```

Set `TABLE_INDEX` to the one you want and restart the container. Then post one entry right away to test, without waiting for the scheduled time:

```bash
docker exec discord-daily-wiki python bot.py --now
```

## Settings

| Variable | Required | Example | Notes |
|---|---|---|---|
| `DISCORD_WEBHOOK_URL` | yes | `https://discord.com/api/webhooks/…` | From step 1. To post in several channels (or servers), make a webhook in each and list the URLs separated by commas. Every channel gets the same entry |
| `WIKI_PAGE` | yes | `https://en.wikipedia.org/wiki/List_of_largest_lakes_of_the_world` | Any Wikipedia page (any language, desktop or mobile link), a Fandom page, or a page on another MediaWiki-based wiki. A bare title means English Wikipedia |
| `TABLE_INDEX` | no | `0` | Which data table(s) to use: `0` is the first, `1` the second, and so on. A range like `0-25` or a list like `0,2,5` pools several tables into one list (useful for pages split into A, B, C… sections), and `all` uses every table. Infoboxes and navigation boxes aren't counted. Use `--list` (below) to see them and get a suggestion |
| `POST_TIME` | no | `09:00` | 24-hour clock. Default `09:00` |
| `TZ` | no | `America/Chicago` | Timezone name. Default `UTC` |
| `TITLE_COLUMN` | no | `Name` | The column used as the embed's title (must match the header text). Default is the first column |
| `COLUMNS` | no | `Name,Area,Countries` | Show only these columns. Default is all of them |
| `MESSAGE_PREFIX` | no | `Lake of the day:` | Text shown above the embed |
| `POST_ON_START` | no | `true` | Post one entry every time the container starts, on top of the daily post. Default `true`. Set to `false` once you've seen it work, so restarts and updates don't post extra entries |
| `EMBED_COLOR` | no | `15105570` | Embed colour as a decimal number |

## Behavior

- If the container was off at the scheduled time, it posts as soon as it comes back up that day. It never posts twice on the same day.
- If Wikipedia or Discord is down, it retries every 10 minutes.
- With several webhooks, if some channels get the post and others fail, the failures are logged but not retried, so channels that already got it never see a duplicate. It retries only if every channel failed.
- It goes through every row once, in random order, then starts a new cycle. The first post of a new cycle is never a repeat of the previous day's.
- The page is downloaded fresh before every post, so changes on the wiki are picked up automatically:
  - **New rows** join the current cycle and the logs say how many appeared.
  - **Edited rows** (for example an updated number) keep their place. A row is recognised by its title and the article it links to, so an edit doesn't make it post again early.
  - **Removed rows** are dropped from the cycle.
- Progress is saved in `/data/state.json`. Delete that file to reset the cycle. Changing `WIKI_PAGE` resets it automatically. Changing `TABLE_INDEX` doesn't: entries already posted stay posted.
- If a row has an image (a flag, a photo and so on), it's shown as the embed thumbnail. Clicking the title opens the linked Wikipedia article.
- Check the logs with `docker logs discord-daily-wiki`, or use the container's log icon in Unraid.
