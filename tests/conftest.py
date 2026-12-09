"""Gedeelde fixtures voor de Aion Logic pytest suite."""
import os
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.aion_logic.const import (
    CONF_ACTIVATION_CODE,
    CONF_GUARD_MODE,
    DOMAIN,
    GUARD_MODE_AUTONOMOUS,
)


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Maakt een standaard MockConfigEntry voor Aion Logic."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Aion Logic",
        unique_id=DOMAIN,
        data={
            CONF_ACTIVATION_CODE: "TEST-LICENSE-123456",
            "weather_entity": "weather.home",
            "person_entities": ["person.kyle"],
        },
        options={
            "weather_entity": "weather.home",
            "person_entities": ["person.kyle"],
            CONF_GUARD_MODE: GUARD_MODE_AUTONOMOUS,
            "systeem_keuze_direct": "Ambisense/MyPyllant",
        },
    )


@pytest.fixture
def mock_api_client():
    """Mockt AionLogicApiClient zodat er nooit echte Cloud-requests vertrekken."""
    with patch("custom_components.aion_logic.AionLogicApiClient") as client_cls:
        instance = client_cls.return_value
        instance.activate_license = AsyncMock(return_value={"valid": True, "message": "OK"})
        instance.validate_connection = AsyncMock(return_value="valid")
        instance.trigger_main_logic = AsyncMock(return_value={"scenario": "Thuis - Dag", "actions": []})
        instance.trigger_proactive_start = AsyncMock(return_value={"info": "Already warm enough."})
        instance.build_dashboard = AsyncMock(return_value={"dashboard_yaml": "views: []", "room_count": 1})
        yield instance


@pytest.fixture(autouse=True)
def prepare_test_www_dir(hass: HomeAssistant):
    """Zorgt dat de statische www-map bestaat in de testconfig van HA."""
    os.makedirs(hass.config.path(f"custom_components/{DOMAIN}/www"), exist_ok=True)
