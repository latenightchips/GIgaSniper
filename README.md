# GigaSniper v3 — GitHub Actions + Discord

Personal notification-only monitor for GIGACOMPUTER.cz. Matches Lenovo ThinkPad X280, 16 GB RAM, in stock, VAT-inclusive price ≤ 4,000 CZK. It never logs in or purchases anything.

## Sitemap-based monitoring

The original search URL is disallowed by Gigacomputer's robots.txt. This implementation never requests that URL. It uses only the explicitly advertised sitemap at https://www.gigacomputer.cz/export/sitemap/ and canonical, individually permitted product detail pages. A diagnostic on 2026-12-19 loaded 2,232 sitemap entries, including 1,608 unique canonical product URLs, and found zero X280 URLs. The sitemap may not refresh immediately, so this is not guaranteed real-time inventory coverage.

Every scan checks robots.txt, verifies that the sitemap is still advertised and permitted, bounds the number and size of requests, waits between requests, refuses redirects, and stops on crawl restrictions and access denial. It backs off for rate limiting. Bounded coverage failures and ambiguous product data fail closed without modifying alert state. Product price, name, SKU, RAM and warehouse stock are parsed from the primary product detail content, not suggested variants. The positive X280 fixture is synthetic until a real listing is available.

A change to the monitor code triggers a public-repository validation job that sends no alerts; when no X280 exists, it parses one permitted representative ThinkPad page. The five-minute monitor still requires manual activation.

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

Requires Python 3; no browser or third-party packages are needed.

```bash
python3 -m venv .venv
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

- 29 offline unit tests passed, including sitemap format and origin restrictions, target matching, product identity, unaffected alert deduplication, and refusal behavior.
- Sitemap and a representative ThinkPad product page were fetched successfully by the separate GitHub diagnostic. No X280 product currently appeared in the sitemap.
- Validation of live primary-product parsing is performed on the next code push. Real matching X280 parsing and Discord delivery still need confirmation. No secrets are committed.
