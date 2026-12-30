"""Tests voor de Aion Logic ConfigFlow en OptionsFlow."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from custom_components.aion_logic.api import ApiAuthError, ApiConnectionError
from custom_components.aion_logic.const import (
    CONF_ACTIVATION_CODE,
    CONF_ALARM_PANEL,
    CONF_CH_EMITTER_TYPE,
    CONF_CH_ENABLE_ENTITY,
    CONF_CH_FAULT_SENSOR,
    CONF_CH_FLOW_TEMP_SENSOR,
    CONF_CH_RELAY_ENTITY,
    CONF_CH_SETPOINT_ENTITY,
    CONF_CENTRAL_VENT,
    CONF_DRIVER_1_NAME,
    CONF_DRIVER_1_NOTIFY,
    CONF_DRIVER_1_SENSOR,
    CONF_DRIVER_2_NAME,
    CONF_DRIVER_2_NOTIFY,
    CONF_DRIVER_2_SENSOR,
    CONF_FALLBACK_CH_SETPOINT,
    CONF_ENERGY_SENSOR,
    CONF_EMERGENCY_CONTACTS,
    CONF_ENABLE_HUMIDITY,
    CONF_ENABLE_NIGHT_VENT,
    CONF_GUARD_MODE,
    CONF_LS_COMING_HOME_SCENE,
    CONF_SAFETY_NET_MODE,
    CONF_SECURITY_NOTIFY,
    CONF_TRAVEL_SENSOR,
    DOMAIN,
    SYSTEM_CORE_BASIC,
    SYSTEM_CORE_PRO,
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


async def test_options_flow_all_configuration_steps(
    hass: HomeAssistant, mock_config_entry
):
    """Doorloopt alle OptionsFlow menu-stappen en area auto-discovery."""
    mock_config_entry.add_to_hass(hass)
    hass.states.async_set("sensor.aion_logic_brain", "Geoptimaliseerd (06:00)")
    hass.states.async_set("sensor.aion_guardian", "Bewaakt (Afwezig)")

    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Woonkamer")
    ent_reg = er.async_get(hass)
    clim = ent_reg.async_get_or_create(
        "climate", "test", "wk_clim", suggested_object_id="woonkamer"
    )
    win = ent_reg.async_get_or_create(
        "binary_sensor", "test", "wk_win", suggested_object_id="raam_wk"
    )
    ent_reg.async_update_entity(clim.entity_id, area_id=area.id)
    ent_reg.async_update_entity(win.entity_id, area_id=area.id)

    async def _open_step(step_id: str):
        res = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        assert res["type"] is FlowResultType.MENU
        return await hass.config_entries.options.async_configure(
            res["flow_id"], {"next_step_id": step_id}
        )

    # 1. General
    step = await _open_step("general")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"], {"person_entities": ["person.kyle"]}
    )
    assert res["step_id"] == "init"

    # 2. Entities
    step = await _open_step("entities")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"], {"weather_entity": "weather.home", "home_wifi_ssid": "AionWiFi"}
    )
    assert res["step_id"] == "init"

    # 3. Area Selection & Edit Area (Auto-Discovery)
    step = await _open_step("area_selection")
    edit = await hass.config_entries.options.async_configure(
        step["flow_id"], {"selected_area": area.id}
    )
    assert edit["step_id"] == "edit_area"
    saved_area = await hass.config_entries.options.async_configure(
        edit["flow_id"], {"zone_name": "Woonkamer", "lookup_prefix": "woonkamer"}
    )
    assert saved_area["step_id"] == "area_selection"
    assert f"area_{area.id}" in mock_config_entry.options

    # 4. Setpoints submenu (woonkamer, badkamer, kantoor, berging, slaapkamer_1)
    sp_menu = await _open_step("setpoints")
    assert sp_menu["step_id"] == "setpoints"
    for sp_step in ("sp_woonkamer", "sp_badkamer", "sp_kantoor", "sp_berging", "sp_sk1"):
        sp_form = await hass.config_entries.options.async_configure(
            sp_menu["flow_id"], {"next_step_id": sp_step}
        )
        sp_menu = await hass.config_entries.options.async_configure(sp_form["flow_id"], {})
        assert sp_menu["step_id"] == "setpoints"

    # 5. Lifestyle
    step = await _open_step("lifestyle")
    res = await hass.config_entries.options.async_configure(step["flow_id"], {})
    assert res["step_id"] == "init"

    # 6. Air quality
    step = await _open_step("air_quality")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"],
        {
            CONF_ENABLE_NIGHT_VENT: True,
            CONF_CENTRAL_VENT: "fan.wtw_unit",
            CONF_ENABLE_HUMIDITY: True,
        },
    )
    assert res["step_id"] == "init"

    # 7. Safety
    step = await _open_step("safety")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"],
        {CONF_GUARD_MODE: "autonomous", CONF_SAFETY_NET_MODE: "away_only"},
    )
    assert res["step_id"] == "init"

    # 8. Wall panel
    step = await _open_step("wall_panel")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"], {"wall_panel_night_brightness": 15}
    )
    assert res["step_id"] == "init"

    # 9. Drivers
    step = await _open_step("drivers")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"],
        {
            CONF_DRIVER_1_NAME: "Kyle",
            CONF_DRIVER_1_SENSOR: "sensor.auto_1",
            CONF_DRIVER_1_NOTIFY: "notify.mobile_app_kyle",
            CONF_DRIVER_2_NAME: "Partner",
            CONF_DRIVER_2_SENSOR: "sensor.auto_2",
            CONF_DRIVER_2_NOTIFY: "notify.mobile_app_partner",
        },
    )
    assert res["step_id"] == "init"

    # 10. Energy
    step = await _open_step("energy")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"],
        {
            "solar_kwp": 4.2,
            "solar_orientation": "zuid",
            CONF_ENERGY_SENSOR: "sensor.energie_prijs",
        },
    )
    assert res["step_id"] == "init"
    assert mock_config_entry.options["solar_kwp"] == 4.2

    # 11. Fallback
    step = await _open_step("fallback")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"], {"fallback_temp": 19.0}
    )
    assert res["step_id"] == "init"
    assert mock_config_entry.options["fallback_temp"] == 19.0


async def test_options_flow_optional_fields_can_be_left_empty(
    hass: HomeAssistant, mock_config_entry
):
    """Controleer dat optionele selectors leeg opgeslagen kunnen worden zonder InvalidData."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_CENTRAL_VENT: "fan.oud",
            CONF_ENERGY_SENSOR: "sensor.oud_tarief",
        },
    )

    async def _open_step(step_id: str):
        res = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        return await hass.config_entries.options.async_configure(
            res["flow_id"], {"next_step_id": step_id}
        )

    # Air quality zonder central_ventilation_unit wist oude keuze
    step = await _open_step("air_quality")
    res = await hass.config_entries.options.async_configure(
        step["flow_id"], {CONF_ENABLE_NIGHT_VENT: False, CONF_ENABLE_HUMIDITY: True}
    )
    assert res["step_id"] == "init"
    assert mock_config_entry.options[CONF_CENTRAL_VENT] is None

    # Drivers zonder verplichte sensor/notify
    step = await _open_step("drivers")
    res = await hass.config_entries.options.async_configure(step["flow_id"], {})
    assert res["step_id"] == "init"
    assert mock_config_entry.options[CONF_DRIVER_1_SENSOR] is None

    # Energy zonder dynamische sensor wist oude keuze
    step = await _open_step("energy")
    res = await hass.config_entries.options.async_configure(step["flow_id"], {})
    assert res["step_id"] == "init"
    assert mock_config_entry.options[CONF_ENERGY_SENSOR] is None


async def test_config_flow_edge_cases_and_remaining_steps(
    hass: HomeAssistant, mock_config_entry
):
    """Test overige ConfigFlow/OptionsFlow takken (unknown error, regio, sp_*, suggested_value wipe)."""
    with patch(
        "custom_components.aion_logic.config_flow.AionLogicApiClient"
    ) as mock_client:
        instance = mock_client.return_value
        instance.activate_license = AsyncMock(side_effect=RuntimeError("boom"))

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        err_res = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ACTIVATION_CODE: "KEY"}
        )
        assert err_res["errors"] == {"base": "invalid_auth"}

        with patch(
            "custom_components.aion_logic.config_flow.validate_input",
            side_effect=RuntimeError("unexpected"),
        ):
            unk_res = await hass.config_entries.flow.async_configure(
                err_res["flow_id"], user_input={CONF_ACTIVATION_CODE: "KEY"}
            )
            assert unk_res["errors"] == {"base": "unknown"}

        # Validatie warning pad als validate_connection != valid
        instance.activate_license = AsyncMock(return_value={"valid": True})
        instance.validate_connection = AsyncMock(return_value="timeout")
        ok_step = await hass.config_entries.flow.async_configure(
            err_res["flow_id"], user_input={CONF_ACTIVATION_CODE: "KEY"}
        )
        assert ok_step["step_id"] == "quick_start"

    # OptionsFlow extra takken
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_TRAVEL_SENSOR: "sensor.waze",
            CONF_LS_COMING_HOME_SCENE: "scene.thuis",
            CONF_ALARM_PANEL: "alarm_control_panel.huis",
            "p1_meter_sensor": "sensor.p1",
            "boiler_entity": "water_heater.boiler",
            "wall_panel_motion_sensor": "binary_sensor.tablet_pir",
        },
    )

    # Test Comfort/Guardian status tekst + non-BE/NL waarschuwing (nl & en)
    hass.states.async_set("sensor.aion_logic_brain", "Aion Comfort")
    hass.states.async_set("sensor.aion_guardian", "Aion Comfort")
    hass.config.country = "DE"
    try:
        hass.config.components.add("cloud")
        hass.data["cloud"] = SimpleNamespace(is_logged_in=True, is_connected=True)
        for lang in ("nl", "en"):
            hass.config.language = lang
            init_res = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
            vo = await hass.config_entries.options.async_configure(
                init_res["flow_id"], {"next_step_id": "virtual_operator"}
            )
            assert vo["step_id"] == "virtual_operator"
    finally:
        if "cloud" in hass.config.components:
            hass.config.components.remove("cloud")
        hass.data.pop("cloud", None)
        hass.config.country = "BE"
        hass.config.language = "nl"

    async def _open_step(step_id: str):
        res = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        return await hass.config_entries.options.async_configure(
            res["flow_id"], {"next_step_id": step_id}
        )

    # Resterende setpoints submenus
    sp_menu = await _open_step("setpoints")
    for sp_step in ("sp_eetkamer", "sp_keuken", "sp_sk2", "sp_sk3"):
        sp_form = await hass.config_entries.options.async_configure(
            sp_menu["flow_id"], {"next_step_id": sp_step}
        )
        sp_menu = await hass.config_entries.options.async_configure(sp_form["flow_id"], {})
        assert sp_menu["step_id"] == "setpoints"

    # Wissen van single-select velden via suggested_value
    step = await _open_step("entities")
    await hass.config_entries.options.async_configure(
        step["flow_id"], {"weather_entity": "weather.home"}
    )
    assert mock_config_entry.options[CONF_TRAVEL_SENSOR] is None

    step = await _open_step("lifestyle")
    await hass.config_entries.options.async_configure(step["flow_id"], {})
    assert mock_config_entry.options[CONF_LS_COMING_HOME_SCENE] is None

    step = await _open_step("safety")
    await hass.config_entries.options.async_configure(
        step["flow_id"], {CONF_GUARD_MODE: "autonomous", CONF_SAFETY_NET_MODE: "away_only"}
    )
    assert mock_config_entry.options[CONF_ALARM_PANEL] is None

    step = await _open_step("wall_panel")
    await hass.config_entries.options.async_configure(
        step["flow_id"], {"wall_panel_night_brightness": 10}
    )
    assert mock_config_entry.options["wall_panel_motion_sensor"] is None

    # Error pad in _async_show_form_step
    with patch.object(
        hass.config_entries, "async_update_entry", side_effect=RuntimeError("save err")
    ):
        step = await _open_step("fallback")
        err_form = await hass.config_entries.options.async_configure(
            step["flow_id"], {"fallback_temp": 18.0}
        )
        assert err_form["errors"] == {"base": "unknown"}


async def test_config_flow_guardian_badge_edit_area_and_legacy_str_options(
    hass: HomeAssistant, mock_config_entry
):
    """Dekt resterende config_flow takken: Guardian-status, string-calendar, edit bestaande zone, brain-warning."""
    mock_config_entry.add_to_hass(hass)
    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Kantoor")
    ent_reg = er.async_get(hass)
    cam = ent_reg.async_get_or_create("camera", "test", "kantoor_cam", suggested_object_id="kantoor_cam")
    lamp = ent_reg.async_get_or_create("light", "test", "kantoor_lamp", suggested_object_id="kantoor_lamp")
    ent_reg.async_update_entity(cam.entity_id, area_id=area.id)
    ent_reg.async_update_entity(lamp.entity_id, area_id=area.id)

    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            "presence_sensors": "sensor.single_tag",
            "family_calendar_entity": "calendar.gezin",
            CONF_SECURITY_NOTIFY: "notify.a, notify.b",
            CONF_EMERGENCY_CONTACTS: None,
        },
    )

    # Guardian actief maar Brain Comfort -> toont Guardian badge in init + energy warning
    hass.states.async_set("sensor.aion_logic_brain", "Aion Comfort")
    hass.states.async_set("sensor.aion_guardian", "Bewaakt (Afwezig)")
    init_res = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert "Guardian" in init_res["description_placeholders"]["license_status"]

    # Open safety (actieve guardian -> geen warning) en energy (comfort brain -> warning)
    safety_res = await hass.config_entries.options.async_configure(
        init_res["flow_id"], {"next_step_id": "safety"}
    )
    assert safety_res["description_placeholders"]["warning_text"] == ""
    await hass.config_entries.options.async_configure(
        safety_res["flow_id"], {CONF_GUARD_MODE: "autonomous", CONF_SAFETY_NET_MODE: "away_only"}
    )

    init_res2 = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    energy_res = await hass.config_entries.options.async_configure(
        init_res2["flow_id"], {"next_step_id": "energy"}
    )
    assert "Neural AI" in energy_res["description_placeholders"]["warning_text"]
    await hass.config_entries.options.async_configure(energy_res["flow_id"], {})

    # Edit area met camera/lamp auto-discovery en daarna opnieuw openen als bestaande zone
    init_res3 = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    area_sel = await hass.config_entries.options.async_configure(
        init_res3["flow_id"], {"next_step_id": "area_selection"}
    )
    edit1 = await hass.config_entries.options.async_configure(
        area_sel["flow_id"], {"selected_area": area.id}
    )
    area_sel2 = await hass.config_entries.options.async_configure(
        edit1["flow_id"], {"zone_name": "Kantoor", "lookup_prefix": "kantoor"}
    )
    edit2 = await hass.config_entries.options.async_configure(
        area_sel2["flow_id"], {"selected_area": area.id}
    )
    assert edit2["step_id"] == "edit_area"

    # Virtual operator met string-notify en lege emergency_contacts
    init_res4 = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    vo = await hass.config_entries.options.async_configure(
        init_res4["flow_id"], {"next_step_id": "virtual_operator"}
    )
    vo_done = await hass.config_entries.options.async_configure(
        vo["flow_id"], {CONF_SECURITY_NOTIFY: ["notify.a"], CONF_EMERGENCY_CONTACTS: ""}
    )
    assert vo_done["step_id"] == "init"

    # Brain actief -> Neural badge in init
    hass.states.async_set("sensor.aion_logic_brain", "Geoptimaliseerd (06:00)")
    init_neural = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert "Neural" in init_neural["description_placeholders"]["license_status"]


async def test_wave3_device_area_discovery_calendar_clear_phone_and_guardian_disabled(
    hass: HomeAssistant, mock_config_entry
):
    """Wave 3 regressietest: device-area discovery, kalender wissen, strikte telefooncheck, Guardian disabled badge."""
    mock_config_entry.add_to_hass(hass)
    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Zolder")
    dev_reg = dr.async_get(hass)
    dev = dev_reg.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={("zigbee", "zolder_dev_1")},
    )
    dev_reg.async_update_device(dev.id, area_id=area.id)
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "climate", "zigbee", "zolder_trv", suggested_object_id="zolder_trv", device_id=dev.id
    )
    ent_reg.async_get_or_create(
        "binary_sensor", "zigbee", "zolder_raam", suggested_object_id="zolder_raam",
        device_id=dev.id, original_device_class="window",
    )

    # Guardian 'Uitgeschakeld' (guard_mode=disabled) mag GEEN Comfort-badge tonen
    hass.states.async_set("sensor.aion_logic_brain", "Aion Comfort")
    hass.states.async_set("sensor.aion_guardian", "Uitgeschakeld")
    init_res = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert "Guardian" in init_res["description_placeholders"]["license_status"]

    safety_res = await hass.config_entries.options.async_configure(
        init_res["flow_id"], {"next_step_id": "safety"}
    )
    assert safety_res["description_placeholders"]["warning_text"] == ""

    # Device-level auto-discovery in edit_area
    init_area = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    sel_res = await hass.config_entries.options.async_configure(
        init_area["flow_id"], {"next_step_id": "area_selection"}
    )
    edit_res = await hass.config_entries.options.async_configure(
        sel_res["flow_id"], {"selected_area": area.id}
    )
    schema_defaults = {k.schema: k.default() for k in edit_res["data_schema"].schema if callable(k.default)}
    assert "climate.zolder_trv" in schema_defaults["climate_entities"]
    assert "binary_sensor.zolder_raam" in schema_defaults["window_sensors"]

    # Kalender wissen + Cloud-API systeemkeuze
    hass.config_entries.async_update_entry(
        mock_config_entry, options={**mock_config_entry.options, "family_calendar_entity": ["calendar.gezin"]}
    )
    init_ent = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    ent_step = await hass.config_entries.options.async_configure(
        init_ent["flow_id"], {"next_step_id": "entities"}
    )
    await hass.config_entries.options.async_configure(
        ent_step["flow_id"],
        {"weather_entity": "weather.home", "systeem_keuze_direct": "Cloud-API (Tado/Netatmo/Nest/Overig)"},
    )
    assert mock_config_entry.options["family_calendar_entity"] == []
    assert mock_config_entry.options["systeem_keuze_direct"] == "Cloud-API (Tado/Netatmo/Nest/Overig)"

    # Strikte telefooncheck weigert niet-numerieke en te korte +32 nummers
    init_vo = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    vo_step = await hass.config_entries.options.async_configure(
        init_vo["flow_id"], {"next_step_id": "virtual_operator"}
    )
    bad_alpha = await hass.config_entries.options.async_configure(
        vo_step["flow_id"], {CONF_SECURITY_NOTIFY: ["notify.a"], CONF_EMERGENCY_CONTACTS: "+32abcdefg"}
    )
    assert bad_alpha["errors"] == {CONF_EMERGENCY_CONTACTS: "invalid_benelux_phone"}


async def test_options_flow_multiple_areas_persisted_without_secret_leak(
    hass: HomeAssistant, mock_config_entry
):
    """Regressietest P0: Meerdere ruimtes achter elkaar bewaren zonder in-place dict-mutatie of code-lek."""
    mock_config_entry.add_to_hass(hass)
    area_reg = ar.async_get(hass)
    area1 = area_reg.async_create("Woonkamer")
    area2 = area_reg.async_create("Keuken")

    init_res = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    sel1 = await hass.config_entries.options.async_configure(
        init_res["flow_id"], {"next_step_id": "area_selection"}
    )
    edit1 = await hass.config_entries.options.async_configure(
        sel1["flow_id"], {"selected_area": area1.id}
    )
    sel2 = await hass.config_entries.options.async_configure(
        edit1["flow_id"], {"zone_name": "Woonkamer", "lookup_prefix": "woonkamer"}
    )
    assert sel2["step_id"] == "area_selection"
    assert f"area_{area1.id}" in mock_config_entry.options

    edit2 = await hass.config_entries.options.async_configure(
        sel2["flow_id"], {"selected_area": area2.id}
    )
    sel3 = await hass.config_entries.options.async_configure(
        edit2["flow_id"], {"zone_name": "Keuken", "lookup_prefix": "keuken"}
    )
    assert sel3["step_id"] == "area_selection"
    assert f"area_{area1.id}" in mock_config_entry.options
    assert f"area_{area2.id}" in mock_config_entry.options
    assert CONF_ACTIVATION_CODE not in mock_config_entry.options


async def test_options_flow_core_link_basic_pro_and_room_sensor(
    hass: HomeAssistant, mock_config_entry
):
    """Test Core Basic, Core Pro routing naar core_link, fallback_ch_setpoint en current_temp_sensor."""
    mock_config_entry.add_to_hass(hass)
    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Woonkamer")

    # 0. Bij standaard systeem staat core_link niet in het menu
    init_default = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert "core_link" not in init_default["menu_options"]

    # 1. Core Basic via entities -> routeert direct naar core_link
    ent_step = await hass.config_entries.options.async_configure(
        init_default["flow_id"], {"next_step_id": "entities"}
    )
    core_basic_step = await hass.config_entries.options.async_configure(
        ent_step["flow_id"],
        {"weather_entity": "weather.home", "systeem_keuze_direct": SYSTEM_CORE_BASIC},
    )
    assert core_basic_step["step_id"] == "core_link"
    init_after_basic = await hass.config_entries.options.async_configure(
        core_basic_step["flow_id"], {CONF_CH_RELAY_ENTITY: "switch.ketel_relais"}
    )
    assert init_after_basic["step_id"] == "init"
    assert "core_link" in init_after_basic["menu_options"]
    assert mock_config_entry.options[CONF_CH_RELAY_ENTITY] == "switch.ketel_relais"

    # Fallback bij Core Basic toont geen fallback_ch_setpoint
    fb_basic = await hass.config_entries.options.async_configure(
        init_after_basic["flow_id"], {"next_step_id": "fallback"}
    )
    fb_basic_keys = {k.schema for k in fb_basic["data_schema"].schema}
    assert CONF_FALLBACK_CH_SETPOINT not in fb_basic_keys
    init_mid = await hass.config_entries.options.async_configure(
        fb_basic["flow_id"], {"fallback_temp": 18.5}
    )

    # 2. Core Pro via entities -> routeert direct naar core_link met telemetrie
    ent_step2 = await hass.config_entries.options.async_configure(
        init_mid["flow_id"], {"next_step_id": "entities"}
    )
    core_pro_step = await hass.config_entries.options.async_configure(
        ent_step2["flow_id"],
        {"weather_entity": "weather.home", "systeem_keuze_direct": SYSTEM_CORE_PRO},
    )
    assert core_pro_step["step_id"] == "core_link"
    init_after_pro = await hass.config_entries.options.async_configure(
        core_pro_step["flow_id"],
        {
            CONF_CH_SETPOINT_ENTITY: "number.opentherm_ch_setpoint",
            CONF_CH_ENABLE_ENTITY: "switch.opentherm_cv_enable",
            CONF_CH_EMITTER_TYPE: "vloerverwarming",
            CONF_CH_FLOW_TEMP_SENSOR: "sensor.aanvoer",
            CONF_CH_FAULT_SENSOR: "sensor.storing",
        },
    )
    assert init_after_pro["step_id"] == "init"
    assert mock_config_entry.options[CONF_CH_EMITTER_TYPE] == "vloerverwarming"
    assert mock_config_entry.options[CONF_CH_FLOW_TEMP_SENSOR] == "sensor.aanvoer"

    # 3. Rechtstreeks openen van core_link zonder optionele velden wist oude sensoren naar None
    core_reopen = await hass.config_entries.options.async_configure(
        init_after_pro["flow_id"], {"next_step_id": "core_link"}
    )
    assert core_reopen["step_id"] == "core_link"
    init_after_clear = await hass.config_entries.options.async_configure(
        core_reopen["flow_id"],
        {
            CONF_CH_SETPOINT_ENTITY: "number.opentherm_ch_setpoint",
            CONF_CH_EMITTER_TYPE: "radiatoren",
        },
    )
    assert init_after_clear["step_id"] == "init"
    assert mock_config_entry.options[CONF_CH_ENABLE_ENTITY] is None
    assert mock_config_entry.options[CONF_CH_FLOW_TEMP_SENSOR] is None
    assert mock_config_entry.options[CONF_CH_FAULT_SENSOR] is None

    # 4. Fallback bij Core Pro bevat wel fallback_ch_setpoint
    fb_pro = await hass.config_entries.options.async_configure(
        init_after_clear["flow_id"], {"next_step_id": "fallback"}
    )
    fb_pro_keys = {k.schema for k in fb_pro["data_schema"].schema}
    assert CONF_FALLBACK_CH_SETPOINT in fb_pro_keys
    init_after_fb = await hass.config_entries.options.async_configure(
        fb_pro["flow_id"], {"fallback_temp": 18.0, CONF_FALLBACK_CH_SETPOINT: 36.0}
    )
    assert mock_config_entry.options[CONF_FALLBACK_CH_SETPOINT] == 36.0

    # 5. Externe ruimtetemperatuursensor opslaan via edit_area
    sel_step = await hass.config_entries.options.async_configure(
        init_after_fb["flow_id"], {"next_step_id": "area_selection"}
    )
    edit_step = await hass.config_entries.options.async_configure(
        sel_step["flow_id"], {"selected_area": area.id}
    )
    saved_step = await hass.config_entries.options.async_configure(
        edit_step["flow_id"],
        {
            "zone_name": "Woonkamer",
            "lookup_prefix": "woonkamer",
            "current_temp_sensor": "sensor.woonkamer_temp",
        },
    )
    assert saved_step["step_id"] == "area_selection"
    assert mock_config_entry.options[f"area_{area.id}"]["current_temp_sensor"] == "sensor.woonkamer_temp"
