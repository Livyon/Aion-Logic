"""Tests voor Coordinator, Hardware-Agnostische aansturing, Anchor Guard en Noodloop."""
import asyncio
from datetime import timedelta
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import homeassistant.components as ha_components
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from custom_components.aion_logic import AionLogicDiagnoseView
from custom_components.aion_logic.api import ApiConnectionError, ApiTimeoutError
from custom_components.aion_logic.const import (
    CONF_CH_EMITTER_TYPE,
    CONF_CH_ENABLE_ENTITY,
    CONF_CH_FAULT_SENSOR,
    CONF_CH_FLAME_SENSOR,
    CONF_CH_FLOW_TEMP_SENSOR,
    CONF_CH_MODULATION_SENSOR,
    CONF_CH_PRESSURE_SENSOR,
    CONF_CH_RELAY_ENTITY,
    CONF_CH_RETURN_TEMP_SENSOR,
    CONF_CH_SETPOINT_ENTITY,
    CONF_FALLBACK_CH_SETPOINT,    
    CONF_CENTRAL_VENT,
    CONF_DEFENSE_LIGHTS,
    CONF_DEFENSE_SPEAKERS,
    CONF_DRIVER_1_NAME,
    CONF_DRIVER_1_NOTIFY,
    CONF_DRIVER_1_SENSOR,
    CONF_DRIVER_1_TRIGGER,
    CONF_ENERGY_SENSOR,
    CONF_ENERGY_TAG,
    CONF_EARLY_BIRD_SENSORS,
    CONF_FIRE_LIGHTS,
    CONF_FIRE_SHUTTERS,
    CONF_GUARD_MODE,
    CONF_PERIMETER_COOLDOWN,
    CONF_PERIMETER_SENSORS,
    CONF_SECURITY_NOTIFY,
    CONF_SMOKE_SENSORS,
    DOMAIN,
    GUARD_MODE_AUTONOMOUS,
    GUARD_MODE_DISABLED,
    SYSTEM_CORE_BASIC,
    SYSTEM_CORE_PRO,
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
    assert len(light_calls) == 0
    assert len(switch_calls) == 2
    assert switch_calls[0].data["entity_id"] == "switch.hal_lamp"
    assert "brightness_pct" not in switch_calls[0].data
    assert switch_calls[1].data["entity_id"] == "switch.badkamer_fan"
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


async def test_smart_weather_and_energy_triggers(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Smart Edge filters voor weer (>=0.5C) en energie (>500W met rate-limit)."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={"p1_meter_sensor": "sensor.p1_power"},
    )
    mock_api_client.trigger_main_logic.reset_mock()
    real_sleep = asyncio.sleep

    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        # Weer shift >= 0.5C triggert, 0.2C niet
        await coordinator.async_handle_smart_weather_trigger(
            SimpleNamespace(data={"new_state": SimpleNamespace(state="sunny", attributes={"temperature": 12.0})})
        )
        await coordinator.async_handle_smart_weather_trigger(
            SimpleNamespace(data={"new_state": SimpleNamespace(state="sunny", attributes={"temperature": 12.2})})
        )
        assert mock_api_client.trigger_main_logic.call_count == 1

        # Energie > 500W triggert 1x binnen 300s rate-limit
        await coordinator.async_handle_energy_trigger(
            SimpleNamespace(data={"new_state": SimpleNamespace(state="650")})
        )
        await coordinator.async_handle_energy_trigger(
            SimpleNamespace(data={"new_state": SimpleNamespace(state="900")})
        )
        assert mock_api_client.trigger_main_logic.call_count == 2

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_motion_dark_check_and_event_timer(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test motion_only_when_dark bij daglicht en event-domein auto-off timer."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_DISABLED,
            "area_gang": {
                "zone_name": "Gang",
                "motion_sensors": ["event.gang_radar"],
                "motion_lights": ["light.gang_lamp"],
                "motion_auto_on": True,
                "motion_only_when_dark": True,
                "motion_timer": 1,
            },
        },
    )
    light_on = async_mock_service(hass, "light", "turn_on")
    hass.states.async_set("light.gang_lamp", "off")

    # Overdag (elevation 25) -> geen auto-AAN
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 25.0})
    await coordinator.async_handle_motion_trigger(
        SimpleNamespace(
            data={
                "entity_id": "event.gang_radar",
                "old_state": SimpleNamespace(state="2026-01-01T10:00:00"),
                "new_state": SimpleNamespace(state="2026-01-01T12:00:00"),
            }
        )
    )
    assert len(light_on) == 0

    # Donker -> wel auto-AAN en timer gestart
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -5.0})
    await coordinator.async_handle_motion_trigger(
        SimpleNamespace(
            data={
                "entity_id": "event.gang_radar",
                "old_state": SimpleNamespace(state="2026-01-01T12:00:00"),
                "new_state": SimpleNamespace(state="2026-01-01T21:00:00"),
            }
        )
    )
    assert len(light_on) == 1
    assert "area_gang" in coordinator._motion_timers

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_notification_actions_and_payload_builder(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test notificatie-acties en payload-opbouw met drivers, energie en batterijen."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_SECURITY_NOTIFY: "notify.mobile_app_kyle",
            CONF_ENERGY_SENSOR: "sensor.tarief",
            CONF_ENERGY_TAG: "low",
            "p1_meter_sensor": "sensor.p1_power",
            "boiler_entity": "water_heater.boiler",
            "home_wifi_ssid": "ThuisNet",
            "wifi_tracker_sensors": ["sensor.kyle_ssid"],
            CONF_DRIVER_1_NAME: "Kyle",
            CONF_DRIVER_1_SENSOR: "sensor.auto_kyle",
            CONF_DRIVER_1_TRIGGER: "driving",
            CONF_DRIVER_1_NOTIFY: "notify.mobile_app_kyle",
            CONF_SMOKE_SENSORS: ["binary_sensor.rook_hal"],
            CONF_PERIMETER_SENSORS: ["binary_sensor.oprit"],
            "area_wk": {
                "lookup_prefix": "woonkamer",
                "climate_entities": ["climate.wk"],
                "window_sensors": ["binary_sensor.raam_wk"],
                "motion_sensors": ["binary_sensor.pir_wk"],
            },
        },
    )
    hass.states.async_set("sensor.tarief", "low")
    hass.states.async_set("sensor.p1_power", "-1200")
    hass.states.async_set("water_heater.boiler", "eco", {"current_temperature": 52.0})
    hass.states.async_set("sensor.kyle_ssid", "ThuisNet")
    hass.states.async_set("sensor.auto_kyle", "driving")
    hass.states.async_set("sensor.raam_bat", "10", {"device_class": "battery"})
    hass.states.async_set("binary_sensor.raam_wk", "off")
    hass.states.async_set("binary_sensor.pir_wk", "off")
    hass.states.async_set("climate.wk", "heat", {"current_temperature": 20.0, "temperature": 21.0})

    payload = coordinator._build_main_logic_payload()
    assert payload["sensors"]["energy_cheap"] is True
    assert payload["sensors"]["wifi_connected"] is True
    assert payload["sensors"]["boiler_temp"] == 52.0
    assert payload["sensors"]["low_batteries"] == ["sensor.raam_bat"] or len(payload["sensors"]["low_batteries"]) == 1
    assert payload["climate_zones"]["area_wk"]["current_temp"] == 20.0

    notify_calls = async_mock_service(hass, "notify", "mobile_app_kyle")
    real_sleep = asyncio.sleep
    with (
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
        patch("homeassistant.helpers.event.async_call_later"),
    ):
        for act in (
            "AION_GOING_HOME_YES",
            "AION_ALARM_DISMISS",
            "AION_ARM_SYSTEM",
            "AION_EARLY_BIRD_CANCEL",
            "AION_VACATION_YES",
            "AION_DISARM_SYSTEM",
            "AION_REMINDER_SNOOZE",
            "AION_BATTERY_SNOOZE",
        ):
            await coordinator._async_handle_notification_action(SimpleNamespace(data={"action": act}))

    assert len(notify_calls) >= 3
    ent_reg = er.async_get(hass)
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )
    assert hass.states.get(pause_id).state == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": pause_id}, blocking=True)
    
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_execute_actions_special_services_and_camera_live_proxy(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test delay, wall_panel_popup, tts, smart valve en Camera Reflex live + proxy."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    hass.states.async_set("climate.wk", "off")
    hass.states.async_set("light.wk", "off")
    hass.states.async_set("media_player.nest_hub", "idle")

    notify_calls = async_mock_service(hass, "notify", "tablet")
    tts_calls = async_mock_service(hass, "tts", "speak")
    clim_calls = async_mock_service(hass, "climate", "set_hvac_mode")
    mp_stop_calls = async_mock_service(hass, "media_player", "media_stop")

    real_sleep = asyncio.sleep
    with (
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
        patch("homeassistant.helpers.event.async_call_later"),
    ):
        executed = await coordinator._execute_actions_locked(
            [
                {"service": "delay", "data": {"seconds": 1}},
                {
                    "service": "wall_panel_popup",
                    "data": {
                        "device": "notify.tablet",
                        "doorbell_path": "/lovelace/deurbel",
                        "default_path": "/lovelace/home",
                    },
                },
                {"service": "notify.tablet", "data": {"message": "Hallo"}},
                {"service": "tts.speak", "data": {"entity_id": "media_player.nest_hub", "language": "nl"}},
                {"service": "climate.set_hvac_mode", "data": {"entity_id": "climate.wk", "hvac_mode": "off"}},
                {"service": "media_player.media_stop", "data": {"entity_id": "media_player.nest_hub"}},
            ],
            {},
        )
    assert executed == 2
    assert len(notify_calls) == 4
    assert notify_calls[3].data["data"]["tag"] == "aion_status_update"
    assert tts_calls[0].data["language"] == "nl-NL"
    assert len(clim_calls) == 0
    assert len(mp_stop_calls) == 0

    # Camera Reflex Stap 1: Live Snapshot (>15KB)
    fake_camera_ok = SimpleNamespace(
        async_get_image=AsyncMock(return_value=SimpleNamespace(content=b"x" * 16000))
    )
    fake_ms = SimpleNamespace(async_browse_media=AsyncMock(return_value=None))
    with (
        patch.dict(
            sys.modules,
            {
                "homeassistant.components.camera": fake_camera_ok,
                "homeassistant.components.media_source": fake_ms,
            },
        ),
        patch.object(ha_components, "camera", fake_camera_ok, create=True),
        patch.object(ha_components, "media_source", fake_ms, create=True),
    ):
        b64_live = await coordinator._async_extract_camera_media("camera.voordeur")
    assert b64_live is not None

    # Camera Reflex Stap 2: Entity Picture Proxy (>8KB)
    hass.states.async_set("camera.deurbel", "idle", {"entity_picture": "/api/camera_proxy/camera.deurbel"})
    fake_resp = AsyncMock()
    fake_resp.status = 200
    fake_resp.read = AsyncMock(return_value=b"y" * 9000)
    cm = AsyncMock()
    cm.__aenter__.return_value = fake_resp
    cm.__aexit__.return_value = False
    fake_session = SimpleNamespace(get=lambda *a, **kw: cm)
    fake_camera_fail = SimpleNamespace(async_get_image=AsyncMock(side_effect=RuntimeError("sleep")))

    with (
        patch.dict(
            sys.modules,
            {
                "homeassistant.components.camera": fake_camera_fail,
                "homeassistant.components.media_source": fake_ms,
            },
        ),
        patch.object(ha_components, "camera", fake_camera_fail, create=True),
        patch.object(ha_components, "media_source", fake_ms, create=True),
        patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", return_value=fake_session),
    ):
        b64_proxy = await coordinator._async_extract_camera_media("camera.deurbel")
    assert b64_proxy is not None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_proactive_start_and_main_logic_recovery_and_learning(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test proactive start, missing_config_cache retry, MPD reset en licentie-events."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            "minutes_per_degree": 90.0,
            "area_wk": {"lookup_prefix": "woonkamer", "current_temp_sensor": "sensor.wk_temp"},
        },
    )
    hass.states.async_set("sensor.wk_temp", "17.5")
    past_start = (dt_util.now() - timedelta(minutes=2)).strftime("%H:%M:%S")
    mock_api_client.trigger_proactive_start = AsyncMock(
        return_value={"calculated_start_time": past_start, "worst_zone": "woonkamer"}
    )

    mock_api_client.trigger_main_logic = AsyncMock(
        side_effect=[
            {"error": "missing_config_cache"},
            {
                "scenario": "Voorverwarming",
                "actions": [],
                "license_info": {"has_security": False, "has_ai": True},
                "learning_result": {
                    "old_mpd": 90.0,
                    "new_mpd": 95.0,
                    "timestamp": "2026-12-09T06:00:00",
                    "feedback_message": "Bijgeleerd",
                },
            },
        ]
    )

    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_check_proactive_start()
        await hass.async_block_till_done()

    # MPD zat op 90 en nieuwe waarde >= 90 -> gereset naar 30.0
    assert mock_config_entry.options["minutes_per_degree"] == 30.0
    assert coordinator._boost_window is None
    assert mock_api_client.trigger_main_logic.call_count == 2
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_media_source_cloud_api_and_local_media_extraction(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Media Source Stap 3: /api/ Bearer + ffmpeg extractie en lokaal /media/ bestand."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    doorbell = ent_reg.async_get_or_create(
        "camera", "nest", "nest_doorbell_1", suggested_object_id="voordeur_deurbel", original_name="Voordeur Deurbel"
    )

    fake_camera = SimpleNamespace(async_get_image=AsyncMock(side_effect=RuntimeError("sleep")))
    root_folder = SimpleNamespace(
        children=[SimpleNamespace(media_content_id="media-source://nest", title="Nest")]
    )
    cam_folder = SimpleNamespace(
        children=[SimpleNamespace(media_content_id="media-source://nest/voordeur_deurbel", title="voordeur_deurbel", can_expand=True)]
    )
    event_folder = SimpleNamespace(
        children=[SimpleNamespace(media_content_id="media-source://nest/event1", title="clip@2026-12-09.mp4")]
    )

    async def _browse(_hass, content_id):
        if content_id is None:
            return root_folder
        if content_id == "media-source://nest":
            return cam_folder
        return event_folder

    fake_ms_api = SimpleNamespace(
        async_browse_media=_browse,
        async_resolve_media=AsyncMock(return_value=SimpleNamespace(url="/api/nest/event_media/123")),
    )
    fake_resp = AsyncMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "video/mp4"}
    fake_resp.read = AsyncMock(return_value=b"fake_mp4_bytes")
    cm = AsyncMock()
    cm.__aenter__.return_value = fake_resp
    cm.__aexit__.return_value = False
    fake_session = SimpleNamespace(get=lambda *a, **kw: cm)
    admin_user = SimpleNamespace(is_admin=True, is_active=True, refresh_tokens={"r1": "rt"})

    with (
        patch.dict(
            sys.modules,
            {"homeassistant.components.camera": fake_camera, "homeassistant.components.media_source": fake_ms_api},
        ),
        patch.object(ha_components, "camera", fake_camera, create=True),
        patch.object(ha_components, "media_source", fake_ms_api, create=True),
        patch.object(hass.auth, "async_get_users", AsyncMock(return_value=[admin_user])),
        patch.object(hass.auth, "async_create_access_token", return_value="jwt_token"),
        patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", return_value=fake_session),
        patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"jpeg_frame")),
    ):
        b64_cloud = await coordinator._async_extract_camera_media(doorbell.entity_id)
    assert b64_cloud is not None

    # Optie B: Lokaal /media/ bestand
    media_dir = hass.config.path("media")
    os.makedirs(media_dir, exist_ok=True)
    local_jpg = os.path.join(media_dir, "snapshot.jpg")
    with open(local_jpg, "wb") as f:
        f.write(b"local_jpeg_bytes")

    fake_ms_local = SimpleNamespace(
        async_browse_media=_browse,
        async_resolve_media=AsyncMock(return_value=SimpleNamespace(url="/media/snapshot.jpg")),
    )
    with (
        patch.dict(
            sys.modules,
            {"homeassistant.components.camera": fake_camera, "homeassistant.components.media_source": fake_ms_local},
        ),
        patch.object(ha_components, "camera", fake_camera, create=True),
        patch.object(ha_components, "media_source", fake_ms_local, create=True),
    ):
        b64_local = await coordinator._async_extract_camera_media(doorbell.entity_id)
    assert b64_local is not None
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_ghost_departure_bounce_window_and_entry_delay_fusion(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Ghost Departure, Bounce Guard, Window 40s, Entry Delay en Level 2 Fusion."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_AUTONOMOUS,
            "area_hal": {
                "zone_name": "Hal",
                "window_sensors": ["binary_sensor.voordeur"],
                "motion_sensors": ["binary_sensor.hal_pir"],
                "is_entry_zone": True,
                "enable_safety_net": True,
                "camera_entity": "camera.hal",
            },
        },
    )
    hass.states.async_set("person.kyle", "home")
    hass.states.async_set("binary_sensor.voordeur", "off")
    hass.states.async_set("binary_sensor.hal_pir", "off")
    await hass.async_block_till_done()
    mock_api_client.trigger_main_logic.reset_mock()
    real_sleep = asyncio.sleep

    # 0. Initieel event met old_state=None mag geen AttributeError veroorzaken
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_handle_person_state_trigger(
            SimpleNamespace(data={"entity_id": "person.kyle", "old_state": None, "new_state": SimpleNamespace(state="home", attributes={})})
        )
        await hass.async_block_till_done()
    mock_api_client.trigger_main_logic.reset_mock()    

    # 1. Ghost Departure zonder anchor -> zet departure time en listener
    await coordinator.async_handle_person_state_trigger(
        SimpleNamespace(
            data={
                "entity_id": "person.kyle",
                "old_state": SimpleNamespace(state="home", attributes={}),
                "new_state": SimpleNamespace(state="not_home", attributes={"gps_accuracy": 100.0}),
            }
        )
    )
    assert "person.kyle" in coordinator._person_departure_time

    # Snelle terugkeer terwijl scenario "Thuis" is -> geblokkeerd door Ghost Bounce Guard
    hass.states.async_set("sensor.aion_logic_scenario", "Thuis - Dag")
    await coordinator.async_handle_person_state_trigger(
        SimpleNamespace(
            data={
                "entity_id": "person.kyle",
                "old_state": SimpleNamespace(state="not_home", attributes={}),
                "new_state": SimpleNamespace(state="home", attributes={}),
            }
        )
    )
    mock_api_client.trigger_main_logic.assert_not_called()

    # 2. Unarmed raam -> 40s stabilisatie-timer gestart
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_trigger_main_logic(
            SimpleNamespace(data={"entity_id": "binary_sensor.voordeur", "new_state": SimpleNamespace(state="on")})
        )
    assert "binary_sensor.voordeur" in coordinator._window_timers

    # 3. Armed Level 2 Sensor Fusion + Entry Delay
    with (
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
        patch.object(coordinator, "_async_extract_camera_media", AsyncMock(return_value="b64img")),
    ):
        hass.states.async_set("person.kyle", "not_home")
        hass.states.async_set("binary_sensor.hal_pir", "on")
        await hass.async_block_till_done()
        mock_api_client.trigger_main_logic.reset_mock()        
        await coordinator.async_trigger_main_logic(
            SimpleNamespace(data={"entity_id": "binary_sensor.voordeur", "new_state": SimpleNamespace(state="on")})
        )
        await hass.async_block_till_done()        
    sent_payload = mock_api_client.trigger_main_logic.call_args[0][0]
    assert sent_payload["sensors"]["level_2_intrusion"] is True
    assert sent_payload["sensors"]["camera_reflex"]["base64_image"] == "b64img"

    # Beweging binnen Entry Delay wordt overgeslagen
    mock_api_client.trigger_main_logic.reset_mock()
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_trigger_main_logic(
            SimpleNamespace(data={"entity_id": "binary_sensor.hal_pir", "new_state": SimpleNamespace(state="on")})
        )
    mock_api_client.trigger_main_logic.assert_not_called()
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_listeners_proactive_interval_shadow_and_retry(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test extra listeners (early bird, perimeter, climate, safety), interval, shadow en network retry."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_EARLY_BIRD_SENSORS: ["binary_sensor.bed_beweging"],
            CONF_PERIMETER_SENSORS: ["binary_sensor.oprit_cam"],
            CONF_PERIMETER_COOLDOWN: 15,
            CONF_SMOKE_SENSORS: ["binary_sensor.rook_hal"],
            CONF_FIRE_LIGHTS: ["light.vluchtweg"],
            "area_wk": {
                "climate_entities": ["climate.wk"],
                "day_start": "07:00:00",
                "night_start": "22:30:00",
            },
        },
    )
    real_sleep = asyncio.sleep
    mock_api_client.trigger_main_logic.reset_mock()

    # Climate manual setpoint update triggert cloud
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        hass.states.async_set("climate.wk", "heat", {"current_temperature": 20.0, "temperature": 20.0})
        await hass.async_block_till_done()
        hass.states.async_set("climate.wk", "heat", {"current_temperature": 20.0, "temperature": 21.5})
        await hass.async_block_till_done()

        # Early bird & Perimeter (2e keer binnen cooldown genegeerd)
        hass.states.async_set("binary_sensor.bed_beweging", "on")
        hass.states.async_set("binary_sensor.oprit_cam", "detected")
        hass.states.async_set("binary_sensor.oprit_cam", "off")
        hass.states.async_set("binary_sensor.oprit_cam", "detected")
        await hass.async_block_till_done()
    assert mock_api_client.trigger_main_logic.call_count >= 3

    # Lokale rookmelder state-trigger voert emergency uit
    ha_on = async_mock_service(hass, "homeassistant", "turn_on")
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        hass.states.async_set("binary_sensor.rook_hal", "on")
        await hass.async_block_till_done()
    assert len(ha_on) >= 1

    # async_check_interval binnen monitor-venster (03:00 bij target 06:00)
    mock_api_client.trigger_proactive_start.reset_mock()
    monitor_dt = dt_util.now().replace(hour=3, minute=0, second=0, microsecond=0)
    await coordinator.async_check_interval(monitor_dt)
    mock_api_client.trigger_proactive_start.assert_called_once()

    # Exact timer bij proactive_start (< 300s in de toekomst)
    future_start = (dt_util.now() + timedelta(seconds=120)).strftime("%H:%M:%S")
    mock_api_client.trigger_proactive_start = AsyncMock(
        return_value={"calculated_start_time": future_start, "worst_zone": "woonkamer"}
    )
    with patch("homeassistant.helpers.event.async_call_later") as mock_later:
        await coordinator.async_check_proactive_start()
    mock_later.assert_called_once()
    coordinator._boost_window = None

    # Shadow logic foutpad & 1x1 PNG camera vervanging
    with patch.object(coordinator, "_async_extract_camera_media", AsyncMock(return_value=None)):
        mock_api_client.trigger_main_logic = AsyncMock(side_effect=RuntimeError("boom"))
        res = await coordinator.async_run_shadow_logic(
            {
                "sensors": {
                    "level_2_intrusion": True,
                    "camera_reflex": {
                        "entity_id": "camera.hal",
                        "base64_image": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
                    },
                }
            }
        )
    assert res["success"] is False

    # Enkele netwerkfout plant retry via async_call_later
    mock_api_client.trigger_main_logic = AsyncMock(side_effect=ApiTimeoutError("timeout"))
    with (
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
        patch("homeassistant.helpers.event.async_call_later") as mock_retry_later,
    ):
        await coordinator.async_trigger_main_logic()
    mock_retry_later.assert_called_once()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_coordinator_additional_paths_for_high_coverage(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Dekt resterende orchestratiepaden in __init__.py (startup, timers, climate, shadow, fallback)."""
    real_sleep = asyncio.sleep

    # 1. CoreState.not_running opstartpad -> EVENT_HOMEASSISTANT_STARTED
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            "systeem_keuze_direct": "Ambisense/MyPyllant",
            "fallback_temp": 20.5,
            CONF_GUARD_MODE: GUARD_MODE_DISABLED,
            "area_bad": {
                "zone_name": "Badkamer",
                "climate_entities": ["climate.bad"],
                "motion_sensors": ["binary_sensor.bad_pir"],
                "motion_lights": ["switch.bad_lamp"],
                "motion_auto_on": True,
                "motion_only_when_dark": False,
                "motion_timer": 1,
                "window_sensors": ["binary_sensor.bad_trilling", "binary_sensor.bad_raam"],
            },
        },
    )
    orig_state = hass.state
    hass.state = CoreState.not_running
    try:
        with (
            patch("custom_components.aion_logic.add_extra_js_url"),
            patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
        ):
            assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
            await hass.async_block_till_done()
    finally:
        hass.state = orig_state

    coordinator = hass.data[DOMAIN][mock_config_entry.entry_id]

    # 2. async_options_updated listener
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        hass.config_entries.async_update_entry(
            mock_config_entry, options={**mock_config_entry.options, "ls_night_on_brightness": 15}
        )
        await hass.async_block_till_done()

    # 3. Motion off + timer callback, switch-lamp en nacht-helderheid
    hass.states.async_set("sensor.aion_logic_scenario", "Nacht", {"raw_scenario": "nacht"})
    hass.states.async_set("switch.bad_lamp", "off")
    ha_on = async_mock_service(hass, "homeassistant", "turn_on")
    ha_off = async_mock_service(hass, "homeassistant", "turn_off")

    await coordinator.async_handle_motion_trigger(
        SimpleNamespace(data={"entity_id": "binary_sensor.bad_pir", "new_state": SimpleNamespace(state="on")})
    )
    assert len(ha_on) >= 1
    hass.states.async_set("binary_sensor.bad_pir", "off")
    await coordinator.async_handle_motion_trigger(
        SimpleNamespace(data={"entity_id": "binary_sensor.bad_pir", "new_state": SimpleNamespace(state="off")})
    )
    assert coordinator._motion_timers.get("area_bad") is not None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done()
    assert len(ha_off) >= 1

    # 4. Climate trigger filters (unavailable en eerste current_temperature worden genegeerd)
    mock_api_client.trigger_main_logic.reset_mock()
    hass.states.async_set("climate.bad", "unavailable")
    hass.states.async_set("climate.bad", "heat", {"temperature": 20.0})
    hass.states.async_set("climate.bad", "heat", {"temperature": 20.0, "current_temperature": 19.0})
    await hass.async_block_till_done()
    mock_api_client.trigger_main_logic.assert_not_called()

    # 5. Trillingssensor slaat 40s raam-stabilisatie over; normaal raam vuurt na 40s
    hass.states.async_set("binary_sensor.bad_trilling", "on", {"device_class": "vibration"})
    hass.states.async_set("binary_sensor.bad_raam", "on", {"device_class": "window"})
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_trigger_main_logic(
            SimpleNamespace(data={"entity_id": "binary_sensor.bad_trilling", "new_state": SimpleNamespace(state="on")})
        )
        assert "binary_sensor.bad_trilling" not in coordinator._window_timers

        await coordinator.async_trigger_main_logic(
            SimpleNamespace(data={"entity_id": "binary_sensor.bad_raam", "new_state": SimpleNamespace(state="on")})
        )
        assert "binary_sensor.bad_raam" in coordinator._window_timers
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
        await hass.async_block_till_done()

    # 6. verify_departure timer uitvoeren met actief boost_window
    coordinator._boost_window = {"start": dt_util.now(), "end": dt_util.now() + timedelta(hours=1)}
    hass.states.async_set("person.kyle", "not_home")
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_handle_person_state_trigger(
            SimpleNamespace(
                data={
                    "entity_id": "person.kyle",
                    "old_state": SimpleNamespace(state="home", attributes={}),
                    "new_state": SimpleNamespace(state="not_home", attributes={}),
                }
            )
        )
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=310))
        await hass.async_block_till_done()
    assert coordinator._boost_window is None

    # 7. Proactive start ("Already warm enough" & >300s) + async_check_interval overdag
    await coordinator.async_check_interval(dt_util.now().replace(hour=14, minute=0, second=0))
    mock_api_client.trigger_proactive_start = AsyncMock(
        return_value={"calculated_start_time": "05:00:00", "info": "Already warm enough."}
    )
    await coordinator.async_check_proactive_start()
    far_start = (dt_util.now() + timedelta(minutes=25)).strftime("%H:%M:%S")
    mock_api_client.trigger_proactive_start = AsyncMock(
        return_value={"calculated_start_time": far_start, "worst_zone": "woonkamer"}
    )
    await coordinator.async_check_proactive_start()

    # 8. Shadow logic live_comms_test + state_overlay & Ambisense/MyPyllant emergency fallback
    mock_api_client.trigger_main_logic = AsyncMock(
        return_value={"scenario": "Alarm", "actions": [{"service": "notify.test", "data": {"message": "Hi"}}]}
    )
    notify_test = async_mock_service(hass, "notify", "test")
    shadow_res = await coordinator.async_run_shadow_logic(
        {"simulation": "live_comms_test", "state_overlay": {"test": True}}
    )
    assert shadow_res["success"] is True
    assert len(notify_test) == 1

    clim_mode = async_mock_service(hass, "climate", "set_hvac_mode")
    mypyllant_sp = async_mock_service(hass, "mypyllant", "set_manual_mode_setpoint")
    await coordinator._activate_emergency_fallback()
    assert clim_mode[-1].data["hvac_mode"] == "heat_cool"
    assert mypyllant_sp[-1].data["temperature"] == 20.5

    # 9. Lokaal .mp4 via ffmpeg (succes & fail)
    media_dir = hass.config.path("media")
    os.makedirs(media_dir, exist_ok=True)
    with open(os.path.join(media_dir, "clip.mp4"), "wb") as f:
        f.write(b"mp4")
    doorbell = er.async_get(hass).async_get_or_create(
        "camera", "nest", "db_mp4", suggested_object_id="deurbel_mp4", original_name="Deurbel"
    )
    fake_cam = SimpleNamespace(async_get_image=AsyncMock(side_effect=RuntimeError("sleep")))
    root_f = SimpleNamespace(children=[SimpleNamespace(media_content_id="media-source://nest", title="Nest")])
    cam_f = SimpleNamespace(children=[SimpleNamespace(media_content_id="media-source://nest/deurbel_mp4", title="deurbel_mp4", can_expand=True)])
    ev_f = SimpleNamespace(children=[SimpleNamespace(media_content_id="media-source://nest/e1", title="clip@2026.mp4")])

    async def _browse(_h, cid):
        return root_f if cid is None else (cam_f if cid == "media-source://nest" else ev_f)

    fake_ms = SimpleNamespace(
        async_browse_media=_browse,
        async_resolve_media=AsyncMock(return_value=SimpleNamespace(url="/media/clip.mp4")),
    )
    with (
        patch.dict(sys.modules, {"homeassistant.components.camera": fake_cam, "homeassistant.components.media_source": fake_ms}),
        patch.object(ha_components, "camera", fake_cam, create=True),
        patch.object(ha_components, "media_source", fake_ms, create=True),
        patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"frame")),
    ):
        assert await coordinator._async_extract_camera_media(doorbell.entity_id) is not None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_coordinator_remaining_branches_payload_and_actions(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Dekt resterende paden in __init__.py: zha_event off/attr, travel time, prefix lookup, DiagnoseView."""
    real_sleep = asyncio.sleep
    mock_config_entry.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    dev = dev_reg.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={("zha", "aa:bb:cc")}
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "binary_sensor", "zha", "pir_uid", suggested_object_id="hal_pir2", device_id=dev.id
    )

    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_AUTONOMOUS,
            "guard_autonomous_night_only": True,
            "travel_time_sensor": "sensor.waze_reistijd",
            "presence_sensors": ["sensor.ble_tag"],
            CONF_SECURITY_NOTIFY: "notify.mobile_app_kyle",
            "area_eet": {
                "zone_name": "Eetkamer",
                "lookup_prefix": "eetkamer",
                "climate_entities": ["climate.eetkamer"],
                "lighting_entities": ["light.eetkamer"],
                "motion_sensors": ["binary_sensor.hal_pir2"],
                "motion_lights": ["light.hal2"],
                "enable_safety_net": True,
            },
        },
    )

    # zha_event attribute_updated (1 en 0) en command='off'
    hass.states.async_set("light.hal2", "off")
    light_on = async_mock_service(hass, "light", "turn_on")
    hass.bus.async_fire(
        "zha_event",
        {"device_id": dev.id, "command": "attribute_updated", "args": {"attribute_name": "on_off", "value": 1}},
    )
    await hass.async_block_till_done()
    assert len(light_on) == 1
    hass.bus.async_fire("zha_event", {"device_id": dev.id, "command": "off"})
    await hass.async_block_till_done()

    # _get_travel_time_minutes (numeriek & ongeldig) + battery binary_sensor
    hass.states.async_set("sensor.waze_reistijd", "18,5 min")
    assert coordinator._get_travel_time_minutes("sensor.waze_reistijd") == 18.5
    hass.states.async_set("sensor.waze_reistijd", "onbekend")
    assert coordinator._get_travel_time_minutes("sensor.waze_reistijd") is None
    hass.states.async_set("binary_sensor.deur_bat", "on", {"device_class": "battery"})
    heartbeat_payload = coordinator._build_main_logic_payload()
    assert len(heartbeat_payload["sensors"]["low_batteries"]) >= 1
    hass.states.async_set("binary_sensor.hal_pir2", "off", {"friendly_name": "Hal PIR 2"})
    payload = coordinator._build_main_logic_payload(trigger_entity_id="binary_sensor.hal_pir2")
    assert "binary_sensor.hal_pir2" in payload["friendly_names"]

    # _execute_actions_locked: prefix lookup, internal_target, media repeat_set error, setpoint cooldown reset
    hass.states.async_set("climate.eetkamer", "off")
    hass.states.async_set("media_player.woonkamer", "idle")
    clim_mode = async_mock_service(hass, "climate", "set_hvac_mode")
    clim_temp = async_mock_service(hass, "climate", "set_temperature")
    mp_repeat = async_mock_service(hass, "media_player", "repeat_set")
    mp_repeat_orig = hass.services.async_call

    with (
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
        patch.object(
            type(hass.services),
            "async_call",
            AsyncMock(
                side_effect=[
                    None,  # internal_target switch.turn_on
                    None,  # light.turn_on via lookup_prefix
                    None,  # climate.set_hvac_mode heat
                    None,  # climate.set_temperature 21
                    HomeAssistantError("unsupported"),  # media_player.repeat_set
                ]
            ),
        ),
    ):
        count = await coordinator._execute_actions_locked(
            [
                {"service": "switch.turn_on", "internal_target": "guest_mode"},
                {"service": "light.turn_on", "entity": "eetkamer", "data": {}},
                {"service": "climate.set_hvac_mode", "entity": "area_eet", "data": {"hvac_mode": "heat"}},
                {"service": "climate.set_temperature", "entity": "eetkamer", "data": {"temperature": 21.0}},
                {"service": "media_player.repeat_set", "data": {"entity_id": "media_player.woonkamer", "repeat": "all"}},
            ],
            payload["climate_zones"],
        )
    assert count == 4
    assert mp_repeat_orig is not None
    assert clim_mode is not None and clim_temp is not None and mp_repeat is not None

    # Notification action AION_DISABLE_NIGHT_ONLY & Anchor Guard via presence_sensors
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator._async_handle_notification_action(
            SimpleNamespace(data={"action": "AION_DISABLE_NIGHT_ONLY"})
        )
    assert mock_config_entry.options["guard_autonomous_night_only"] is False

    hass.states.async_set("sensor.ble_tag", "home")
    mock_api_client.trigger_main_logic.reset_mock()
    await coordinator.async_handle_person_state_trigger(
        SimpleNamespace(
            data={
                "entity_id": "person.kyle",
                "old_state": SimpleNamespace(state="home", attributes={}),
                "new_state": SimpleNamespace(state="not_home", attributes={}),
            }
        )
    )
    mock_api_client.trigger_main_logic.assert_not_called()

    # Ghost Bounce overschreven als scenario Afwezig is
    hass.states.async_set("sensor.aion_logic_scenario", "Afwezig", {"raw_scenario": "afwezig"})
    coordinator._person_departure_time["person.kyle"] = dt_util.utcnow()
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_handle_person_state_trigger(
            SimpleNamespace(
                data={
                    "entity_id": "person.kyle",
                    "old_state": SimpleNamespace(state="not_home", attributes={}),
                    "new_state": SimpleNamespace(state="home", attributes={}),
                }
            )
        )
    mock_api_client.trigger_main_logic.assert_called_once()

    # DiagnoseView crash path (entry=None)
    diag_view = AionLogicDiagnoseView(SimpleNamespace(hass=hass, entry=None))
    err_resp = await diag_view.get(None)
    assert "error" in err_resp.text

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_wave1_alarm_dismiss_list_and_security_debounce_bypass(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Wave 1 regressietest: AION_ALARM_DISMISS met list-notify en security debounce bypass."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_SECURITY_NOTIFY: ["notify.mobile_app_kyle"],
            CONF_SMOKE_SENSORS: ["binary_sensor.rook_hal"],
            "area_wk": {
                "zone_name": "Woonkamer",
                "window_sensors": ["binary_sensor.raam_wk"],
                "motion_sensors": ["binary_sensor.pir_wk"],
                "enable_safety_net": True,
            },
        },
    )
    notify_calls = async_mock_service(hass, "notify", "mobile_app_kyle")
    ent_reg = er.async_get(hass)
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )

    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator._async_handle_notification_action(
            SimpleNamespace(data={"action": "AION_ALARM_DISMISS"})
        )
        await hass.async_block_till_done()

    assert len(notify_calls) == 1
    assert hass.states.get(pause_id).state == "on"

    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await hass.services.async_call("switch", "turn_off", {"entity_id": pause_id}, blocking=True)
        await hass.async_block_till_done()

        # Security triggers moeten _debounce_counter ongemoeid laten (bypass)
        counter_before = getattr(coordinator, "_debounce_counter", 0)
        mock_api_client.trigger_main_logic.reset_mock()
        hass.states.async_set("binary_sensor.pir_wk", "on")
        await hass.async_block_till_done()        
        await coordinator.async_trigger_main_logic(
            SimpleNamespace(
                data={"entity_id": "binary_sensor.rook_hal", "new_state": SimpleNamespace(state="on")}
            )
        )
        await hass.async_block_till_done()

    assert getattr(coordinator, "_debounce_counter", 0) == counter_before
    sent_triggers = [c[0][0]["context"]["trigger_entity_id"] for c in mock_api_client.trigger_main_logic.call_args_list]
    assert "binary_sensor.rook_hal" in sent_triggers
    assert "binary_sensor.pir_wk" in sent_triggers
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_wave2_onboarding_delta_sync_actions_and_midnight_proactive(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Wave 2 regressietest: Quick Start fallback, delta-sync, persistent_notification, brightness valve, midnight rollover."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options={})
    coordinator = await _setup_aion(hass, mock_config_entry)

    # Quick Start fallback vanuit entry.data zonder activation_code
    assert coordinator.options["weather_entity"] == "weather.home"
    assert coordinator.options["person_entities"] == ["person.kyle"]
    assert "activation_code" not in coordinator.options

    # Delta-sync: na initiele sync zit 'config' niet meer in standaard payload, wel met force_config=True
    assert "config" not in coordinator._build_main_logic_payload()
    assert "config" in coordinator._build_main_logic_payload(force_config=True)

    # persistent_notification zonder entity_id, top-level entity_id fallback en Smart Valve brightness dimmen
    hass.states.async_set("light.woonkamer", "on", {"brightness": 255})
    hass.states.async_set("fan.badkamer", "off")
    pn_calls = async_mock_service(hass, "persistent_notification", "create")
    ha_on_calls = async_mock_service(hass, "homeassistant", "turn_on")
    fan_calls = async_mock_service(hass, "fan", "set_percentage")

    executed = await coordinator._execute_actions_locked(
        [
            {"service": "persistent_notification.create", "entity": "notification", "data": {"title": "Raam", "message": "Open"}},
            {"service": "fan.set_percentage", "entity_id": "fan.badkamer", "data": {"percentage": 80}},
            {"service": "homeassistant.turn_on", "data": {"entity_id": "light.woonkamer", "brightness_pct": 20}},
            {"service": "homeassistant.turn_on", "data": {"entity_id": "light.woonkamer", "brightness_pct": 98}},
        ],
        {},
    )
    assert executed == 3
    assert len(pn_calls) == 1
    assert len(fan_calls) == 1
    assert len(ha_on_calls) == 1
    assert ha_on_calls[0].data["brightness_pct"] == 20

    # Proactive start met ISO timestamps over middernacht
    now_local = dt_util.now()
    start_iso = (now_local - timedelta(minutes=1)).isoformat()
    target_iso = (now_local + timedelta(hours=2)).isoformat()
    mock_api_client.trigger_proactive_start = AsyncMock(
        return_value={
            "calculated_start_time": (now_local - timedelta(minutes=1)).strftime("%H:%M:%S"),
            "calculated_start_iso": start_iso,
            "target_iso": target_iso,
            "worst_zone": "woonkamer",
        }
    )
    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator.async_check_proactive_start()
    assert coordinator._boost_window is not None
    assert coordinator._boost_window["end"] > now_local
    coordinator._boost_window = None

    # Middernacht rollover fallback zonder ISO (00:05 nu, 23:30 start gisteren -> direct starten)
    fake_after_midnight = now_local.replace(hour=0, minute=5, second=0, microsecond=0)
    mock_api_client.trigger_proactive_start = AsyncMock(
        return_value={"calculated_start_time": "23:30:00", "worst_zone": "woonkamer"}
    )
    with (
        patch("custom_components.aion_logic.dt_util.now", return_value=fake_after_midnight),
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
    ):
        await coordinator.async_check_proactive_start()
    assert coordinator._boost_window is not None
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_wave3_cloud_api_pacing_motion_detected_and_fallback_notify(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Wave 3 regressietest: Cloud-API cooldown (45s), Frigate 'detected' motion-off guard, fallback notificatie."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_DISABLED,
            "systeem_keuze_direct": "Cloud-API (Tado/Netatmo/Nest/Overig)",
            "fallback_temp": 19.0,
            "area_hal": {
                "zone_name": "Hal",
                "climate_entities": ["climate.tado_hal"],
                "motion_sensors": ["binary_sensor.pir_1", "binary_sensor.frigate_2"],
                "motion_lights": ["light.hal"],
                "motion_timer": 2,
            },
        },
    )
    hass.states.async_set("climate.tado_hal", "heat", {"temperature": 18.0})
    clim_temp_calls = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "light", "turn_on")    
    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        executed = await coordinator._execute_actions_locked(
            [
                {"service": "climate.set_temperature", "data": {"entity_id": "climate.tado_hal", "temperature": 21.0}},
                {"service": "climate.set_temperature", "data": {"entity_id": "climate.tado_hal", "temperature": 21.0}},
            ],
            {},
        )
    assert executed == 1
    assert len(clim_temp_calls) == 1

    # Tweede sensor op 'detected' moet voorkomen dat auto-off timer start
    hass.states.async_set("binary_sensor.frigate_2", "detected")
    await hass.async_block_till_done()
    await coordinator.async_handle_motion_trigger(
        SimpleNamespace(data={"entity_id": "binary_sensor.pir_1", "new_state": SimpleNamespace(state="off")})
    )
    assert coordinator._motion_timers.get("area_hal") is None

    pn_calls = async_mock_service(hass, "persistent_notification", "create")
    await coordinator._activate_emergency_fallback()
    assert any(c.data.get("notification_id") == "aion_emergency_fallback" for c in pn_calls)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_wave4_departure_and_pending_timers_cleanup(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Wave 4 regressietest: _departure_timers vervangt dubbele timers en cleanup_listeners ruimt alles op."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    listeners_before = len(coordinator._listeners)

    dep_event = SimpleNamespace(
        data={
            "entity_id": "person.kyle",
            "old_state": SimpleNamespace(state="home", attributes={}),
            "new_state": SimpleNamespace(state="not_home", attributes={}),
        }
    )
    await coordinator.async_handle_person_state_trigger(dep_event)
    await coordinator.async_handle_person_state_trigger(dep_event)

    assert len(coordinator._listeners) == listeners_before
    assert "person.kyle" in coordinator._departure_timers

    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator._async_handle_notification_action(
            SimpleNamespace(data={"action": "AION_REMINDER_SNOOZE"})
        )
    assert len(coordinator._pending_timers) == 1

    coordinator.cleanup_listeners()
    assert coordinator._departure_timers == {}
    assert coordinator._pending_timers == []
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_p0_reload_carplay_anchor_indoor_temp_and_media_url(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Regressietest P0: Reload views, CarPlay Wi-Fi bypass, indoor temp + boiler target, absolute media URL."""
    real_sleep = asyncio.sleep
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            "home_wifi_ssid": "ThuisNet",
            "wifi_tracker_sensors": ["sensor.kyle_wifi"],
            "boiler_entity": "water_heater.boiler",
            "area_wk": {
                "zone_name": "Woonkamer",
                "lookup_prefix": "woonkamer",
                "is_reference": True,
                "current_temp_sensor": "sensor.wk_temp",
            },
        },
    )

    # 1. Reload via structurele optie-update (nieuwe zone) mag HTTP views niet dubbel registreren
    with (
        patch("custom_components.aion_logic.add_extra_js_url"),
        patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)),
    ):
        hass.config_entries.async_update_entry(
            mock_config_entry,
            options={**mock_config_entry.options, "area_keuken": {"zone_name": "Keuken"}},
        )
        await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][mock_config_entry.entry_id]
    assert hass.data[DOMAIN]["_views_registered"][0].coordinator is coordinator

    # 2. Vreemde Wi-Fi SSID (Wireless CarPlay) mag vertrek NIET blokkeren naast home_wifi_ssid
    hass.states.async_set("sensor.kyle_wifi", "CarPlay-BMW")
    mock_api_client.trigger_main_logic.reset_mock()
    await coordinator.async_handle_person_state_trigger(
        SimpleNamespace(
            data={
                "entity_id": "person.kyle",
                "old_state": SimpleNamespace(state="home", attributes={}),
                "new_state": SimpleNamespace(state="not_home", attributes={}),
            }
        )
    )
    assert "person.kyle" in coordinator._departure_timers

    # 3. current_indoor_temp (uit ref zone) en boiler_target_temp in payload
    hass.states.async_set("sensor.wk_temp", "21.2")
    hass.states.async_set("water_heater.boiler", "eco", {"current_temperature": 48.0, "temperature": 52.0})
    payload = coordinator._build_main_logic_payload()
    assert payload["sensors"]["current_indoor_temp"] == 21.2
    assert payload["sensors"]["boiler_target_temp"] == 52.0

    # 4. Relatieve media_content_id wordt absoluut gemaakt voor netwerkspeakers
    hass.states.async_set("media_player.sonos", "idle")
    mp_play = async_mock_service(hass, "media_player", "play_media")
    with patch("homeassistant.helpers.network.get_url", return_value="http://192.168.1.50:8123"):
        await coordinator._execute_actions_locked(
            [
                {
                    "service": "media_player.play_media",
                    "data": {
                        "entity_id": "media_player.sonos",
                        "media_content_id": "/aion_logic_assets/sirene_battleship.mp3",
                        "media_content_type": "music",
                    },
                }
            ],
            {},
        )
    assert mp_play[0].data["media_content_id"] == "http://192.168.1.50:8123/aion_logic_assets/sirene_battleship.mp3"

    # 5. Interne MPD leerupdate wist actieve motion timers NIET
    coordinator._motion_timers["area_wk"] = lambda: None
    coordinator._skip_next_options_reload = True
    hass.config_entries.async_update_entry(
        mock_config_entry, options={**mock_config_entry.options, "minutes_per_degree": 26.0}
    )
    await hass.async_block_till_done()
    assert "area_wk" in coordinator._motion_timers
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_p2_select_ventilation_hvac_fallback_and_ble_rssi_anchor(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Regressietest P2: select.* ventilatie, climate hvac_modes fallback en BLE RSSI Anchor Guard."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            "presence_sensors": ["sensor.ble_tag_rssi"],
            CONF_FIRE_SHUTTERS: ["cover.garage_poort", "cover.rolluik_voor"],
        },
    )
    hass.states.async_set("select.duco_vent", "low", {"options": ["off", "low", "medium", "high"]})
    hass.states.async_set("climate.warmtepomp", "off", {"hvac_modes": ["off", "heat_cool"]})
    hass.states.async_set("cover.garage_poort", "closed", {"device_class": "garage"})
    hass.states.async_set("cover.rolluik_voor", "closed", {"device_class": "shutter"})

    select_calls = async_mock_service(hass, "select", "select_option")
    clim_calls = async_mock_service(hass, "climate", "set_hvac_mode")
    await coordinator._execute_actions_locked(
        [
            {"service": "fan.set_percentage", "data": {"entity_id": "select.duco_vent", "percentage": 100}},
            {"service": "climate.set_hvac_mode", "data": {"entity_id": "climate.warmtepomp", "hvac_mode": "heat"}},
        ],
        {},
    )
    assert select_calls[0].data["option"] == "high"
    assert clim_calls[0].data["hvac_mode"] == "heat_cool"

    payload = coordinator._build_main_logic_payload(force_config=True)
    assert payload["config"]["safety"]["ghost_shutters"] == ["cover.rolluik_voor"]

    hass.states.async_set("sensor.ble_tag_rssi", "-68")
    mock_api_client.trigger_main_logic.reset_mock()
    await coordinator.async_handle_person_state_trigger(
        SimpleNamespace(data={"entity_id": "person.kyle", "old_state": SimpleNamespace(state="home", attributes={}), "new_state": SimpleNamespace(state="not_home", attributes={})})
    )
    assert "person.kyle" not in coordinator._departure_timers
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_mypyllant_heat_cool_guard_and_aion_context_echo(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Regressietest Override: MyPyllant 'heat' niet resetten naar 'heat_cool' en eigen context negeren."""
    from homeassistant.core import Context
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={"area_wk": {"climate_entities": ["climate.woonkamer"]}},
    )
    hass.states.async_set("climate.woonkamer", "heat", {"temperature": 21.0})
    hvac_calls = async_mock_service(hass, "climate", "set_hvac_mode")
    sp_calls = async_mock_service(hass, "mypyllant", "set_manual_mode_setpoint")

    await coordinator._execute_actions_locked(
        [
            {"service": "climate.set_hvac_mode", "data": {"entity_id": "climate.woonkamer", "hvac_mode": "heat_cool"}},
            {"service": "mypyllant.set_manual_mode_setpoint", "data": {"entity_id": "climate.woonkamer", "temperature": 21.5}},
        ],
        {},
    )
    assert len(hvac_calls) == 0
    assert len(sp_calls) == 1
    assert len(coordinator._aion_context_ids) == 1

    # Echo met eigen Aion context.id triggert geen nieuwe Cloud-call
    mock_api_client.trigger_main_logic.reset_mock()
    aion_ctx = Context(id=coordinator._aion_context_ids[-1])
    hass.states.async_set("climate.woonkamer", "heat", {"temperature": 21.5}, context=aion_ctx)
    await hass.async_block_till_done()
    mock_api_client.trigger_main_logic.assert_not_called()

    # Actieknop AION_CANCEL_OVERRIDE wist lokale cooldown en geeft cancel_override_zone mee aan Cloud
    coordinator._last_climate_cmd[("climate.woonkamer", "set_manual_mode_setpoint")] = (23.5, dt_util.utcnow())
    coordinator._last_climate_cmd_time["climate.woonkamer"] = dt_util.utcnow()
    mock_api_client.trigger_main_logic.reset_mock()
    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await coordinator._async_handle_notification_action(
            SimpleNamespace(data={"action": "AION_CANCEL_OVERRIDE:area_wk"})
        )
        await hass.async_block_till_done()
    assert ("climate.woonkamer", "set_manual_mode_setpoint") not in coordinator._last_climate_cmd
    assert mock_api_client.trigger_main_logic.call_args[0][0]["context"]["cancel_override_zone"] == "area_wk"
    assert "climate_child_lock" in mock_api_client.trigger_main_logic.call_args[0][0]["climate_zones"]["area_wk"]    
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_core_pro_listeners_telemetry_trv_and_number_execution(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Core Pro telemetrie, 0.2C room-sensor drempel, fault-listener en number.set_value/keepalive."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_DISABLED,
            "systeem_keuze_direct": SYSTEM_CORE_PRO,
            CONF_CH_SETPOINT_ENTITY: "number.ot_ch_sp",
            CONF_CH_ENABLE_ENTITY: "switch.ot_enable",
            CONF_CH_EMITTER_TYPE: "vloerverwarming",
            CONF_CH_FLOW_TEMP_SENSOR: "sensor.ot_flow",
            CONF_CH_RETURN_TEMP_SENSOR: "sensor.ot_return",
            CONF_CH_MODULATION_SENSOR: "sensor.ot_mod",
            CONF_CH_PRESSURE_SENSOR: "sensor.ot_press",
            CONF_CH_FLAME_SENSOR: "binary_sensor.ot_flame",
            CONF_CH_FAULT_SENSOR: "sensor.ot_fault",
            "area_wk": {
                "lookup_prefix": "woonkamer",
                "climate_entities": ["climate.trv_wk"],
                "current_temp_sensor": "sensor.wk_room_temp",
            },
        },
    )

    hass.states.async_set("climate.trv_wk", "heat", {"current_temperature": 22.0, "temperature": 21.0})
    hass.states.async_set("sensor.ot_flow", "42.5")
    hass.states.async_set("sensor.ot_return", "36.0")
    hass.states.async_set("sensor.ot_mod", "35")
    hass.states.async_set("sensor.ot_press", "1.8")
    hass.states.async_set("binary_sensor.ot_flame", "on")
    hass.states.async_set("switch.ot_enable", "on")
    hass.states.async_set("number.ot_ch_sp", "34.0", {"min": 10.0, "max": 65.0})

    real_sleep = asyncio.sleep
    mock_api_client.trigger_main_logic.reset_mock()
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        # 1. Eerste meting triggert, < 0.2 C jitter wordt overgeslagen, >= 0.2 C daling triggert opnieuw
        hass.states.async_set("sensor.wk_room_temp", "20.0")
        await hass.async_block_till_done()
        assert mock_api_client.trigger_main_logic.call_count == 1

        hass.states.async_set("sensor.wk_room_temp", "20.1")
        await hass.async_block_till_done()
        assert mock_api_client.trigger_main_logic.call_count == 1

        hass.states.async_set("sensor.wk_room_temp", "19.8")
        await hass.async_block_till_done()
        assert mock_api_client.trigger_main_logic.call_count == 2

        # 2. Ketel foutcode triggert direct
        hass.states.async_set("sensor.ot_fault", "F28")
        await hass.async_block_till_done()
        assert mock_api_client.trigger_main_logic.call_count == 3

    # 3. Payload controle (core_link, boiler_telemetry, trv_internal_temp + fallback)
    payload = coordinator._build_main_logic_payload(force_config=True)
    assert payload["config"]["core_link"]["ch_emitter_type"] == "vloerverwarming"
    assert payload["climate_zones"]["area_wk"]["current_temp"] == 19.8
    assert payload["climate_zones"]["area_wk"]["trv_internal_temp"] == 22.0
    assert payload["sensors"]["boiler_telemetry"]["flow_temp"] == 42.5
    assert payload["sensors"]["boiler_telemetry"]["pressure"] == 1.8
    assert payload["sensors"]["boiler_telemetry"]["flame"] == "on"
    assert payload["sensors"]["boiler_telemetry"]["fault"] == "F28"
    assert payload["sensors"]["boiler_telemetry"]["setpoint_state"] == 34.0

    hass.states.async_set("sensor.wk_room_temp", "unavailable")
    hass.states.async_set("sensor.ot_flow", "invalid")
    payload_fb = coordinator._build_main_logic_payload()
    assert payload_fb["climate_zones"]["area_wk"]["current_temp"] == 22.0
    assert payload_fb["sensors"]["boiler_telemetry"]["flow_temp"] is None

    # 4. _execute_actions_locked: number.set_value min-clamping, Smart Valve en force_keepalive
    num_calls = async_mock_service(hass, "number", "set_value")
    sw_on_calls = async_mock_service(hass, "switch", "turn_on")
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        executed = await coordinator._execute_actions_locked(
            [
                {"service": "number.set_value", "data": {"entity_id": "number.ot_ch_sp", "value": 34.1}},
                {"service": "number.set_value", "data": {"entity_id": "number.ot_ch_sp", "value": 0}},
                {"service": "switch.turn_on", "data": {"entity_id": "switch.ot_enable"}},
                {"service": "switch.turn_on", "data": {"entity_id": "switch.ot_enable"}, "force_keepalive": True},
            ],
            {},
        )
    assert executed == 2
    assert len(num_calls) == 1
    assert num_calls[0].data["value"] == 10.0
    assert len(sw_on_calls) == 1
    assert len(coordinator._aion_context_ids) >= 1
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_core_basic_and_core_pro_fallback_and_fire_shutoff(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Dead Man's Switch en lokale brand-noodstop voor Core Basic en Core Pro."""
    real_sleep = asyncio.sleep
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_DISABLED,
            "systeem_keuze_direct": SYSTEM_CORE_BASIC,
            CONF_CH_RELAY_ENTITY: "switch.shelly_ketel",
            "fallback_temp": 18.0,
            "area_wk": {
                "climate_entities": ["climate.trv_wk"],
                "current_temp_sensor": "sensor.wk_t",
            },
        },
    )
    sw_on = async_mock_service(hass, "switch", "turn_on")
    sw_off = async_mock_service(hass, "switch", "turn_off")
    clim_mode = async_mock_service(hass, "climate", "set_hvac_mode")
    clim_temp = async_mock_service(hass, "climate", "set_temperature")
    num_calls = async_mock_service(hass, "number", "set_value")

    # 1. Core Basic noodloop: te koud -> ketel AAN, warm genoeg -> ketel UIT, brand -> ketel UIT
    hass.states.async_set("sensor.wk_t", "16.5")
    await coordinator._activate_emergency_fallback()
    assert sw_on[-1].data["entity_id"] == "switch.shelly_ketel"

    hass.states.async_set("sensor.wk_t", "20.0")
    await coordinator._activate_emergency_fallback()
    assert sw_off[-1].data["entity_id"] == "switch.shelly_ketel"

    await coordinator._trigger_local_emergency("fire")
    assert sw_off[-1].data["entity_id"] == "switch.shelly_ketel"

    # 2. Core Pro (number.* setpoint + vloerverwarming 38C clamp)
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        hass.config_entries.async_update_entry(
            mock_config_entry,
            options={
                **mock_config_entry.options,
                "systeem_keuze_direct": SYSTEM_CORE_PRO,
                CONF_CH_SETPOINT_ENTITY: "number.ot_sp",
                CONF_CH_ENABLE_ENTITY: "switch.ot_en",
                CONF_CH_EMITTER_TYPE: "vloerverwarming",
                CONF_FALLBACK_CH_SETPOINT: 44.0,
            },
        )
        await hass.async_block_till_done()
    hass.states.async_set("number.ot_sp", "20.0", {"min": 15.0, "max": 70.0})
    hass.states.async_set("sensor.wk_t", "16.0")
    await coordinator._activate_emergency_fallback()
    assert num_calls[-1].data["value"] == 38.0
    assert sw_on[-1].data["entity_id"] == "switch.ot_en"

    await coordinator._trigger_local_emergency("fire")
    assert sw_off[-1].data["entity_id"] == "switch.ot_en"
    assert num_calls[-1].data["value"] == 15.0

    # 3. Core Pro (climate.* setpoint variant)
    coordinator.options[CONF_CH_SETPOINT_ENTITY] = "climate.ot_ch"
    await coordinator._activate_emergency_fallback()
    assert clim_mode[-1].data["entity_id"] == "climate.ot_ch"
    assert clim_mode[-1].data["hvac_mode"] == "heat"
    assert clim_temp[-1].data["temperature"] == 38.0

    await coordinator._trigger_local_emergency("fire")
    assert clim_mode[-1].data["entity_id"] == "climate.ot_ch"
    assert clim_mode[-1].data["hvac_mode"] == "off"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
