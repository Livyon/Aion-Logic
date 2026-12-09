"""Tests voor Coordinator, Hardware-Agnostische aansturing, Anchor Guard en Noodloop."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import homeassistant.components as ha_components
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant.common import async_mock_service

from custom_components.aion_logic.api import ApiConnectionError
from custom_components.aion_logic.const import (
    CONF_CENTRAL_VENT,
    CONF_DEFENSE_LIGHTS,
    CONF_DEFENSE_SPEAKERS,
    CONF_FIRE_LIGHTS,
    CONF_FIRE_SHUTTERS,
    CONF_GUARD_MODE,
    DOMAIN,
    GUARD_MODE_DISABLED,
)


async def _setup_aion(hass: HomeAssistant, entry, options: dict | None = None):
    """Helper om Aion Logic schoon op te zetten met gemockte frontend-registratie."""
    if not hass.config_entries.async_get_entry(entry.entry_id):
        entry.add_to_hass(hass)
    if options:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, **options}
        )    
    real_sleep = asyncio.sleep
    with (
        patch("custom_components.aion_logic.add_extra_js_url"),
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


async def test_setup_and_unload_entry(hass: HomeAssistant, mock_config_entry, mock_api_client):
    """Test dat integratie zonder fouten opstart en weer wordt ontladen."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    assert coordinator is not None

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.entry_id not in hass.data.get(DOMAIN, {})


async def test_cloud_api_mypyllant_setpoint_and_cooldown(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Hardware-Agnostische check (Cloud-API): MyPyllant payload-mapping en 45s cooldown."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    hass.states.async_set("climate.woonkamer", "heat", {"temperature": 19.0})
    calls = async_mock_service(hass, "mypyllant", "set_manual_mode_setpoint")

    actions = [
        {
            "service": "mypyllant.set_manual_mode_setpoint",
            "data": {"entity_id": "climate.woonkamer", "setpoint": 21.0},
        },
        # Identiek tweede commando binnen 45s cooldown moet worden overgeslagen
        {
            "service": "mypyllant.set_manual_mode_setpoint",
            "data": {"entity_id": "climate.woonkamer", "setpoint": 21.0},
        },
    ]

    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        executed = await coordinator._execute_actions_locked(actions, {})
        await hass.async_block_till_done()

    assert executed == 1
    assert len(calls) == 1
    assert calls[0].data["temperature"] == 21.0
    assert "setpoint" not in calls[0].data
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_cloud_api_nest_camera_fail_fast(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Hardware-Agnostische check (Cloud-API): Nest indoor/outdoor activeert Fail-Fast."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    nest_cam = ent_reg.async_get_or_create(
        "camera",
        "nest",
        "nest_living_1",
        suggested_object_id="nest_woonkamer",
        original_name="Woonkamer Camera",
    )

    fake_camera = SimpleNamespace(
        async_get_image=AsyncMock(side_effect=RuntimeError("sleep"))
    )
    fake_media_source = SimpleNamespace(async_browse_media=AsyncMock())
    
    with (
        patch.dict(
            sys.modules,
            {
                "homeassistant.components.camera": fake_camera,
                "homeassistant.components.media_source": fake_media_source,
            },
        ),
        patch.object(ha_components, "camera", fake_camera, create=True),
        patch.object(ha_components, "media_source", fake_media_source, create=True),
    ):
        result = await coordinator._async_extract_camera_media(nest_cam.entity_id)

    assert result is None
    fake_media_source.async_browse_media.assert_not_called()
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_local_zigbee_spam_filter_and_zha_event(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Hardware-Agnostische check (Lokaal/Zigbee): Spam-filter en stateless zha_event."""
    mock_config_entry.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={("zha", "00:11:22:33:44:55")},
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "binary_sensor",
        "zha",
        "hal_motion_uid",
        suggested_object_id="hal_motion",
        device_id=device.id,
    )
    hass.states.async_set("binary_sensor.hal_motion", "off")
    
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_DISABLED,
            "systeem_keuze_direct": "Zigbee/Lokaal",
            "area_hal": {
                "zone_name": "Hal",
                "motion_sensors": ["binary_sensor.hal_motion"],
                "motion_lights": ["light.hal_lamp"],
                "motion_auto_on": True,
                "motion_only_when_dark": False,
                "motion_timer": 2,
            },
        },
    )
    assert coordinator is not None

    light_on_calls = async_mock_service(hass, "light", "turn_on")

    # 1. Lamp al aan binnen 5% tolerantie -> Zigbee Spam Filter blokkeert commando
    hass.states.async_set("light.hal_lamp", "on", {"brightness": 250})
    hass.bus.async_fire("zha_event", {"device_id": device.id, "command": "on_with_timed_off"})
    await hass.async_block_till_done()
    assert len(light_on_calls) == 0

    # 2. Lamp uit -> zha_event schakelt licht direct in
    hass.states.async_set("light.hal_lamp", "off")
    hass.bus.async_fire("zha_event", {"device_id": device.id, "command": "on_with_timed_off"})
    await hass.async_block_till_done()
    assert len(light_on_calls) == 1
    assert light_on_calls[0].data["brightness_pct"] == 100
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_local_switch_strips_brightness_and_translates_fan(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Hardware-Agnostische check (Lokaal): Switch stript brightness_pct en fan.set_percentage."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={"systeem_keuze_direct": "Zigbee/Lokaal"},
    )
    hass.states.async_set("switch.hal_lamp", "off")
    hass.states.async_set("switch.badkamer_fan", "off")

    light_calls = async_mock_service(hass, "light", "turn_on")
    switch_calls = async_mock_service(hass, "switch", "turn_on")

    actions = [
        {
            "service": "light.turn_on",
            "data": {"entity_id": "switch.hal_lamp", "brightness_pct": 80},
        },
        {
            "service": "fan.set_percentage",
            "data": {"entity_id": "switch.badkamer_fan", "percentage": 75},
        },
    ]
    executed = await coordinator._execute_actions_locked(actions, {})
    await hass.async_block_till_done()

    assert executed == 2
    assert len(light_calls) == 1
    assert "brightness_pct" not in light_calls[0].data
    assert len(switch_calls) == 1
    assert switch_calls[0].data["entity_id"] == "switch.badkamer_fan"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_local_life_safety_fire_and_intrusion(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test lokale noodreflexen (Brand & Inbraak) zonder internetverbinding."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_FIRE_LIGHTS: ["light.vluchtweg"],
            CONF_FIRE_SHUTTERS: ["cover.rolluik_voor"],
            CONF_CENTRAL_VENT: "fan.wtw_unit",
            CONF_DEFENSE_LIGHTS: ["light.sirene_licht"],
            CONF_DEFENSE_SPEAKERS: ["media_player.hal_speaker"],
            "defense_sirens": ["siren.zigbee_sirene"],
            "area_woonkamer": {"climate_entities": ["climate.woonkamer"]},
        },
    )

    ha_on = async_mock_service(hass, "homeassistant", "turn_on")
    ha_off = async_mock_service(hass, "homeassistant", "turn_off")
    cover_open = async_mock_service(hass, "cover", "open_cover")
    clim_mode = async_mock_service(hass, "climate", "set_hvac_mode")
    siren_on = async_mock_service(hass, "siren", "turn_on")
    mp_vol = async_mock_service(hass, "media_player", "volume_set")
    mp_play = async_mock_service(hass, "media_player", "play_media")

    await coordinator._trigger_local_emergency("fire")
    await coordinator._trigger_local_emergency("intrusion")
    await hass.async_block_till_done()

    assert len(ha_on) == 2
    assert len(ha_off) == 1
    assert len(cover_open) == 1
    assert clim_mode[0].data["hvac_mode"] == "off"
    assert len(siren_on) == 1
    assert mp_vol[0].data["volume_level"] == 1.0
    assert "sirene_battleship.mp3" in mp_play[0].data["media_content_id"]
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_anchor_guard_blocks_false_gps_departure(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dat Anchor Guard een GPS-vertrek blokkeert zolang Wi-Fi nog thuis is."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={"wifi_tracker_sensors": ["sensor.kyle_wifi"]},
    )
    hass.states.async_set("sensor.kyle_wifi", "home")

    mock_api_client.trigger_main_logic.reset_mock()
    event = SimpleNamespace(
        data={
            "entity_id": "person.kyle",
            "old_state": SimpleNamespace(state="home", attributes={}),
            "new_state": SimpleNamespace(state="not_home", attributes={}),
        }
    )
    await coordinator.async_handle_person_state_trigger(event)

    mock_api_client.trigger_main_logic.assert_not_called()
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_dead_mans_switch_activates_emergency_fallback(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dat 3 opeenvolgende Cloud-fouten de lokale noodloop activeren."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            "systeem_keuze_direct": "Zigbee/Lokaal",
            "fallback_temp": 19.5,
            "area_woonkamer": {"climate_entities": ["climate.woonkamer"]},
        },
    )
    mock_api_client.trigger_main_logic = AsyncMock(side_effect=ApiConnectionError("offline"))

    clim_mode = async_mock_service(hass, "climate", "set_hvac_mode")
    clim_temp = async_mock_service(hass, "climate", "set_temperature")

    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        coordinator._fail_count = 2
        await coordinator.async_trigger_main_logic()
        await hass.async_block_till_done()

    assert clim_mode[0].data["hvac_mode"] == "heat"
    assert clim_temp[0].data["temperature"] == 19.5
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
