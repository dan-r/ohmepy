import unittest
from unittest.mock import AsyncMock, patch
from ohme import OhmeApiClient, ChargePriority


def account(integration=None):
    return {
        "cars": [],
        "userSettings": {"chargeSettings": [{"enabled": False}]},
        "chargeDevices": [
            {
                "id": "serial123",
                "modelCapabilities": {},
                "optionalSettings": {},
                "modelTypeDisplayName": "Ohme ePod",
                "firmwareVersionLabel": "1.0",
            }
        ],
        "tariff": {"dsrTariff": integration is not None},
        "smartElectricitySupplierIntegration": integration,
    }


IOG = {
    "id": "UK_OCTOPUS_ENERGY",
    "offPeakQuotaConfig": {
        "currentValue": "PRIORITISE_OFF_PEAK_COST",
        "durationS": 21600,
        "helpArticleUrl": "https://ohme-ev.com/support/prioritise-savings-or-your-target-with-intelligent-octopus-go/",
    },
}


class TestChargePriority(unittest.IsolatedAsyncioTestCase):
    async def _update(self, resp):
        client = OhmeApiClient("test@example.com", "password")
        with patch.object(client, "_make_request", AsyncMock(return_value=resp)):
            await client.async_update_device_info()
        return client

    async def test_reads_iog_priority(self):
        client = await self._update(account(IOG))
        self.assertTrue(client.is_capable("charge_priority"))
        self.assertIs(client.charge_priority, ChargePriority.OFF_PEAK_COST)
        self.assertEqual(client.off_peak_quota, 21600)

    async def test_not_available_without_integration(self):
        client = await self._update(account(None))
        self.assertFalse(client.is_capable("charge_priority"))
        self.assertIsNone(client.charge_priority)
        self.assertIsNone(client.off_peak_quota)

    async def test_not_available_without_quota_config(self):
        client = await self._update(account({"id": "UK_OCTOPUS_ENERGY", "offPeakQuotaConfig": None}))
        self.assertFalse(client.is_capable("charge_priority"))

    async def test_unknown_value_is_none(self):
        integration = {"offPeakQuotaConfig": {"currentValue": "SOMETHING_NEW", "durationS": 21600}}
        client = await self._update(account(integration))
        self.assertIsNone(client.charge_priority)
        self.assertFalse(client.is_capable("charge_priority"))

    async def test_set_priority(self):
        client = OhmeApiClient("test@example.com", "password")
        client.charge_priority = ChargePriority.OFF_PEAK_COST
        request = AsyncMock(return_value=True)
        with patch.object(client, "_make_request", request):
            self.assertTrue(await client.async_set_charge_priority(ChargePriority.CHARGE_TARGET))
        request.assert_awaited_once_with(
            "PUT", "/v2/users/me/settings/off-peak-quota-duration/PRIORITISE_CHARGE_TARGET"
        )
        self.assertIs(client.charge_priority, ChargePriority.CHARGE_TARGET)

    async def test_set_priority_from_string(self):
        client = OhmeApiClient("test@example.com", "password")
        request = AsyncMock(return_value=True)
        with patch.object(client, "_make_request", request):
            await client.async_set_charge_priority("PRIORITISE_OFF_PEAK_COST")
        request.assert_awaited_once_with(
            "PUT", "/v2/users/me/settings/off-peak-quota-duration/PRIORITISE_OFF_PEAK_COST"
        )
        self.assertIs(client.charge_priority, ChargePriority.OFF_PEAK_COST)
