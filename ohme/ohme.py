"""Ohme API library."""

import logging
import asyncio
import json
import base64
from time import time
from enum import Enum
from typing import Any, List, Mapping, Optional, Self, TypedDict
from dataclasses import dataclass
import datetime
import aiohttp
from .utils import ChargeSlot, slot_list, vehicle_to_name
from .const import VERSION, GOOGLE_API_KEY
from .models import (
    ChargerStatus,
    ChargerMode,
    SummaryGranularity,
    ChargeSummary,
    ChargerPower,
    BatteryReading,
)

_LOGGER = logging.getLogger(__name__)


class OhmeApiClient:
    """API client for Ohme EV chargers."""

    def __init__(
        self, email: str, password: str, session: Optional[aiohttp.ClientSession] = None
    ) -> None:
        if email is None or password is None:
            raise AuthException("Credentials not provided")

        # Credentials from configuration
        self.email = email
        self._password = password

        # Charger and its capabilities
        self.device_info: dict[str, Any] = {}
        self._charge_session: dict[str, Any] = {}
        self._next_session: dict[str, Any] = {}
        self._cars: list[Any] = []

        self.energy: float = 0.0
        self.battery: int = 0
        self._vehicle_reading: Optional[tuple[str, BatteryReading]] = None

        self._capabilities: dict[str, bool | str | list[str]] = {}
        self._configuration: dict[str, bool | str] = {}
        self.cap_available: bool = True
        self.cap_enabled: bool = False
        self.available: bool = False

        # Authentication
        self._token_birth: float = 0.0
        self._token: str | None = None
        self._refresh_token: str | None = None
        self._user_id: str | None = None

        # User info
        self.serial = ""
        self.session_id: str = ""

        # Sessions
        self._session = session
        self._close_session = False
        self._timeout = 10
        self._last_rule: dict[str, Any] = {}

    # Auth methods

    async def async_login(self) -> bool:
        """Refresh the user auth token from the stored credentials."""
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._close_session = True

        async with asyncio.timeout(self._timeout):
            async with self._session.post(
                f"https://www.googleapis.com/identitytoolkit/v3/relyingparty/verifyPassword?key={GOOGLE_API_KEY}",
                data={
                    "email": self.email,
                    "password": self._password,
                    "returnSecureToken": True,
                },
            ) as resp:
                if resp.status != 200:
                    raise AuthException("Incorrect credentials")

                resp_json = await resp.json()
                self._token_birth = time()
                self._token = resp_json["idToken"]
                self._refresh_token = resp_json["refreshToken"]
                self._user_id = self._extract_user_id(self._token)
                return True
        raise AuthException("Incorrect credentials")

    async def _async_refresh_session(self) -> bool:
        """Refresh auth token if needed."""
        if self._token is None:
            return await self.async_login()

        # Don't refresh token unless its over 45 mins old
        if time() - self._token_birth < 2700:
            return True

        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._close_session = True

        async with asyncio.timeout(self._timeout):
            async with self._session.post(
                f"https://securetoken.googleapis.com/v1/token?key={GOOGLE_API_KEY}",
                data={
                    "grantType": "refresh_token",
                    "refreshToken": self._refresh_token,
                },
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    msg = f"Ohme auth refresh error: {text}"
                    _LOGGER.error(msg)
                    raise AuthException(msg)

                resp_json = await resp.json()
                self._token_birth = time()
                self._token = resp_json["id_token"]
                self._refresh_token = resp_json["refresh_token"]
                self._user_id = self._extract_user_id(self._token)
                return True

    # Internal methods

    async def _handle_api_error(self, url: str, resp: aiohttp.ClientResponse):
        """Raise an exception if API response failed."""
        if resp.status != 200:
            text = await resp.text()
            msg = f"Ohme API response error: {url}, {resp.status}; {text}"
            _LOGGER.error(msg)
            raise ApiException(msg)

    async def _make_request(
        self,
        method: str,
        url: str,
        data: Optional[Mapping[str, str | bool]] = None,
        skip_json: bool = False,
    ):
        """Make an HTTP request."""
        await self._async_refresh_session()

        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._close_session = True

        async with asyncio.timeout(self._timeout):
            async with self._session.request(
                method=method,
                url=f"https://api.ohme.io{url}",
                data=json.dumps(data)
                if data and method in {"PUT", "POST", "PATCH"}
                else data,
                headers={
                    "Authorization": f"Firebase {self._token}",
                    "Content-Type": "application/json",
                    "User-Agent": f"ohmepy/{VERSION}",
                },
            ) as resp:
                _LOGGER.debug(
                    "%s request to %s, status code %s", method, url, resp.status
                )
                await self._handle_api_error(url, resp)

                if skip_json and method == "POST":
                    return await resp.text()

                return await resp.json() if method != "PUT" else True

    @staticmethod
    def _battery_reading(soc: Optional[Mapping[str, Any]]) -> Optional[BatteryReading]:
        """Parse a batterySoc object."""
        if not soc or soc.get("percent") is None:
            return None
        timestamp = soc.get("timestamp")
        return BatteryReading(
            percent=soc["percent"],
            timestamp=datetime.datetime.fromtimestamp(timestamp / 1000, datetime.UTC)
            if timestamp
            else None,
            source=soc.get("source"),
        )

    @staticmethod
    def _extract_user_id(token: str | None) -> str | None:
        """Extract user_id from a JWT token payload."""
        if not token:
            return None
        try:
            payload = token.split(".")[1]
            payload += "=" * ((4 - len(payload) % 4) % 4)
            return json.loads(base64.b64decode(payload)).get("user_id")
        except Exception:
            return None

    def _charge_in_progress(self) -> bool:
        """Is a charge in progress? Used to determine if schedule or session should be adjusted."""
        return (
            self.status is not ChargerStatus.UNPLUGGED
            and self.status is not ChargerStatus.PENDING_APPROVAL
        )

    # Simple getters

    def is_capable(self, capability: str) -> bool:
        """Return whether or not this model has a given capability."""
        return bool(self._capabilities.get(capability))

    def configuration_value(self, value: str) -> bool:
        """Return a boolean configuration value."""
        return bool(self._configuration.get(value))

    @property
    def status(self) -> ChargerStatus:
        """Return status from enum."""
        if self._charge_session["mode"] == "PENDING_APPROVAL":
            return ChargerStatus.PENDING_APPROVAL
        elif self._charge_session["mode"] == "DISCONNECTED":
            return ChargerStatus.UNPLUGGED
        elif self._charge_session["mode"] == "STOPPED":
            return ChargerStatus.PAUSED
        elif self._charge_session["mode"] == "FINISHED_CHARGE":
            return ChargerStatus.FINISHED
        elif (
            self._charge_session.get("power")
            and self._charge_session["power"].get("watt", 0) > 0
        ):
            return ChargerStatus.CHARGING
        else:
            return ChargerStatus.PLUGGED_IN

    @property
    def mode(self) -> Optional[ChargerMode]:
        """Return status from enum."""
        if self._charge_session["mode"] == "SMART_CHARGE":
            return ChargerMode.SMART_CHARGE
        elif self._charge_session["mode"] == "MAX_CHARGE":
            return ChargerMode.MAX_CHARGE
        elif self._charge_session["mode"] == "STOPPED":
            return ChargerMode.PAUSED

        return None

    @property
    def max_charge(self) -> bool:
        """Get if max charge is enabled."""
        return self._charge_session.get("mode") == "MAX_CHARGE"

    @property
    def power(self) -> ChargerPower:
        """Return all power readings."""

        charge_power = self._charge_session.get("power") or {}
        return ChargerPower(
            watts=charge_power.get("watt", 0),
            amps=charge_power.get("amp", 0),
            volts=charge_power.get("volt", None),
        )

    @property
    def target_soc(self) -> int:
        """Target state of charge."""
        if (
            self.status is ChargerStatus.PAUSED
            and self._charge_session.get("suspendedRule") is not None
        ):
            return self._charge_session.get("suspendedRule", {}).get("targetPercent", 0)
        elif self._charge_in_progress():
            return int(self._charge_session["appliedRule"]["targetPercent"])

        return int(self._next_session.get("targetPercent", 0))

    @property
    def target_time(self) -> tuple[int, int]:
        """Target state of charge."""
        if self._charge_in_progress():
            target = int(self._charge_session["appliedRule"]["targetTime"])
        else:
            target = int(self._next_session.get("targetTime", 0))

        return (target // 3600, (target % 3600) // 60)

    @property
    def preconditioning(self) -> int:
        """Preconditioning time."""
        if self._charge_in_progress():
            if self._last_rule.get("preconditioningEnabled"):
                return int(self._last_rule.get("preconditionLengthMins", 0))
        else:
            if self._next_session.get("preconditioningEnabled"):
                return int(self._next_session.get("preconditionLengthMins", 0))

        return 0

    @property
    def slots(self) -> list[ChargeSlot]:
        """Slot list."""
        return slot_list(self._charge_session)

    @property
    def slots_full(self) -> list[ChargeSlot]:
        """Slot list."""
        return slot_list(self._charge_session, collapse=False)

    @property
    def battery_reading(self) -> Optional[BatteryReading]:
        """Last state of charge read from the vehicle API.

        The newest reading that is not Ohme's estimate, from the session's
        car, the session itself and the last vehicle refresh of the current
        car. After unplugging, the session's car keeps the reading from the
        end of that session.
        """
        readings = [
            self._battery_reading(
                (self._charge_session.get("car") or {}).get("batterySoc")
            ),
            self._battery_reading(self._charge_session.get("batterySoc")),
        ]
        current_vehicle_id = self._cars[0].get("id") if len(self._cars) > 0 else None
        if self._vehicle_reading and self._vehicle_reading[0] == current_vehicle_id:
            readings.append(self._vehicle_reading[1])
        readings = [
            r for r in readings if r is not None and r.source != "EXTRAPOLATION"
        ]
        if not readings:
            return None
        oldest = datetime.datetime.min.replace(tzinfo=datetime.UTC)
        return max(readings, key=lambda r: r.timestamp or oldest)

    @property
    def battery_estimate(self) -> Optional[BatteryReading]:
        """Ohme's estimate of the state of charge during a charge."""
        reading = self._battery_reading(self._charge_session.get("batterySoc"))
        if reading is None or reading.source != "EXTRAPOLATION":
            return None
        return reading

    @property
    def solar_enabled(self) -> bool:
        """Solar mode state."""
        return self._configuration.get("solarMode") in ("ZERO_EXPORT", "PURE_SOLAR")

    @property
    def next_slot_start(self) -> datetime.datetime | None:
        """Next slot start."""
        return min(
            (
                slot.start
                for slot in self.slots
                if slot.start > datetime.datetime.now().astimezone()
            ),
            default=None,
        )

    @property
    def next_slot_end(self) -> datetime.datetime | None:
        """Next slot start."""
        return min(
            (
                slot.end
                for slot in self.slots
                if slot.end > datetime.datetime.now().astimezone()
            ),
            default=None,
        )

    @property
    def vehicles(self) -> list[str]:
        """Return a list of vehicle names."""
        output = []
        for vehicle in self._cars:
            output.append(vehicle_to_name(vehicle))
        return output

    @property
    def current_vehicle(self) -> Optional[str]:
        """Returns the name of the currently selected vehicle."""
        # The selected vehicle is the first one in this list
        if len(self._cars) > 0:
            return vehicle_to_name(self._cars[0])
        return None

    # Push methods

    async def async_pause_charge(self) -> bool:
        """Pause an ongoing charge"""
        result = await self._make_request(
            "POST", f"/v1/chargeSessions/{self.session_id or self.serial}/stop", skip_json=True
        )
        return bool(result)

    async def async_resume_charge(self) -> bool:
        """Resume a paused charge"""
        result = await self._make_request(
            "POST", f"/v1/chargeSessions/{self.session_id or self.serial}/resume", skip_json=True
        )
        return bool(result)

    async def async_approve_charge(self) -> bool:
        """Approve a charge"""
        result = await self._make_request(
            "PUT", f"/v1/chargeSessions/{self.session_id or self.serial}/approve?approve=true"
        )
        return bool(result)

    async def async_max_charge(self, state: bool = True) -> bool:
        """Enable max charge"""
        result = await self._make_request(
            "PUT",
            f"/v2/charge-devices/{self.serial}/charge-sessions/active/{self.serial}/max-charge?enabled="
            + str(state).lower(),
        )
        return bool(result)

    async def async_set_mode(self, mode: ChargerMode | str) -> None:
        """Set charger mode."""
        if isinstance(mode, str):
            mode = ChargerMode(mode)

        if mode is ChargerMode.MAX_CHARGE:
            await self.async_max_charge(True)
        elif mode is ChargerMode.SMART_CHARGE:
            await self.async_max_charge(False)
        elif mode is ChargerMode.PAUSED:
            await self.async_pause_charge()

    async def async_change_price_cap(
        self, enabled: Optional[bool] = None, cap: Optional[float] = None
    ) -> bool:
        """Change price cap settings."""
        settings = await self._make_request("GET", "/v1/users/me/settings")
        if enabled is not None:
            settings["chargeSettings"][0]["enabled"] = enabled

        if cap is not None:
            settings["chargeSettings"][0]["value"] = cap

        result = await self._make_request("PUT", "/v1/users/me/settings", data=settings)
        return bool(result)

    async def async_update_schedule(
        self,
        target_percent: Optional[int] = None,
        target_time: Optional[tuple[int, int]] = None,
        pre_condition: Optional[bool] = None,
        pre_condition_length: Optional[int] = None,
    ) -> bool:
        """Update the schedule for the next charge."""
        rule = self._next_session

        # Account for user having no rules
        if not rule:
            return False

        # Update percent and time if provided
        if target_percent is not None:
            rule["targetPercent"] = target_percent
        if target_time is not None:
            rule["targetTime"] = (target_time[0] * 3600) + (target_time[1] * 60)

        # Update pre-conditioning if provided
        if pre_condition is not None:
            rule["preconditioningEnabled"] = pre_condition
        if pre_condition_length:
            rule["preconditionLengthMins"] = pre_condition_length

        await self._make_request("PUT", f"/v1/chargeRules/{rule['id']}", data=rule)
        return True

    async def async_set_target(
        self,
        target_percent: Optional[int] = None,
        target_time: Optional[tuple[int, int]] = None,
        pre_condition_length: Optional[int] = None,
    ) -> bool:
        """Set a target time/percentage."""
        data: dict = {}

        if target_percent is not None:
            data["targetPercent"] = target_percent

        if target_time is not None:
            data["targetTime"] = (target_time[0] * 3600) + (target_time[1] * 60)

        if pre_condition_length is not None:
            data["preconditioning"] = {
                "enabled": pre_condition_length > 0,
                "lengthMins": pre_condition_length or 15,
                "temperature": None,
            }

        rule = self._last_rule
        if rule.get("id") is None:
            rule = self._next_session

        # Like the Ohme app: only persist the change when the account has
        # editable charge rules and the rule is not from a routine. Otherwise
        # the rule only exists for this session and persisting it returns 404.
        settings = await self._make_request("GET", "/v1/users/me/settings")
        editable = (
            settings.get("chargeRuleConfigTypeOverride") == "CHARGE_RULES_MANDATORY"
            or settings.get("chargeRuleConfigType") == "CHARGE_RULES_SETTABLE"
        )
        from_routine = rule.get("ruleNameDisplay") not in (None, "DISPLAY_NOTHING")
        persist = editable and not from_routine
        recalculate = not persist or self.status is not ChargerStatus.UNPLUGGED

        await self._make_request(
            "PATCH",
            f"/v2/users/me/charge-rules/{rule.get('id')}"
            f"?persist={str(persist).lower()}&recalculateSession={str(recalculate).lower()}",
            data=data,
        )
        return True

    async def async_set_state_of_charge(
        self,
        state_of_charge: int,
    ) -> bool:
        """Set the state of charge of the current vehicle."""
        current_vehicle_id = self._cars[0].get("id") if len(self._cars) > 0 else None
        if current_vehicle_id is None:
            raise ApiException("Current vehicle not found")

        await self._make_request(
            "PUT",
            f"/v1/car/{current_vehicle_id}/state-of-charge",
            data={"currentChargePercent": state_of_charge},
        )
        return True

    async def async_set_configuration_value(self, values: Mapping[str, bool]) -> bool:
        """Set a configuration value or values."""
        result = await self._make_request(
            "PUT", f"/v1/chargeDevices/{self.serial}/appSettings", data=values
        )
        await asyncio.sleep(1)  # The API is slow to update after this request

        return bool(result)

    async def async_set_vehicle(self, selected_name: str) -> bool:
        """Set the vehicle to be charged."""
        for vehicle in self._cars:
            if vehicle_to_name(vehicle) == selected_name:
                result = await self._make_request(
                    "PUT", f"/v1/car/{vehicle['id']}/select"
                )

                return True
        return False

    async def async_set_solar_mode(self, enabled: bool) -> bool:
        """Set solar mode."""
        return await self.async_set_configuration_value(
            {"solarMode": "ZERO_EXPORT" if enabled else "IGNORE"}
        )

    # Pull methods

    async def async_get_charge_session(self) -> None:
        """Fetch charge sessions endpoint."""
        # Retry if state is CALCULATING or DELIVERING
        for attempt in range(3):
            resp = await self._make_request("GET", "/v1/chargeSessions")
            resp = resp[0]

            if resp.get("mode") != "CALCULATING" and resp.get("mode") != "DELIVERING":
                break

            if attempt < 2:  # Only sleep if there are more retries left
                await asyncio.sleep(1)

        self._charge_session = resp

        # Get session ID
        if "sessionId" in resp:
            self.session_id = resp["sessionId"]
        else:
            self.session_id = self.serial

        # Get available status
        if "chargerStatus" in resp and isinstance(resp["chargerStatus"], dict):
            self.available = bool(resp["chargerStatus"].get("online"))
        else:
            self.available = False

        # Store last rule
        if "appliedRule" in resp:
            self._last_rule = resp["appliedRule"]

        # Get energy reading
        if self._charge_in_progress() and resp.get("batterySoc") is not None:
            self.energy = max(0, self.energy, resp["batterySoc"].get("wh") or 0)
        else:
            self.energy = 0

        reading = self.battery_reading
        self.battery = (
            reading.percent
            if reading is not None
            else ((resp.get("car") or {}).get("batterySoc") or {}).get("percent")
            or (resp.get("batterySoc") or {}).get("percent")
            or 0
        )

        resp = await self._make_request("GET", "/v1/chargeSessions/nextSessionInfo")
        self._next_session = resp.get("rule", {})

    async def async_get_charge_summary(
        self,
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        granularity: SummaryGranularity = SummaryGranularity.DAY,
    ) -> ChargeSummary:
        """
        Fetch charge sessions summary.

        :param start_ts: Unix timestamp in milliseconds for start of summary. Defaults to 24 hours ago.
        :param end_ts: Unix timestamp in milliseconds for end of summary. Defaults to now.
        :param granularity: Granularity of the summary data. Can be "DAY" or "HOUR".
        """
        if end_ts is None:
            end_ts = int(time() * 1000)

        if start_ts is None:
            start_ts = end_ts - (24 * 60 * 60 * 1000)

        if not self._token:
            await self._async_refresh_session()

        if not self._token:
            raise AuthException("Not authenticated")

        if not self._user_id:
            self._user_id = self._extract_user_id(self._token)
        if not self._user_id:
            raise ApiException("Could not determine user ID from API token")

        url = f"/v1/chargeSessions/summary/users/{self._user_id}?endTs={end_ts}&granularity={granularity.value}&startTs={start_ts}"
        resp = await self._make_request("GET", url)
        resp["granularity"] = SummaryGranularity(resp["granularity"])
        return resp

    async def async_update_vehicle_battery(self) -> Optional[BatteryReading]:
        """Have Ohme fetch the state of charge from the vehicle API."""
        current_vehicle_id = self._cars[0].get("id") if len(self._cars) > 0 else None
        if current_vehicle_id is None:
            raise ApiException("Current vehicle not found")

        resp = await self._make_request(
            "GET",
            f"/v1/cars/{current_vehicle_id}/api/status?statusRetrievalErrors=true",
        )

        battery = self._battery_reading(resp.get("soc"))
        if battery is not None:
            self._vehicle_reading = (current_vehicle_id, battery)
            self.battery = battery.percent
        return battery

    async def async_update_device_info(self) -> bool:
        """Update _device_info with our charger model."""
        resp = await self._make_request("GET", "/v1/users/me/account")
        self._cars = resp.get("cars") or []

        try:
            self.cap_enabled = resp["userSettings"]["chargeSettings"][0]["enabled"]
        except:
            pass

        device = resp["chargeDevices"][0]

        self._capabilities = device["modelCapabilities"]
        self._configuration = device["optionalSettings"]
        self.serial = device["id"]

        self.device_info = {
            "name": device["modelTypeDisplayName"],
            "model": device["modelTypeDisplayName"].replace("Ohme ", ""),
            "sw_version": device["firmwareVersionLabel"],
        }

        if resp["tariff"] is not None and resp["tariff"]["dsrTariff"]:
            self.cap_available = False

        solar_modes = device["modelCapabilities"].get("solarModes")
        if isinstance(solar_modes, list) and len(solar_modes) > 0:
            self._capabilities["solar"] = True

        return True

    async def close(self) -> None:
        """Close open client session."""
        if self._session and self._close_session:
            await self._session.close()

    async def __aenter__(self) -> Self:
        """Async enter."""
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Async exit."""
        await self.close()


# Exceptions
class ApiException(Exception): ...


class AuthException(ApiException): ...
