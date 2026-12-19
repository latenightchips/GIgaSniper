# GigaSniper v2 — GitHub Actions + Discord

Personal notification-only monitor for GIGACOMPUTER.cz. Matches Lenovo ThinkPad X280, 16 GB RAM, in stock, VAT-inclusive price ≤ 4,000 CZK. It never logs in or purchases anything.

## Why v2?

The live search at https://www.gigacomputer.cz/hledani/?q=ThinkPad%20X280 renders its results with JavaScript. A raw HTML-only scraper may see an empty shell. This version uses Playwright and Chrome and checks the rendered results. The browser inspection on 2026-12-18 showed no products for this exact query; the shorter X280 query was auto-corrected to an unrelated result. A real, currently available X280 card has not yet been validated. Unit test cards are synthetic.

The script checks robots.txt before every shop visit, refuses disallowed access, and does not bypass access restrictions or rate limits. It halts on 401/403 or disallow, backs off for 429, and fails on unrecognized results or pagination. Confirm the shop permits this kind of monitoring before enabling the schedule.

## GitHub setup

1. Create a separate **GigaSniper** repository, not MarketScaner. Choose Public for the free standard GitHub-hosted runner; code, logs, and non-secret state are publicly visible.
2. Upload the contents of this folder (including hidden .github directory), not the ZIP itself. Git push from Ubuntu is also fine.
3. On Discord, create a private channel; edit its Integrations → Webhooks → New Webhook. Copy the webhook URL. **Do not share it in chat or commit it.**
4. In GitHub, Settings → Secrets and variables → Actions → New repository secret, name it `DISCORD_WEBHOOK`, and paste its value. Never put it in a repository file.
5. In Actions → GigaSniper → Run workflow, select `check`. Confirm the log reports recognizable rendered results and no unexpected errors. This mode sends nothing and never saves state.
6. Run again with `test-alert` and confirm Discord receives the test message.
7. Run with `monitor` once; view the job logs and confirm expected behavior. On a matching listing, this sends a notification and commits only state.json.
8. Only after these checks, create an Actions **repository variable** called `MONITOR_ENABLED` with value `true`. Remove it or change to `false` to stop scheduled checks. Manual workflows remain available.

The staged schedule is every five minutes (UTC minute 02, 07, …, 57). Scheduled jobs run only if the repository is public AND MONITOR_ENABLED is true. Manual jobs still work for testing in a private repository. GitHub may delay scheduled runs, so alerts are not guaranteed within five minutes. The standard hosted Ubuntu runner is free for public repositories; code and job logs are visible to everyone. Never commit your webhook, other secrets, or private information. The search target and deduplication state are intentionally public. If you ever make the repository private, scheduled jobs are skipped to avoid unexpectedly consuming paid minutes. Adjust both the cron and the `--interval` value together if changing cadence.

The workflow uses repository-scoped `contents: write` to commit deduplication state. It runs only on the default branch and has a concurrency group; it does not run on pull requests. A locked/protected default branch or missing write access can prevent state persistence. First successful alerts and subsequent matching-price drops/restocks may alert again if state could not be pushed. Review workflow failures. A 403/robots denial sets blocked=true in state.json; do not reset until the cause is resolved and access is permitted.

## Local Ubuntu dry run

Requires Python 3 and installed Google Chrome (the script uses Playwright's chrome channel).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
.venv/bin/python gigasniper.py --mode check
```

To test Discord locally without storing the secret in shell history:

```bash
read -rsp 'Discord webhook URL: ' DISCORD_WEBHOOK; echo
export DISCORD_WEBHOOK
.venv/bin/python gigasniper.py --mode test-alert
unset DISCORD_WEBHOOK
```

The local version is one-shot. The GitHub workflow is what runs independently while Ubuntu is off.

## Verification status

- 16 unit tests passed (synthetic card data, filter boundary, invalid results, deduplication, failure state, dry run and HTTP refusals).
- GitHub workflow YAML parsed and opt-in gate verified.
- Live browser inspection confirmed search URL, JavaScript-rendered results container, card layout for an unrelated product, and exact X280 search returning no products.
- GitHub runner, shop robots policy, real X280 card, and Discord delivery still need the end-to-end checks above. No webhook or account credentials are present in this package.
