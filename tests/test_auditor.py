import json
import tempfile
import unittest
from pathlib import Path

from auditor import InstantlyClient, audit_campaign, run


def campaign(**overrides):
    value = {
        "id": "campaign-1",
        "name": "Campaign",
        "status": 1,
        "daily_limit": 25,
        "campaign_schedule": {
            "schedules": [
                {
                    "timing": {"from": "09:00", "to": "17:00"},
                    "days": {
                        "0": True,
                        "1": True,
                        "2": True,
                        "3": True,
                        "4": True,
                        "5": False,
                        "6": False,
                    },
                }
            ]
        },
        "text_only": True,
        "insert_unsubscribe_header": True,
        "stop_on_auto_reply": True,
        "open_tracking": False,
        "email_list": ["sender@example.com"],
        "sequences": [
            {
                "steps": [
                    {"delay": 0, "delay_unit": "days"},
                    {"delay": 3, "delay_unit": "days"},
                    {"delay": 5, "delay_unit": "days"},
                    {"delay": 7, "delay_unit": "days"},
                ]
            }
        ],
    }
    value.update(overrides)
    return value


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class AuditorTests(unittest.TestCase):
    def test_compliant_campaign_passes(self):
        result = audit_campaign(
            campaign(), {"emails_sent_count": 1000, "bounced_count": 10}
        )
        self.assertTrue(result.passed)

    def test_critical_drift_is_detected(self):
        value = campaign(
            daily_limit=201,
            insert_unsubscribe_header=False,
            email_list=[],
        )
        result = audit_campaign(
            value, {"emails_sent_count": 500, "bounced_count": 120}
        )
        rules = {issue.rule for issue in result.issues}
        self.assertTrue(result.has_critical)
        self.assertTrue({"daily_limit", "unsubscribe_header", "bounces", "no_senders"} <= rules)

    def test_missing_analytics_fails_closed(self):
        result = audit_campaign(campaign(), None)
        self.assertTrue(result.has_critical)
        self.assertIn("audit_data", {issue.rule for issue in result.issues})

    def test_campaign_pagination(self):
        client = InstantlyClient("test-key")
        responses = iter(
            [
                {"items": [{"id": "1"}], "next_starting_after": "1"},
                {"items": [{"id": "2"}], "next_starting_after": None},
            ]
        )
        calls = []

        def get(url, params=None, timeout=None):
            calls.append((url, params, timeout))
            return FakeResponse(next(responses))

        client.session.get = get
        self.assertEqual([row["id"] for row in client.list_campaigns()], ["1", "2"])
        self.assertEqual(calls[1][1]["starting_after"], "1")

    def test_fixture_cli_writes_json_and_returns_critical(self):
        payload = {
            "campaigns": [campaign()],
            "analytics": [
                {"campaign_id": "campaign-1", "emails_sent_count": 10, "bounced_count": 2}
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "fixture.json"
            report = Path(directory) / "report.json"
            fixture.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(run(["--fixture", str(fixture), "--json", str(report)]), 1)
            self.assertTrue(report.exists())


if __name__ == "__main__":
    unittest.main()
