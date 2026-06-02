# Instantly Deliverability Auditor

A command-line tool that audits cold-email campaigns in [Instantly](https://instantly.ai) against a deliverability standard and reports every campaign that drifts from it — before bad settings quietly burn your sender reputation.

Built after manually QA-ing ~25 live campaigns and finding the same failure modes over and over: per-campaign daily limits set far too high, 24/7 sending windows, missing unsubscribe headers, open-tracking left on, and campaigns running with a high bounce count that should have been paused.

## What it checks

| Check | Default rule |
|---|---|
| Per-campaign daily limit | ≤ 25 |
| Sending window | business hours only (no 24/7) |
| Plain-text sending | required |
| List-unsubscribe header | required |
| Stop-on-auto-reply | required |
| Open tracking | must be off |
| Sequence cadence | step gaps of 3 / 5 / 7 days |
| Bounce health | < 3% rate, hard stop at 100 bounces |
| Active campaign senders | must have ≥ 1 connected sender |

All thresholds live in the `RULES` dict at the top of `auditor.py` — edit them to match your own sending policy.

## Usage

```bash
export INSTANTLY_API_KEY=...          # never hard-code this
pip install -r requirements.txt
python auditor.py                     # prints an audit report
python auditor.py --json report.json  # also writes a machine-readable report
```

The process exits non-zero if any campaign has a **critical** issue, so it drops straight into a cron job or CI step that alerts you when something needs attention.

## Example output

```
INSTANTLY DELIVERABILITY AUDIT
========================================
Campaigns audited : 25
Passing           : 22
With issues       : 3
With CRITICAL     : 1
========================================

[active] AI SDR  (id=...)
   ‼ critical daily_limit: daily limit 201 > max 25
   ‼ critical bounces: 720 bounces (>= 100); pause and investigate
   • warning  open_tracking: open tracking on; hurts deliverability
```

## Design notes

- **The rules engine is the product.** The HTTP client is deliberately thin and isolated in `InstantlyClient` so the audit logic stays readable and testable without a network.
- **Defensive parsing.** Campaign fields are read with `.get()` and fallbacks so a minor API shape change degrades gracefully instead of crashing.
- **Verify the API surface.** The endpoint paths and field names in `InstantlyClient` are kept in one place and should be confirmed against the current Instantly API docs before running — they are not guaranteed-correct API syntax.

## Files

- `auditor.py` — the tool (rules engine, audit logic, reporter, thin API client).
- `requirements.txt` — just `requests`.
- `.env.example` — the one variable you need.
