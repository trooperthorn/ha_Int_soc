"""One way to reach the Supervisor REST passthrough on every supported core.

HA SOC reads Supervisor endpoints that aiohasupervisor does not wrap (journal
logs, boot lists, resolution info, app info) through core's own passthrough
client, ``HassIO.send_command``. Core 2026.12 removed the
``homeassistant.components.hassio.const.DATA_COMPONENT`` key that every caller
used to fetch that client and replaced it with
``homeassistant.components.hassio.handler.get_supervisor_passthrough_client``.
No developer blog post announced it; the import simply fails, which broke the
Logs view, crash forensics, observe push, and the Terminal app info on
2026.12.0.

The floor in hacs.json is 2026.9.0 and the test harness is built from core
2026.10.4, where only the old key exists, so the older location stays as a
fallback in this one place (the same pattern as probe.py's supervisor user
lookup). Verified against core 2026.12.0 (hassio/handler.py, the
``KEY_SUPERVISOR_PASSTHROUGH_CLIENT`` singleton) and 2026.10.4
(hassio/const.py, ``DATA_COMPONENT``).
"""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant


def passthrough(hass: HomeAssistant) -> Any:
    """Core's Supervisor passthrough client (has ``send_command``).

    Raises KeyError or ImportError when this is not a Supervisor install;
    every caller already treats a Supervisor call as best effort.
    """
    try:
        from homeassistant.components.hassio.handler import (
            get_supervisor_passthrough_client,
        )
    except ImportError:
        from homeassistant.components.hassio.const import DATA_COMPONENT

        return hass.data[DATA_COMPONENT]
    return get_supervisor_passthrough_client(hass)
