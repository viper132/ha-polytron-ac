"""Support for Polytron Smart AC climate devices."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
    HVACAction,
)
from homeassistant.components.climate.const import (
    SWING_OFF,
    SWING_VERTICAL,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    HVAC_MODE_TO_POLYTRON,
    POLYTRON_TO_HVAC_MODE,
    FAN_MODE_TO_POLYTRON,
    POLYTRON_TO_FAN_MODE,
)
from .polytron_api import PolytronAuthError

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Polytron climate platform."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    coordinator = entry_data["coordinator"]
    api = entry_data["api"]
    devices = entry_data["devices"]

    entities = []
    for dev in devices:
        sn = dev.get("serialNumber")
        if sn:
            entities.append(PolytronClimateEntity(coordinator, api, dev))

    async_add_entities(entities)

class PolytronClimateEntity(CoordinatorEntity, ClimateEntity):
    """Representation of a Polytron Smart AC unit."""

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1.0
    _attr_min_temp = 16.0
    _attr_max_temp = 32.0
    _attr_has_entity_name = True
    _attr_name = None

    _attr_hvac_modes = [
        HVACMode.OFF,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.AUTO,
    ]
    _attr_fan_modes = ["auto", "low", "medium", "high"]
    _attr_swing_modes = [SWING_OFF, SWING_VERTICAL]

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator, api, dev_meta: dict):
        """Initialize the climate entity."""
        super().__init__(coordinator)
        self._api = api
        self._meta = dev_meta
        self._serial = dev_meta["serialNumber"]
        self._attr_unique_id = f"polytron_ac_{self._serial}"
        
        self._attr_device_info = {
            "identifiers": {(DOMAIN, self._serial)},
            "name": dev_meta.get("label", "Polytron AC"),
            "manufacturer": "Polytron",
            "model": f"Neuva Pro ({dev_meta.get('jenisPerangkat', 'AE04')})",
            "sw_version": "IRAA-02-04",
        }

    @property
    def available(self) -> bool:
        """Unavailable rather than a made-up state when the last read failed."""
        return super().available and bool(self._dev_data)

    async def _async_send(self, enum_id: int, dtyp: int, value: int) -> None:
        """Send one command and report failures to the caller."""
        try:
            success = await self.hass.async_add_executor_job(
                self._api.send_control, self._serial, enum_id, dtyp, value
            )
        except PolytronAuthError as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError("Polytron session expired, sign in again") from err
        except Exception as err:
            raise HomeAssistantError(f"Polytron command failed: {err}") from err
        if not success:
            raise HomeAssistantError("Polytron cloud rejected the command")

    @property
    def _dev_data(self) -> dict:
        """Get live data for this device from coordinator."""
        if not self.coordinator.data:
            return {}
        return self.coordinator.data.get(self._serial, {}).get("state", {})

    @property
    def _controls(self) -> dict:
        return self._dev_data.get("controls", {})

    @property
    def _sensors(self) -> dict:
        return self._dev_data.get("sensors", {})

    @property
    def hvac_mode(self) -> HVACMode:
        """Return current operation mode."""
        power = self._controls.get("power", 0)
        if power == 0:
            return HVACMode.OFF
        mode_val = self._controls.get("mode", 2)
        mode_str = POLYTRON_TO_HVAC_MODE.get(mode_val, "cool")
        return HVACMode(mode_str)

    @property
    def hvac_action(self) -> HVACAction:
        """Return the current running action."""
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self.hvac_mode == HVACMode.COOL:
            # Check if compressor is active via power consumption
            watt = self._sensors.get("power_watt", 0)
            return HVACAction.COOLING if watt > 100 else HVACAction.IDLE
        if self.hvac_mode == HVACMode.DRY:
            return HVACAction.DRYING
        if self.hvac_mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        return HVACAction.IDLE

    @property
    def target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        return float(self._controls.get("target_temp", 24))

    @property
    def current_temperature(self) -> float | None:
        """Return the current room temperature from sensor."""
        return self._sensors.get("room_temp")

    @property
    def fan_mode(self) -> str | None:
        """Return the fan setting."""
        return POLYTRON_TO_FAN_MODE.get(self._controls.get("fan_speed"))

    @property
    def swing_mode(self) -> str | None:
        """Return the swing setting."""
        swing_val = self._controls.get("swing", 0)
        return SWING_VERTICAL if swing_val == 1 else SWING_OFF

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        temp_int = int(round(temperature))
        # Ensure bounds 16 - 32
        temp_int = max(16, min(32, temp_int))
        await self._async_send(3, 3, temp_int)
        await self._async_apply("target_temp", temp_int)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        if hvac_mode == HVACMode.OFF:
            await self._async_send(0, 2, 0)
            await self._async_apply("power", 0)
            return

        # Turn ON if currently OFF
        if self._controls.get("power", 0) == 0:
            await self._async_send(0, 2, 1)
            self._controls["power"] = 1

        mode_code = HVAC_MODE_TO_POLYTRON.get(str(hvac_mode), 2)
        await self._async_send(1, 3, mode_code)
        await self._async_apply("mode", mode_code)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        fan_code = FAN_MODE_TO_POLYTRON[fan_mode.lower()]
        await self._async_send(4, 3, fan_code)
        await self._async_apply("fan_speed", fan_code)

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set new target swing operation."""
        swing_val = 1 if swing_mode == SWING_VERTICAL else 0
        await self._async_send(5, 2, swing_val)
        await self._async_apply("swing", swing_val)

    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        await self._async_send(0, 2, 1)
        await self._async_apply("power", 1)

    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def _async_apply(self, key: str, value: int) -> None:
        """Show an accepted command right away, then re-read the device."""
        self._controls[key] = value
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
