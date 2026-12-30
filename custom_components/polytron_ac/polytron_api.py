"""Polytron IoT API Client for Home Assistant."""
import urllib.request
import urllib.parse
import urllib.error
import base64
import json
import ssl
import logging

_LOGGER = logging.getLogger(__name__)

# Loading certificates blocks, so do it at import time, outside the event loop
_SSL_CONTEXT = ssl.create_default_context()

class PolytronError(Exception):
    """The Polytron cloud returned no usable answer."""


class PolytronAuthError(PolytronError):
    """The stored session token is no longer accepted."""


class PolytronAPI:
    AUTH_BASE = "https://ism.fira.id"
    IOT_BASE = "https://ah.iot.polytron.co.id/rest/v5"
    USRSAPP_BASE = "https://usrsapp.iot.polytron.co.id"
    DEVSAPP_BASE = "https://devsapp.iot.polytron.co.id"

    GATEWAY_AUTH_FIRA = base64.b64encode(b"Smart_home:Smart_home132").decode()
    GATEWAY_AUTH_USRSAPP = base64.b64encode(b"usrsappUser:usrsappPass").decode()
    GATEWAY_AUTH_DEVSAPP = base64.b64encode(b"devsappUser:devsappPass").decode()

    def __init__(self, username: str, token: str, user_b: str = None):
        self.username = username
        self.token = token
        self.user_b = user_b
        self.ssl_ctx = _SSL_CONTEXT

    @staticmethod
    def request_wa_otp(phone: str) -> dict:
        url = f"{PolytronAPI.AUTH_BASE}/api"
        payload = {
            "username": phone,
            "app_name": "smarthome",
            "app_action": "wa_otp",
            "app_language": "1",
            "sms_header": "<#> Polytron IOT",
            "sms_footer": ""
        }
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={
            "Authorization": f"Basic {PolytronAPI.GATEWAY_AUTH_FIRA}",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "okhttp/4.9.0"
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    @staticmethod
    def verify_otp(phone: str, otp_code: str) -> dict:
        url = f"{PolytronAPI.AUTH_BASE}/api"
        payload = {
            "username": phone,
            "otp_code": otp_code,
            "app_name": "smarthome",
            "app_action": "verify_otp",
            "app_language": "1"
        }
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={
            "Authorization": f"Basic {PolytronAPI.GATEWAY_AUTH_FIRA}",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "okhttp/4.9.0"
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_devices(self) -> list:
        query = urllib.parse.urlencode({"uname": self.username, "token": self.token})
        url = f"{self.USRSAPP_BASE}/users/home?{query}"
        req = urllib.request.Request(url, headers={
            "Authorization": f"Basic {self.GATEWAY_AUTH_USRSAPP}",
            "Accept": "*/*",
            "User-Agent": "okhttp/4.9.0"
        })
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            if err.code == 401:
                raise PolytronAuthError("Session token rejected") from err
            raise
        message = data.get("message")
        if not isinstance(message, dict) or "devices" not in message:
            raise PolytronError("Unexpected device list response")
        return message["devices"]

    def _open_device_request(self, req) -> dict:
        """Call the device API, telling an expired token apart from other errors."""
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            # The device API answers 500, not 401, for a bad token, so ask
            # the account API, which raises PolytronAuthError if it is expired.
            if err.code in (401, 500):
                self.get_devices()
            raise

    def get_live_state(self, serial: str, tz: str = "Asia/Jakarta") -> dict:
        query = urllib.parse.urlencode({
            "uname": self.username,
            "token": self.token,
            "sn": serial,
            "tz": tz
        })
        url = f"{self.DEVSAPP_BASE}/devices/home?{query}"
        req = urllib.request.Request(url, headers={
            "Authorization": f"Basic {self.GATEWAY_AUTH_DEVSAPP}",
            "Accept": "*/*",
            "User-Agent": "okhttp/4.9.0"
        })
        data = self._open_device_request(req)
        raw = data.get("data")
        if not isinstance(raw, dict):
            raise PolytronError("Unexpected device state response")

        controls = {}
        for item in raw.get("con", []):
            e = item.get("enum")
            d = item.get("data")
            if e == "0":
                controls["power"] = int(d) if d else 0
            elif e == "1":
                controls["mode"] = int(d) if d else 2
            elif e == "3":
                controls["target_temp"] = int(d) if d else 24
            elif e == "4":
                if d:
                    controls["fan_speed"] = int(d)
            elif e == "5":
                controls["swing"] = int(d) if d else 0

        sensors = {}
        for item in raw.get("sen", []):
            e = item.get("enum")
            d = item.get("data")
            if e == "0" and d:
                try:
                    sensors["room_temp"] = float(d) / 10.0 if len(d) == 3 else float(d)
                except ValueError:
                    pass
            elif e == "1" and d:
                try:
                    sensors["power_watt"] = float(d)
                except ValueError:
                    pass
            elif e == "2" and d and item.get("hist") == "0":
                try:
                    sensors["energy_kwh"] = float(d) / 1000.0
                except ValueError:
                    pass

        # RSSI
        for item in raw.get("inf", []):
            if item.get("enum") == "7":
                try:
                    sensors["rssi"] = int(item.get("data", 0))
                except ValueError:
                    pass

        # Without a power value the state is unknown, not "off"
        if "power" not in controls:
            raise PolytronError("Device state has no power value")

        return {
            "serialNumber": serial,
            "controls": controls,
            "sensors": sensors
        }

    def send_control(self, serial: str, enum_id: int, dtyp: int, data_val: int) -> bool:
        url = f"{self.DEVSAPP_BASE}/devices/control"
        payload = {
            "uname": self.username,
            "token": self.token,
            "sn": serial,
            "enum": str(enum_id),
            "dtyp": str(dtyp),
            "data": str(data_val)
        }
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={
            "Authorization": f"Basic {self.GATEWAY_AUTH_DEVSAPP}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "*/*",
            "User-Agent": "okhttp/4.9.0"
        })
        return self._open_device_request(req).get("errc") == "0"
