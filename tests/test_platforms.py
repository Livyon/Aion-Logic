"""Tests voor de Aion Logic platformen (sensor, switch, binary_sensor, device_tracker, calendar)."""
from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.aion_logic.const import (
    CONF_FAMILY_CALENDAR,
    CONF_SMOKE_SENSORS,
    DOMAIN,
)


async def _setup_aion(hass: HomeAssistant, entry):
    entry.add_to_hass(hass)
    with patch("custom_components.aion_logic.add_extra_js_url"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_sensors_scenario_and_guardian_license_lock(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Scenario, Background URL en Guardian status + licentie unlock."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_SMOKE_SENSORS: ["binary_sensor.rook_hal"],
        },
    )
    await _setup_aion(hass, mock_config_entry)

    hass.bus.async_fire(
        "aion_logic_scenario_update",
        {"scenario": "Thuis - Avond", "raw_scenario": "Thuis - Avond"},
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aion_logic_scenario").state == "Thuis - Avond"
    assert (
        hass.states.get("sensor.aion_logic_background_url").state
        == f"/{DOMAIN}_assets/thuis-avond.jpg"
    )

    # Licentie lock naar Comfort
    hass.bus.async_fire(
        "aion_logic_security_update",
        {"status": "disabled", "display_state": "Comfort (Geen Guard)"},
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.aion_guardian").state == "Comfort (Geen Guard)"

    # Unlock en rookmelder trigger
    hass.bus.async_fire("aion_logic_security_update", {"status": "active"})
    hass.states.async_set("binary_sensor.rook_hal", "on")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.aion_guardian").state == "GEVAAR"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_pause_switch_auto_resets_after_15_minutes(
    hass: HomeAssistant, mock_config_entry, mock_api_client, freezer
):
    """Test dat Aion Guard Pauze zichzelf na 15 minuten automatisch uitschakelt."""
    await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )
    assert pause_id is not None

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": pause_id}, blocking=True
    )
    assert hass.states.get(pause_id).state == "on"

    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(pause_id).state == "off"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_binary_sensor_area_active(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dat AionAreaActiveSensor reageert op lichten in de geconfigureerde zone."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            "area_keuken": {
                "zone_name": "Keuken",
                "lighting_entities": ["light.keuken_spot"],
            },
        },
    )
    hass.states.async_set("light.keuken_spot", "off")
    await _setup_aion(hass, mock_config_entry)

    ent_reg = er.async_get(hass)
    active_id = ent_reg.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{mock_config_entry.entry_id}_active_keuken"
    )
    assert hass.states.get(active_id).state == "off"

    hass.states.async_set("light.keuken_spot", "on")
    await hass.async_block_till_done()
    assert hass.states.get(active_id).state == "on"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_ble_tag_tracker_rssi_and_180s_stale_timeout(
    hass: HomeAssistant, mock_config_entry, mock_api_client, freezer
):
    """Test BLE Tag RSSI-drempel (-125) en 180s stale timeout."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            "presence_sensors": ["sensor.ble_sleutel_rssi"],
        },
    )
    await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    tracker_id = ent_reg.async_get_entity_id(
        "device_tracker", DOMAIN, f"{mock_config_entry.entry_id}_sensor.ble_sleutel_rssi_tracker"
    )
    assert hass.states.get(tracker_id).state == "not_home"

    # Extreem zwak signaal (< -125) negeren
    hass.states.async_set("sensor.ble_sleutel_rssi", "-130")
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "not_home"

    # Valide RSSI zet tracker op home
    hass.states.async_set("sensor.ble_sleutel_rssi", "-72")
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "home"

    # Na 185s zonder update valt tracker terug op not_home
    freezer.tick(timedelta(seconds=185))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "not_home"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_proxy_calendar_merges_events(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dat de Gezinsagenda proxy meerdere agenda's chronologisch samenvoegt."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_FAMILY_CALENDAR: ["calendar.werk", "calendar.prive"],
        },
    )
    await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    cal_id = ent_reg.async_get_entity_id(
        "calendar", DOMAIN, f"{mock_config_entry.entry_id}_family_calendar_proxy"
    )

    now = dt_util.now()
    t1 = (now + timedelta(hours=3)).isoformat()
    t2 = (now + timedelta(hours=4)).isoformat()
    t0 = (now + timedelta(hours=1)).isoformat()
    t0_end = (now + timedelta(hours=2)).isoformat()

    async def _fake_get_events(call):
        return {
            "calendar.werk": {"events": [{"summary": "Meeting", "start": t1, "end": t2}]},
            "calendar.prive": {"events": [{"summary": "Tandarts", "start": t0, "end": t0_end}]},
        }

    hass.services.async_register(
        "calendar", "get_events", _fake_get_events, supports_response=True
    )
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": cal_id, "start_date_time": now.isoformat(), "end_date_time": (now + timedelta(days=1)).isoformat()},
        blocking=True,
        return_response=True,
    )
    assert [e["summary"] for e in events[cal_id]["events"]] == ["Tandarts", "Meeting"]
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
