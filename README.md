# Instantly Deliverability Auditor

A small Python command-line tool that turns an outbound sending policy into repeatable, fail-closed campaign checks. It reads the current Instantly API v2 campaign and analytics shapes, explains every violation, and exits non-zero when a critical issue is present.

![Offline audit fixture report](docs/audit-report.svg)

## Business problem

Campaign settings drift quietly: a daily limit changes, a weekend schedule is enabled, tracking is turned on, or an active campaign loses its sending accounts. Manual spot checks are difficult to repeat and easy to document inconsistently. This tool makes the policy explicit and produces both a human report and machine-readable JSON.

## Architecture and data flow

```text
Instantly API v2
  ├─ GET /api/v2/campaigns (paginated settings)
  └─ GET /api/v2/campaigns/analytics (send + bounce counts)
                  │
                  ▼
          deterministic rules engine
                  │
          ┌───────┴────────┐
          ▼                ▼
     terminal report    JSON report
          │
          └─ exit 0 pass / 1 critical / 2 execution failure
```

The API client is intentionally thin. `audit_campaign()` is a pure function that accepts one campaign plus its analytics, so the rules can be tested without a network or account.

## Checks

| Check | Default policy |
|---|---|
| Per-campaign daily limit | 25 or fewer |
| Sending schedule | weekdays, 08:00–18:00 |
| Plain-text sending | required |
| List-unsubscribe header | required |
| Stop on auto-reply | required |
| Open tracking | off |
| Sequence cadence | 3 / 5 / 7 day gaps |
| Bounce health | 3% maximum; hard stop at 100 bounces |
| Active campaign senders | at least one account in `email_list` |

Missing required API fields or analytics fail closed as `audit_data` issues instead of silently passing.

## Setup and usage

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# Reproducible offline demo; exits 1 because one fixture is intentionally unsafe.
python auditor.py --fixture examples/campaigns.json --json report.json

# Live read-only audit.
$env:INSTANTLY_API_KEY="your_v2_key_here"   # PowerShell
python auditor.py --json report.json
```

The API key needs read access for campaigns and campaign analytics. The tool never activates, pauses, or edits a campaign.

## Tests and failure handling

```bash
python -m unittest discover -s tests -v
```

The tests cover a passing campaign, multiple critical violations, missing analytics, multi-page API responses, and the offline CLI/JSON path. HTTP errors, invalid response shapes, malformed fixtures, and missing credentials exit with status `2` and a concise error on stderr.

## Verified case study

The included offline fixture proves the rule engine can distinguish one policy-compliant campaign from one campaign containing an excessive daily limit, an all-day/weekend schedule, missing unsubscribe protection, tracking, unsafe bounce volume, and zero senders. The repository does not claim a live deliverability lift or production incident reduction; those outcomes require account-level before/after evidence.

## Files

- `auditor.py` — API client, deterministic rules, reporting, and CLI.
- `examples/campaigns.json` — official-shape offline demo data.
- `tests/test_auditor.py` — standard-library unit tests.
- `.env.example` — credential name only; no key is committed.
