import unittest
from unittest.mock import AsyncMock, patch
from ohme import OhmeApiClient

RULE = {"id": "session-rule", "targetPercent": 100.0, "ruleNameDisplay": "DISPLAY_NOTHING"}
NEXT_RULE = {"id": "next-rule", "targetPercent": 100.0, "ruleNameDisplay": "DISPLAY_NOTHING"}


class TestSetTarget(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = OhmeApiClient("test@example.com", "password")
        self.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 1300}}
        self.client._last_rule = dict(RULE)
        self.client._next_session = dict(NEXT_RULE)

    async def _set(self, settings, **kwargs):
        calls = []

        async def fake(method, url, data=None, skip_json=False):
            calls.append((method, url, data))
            return settings if url == "/v1/users/me/settings" else {}

        with patch.object(self.client, "_make_request", AsyncMock(side_effect=fake)):
            self.assertTrue(await self.client.async_set_target(**kwargs))
        return calls[-1]

    async def test_not_editable_patches_session_only(self):
        method, url, data = await self._set({"chargeRuleConfigType": "NONE"}, target_percent=20)
        self.assertEqual(method, "PATCH")
        self.assertEqual(
            url,
            "/v2/users/me/charge-rules/session-rule?persist=false&recalculateSession=true",
        )
        self.assertEqual(data, {"targetPercent": 20})

    async def test_editable_persists(self):
        _, url, _ = await self._set({"chargeRuleConfigType": "CHARGE_RULES_SETTABLE"}, target_percent=80)
        self.assertEqual(
            url,
            "/v2/users/me/charge-rules/session-rule?persist=true&recalculateSession=true",
        )

    async def test_mandatory_override_persists(self):
        _, url, _ = await self._set(
            {"chargeRuleConfigType": "NONE", "chargeRuleConfigTypeOverride": "CHARGE_RULES_MANDATORY"},
            target_percent=80,
        )
        self.assertIn("persist=true", url)

    async def test_routine_rule_not_persisted(self):
        self.client._last_rule["ruleNameDisplay"] = "DISPLAY_ROUTINE_NAME"
        _, url, _ = await self._set({"chargeRuleConfigType": "CHARGE_RULES_SETTABLE"}, target_percent=80)
        self.assertIn("persist=false&recalculateSession=true", url)

    async def test_unplugged_persisted_rule_not_recalculated(self):
        self.client._charge_session = {"mode": "DISCONNECTED"}
        self.client._last_rule = {"id": None}
        _, url, _ = await self._set({"chargeRuleConfigType": "CHARGE_RULES_SETTABLE"}, target_percent=80)
        self.assertEqual(
            url,
            "/v2/users/me/charge-rules/next-rule?persist=true&recalculateSession=false",
        )
