"""Tests voor de Aion Logic ConfigFlow en OptionsFlow."""
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.aion_logic.api import ApiAuthError, ApiConnectionError
from custom_components.aion_logic.const import (
    CONF_ACTIVATION_CODE,
    CONF_EMERGENCY_CONTACTS,
    CONF_SECURITY_NOTIFY,
    DOMAIN,
)


async def test_user_flow_success(hass: HomeAssistant):
    """Test volledige onboarding: licentiecheck -> quick_start -> entry aangemaakt."""
    with patch(
        "custom_components.aion_logic.config_flow.AionLogicApiClient"
    ) as mock_client:
        instance = mock_client.return_value
        instance.activate_license = AsyncMock(return_value={"valid": True, "message": "OK"})
        instance.validate_connection = AsyncMock(return_value="valid")

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ACTIVATION_CODE: "VALID-KEY"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "quick_start"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                "weather_entity": "weather.home",
                "person_entities": ["person.kyle"],
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_ACTIVATION_CODE] == "VALID-KEY"
        assert result["data"]["weather_entity"] == "weather.home"


async def test_user_flow_errors(hass: HomeAssistant):
    """Test foutafhandeling bij ongeldige licentie en verbindingsfout."""
    with patch(
        "custom_components.aion_logic.config_flow.AionLogicApiClient"
    ) as mock_client:
        instance = mock_client.return_value
        instance.activate_license = AsyncMock(side_effect=ApiAuthError("invalid"))

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ACTIVATION_CODE: "WRONG"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "invalid_auth"}

        instance.activate_license = AsyncMock(side_effect=ApiConnectionError("offline"))
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ACTIVATION_CODE: "VALID"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}


async def test_options_flow_virtual_operator_benelux_validation(
    hass: HomeAssistant, mock_config_entry
):
    """Test dat de Virtuele Meldkamer alleen geldige BE/NL telefoonnummers accepteert."""
    mock_config_entry.add_to_hass(hass)
    hass.config.country = "BE"

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "virtual_operator"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "virtual_operator"

    # Ongeldig telefoonnummer moet worden geblokkeerd
    bad_result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_SECURITY_NOTIFY: ["notify.mobile_app_kyle"],
            CONF_EMERGENCY_CONTACTS: "12345",
        },
    )
    assert bad_result["type"] is FlowResultType.FORM
    assert bad_result["errors"] == {CONF_EMERGENCY_CONTACTS: "invalid_benelux_phone"}

    # Geldige BE/NL nummers keren terug naar het hoofdmenu
    ok_result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_SECURITY_NOTIFY: ["notify.mobile_app_kyle"],
            CONF_EMERGENCY_CONTACTS: "+32470123456, +31612345678",
        },
    )
    assert ok_result["type"] is FlowResultType.MENU
    assert ok_result["step_id"] == "init"
    assert mock_config_entry.options[CONF_EMERGENCY_CONTACTS] == "+32470123456, +31612345678"
