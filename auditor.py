#!/usr/bin/env python3
"""Audit Instantly API v2 campaigns against a configurable sending policy."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import requests


RULES = {
    "max_daily_limit_per_campaign": 25,
    "allowed_send_days": [0, 1, 2, 3, 4],
    "earliest_send_time": "08:00",
    "latest_send_time": "18:00",
    "require_text_only": True,
    "require_unsubscribe_header": True,
    "require_auto_reply_stop": True,
    "require_open_tracking_off": True,
    "expected_step_gaps_days": [3, 5, 7],
    "max_bounce_rate": 0.03,
    "max_bounces_absolute": 100,
}

STATUS_LABELS = {
    -99: "account-suspended",
    -2: "bounce-protect",
    -1: "accounts-unhealthy",
    0: "draft",
    1: "active",
    2: "paused",
    3: "completed",
    4: "running-subsequences",
}


@dataclass
class Issue:
    severity: str
    rule: str
    detail: str


@dataclass
class CampaignAudit:
    campaign_id: str
    name: str
    status: str
    issues: list[Issue] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.issues

    @property
    def has_critical(self) -> bool:
        return any(issue.severity == "critical" for issue in self.issues)


class InstantlyClient:
    """Small Instantly API v2 client with pagination and bounded timeouts."""

    def __init__(self, api_key: str, base_url: str = "https://api.instantly.ai"):
        if not api_key:
            raise ValueError("INSTANTLY_API_KEY is not set")
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(
            {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        )

    def list_campaigns(self) -> list[dict[str, Any]]:
        campaigns: list[dict[str, Any]] = []
        starting_after: str | None = None
        while True:
            params: dict[str, Any] = {"limit": 100}
            if starting_after:
                params["starting_after"] = starting_after
            response = self.session.get(
                f"{self.base_url}/api/v2/campaigns", params=params, timeout=30
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise ValueError("Unexpected campaign-list response shape")
            campaigns.extend(payload["items"])
            starting_after = payload.get("next_starting_after")
            if not starting_after:
                return campaigns

    def campaign_analytics(self) -> list[dict[str, Any]]:
        response = self.session.get(
            f"{self.base_url}/api/v2/campaigns/analytics", timeout=30
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("Unexpected campaign-analytics response shape")
        return payload


def audit_campaign(
    campaign: dict[str, Any],
    analytics: dict[str, Any] | None = None,
    rules: dict[str, Any] = RULES,
) -> CampaignAudit:
    """Audit one official Instantly API v2 campaign object."""
    status_value = campaign.get("status")
    audit = CampaignAudit(
        campaign_id=str(campaign.get("id", "?")),
        name=str(campaign.get("name", "<unnamed>")),
        status=STATUS_LABELS.get(status_value, str(status_value or "unknown")),
    )

    def flag(severity: str, rule: str, detail: str) -> None:
        audit.issues.append(Issue(severity, rule, detail))

    daily_limit = campaign.get("daily_limit")
    if daily_limit is None:
        flag("critical", "audit_data", "daily_limit is missing from the API response")
    elif daily_limit > rules["max_daily_limit_per_campaign"]:
        flag(
            "critical",
            "daily_limit",
            f"daily limit {daily_limit} > max {rules['max_daily_limit_per_campaign']}",
        )

    _audit_schedule(campaign.get("campaign_schedule"), rules, flag)

    _require_boolean(
        campaign,
        "text_only",
        expected=True,
        severity="warning",
        rule="text_only",
        failure="HTML sending enabled; policy requires plain text",
        flag=flag,
        enabled=rules["require_text_only"],
    )
    _require_boolean(
        campaign,
        "insert_unsubscribe_header",
        expected=True,
        severity="critical",
        rule="unsubscribe_header",
        failure="list-unsubscribe header is disabled",
        flag=flag,
        enabled=rules["require_unsubscribe_header"],
    )
    _require_boolean(
        campaign,
        "stop_on_auto_reply",
        expected=True,
        severity="warning",
        rule="auto_reply_stop",
        failure="sequence does not stop on auto-reply",
        flag=flag,
        enabled=rules["require_auto_reply_stop"],
    )
    _require_boolean(
        campaign,
        "open_tracking",
        expected=False,
        severity="warning",
        rule="open_tracking",
        failure="open tracking is enabled",
        flag=flag,
        enabled=rules["require_open_tracking_off"],
    )

    gaps = _step_gaps(campaign.get("sequences"))
    if gaps is None:
        flag("warning", "audit_data", "sequence cadence could not be read")
    elif gaps and gaps != rules["expected_step_gaps_days"][: len(gaps)]:
        flag(
            "warning",
            "cadence",
            f"step gaps {gaps} differ from expected "
            f"{rules['expected_step_gaps_days'][:len(gaps)]}",
        )

    if analytics is None:
        flag("critical", "audit_data", "campaign analytics are unavailable")
    else:
        sent = analytics.get("emails_sent_count")
        bounces = analytics.get("bounced_count")
        if not isinstance(sent, (int, float)) or not isinstance(bounces, (int, float)):
            flag("critical", "audit_data", "bounce analytics are incomplete")
        elif bounces >= rules["max_bounces_absolute"]:
            flag(
                "critical",
                "bounces",
                f"{bounces:g} bounces (>= {rules['max_bounces_absolute']}); pause and investigate",
            )
        elif sent > 0 and bounces / sent > rules["max_bounce_rate"]:
            flag(
                "critical",
                "bounce_rate",
                f"bounce rate {bounces / sent:.1%} > {rules['max_bounce_rate']:.0%}",
            )

    senders = campaign.get("email_list")
    if not isinstance(senders, list):
        flag("critical", "audit_data", "email_list is missing from the API response")
    elif status_value == 1 and not senders:
        flag("critical", "no_senders", "active campaign has 0 connected senders")

    return audit


def _require_boolean(
    data: dict[str, Any],
    key: str,
    *,
    expected: bool,
    severity: str,
    rule: str,
    failure: str,
    flag: Any,
    enabled: bool,
) -> None:
    if not enabled:
        return
    if key not in data or data[key] is None:
        flag("critical", "audit_data", f"{key} is missing from the API response")
    elif data[key] is not expected:
        flag(severity, rule, failure)


def _audit_schedule(schedule: Any, rules: dict[str, Any], flag: Any) -> None:
    schedules = schedule.get("schedules") if isinstance(schedule, dict) else None
    if not isinstance(schedules, list) or not schedules:
        flag("critical", "audit_data", "campaign schedule is missing or empty")
        return
    allowed_days = {str(day) for day in rules["allowed_send_days"]}
    for item in schedules:
        timing = item.get("timing", {}) if isinstance(item, dict) else {}
        days = item.get("days", {}) if isinstance(item, dict) else {}
        start = timing.get("from")
        end = timing.get("to")
        active_days = {str(day) for day, enabled in days.items() if enabled}
        if not start or not end or not active_days:
            flag("critical", "audit_data", "schedule timing or active days are incomplete")
            continue
        if not active_days.issubset(allowed_days):
            flag("critical", "schedule", "sending is enabled outside allowed business days")
        if start < rules["earliest_send_time"] or end > rules["latest_send_time"]:
            flag(
                "critical",
                "schedule",
                f"sending window {start}-{end} is outside "
                f"{rules['earliest_send_time']}-{rules['latest_send_time']}",
            )


def _step_gaps(sequences: Any) -> list[int] | None:
    if not isinstance(sequences, list) or not sequences:
        return None
    steps = sequences[0].get("steps") if isinstance(sequences[0], dict) else None
    if not isinstance(steps, list):
        return None
    gaps: list[int] = []
    for step in steps[1:]:
        if not isinstance(step, dict):
            return None
        unit = step.get("delay_unit", "days")
        delay = step.get("delay")
        if unit != "days" or not isinstance(delay, int):
            return None
        gaps.append(delay)
    return gaps


def print_report(audits: list[CampaignAudit]) -> None:
    total = len(audits)
    passed = sum(audit.passed for audit in audits)
    critical = sum(audit.has_critical for audit in audits)
    print("\nINSTANTLY DELIVERABILITY AUDIT")
    print("=" * 40)
    print(f"Campaigns audited : {total}")
    print(f"Passing           : {passed}")
    print(f"With issues       : {total - passed}")
    print(f"With CRITICAL     : {critical}")
    print("=" * 40)
    for audit in audits:
        if audit.passed:
            continue
        print(f"\n[{audit.status}] {audit.name}  (id={audit.campaign_id})")
        for issue in sorted(audit.issues, key=lambda value: value.severity != "critical"):
            mark = "!!" if issue.severity == "critical" else "-"
            print(f"   {mark} {issue.severity:8} {issue.rule}: {issue.detail}")


def _load_fixture(path: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Fixture must be an object with campaigns and analytics arrays")
    campaigns = payload.get("campaigns")
    analytics = payload.get("analytics")
    if not isinstance(campaigns, list) or not isinstance(analytics, list):
        raise ValueError("Fixture must contain campaigns and analytics arrays")
    return campaigns, analytics


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit Instantly API v2 campaigns for deliverability"
    )
    parser.add_argument("--json", metavar="PATH", help="write a JSON report")
    parser.add_argument("--fixture", metavar="PATH", help="audit an offline fixture")
    parser.add_argument("--base-url", default="https://api.instantly.ai")
    args = parser.parse_args(argv)

    try:
        if args.fixture:
            campaigns, analytics_rows = _load_fixture(args.fixture)
        else:
            client = InstantlyClient(os.environ.get("INSTANTLY_API_KEY", ""), args.base_url)
            campaigns = client.list_campaigns()
            analytics_rows = client.campaign_analytics()
        analytics_by_id = {
            str(row.get("campaign_id")): row for row in analytics_rows if row.get("campaign_id")
        }
        audits = [
            audit_campaign(campaign, analytics_by_id.get(str(campaign.get("id"))))
            for campaign in campaigns
        ]
    except (OSError, ValueError, json.JSONDecodeError, requests.RequestException) as exc:
        print(f"Audit failed: {exc}", file=sys.stderr)
        return 2

    print_report(audits)
    if args.json:
        Path(args.json).write_text(
            json.dumps([asdict(audit) for audit in audits], indent=2),
            encoding="utf-8",
        )
        print(f"\nJSON report written to {args.json}")
    return 1 if any(audit.has_critical for audit in audits) else 0


if __name__ == "__main__":
    raise SystemExit(run())
