import unittest
from ohme import OhmeApiClient


class TestChargeSessionId(unittest.IsolatedAsyncioTestCase):
    def _client(self, session):
        client = OhmeApiClient("test@example.com", "password")
        client.serial = "ohme123"
        self.calls = []

        async def make_request(method, url, data=None, skip_json=False):
            self.calls.append(f"{method} {url}")
            if url == "/v1/chargeSessions":
                return [session]
            if url == "/v1/chargeSessions/nextSessionInfo":
                return {"rule": {}}
            return "" if method == "POST" else True

        client._make_request = make_request
        return client

    async def _actions(self, client):
        self.calls.clear()
        await client.async_approve_charge()
        await client.async_pause_charge()
        await client.async_resume_charge()
        return self.calls

    async def test_actions_use_session_id(self):
        client = self._client({"mode": "PENDING_APPROVAL", "sessionId": "ohme123-20261008-130652-1"})
        await client.async_get_charge_session()

        self.assertEqual(await self._actions(client), [
            "PUT /v1/chargeSessions/ohme123-20261008-130652-1/approve?approve=true",
            "GET /v1/chargeSessions",
            "GET /v1/chargeSessions/nextSessionInfo",
            "POST /v1/chargeSessions/ohme123-20261008-130652-1/stop",
            "POST /v1/chargeSessions/ohme123-20261008-130652-1/resume",
        ])

    async def test_actions_fall_back_to_serial_without_session_id(self):
        client = self._client({"mode": "DISCONNECTED"})
        await client.async_get_charge_session()

        self.assertEqual(await self._actions(client), [
            "PUT /v1/chargeSessions/ohme123/approve?approve=true",
            "GET /v1/chargeSessions",
            "GET /v1/chargeSessions/nextSessionInfo",
            "POST /v1/chargeSessions/ohme123/stop",
            "POST /v1/chargeSessions/ohme123/resume",
        ])

    async def test_actions_fall_back_to_serial_from_fresh_client(self):
        client = self._client({"mode": "DISCONNECTED"})

        self.assertEqual(await self._actions(client), [
            "PUT /v1/chargeSessions/ohme123/approve?approve=true",
            "GET /v1/chargeSessions",
            "GET /v1/chargeSessions/nextSessionInfo",
            "POST /v1/chargeSessions/ohme123/stop",
            "POST /v1/chargeSessions/ohme123/resume",
        ])


class TestPauseCharge(unittest.IsolatedAsyncioTestCase):
    def _client(self, *sessions):
        client = OhmeApiClient("test@example.com", "password")
        client.serial = "ohme123"
        self.calls = []
        live = list(sessions)

        async def make_request(method, url, data=None, skip_json=False):
            self.calls.append(f"{method} {url}")
            if url == "/v1/chargeSessions":
                return [live.pop(0)]
            if url == "/v1/chargeSessions/nextSessionInfo":
                return {"rule": {}}
            return "" if method == "POST" else True

        client._make_request = make_request
        return client

    async def test_pause_on_finished_session_sends_nothing(self):
        client = self._client({"mode": "FINISHED_CHARGE"})

        self.assertTrue(await client.async_pause_charge())
        self.assertNotIn("POST /v1/chargeSessions/ohme123/stop", self.calls)

    async def test_pause_checks_the_live_session(self):
        # Cached session is finished, but a new one has started since.
        client = self._client(
            {"mode": "FINISHED_CHARGE"},
            {"mode": "MAX_CHARGE", "power": {"watt": 1300}},
        )
        await client.async_get_charge_session()
        self.calls.clear()

        self.assertTrue(await client.async_pause_charge())
        self.assertEqual(self.calls[-1], "POST /v1/chargeSessions/ohme123/stop")

    async def test_set_mode_paused_on_finished_session_sends_nothing(self):
        client = self._client({"mode": "FINISHED_CHARGE"})

        await client.async_set_mode("paused")
        self.assertNotIn("POST /v1/chargeSessions/ohme123/stop", self.calls)

    async def test_pause_and_resume_return_true_on_empty_body(self):
        client = self._client({"mode": "MAX_CHARGE", "power": {"watt": 1300}})

        self.assertTrue(await client.async_pause_charge())
        self.assertTrue(await client.async_resume_charge())


if __name__ == "__main__":
    unittest.main()
