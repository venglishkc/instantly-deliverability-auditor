#!/usr/bin/env python3
"""
Instantly Deliverability Auditor
================================
Audits cold-email campaigns against a deliverability standard and reports
every campaign that drifts from it: daily send limits, sending window,
plain-text sending, unsubscribe headers, auto-reply handling, open-tracking,
step cadence spacing, and bounce-rate health.

The value here is the RULES engine and the audit logic, not the HTTP plumbing.
The Instantly API client below is intentionally thin and isolated so you can
point it at the current API.

IMPORTANT: Verify the endpoint paths and response field names in InstantlyClient
against the current Instantly API documentation before running. They are kept in
one place precisely so they are easy to confirm/adjust. Nothing here should be
treated as guaranteed-correct API syntax.

Usage:
    export INSTANTLY_API_KEY=...           # never hard-code this
    python auditor.py                      # audit + print report
    python auditor.py --json report.json   # also write machine-readable report
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field, asdict

import requests  # pip install requests


# --------------------------------------------------------------------------- #
# Deliverability standard — edit these to match your sending policy.
# --------------------------------------------------------------------------- #
RULES = {
    "max_daily_limit_per_campaign": 25,   # high per-campaign limits torch reputation
    "require_business_hours": True,        # no 24/7 sending
    "require_text_only": True,             # plain-text sends, no heavy HTML
    "require_unsubscribe_header": True,    # list-unsubscribe header present
    "require_auto_reply_stop": True,       # stop sequence on auto-reply
    "require_open_tracking_off": True,     # open-tracking pixels hurt deliverability
    "expected_step_gaps_days": [3, 5, 7],  # spacing between sequence steps
    "max_bounce_rate": 0.03,               # 3% — above this, pause and investigate
    "max_bounces_absolute": 100,           # hard stop regardless of rate
}


@dataclass
class Issue:
    severity: str          # "critical" | "warning"
    rule: str
    detail: str


@dataclass
class CampaignAudit:
    campaign_id: str
    name: str
    status: str
    issues: list = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.issues) == 0

    @property
    def has_critical(self) -> bool:
        return any(i.severity == "critical" for i in self.issues)


# --------------------------------------------------------------------------- #
# Thin API client — CONFIRM these paths/fields against current Instantly docs.
# --------------------------------------------------------------------------- #
class InstantlyClient:
    def __init__(self, api_key: str, base_url: str = "https://api.instantly.ai"):
        if not api_key:
            raise SystemExit("INSTANTLY_API_KEY is not set.")
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {api_key}"})

    def list_campaigns(self) -> list[dict]:
        # VERIFY endpoint + pagination shape against current API docs.
        resp = self.session.get(f"{self.base_url}/api/v2/campaigns", timeout=30)
        resp.raise_for_status()
        data = resp.json()
        return data.get("items", data if isinstance(data, list) else [])

    def get_campaign(self, campaign_id: str) -> dict:
        # VERIFY endpoint + field names against current API docs.
        resp = self.session.get(
            f"{self.base_url}/api/v2/campaigns/{campaign_id}", timeout=30
        )
        resp.raise_for_status()
        return resp.json()


# --------------------------------------------------------------------------- #
# Audit logic — this is the part that encodes the deliverability standard.
# --------------------------------------------------------------------------- #
def audit_campaign(c: dict, rules: dict = RULES) -> CampaignAudit:
    """Audit a single campaign dict against the rules. Field names here are
    defensive (.get with fallbacks) so they survive minor API shape changes."""
    audit = CampaignAudit(
        campaign_id=str(c.get("id", "?")),
        name=c.get("name", "<unnamed>"),
        status=c.get("status", "unknown"),
    )

    def flag(sev, rule, detail):
        audit.issues.append(Issue(sev, rule, detail))

    daily = c.get("daily_limit")
    if daily is not None and daily > rules["max_daily_limit_per_campaign"]:
        flag("critical", "daily_limit",
             f"daily limit {daily} > max {rules['max_daily_limit_per_campaign']}")

    if rules["require_business_hours"] and c.get("schedule_24_7", False):
        flag("critical", "schedule", "sending 24/7 instead of business hours")

    if rules["require_text_only"] and not c.get("text_only", False):
        flag("warning", "text_only", "HTML sending enabled; prefer plain text")

    if rules["require_unsubscribe_header"] and not c.get("unsubscribe_header", False):
        flag("critical", "unsubscribe_header", "missing list-unsubscribe header")

    if rules["require_auto_reply_stop"] and not c.get("stop_on_auto_reply", False):
        flag("warning", "auto_reply_stop", "does not stop sequence on auto-reply")

    if rules["require_open_tracking_off"] and c.get("open_tracking", False):
        flag("warning", "open_tracking", "open tracking on; hurts deliverability")

    # Cadence spacing between sequence steps.
    gaps = _step_gaps(c.get("sequence_steps", []))
    expected = rules["expected_step_gaps_days"]
    if gaps and gaps != expected[: len(gaps)]:
        flag("warning", "cadence",
             f"step gaps {gaps} differ from expected {expected[: len(gaps)]}")

    # Bounce health.
    sent = c.get("emails_sent", 0) or 0
    bounces = c.get("bounces", 0) or 0
    if bounces >= rules["max_bounces_absolute"]:
        flag("critical", "bounces",
             f"{bounces} bounces (>= {rules['max_bounces_absolute']}); pause and investigate")
    elif sent and (bounces / sent) > rules["max_bounce_rate"]:
        flag("critical", "bounce_rate",
             f"bounce rate {bounces/sent:.1%} > {rules['max_bounce_rate']:.0%}")

    if c.get("status") == "active" and c.get("sender_count", 1) == 0:
        flag("critical", "no_senders", "active campaign has 0 connected senders")

    return audit


def _step_gaps(steps: list[dict]) -> list[int]:
    """Return the day-gaps between consecutive sequence steps."""
    delays = [s.get("delay_days") for s in steps if s.get("delay_days") is not None]
    return delays[1:] if len(delays) > 1 else delays


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def print_report(audits: list[CampaignAudit]) -> None:
    total = len(audits)
    passed = sum(a.passed for a in audits)
    critical = [a for a in audits if a.has_critical]

    print("\nINSTANTLY DELIVERABILITY AUDIT")
    print("=" * 40)
    print(f"Campaigns audited : {total}")
    print(f"Passing           : {passed}")
    print(f"With issues       : {total - passed}")
    print(f"With CRITICAL     : {len(critical)}")
    print("=" * 40)

    for a in audits:
        if a.passed:
            continue
        print(f"\n[{a.status}] {a.name}  (id={a.campaign_id})")
        for i in sorted(a.issues, key=lambda x: x.severity != "critical"):
            mark = "‼" if i.severity == "critical" else "•"
            print(f"   {mark} {i.severity:8} {i.rule}: {i.detail}")

    if critical:
        print("\nRecommended: pause campaigns flagged CRITICAL on bounces/senders "
              "before they damage sender reputation further.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit Instantly campaigns for deliverability.")
    ap.add_argument("--json", metavar="PATH", help="write a JSON report to PATH")
    ap.add_argument("--base-url", default="https://api.instantly.ai",
                    help="API base URL (verify against current docs)")
    args = ap.parse_args()

    client = InstantlyClient(os.environ.get("INSTANTLY_API_KEY", ""), args.base_url)

    campaigns = client.list_campaigns()
    audits = [audit_campaign(client.get_campaign(c["id"])) for c in campaigns]

    print_report(audits)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump([asdict(a) for a in audits], f, indent=2, default=lambda o: o.__dict__)
        print(f"\nJSON report written to {args.json}")

    # Non-zero exit if any campaign has a critical issue — handy in CI/cron.
    return 1 if any(a.has_critical for a in audits) else 0


if __name__ == "__main__":
    sys.exit(main())
