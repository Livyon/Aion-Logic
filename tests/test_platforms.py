"""Tests voor de Aion Logic platformen (sensor, switch, binary_sensor, device_tracker, calendar)."""
import asyncio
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


async def _setup_aion(hass: HomeAssistant, entry, options: dict | None = None):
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


async def test_sensors_scenario_and_guardian_license_lock(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Scenario, Background URL en Guardian status + licentie unlock."""
    await _setup_aion(
        hass,
        mock_config_entry,
        options={CONF_SMOKE_SENSORS: ["binary_sensor.rook_hal"]},
    )

    ent_reg = er.async_get(hass)
    scenario_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_current_scenario"
    )
    bg_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_background_url"
    )
    guardian_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_guardian_status"
    )
    assert scenario_id and bg_id and guardian_id
    
    hass.bus.async_fire(
        "aion_logic_scenario_update",
        {"scenario": "Thuis - Avond", "raw_scenario": "Thuis - Avond"},
    )
    await hass.async_block_till_done()

    assert hass.states.get(scenario_id).state == "Thuis - Avond"
    assert hass.states.get(bg_id).state == f"/{DOMAIN}_assets/thuis-avond.jpg"

    # Licentie lock naar Comfort
    hass.bus.async_fire(
        "aion_logic_security_update",
        {"status": "disabled", "display_state": "Comfort (Geen Guard)"},
    )
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "Comfort (Geen Guard)"

    # Unlock en rookmelder trigger
    hass.bus.async_fire("aion_logic_security_update", {"status": "active"})
    hass.states.async_set("binary_sensor.rook_hal", "on")
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "GEVAAR"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_pause_switch_auto_resets_after_15_minutes(
    hass: HomeAssistant, mock_config_entry, mock_api_client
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

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15, seconds=1))
    await hass.async_block_till_done()

    assert hass.states.get(pause_id).state == "off"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_binary_sensor_area_active(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dat AionAreaActiveSensor reageert op lichten in de geconfigureerde zone."""
    hass.states.async_set("light.keuken_spot", "off")
    await _setup_aion(
        hass,
        mock_config_entry,
        options={
            "area_keuken": {
                "zone_name": "Keuken",
                "lighting_entities": ["light.keuken_spot"],
            },
        },
    )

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
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test BLE Tag RSSI-drempel (-125) en 180s stale timeout."""
    await _setup_aion(
        hass,
        mock_config_entry,
        options={"presence_sensors": ["sensor.ble_sleutel_rssi"]},
    )
    trackers = hass.states.async_all("device_tracker")
    assert len(trackers) == 1
    tracker_id = trackers[0].entity_id
    assert tracker_id is not None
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
    future_time = dt_util.utcnow() + timedelta(seconds=185)
    with patch("homeassistant.util.dt.utcnow", return_value=future_time):
        async_fire_time_changed(hass, future_time)
        await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "not_home"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_proxy_calendar_merges_events(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dat de Gezinsagenda proxy meerdere agenda's chronologisch samenvoegt."""
    await _setup_aion(
        hass,
        mock_config_entry,
        options={CONF_FAMILY_CALENDAR: ["calendar.werk", "calendar.prive"]},
    )
    ent_reg = er.async_get(hass)
    cal_id = ent_reg.async_get_entity_id(
        "calendar", DOMAIN, f"{mock_config_entry.entry_id}_family_calendar_proxy"
    )

    now = dt_util.now()
    t1 = (now + timedelta(hours=3)).isoformat()
    t2 = (now + timedelta(hours=4)).isoformat()
    t0 = (now + timedelta(hours=1)).isoformat()
    t0_end = (now + timedelta(hours=2)).isoformat()

    service_reg_cls = type(hass.services)
    orig_async_call = service_reg_cls.async_call

    async def _wrapped_async_call(self, domain, service, service_data=None, *args, **kwargs):
        if domain == "calendar" and service == "get_events" and service_data:
            target = service_data.get("entity_id")
            if target == "calendar.werk":
                return {"calendar.werk": {"events": [{"summary": "Meeting", "start": t1, "end": t2}]}}
            if target == "calendar.prive":
                return {"calendar.prive": {"events": [{"summary": "Tandarts", "start": t0, "end": t0_end}]}}
        return await orig_async_call(self, domain, service, service_data, *args, **kwargs)

    with patch.object(service_reg_cls, "async_call", _wrapped_async_call):
        events = await hass.services.async_call(
            "calendar",
            "get_events",
            {"entity_id": cal_id, "start_date_time": now.isoformat(), "end_date_time": (now + timedelta(days=1)).isoformat()},
            blocking=True,
            return_response=True,
        )
    assert [e["summary"] for e in events[cal_id]["events"]] == ["Tandarts", "Meeting"]
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
