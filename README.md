# Flip Finder (stage 1)

Watches **Facebook Marketplace**, **Gumtree** and **eBay** for washing machines, tumble dryers and washer dryers near your home postcode (`HOME_POSTCODE` in `.env`). It rejects anything broken, untested or not a whole machine, prices the rest from your seed table, subtracts diesel (real road distance), cleaning and fees, and alerts you only when the profit clears your threshold.

It never logs in to anything and never messages anyone. You send the messages.

Facebook Marketplace, Preloved and Freegle come in stage 2. The code is built so they plug in as extra sources.

## How a listing is checked (cheapest checks first)

1. Already seen? Skip.
2. Over max price? Reject.
3. Fault words, parts/accessories, integrated, trade seller, "sold as seen" with no working claim? Reject.
4. Find the location, get the real road route. Over `max_drive_minutes`? Reject.
5. Could it hit the profit threshold even at the **best** seed price? If not, reject (saves paying for AI).
6. eBay only: fetch the full description and re-check the fault words.
7. Claude reads the title, description and first 2 photos. Faulty, not a machine, or integrated: reject. Unknown condition: only allowed at £15 or under.
8. Resale from the seed table (type × brand tier, ×0.85 if 8+ years old, ×1.1 if 9kg+), then profit after diesel, cleaning and fees.
9. Profit ≥ £40 + £1 per mile beyond 10 miles? Alert. Auctions: alert with the maximum bid that still leaves that profit.

Every working machine the AI sees is also saved as a "comp", ready for stage 3's real local pricing.

## Setup on your laptop (for dry-run)

1. Install Python 3.12 from python.org (tick "Add python.exe to PATH").
2. In this folder:
   ```powershell
   python -m venv .venv
   ```
   ```powershell
   .venv\Scripts\pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` and fill in the keys (see "Accounts" below).
4. Fill in `vehicle_mpg`, `diesel_price_per_litre` and `seed_resale_prices` in `config.yaml`.
5. Check everything:
   ```powershell
   .venv\Scripts\python -m flipfinder check
   ```

## Trying it

See the filters and maths on 12 made-up listings, with no keys and no cost (uses example numbers, a keyword stand-in for the AI, and straight-line distances):
```powershell
.venv\Scripts\python -m flipfinder --config tests\fixtures\config.replay.yaml replay tests\fixtures\sample_listings.json --offline
```

One real pass of eBay and Gumtree, printing alerts and every rejection with its reason:
```powershell
.venv\Scripts\python -m flipfinder run --dry-run --once --show-rejects
```

Keep running on schedule, still only printing:
```powershell
.venv\Scripts\python -m flipfinder run --dry-run
```

See the last 50 listings and why each was kept or rejected:
```powershell
.venv\Scripts\python -m flipfinder recent
```

Dry runs use their own database (`flipfinder-dryrun.db`), so anything seen while testing will still alert when you go live.

Tests:
```powershell
.venv\Scripts\python -m pytest -q
```

## Accounts (in this order)

| # | What | Where | Goes in `.env` as |
|---|------|-------|-------------------|
| 1 | OpenRouteService token (free) | openrouteservice.org → sign up → Dashboard → Tokens | `ORS_API_KEY` |
| 2 | eBay production keyset (free) | developer.ebay.com → Application Keysets → Production. For "Marketplace Account Deletion" choose **opt out / exempted** (this tool stores no eBay user data). Then set `ebay: enabled: true` in config.yaml. | `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET` |
| 3 | Telegram bot (free, when going live) | Message @BotFather → `/newbot` → copy the token. Send your new bot "hi", then run `python -m flipfinder telegram-chat-id`. | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` |
| – | Claude API key (optional, paid) | Only if you turn on `ai.enabled`. console.anthropic.com → API Keys, plus credit. | `ANTHROPIC_API_KEY` |

## Going live

```powershell
.venv\Scripts\python -m flipfinder run
```

Telegram commands: `/pause`, `/resume`, `/threshold 50`, `/threshold`, `/bought 12 45`, `/status`, `/help`.
Alerts found during quiet hours (23:00–07:00) are held and sent at 07:00 unless profit is £80+.

## Costs: free by default

- **Gumtree**: free. Reads Gumtree's public search pages directly (washing machines and tumble dryers near your postcode, newest first), 2 pages every 10 minutes, plus one ad page for each listing that passes the cheap checks. No login. If Gumtree changes its page layout, the log says "Gumtree page layout changed" and that source needs a small fix; the rest keeps running.
- **eBay**: free (official API, about 860 calls/day, inside eBay's 5,000/day limit).
- **Checks**: free rules by default (`ai.enabled: false`): fault words, parts/wanted ads, integrated, trade sellers, and whether the seller says it works.
- **Optional Claude check** (`ai.enabled: true`): also reads the text and photos, catching things like a caveat buried in the description. Only listings that pass every free check reach it, so it's a fraction of a penny each; needs `ANTHROPIC_API_KEY` with credit. `budget.monthly_cap_gbp` caps it.
- **Routing** (OpenRouteService) and **Telegram**: free.

## Where it runs: GitHub (free, laptop can be off)

It runs on GitHub's free scheduled computers every 10 minutes (`.github/workflows/flipfinder.yml`). The repo is public, which gives unlimited free run time; nothing private is in the code. Each run answers any Telegram commands sent since the last one, scans, alerts, and saves its memory (seen listings, /pause, /threshold) for the next run. A keep-alive step makes a tiny commit every ~50 days so GitHub doesn't pause the schedule.

- Keys and your home postcode live in the repo's **Settings → Secrets and variables → Actions** (never in the code).
- After changing `config.yaml` or the code here, upload it: `git add -A`, `git commit -m "..."`, `git push`.
- Run it now: `gh workflow run flipfinder.yml`. See recent runs: `gh run list`.
- When eBay approves your keys: add `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` as secrets, set `ebay: enabled: true`, and push.

## Hosting on your own Linux server (alternative)

```bash
sudo useradd --system --create-home --home-dir /opt/flipfinder flipfinder
sudo -u flipfinder git clone <this folder> /opt/flipfinder    # or copy it with scp/rsync
cd /opt/flipfinder
sudo -u flipfinder python3 -m venv .venv
sudo -u flipfinder .venv/bin/pip install -r requirements.txt
sudo -u flipfinder cp .env.example .env && sudo -u flipfinder nano .env && sudo chmod 600 .env
sudo -u flipfinder .venv/bin/python -m flipfinder check
sudo cp deploy/flipfinder.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now flipfinder
journalctl -u flipfinder -f
```
It runs as its own user and restarts itself if it crashes or the server reboots.
