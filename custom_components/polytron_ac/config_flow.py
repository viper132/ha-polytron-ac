"""Config flow for Polytron Smart AC integration."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult

from .const import DOMAIN, CONF_USERNAME, CONF_TOKEN, CONF_USER_B
from .polytron_api import PolytronAPI

_LOGGER = logging.getLogger(__name__)

class PolytronConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Polytron Smart AC."""

    VERSION = 1

    def __init__(self):
        self._phone: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle initial step: phone number entry."""
        errors: dict[str, str] = {}

        if user_input is not None:
            phone = user_input.get(CONF_USERNAME, "").strip()
            # Standardize leading zeros or country codes if necessary
            if phone.startswith("+"):
                phone = phone[1:]
            
            if phone:
                try:
                    res = await self.hass.async_add_executor_job(
                        PolytronAPI.request_wa_otp, phone
                    )
                    if res.get("error") == "0":
                        self._phone = phone
                        return await self.async_step_otp()
                    else:
                        errors["base"] = "otp_send_failed"
                except Exception as err:
                    _LOGGER.exception("Failed to request OTP from Polytron: %s", err)
                    errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_USERNAME): str,
            }),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        """Start over after the session token was rejected."""
        self._phone = entry_data[CONF_USERNAME]
        return await self.async_step_reauth_confirm()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let the user request a new OTP by hand."""
        self._phone = self._get_reconfigure_entry().data[CONF_USERNAME]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Send an OTP only once the user asks for it."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                res = await self.hass.async_add_executor_job(
                    PolytronAPI.request_wa_otp, self._phone
                )
                if res.get("error") == "0":
                    return await self.async_step_otp()
                errors["base"] = "otp_send_failed"
            except Exception as err:
                _LOGGER.exception("Failed to request OTP from Polytron: %s", err)
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"phone": self._phone or ""},
        )

    async def async_step_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle OTP verification step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            otp_code = user_input.get("otp_code", "").strip()
            try:
                res = await self.hass.async_add_executor_job(
                    PolytronAPI.verify_otp, self._phone, otp_code
                )
                token = res.get("token") or res.get("data", {}).get("token")
                if token:
                    await self.async_set_unique_id(self._phone)
                    if self.source in (
                        config_entries.SOURCE_REAUTH,
                        config_entries.SOURCE_RECONFIGURE,
                    ):
                        entry = (
                            self._get_reauth_entry()
                            if self.source == config_entries.SOURCE_REAUTH
                            else self._get_reconfigure_entry()
                        )
                        return self.async_update_reload_and_abort(
                            entry,
                            data_updates={
                                CONF_TOKEN: token,
                                CONF_USER_B: res.get("userB", ""),
                            },
                        )
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"Polytron ({self._phone})",
                        data={
                            CONF_USERNAME: self._phone,
                            CONF_TOKEN: token,
                            CONF_USER_B: res.get("userB", "")
                        }
                    )
                else:
                    errors["base"] = "invalid_otp"
            except Exception as err:
                _LOGGER.exception("Failed to verify OTP with Polytron: %s", err)
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="otp",
            data_schema=vol.Schema({
                vol.Required("otp_code"): str,
            }),
            errors=errors,
            description_placeholders={"phone": self._phone or ""},
        )
