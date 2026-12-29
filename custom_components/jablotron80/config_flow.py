import logging
import traceback
import asyncio
import voluptuous as vol
from collections import OrderedDict
from typing import Any, Dict, Optional, List
from homeassistant import config_entries, core, exceptions
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.core import callback

LOGGER = logging.getLogger(__name__)
from .jablotron import (
    JA80CentralUnit,
    JablotronConstants,
    JablotronDevice,
    JablotronCode,
)
from .const import (
    SETUP_PANEL_PATH,
    CONFIGURATION_CODE_MODE,
    CODE_MODE_COMMON,
    CODE_MODE_PERSONAL,
    CONFIGURATION_ENCRYPT_CODES,
    CONFIGURATION_ENCRYPTION_KEY_FILE,
    CONFIGURATION_SERIAL_PORT,
    CONFIGURATION_NUMBER_OF_WIRED_DEVICES,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_DEVICES,
    CONFIGURATION_CODES,
    CONFIGURATION_CENTRAL_SETTINGS,
    CABLE_MODELS,
    CABLE_MODEL,
    DEFAULT_CABLE_MODEL,
    DEVICE_CONTROL_PANEL,
    DEVICE_KEY_FOB,
    DEVICE_MOTION_DETECTOR,
    DEVICE_OTHER,
    DEVICE_SIREN_INDOOR,
    DEVICE_SIREN_OUTDOOR,
    DOMAIN,
    DEFAULT_SERIAL_PORT,
    MAX_NUMBER_OF_WIRED_DEVICES,
    MIN_NUMBER_OF_WIRED_DEVICES,
    NAME,
    DEVICES,
    DEVICE_DOOR_OPENING_DETECTOR,
    DEVICE_KEYPAD,
    DEVICE_SMOKE_DETECTOR,
    DEVICE_CONFIGURATION_REQUIRE_CODE_TO_ARM,
    DEVICE_CONFIGURATION_SYSTEM_MODE,
    CONFIGURATION_REQUIRE_CODE_TO_ARM,
    CONFIGURATION_REQUIRE_CODE_TO_DISARM,
    CONFIGURATION_QUIETEN_EXPECTED_WARNINGS,
    CONFIGURATION_VERBOSE_CONNECTION_LOGGING,
    CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
    DEFAULT_CONFIGURATION_REQUIRE_CODE_TO_ARM,
    DEFAULT_CONFIGURATION_REQUIRE_CODE_TO_DISARM,
    DEFAULT_CONFIGURATION_QUIETEN_EXPECTED_WARNINGS,
    DEFAULT_CONFIGURATION_VERBOSE_CONNECTION_LOGGING,
    DEFAULT_CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
)


class Jablotron80ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    _config: Optional[Dict[str, Any]] = None
    _devices: Optional[List[JablotronDevice]] = None
    _codes: Optional[List[JablotronCode]] = None
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return JablotronOptionsFlow(config_entry)

    async def async_step_user(self, user_input: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Handle the initial step."""
        # This goes through the steps to take the user through the setup process.
        # Using this it is possible to update the UI and prompt for additional
        # information. This example provides a single form (built from `DATA_SCHEMA`),
        # and when that has some validated input, it calls `async_create_entry` to
        # actually create the HA config entry. Note the "title" value is returned by
        # `validate_input` above.
        errors = {}
        cables_by_names = {value: key for key, value in CABLE_MODELS.items()}
        if user_input is not None:

            # try:
            unique_id = user_input[CONFIGURATION_SERIAL_PORT]
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()
            self._config = {
                CABLE_MODEL: cables_by_names[user_input[CABLE_MODEL]],
                CONFIGURATION_SERIAL_PORT: user_input[CONFIGURATION_SERIAL_PORT],
                CONFIGURATION_PASSWORD: user_input[CONFIGURATION_PASSWORD],
                CONFIGURATION_NUMBER_OF_WIRED_DEVICES: user_input[CONFIGURATION_NUMBER_OF_WIRED_DEVICES],
            }
            cu = JA80CentralUnit(None, self._config, None)
            try:
                await cu.initialize()
            except asyncio.TimeoutError:
                LOGGER.error("No status received from the control panel")
                return self.async_abort(reason="cannot_connect")
            try:
                result = await cu.read_settings()
            finally:
                await cu.shutdown()
            self._config[CONFIGURATION_CENTRAL_SETTINGS] = {
                DEVICE_CONFIGURATION_REQUIRE_CODE_TO_ARM: cu.is_code_required_for_arm(),
                DEVICE_CONFIGURATION_SYSTEM_MODE: cu.mode,
            }

            if result:
                self._devices = cu.devices
                self._codes = cu.codes
                if result and user_input[CONFIGURATION_NUMBER_OF_WIRED_DEVICES] == 0:
                    if len(self._codes) == 0:
                        return self.async_create_entry(title=NAME, data=self._config)
                    return await self.async_step_codes()
                else:
                    return await self.async_step_devices()
            else:
                errors["base"] = "settings_unavailable"
                LOGGER.error("Could not read settings!")
                return self.async_abort(reason="settings_unavailable")
            # except AbortFlow as ex:
            #    return self.async_abort(reason=ex.reason)
            # except Exception as ex:
            #    LOGGER.debug(format(ex))
            #    LOGGER.error("Unknown error connecting to %s at %s",NAME,user_input[CONFIGURATION_SERIAL_PORT])
            #    return self.async_abort(reason="unknown")
        # If there is no user input or there were errors, show the form again, including any errors that were found with the input.
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CABLE_MODEL, default=DEFAULT_CABLE_MODEL): vol.In(
                        list(CABLE_MODELS.values())
                    ),
                    vol.Required(CONFIGURATION_SERIAL_PORT, default=DEFAULT_SERIAL_PORT): str,
                    vol.Required(CONFIGURATION_PASSWORD): str,
                    vol.Optional(
                        CONFIGURATION_NUMBER_OF_WIRED_DEVICES,
                        default=MIN_NUMBER_OF_WIRED_DEVICES,
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=0, max=MAX_NUMBER_OF_WIRED_DEVICES),
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_devices(self, user_input: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        errors = {}
        devices_by_names = {value: key for key, value in DEVICES.items()}
        if user_input is not None:
            try:

                devices = {}
                for device in self._devices:
                    devices[device.id] = {
                        "serial_number": device.serial_number,
                        "reaction": device.reaction,
                        "zone": device.zone.id if device.zone is not None else "None",
                        "model": device.model,
                        "manufacturer": device.manufacturer,
                    }
                for input in sorted(user_input):
                    parts = input.split("_")
                    if parts[0] == "device" and (parts[2] == "name" or parts[2] == "type"):
                        if parts[2] == "type":
                            devices[int(parts[1])][parts[2]] = devices_by_names[user_input[input]]
                        else:
                            devices[int(parts[1])][parts[2]] = user_input[input]

                self._config[CONFIGURATION_DEVICES] = devices
                if len(self._codes) == 0:
                    return self.async_create_entry(title=NAME, data=self._config)
                return await self.async_step_codes()

            except Exception:
                LOGGER.exception(f"Unexpected error")

                return self.async_abort(reason="unknown")

        fields = OrderedDict()

        for device in self._devices:

            LOGGER.debug(f"{device.id}")

            if device.is_keypad:
                default_device = DEVICES[DEVICE_KEYPAD]
            elif device.reaction == JablotronConstants.REACTION_FIRE_ALARM:
                default_device = DEVICES[DEVICE_SMOKE_DETECTOR]
            elif device.is_motion:
                default_device = DEVICES[DEVICE_MOTION_DETECTOR]
            elif device.is_keyfob:
                default_device = DEVICES[DEVICE_KEY_FOB]
            elif device.is_central_unit:
                default_device = DEVICES[DEVICE_CONTROL_PANEL]
            elif device.is_outdoor_siren:
                default_device = DEVICES[DEVICE_SIREN_OUTDOOR]
            elif device.is_indoor_siren:
                default_device = DEVICES[DEVICE_SIREN_INDOOR]
            elif device.is_door:
                default_device = DEVICES[DEVICE_DOOR_OPENING_DETECTOR]
            else:
                default_device = DEVICES[DEVICE_OTHER]
            fields[vol.Required("device_{:03}_type".format(device.id), default=default_device)] = vol.In(
                list(DEVICES.values())
            )
            fields[vol.Required("device_{:03}_name".format(device.id), default=device.name)] = str

        return self.async_show_form(
            step_id="devices",
            data_schema=vol.Schema(fields),
            errors=errors,
        )

    async def async_step_codes(self, user_input: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        errors = {}
        if user_input is not None:
            try:

                codes = {}
                for code in self._codes:
                    codes[code.id] = {
                        "reaction": code.reaction,
                        "code1": code.code1,
                        "code2": code.code2,
                    }
                for input in sorted(user_input):
                    parts = input.split("_")
                    if parts[0] == "code" and parts[2] == "name":
                        codes[int(parts[1])][parts[2]] = user_input[input]

                self._config[CONFIGURATION_CODES] = codes
                return self.async_create_entry(title=NAME, data=self._config)

            except Exception as ex:
                LOGGER.debug(format(ex))

                return self.async_abort(reason="unknown")

        fields = OrderedDict()

        for code in self._codes:
            default_name = f"code {code.code_id} user"
            if code.id == 0:
                default_name = "Master"
            if code.id == 63:
                default_name = "Service"
            fields[vol.Required("code_{:03}_name".format(code.id), default=default_name)] = str

        return self.async_show_form(
            step_id="codes",
            data_schema=vol.Schema(fields),
            errors=errors,
        )


class JablotronOptionsFlow(config_entries.OptionsFlow):

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry: config_entries.ConfigEntry = config_entry

    async def async_step_init(self, user_input: Optional[Dict[str, Any]] = None):
        errors = {}
        if user_input is not None:
            from .credentials import (
                CredentialError,
                decoded_config,
                create_key,
                read_key,
                async_prepare_entry,
            )
            from .user_codes import DATA_USER_CODES, UserCodeError
            from .user_code_api import async_setup_user_codes

            options = dict(user_input)
            generate = options.pop("create_encryption_key", False)
            try:
                await async_setup_user_codes(self.hass)
                manager = self.hass.data[DOMAIN][DATA_USER_CODES]
                # Verify all old data before attempting to create a new key.
                await self.hass.async_add_executor_job(
                    decoded_config, self._config_entry.data, self._config_entry.entry_id
                )
                await manager.async_validate_entry(self._config_entry.entry_id)
                if options.get(CONFIGURATION_ENCRYPT_CODES, False):
                    path = options.get(CONFIGURATION_ENCRYPTION_KEY_FILE, "")
                    await self.hass.async_add_executor_job(create_key if generate else read_key, path)
                data = await async_prepare_entry(self.hass, self._config_entry, options, manager)
                # Config and options are updated together after the private-store
                # write succeeds; no PIN is returned in flow results.
                self.hass.config_entries.async_update_entry(self._config_entry, data=data, options=options)
                return self.async_create_entry(title=NAME, data=options)
            except (CredentialError, UserCodeError, OSError):
                errors["base"] = "credentials_unavailable"
        values = user_input if user_input is not None else self._config_entry.options
        return self.async_show_form(
            step_id="init",
            errors=errors,
            description_placeholders={
                "setup_url": f"/{SETUP_PANEL_PATH}?entry_id={self._config_entry.entry_id}"
            },
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONFIGURATION_ENCRYPT_CODES,
                        default=values.get(CONFIGURATION_ENCRYPT_CODES, False),
                    ): bool,
                    vol.Optional(
                        CONFIGURATION_ENCRYPTION_KEY_FILE,
                        default=values.get(
                            CONFIGURATION_ENCRYPTION_KEY_FILE, self.hass.config.path(".jablotron80.key")
                        ),
                    ): str,
                    vol.Optional("create_encryption_key", default=False): bool,
                    vol.Optional(
                        CONFIGURATION_CODE_MODE,
                        default=values.get(CONFIGURATION_CODE_MODE, CODE_MODE_COMMON),
                    ): vol.In([CODE_MODE_COMMON, CODE_MODE_PERSONAL]),
                    vol.Optional(
                        CONFIGURATION_REQUIRE_CODE_TO_DISARM,
                        default=values.get(
                            CONFIGURATION_REQUIRE_CODE_TO_DISARM,
                            DEFAULT_CONFIGURATION_REQUIRE_CODE_TO_DISARM,
                        ),
                    ): bool,
                    vol.Optional(
                        CONFIGURATION_REQUIRE_CODE_TO_ARM,
                        default=values.get(
                            CONFIGURATION_REQUIRE_CODE_TO_ARM,
                            DEFAULT_CONFIGURATION_REQUIRE_CODE_TO_ARM,
                        ),
                    ): bool,
                    vol.Optional(
                        CONFIGURATION_QUIETEN_EXPECTED_WARNINGS,
                        default=values.get(
                            CONFIGURATION_QUIETEN_EXPECTED_WARNINGS,
                            DEFAULT_CONFIGURATION_QUIETEN_EXPECTED_WARNINGS,
                        ),
                    ): bool,
                    vol.Optional(
                        CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
                        default=self._config_entry.options.get(
                            CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
                            DEFAULT_CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
                        ),
                    ): bool,
                    vol.Optional(
                        CONFIGURATION_VERBOSE_CONNECTION_LOGGING,
                        default=values.get(
                            CONFIGURATION_VERBOSE_CONNECTION_LOGGING,
                            DEFAULT_CONFIGURATION_VERBOSE_CONNECTION_LOGGING,
                        ),
                    ): bool,
                }
            ),
        )
