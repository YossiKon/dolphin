"""Test helpers from whichever Home Assistant test plugin is installed.

Home Assistant 2026.12 ships its own plugin, pytest-homeassistant. Older
versions are tested with pytest-homeassistant-custom-component.
"""

from __future__ import annotations

try:
    from pytest_homeassistant.common import (
        MockConfigEntry,
        async_fire_time_changed,
        async_mock_restore_state_shutdown_restart,
        mock_restore_cache_with_extra_data,
    )
    from pytest_homeassistant.test_util.aiohttp import (
        AiohttpClientMocker,
        AiohttpClientMockResponse,
    )
except ImportError:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
        async_mock_restore_state_shutdown_restart,
        mock_restore_cache_with_extra_data,
    )
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMocker,
        AiohttpClientMockResponse,
    )

__all__ = [
    "AiohttpClientMockResponse",
    "AiohttpClientMocker",
    "MockConfigEntry",
    "async_fire_time_changed",
    "async_mock_restore_state_shutdown_restart",
    "mock_restore_cache_with_extra_data",
]
