"""Serve the bundled dashboard module and the administrator's setup page; never modify dashboards."""

import asyncio
from pathlib import Path

from homeassistant.components.http import StaticPathConfig

from .const import DATA_KEEP_PANEL, DOMAIN, SETUP_PANEL_PATH

BASE_URL = "/jablotron80/frontend"
RESOURCE_URL = f"{BASE_URL}/jablotron-user-code-card.js"
SETUP_PANEL_URL = f"{BASE_URL}/jablotron-setup-panel.js"
_DATA_LOCK = "frontend_setup_lock"
_DATA_READY = "frontend_ready"
_DATA_PANEL_READY = "setup_panel_ready"


async def async_setup_frontend(hass):
    """Register once, including concurrent config-entry setup and reloads.

    Only these public JavaScript files are exposed. Credentials and key files are
    never served. Resource selection remains an explicit dashboard-owner choice.
    """
    data = hass.data.setdefault(DOMAIN, {})
    lock = data.setdefault(_DATA_LOCK, asyncio.Lock())
    async with lock:
        if data.get(_DATA_READY):
            return
        folder = Path(__file__).parent / "frontend"
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(url, str(folder / url.rsplit("/", 1)[1]), False)
                for url in (RESOURCE_URL, SETUP_PANEL_URL)
            ]
        )
        data[_DATA_READY] = True


async def async_setup_panel(hass):
    """Offer the setup page to administrators.

    It has no sidebar entry: the control panel's device and the integration's options open it. Don't pass
    config_panel_domain, or the page replaces the options.
    """
    from homeassistant.components.panel_custom import async_register_panel
    from homeassistant.loader import async_get_integration

    data = hass.data.setdefault(DOMAIN, {})
    lock = data.setdefault(_DATA_LOCK, asyncio.Lock())
    async with lock:
        if data.get(_DATA_PANEL_READY):
            return
        integration = await async_get_integration(hass, DOMAIN)
        await async_register_panel(
            hass,
            frontend_url_path=SETUP_PANEL_PATH,
            webcomponent_name="jablotron-setup-panel",
            # The version makes browsers load the new file after an update.
            module_url=f"{SETUP_PANEL_URL}?v={integration.version}",
            embed_iframe=False,
            require_admin=True,
        )
        data[_DATA_PANEL_READY] = True


def async_remove_panel(hass):
    from homeassistant.components.frontend import async_remove_panel as remove

    data = hass.data.get(DOMAIN, {})
    if not data.get(DATA_KEEP_PANEL) and data.pop(_DATA_PANEL_READY, False):
        remove(hass, SETUP_PANEL_PATH)
