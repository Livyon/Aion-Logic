"""Tests voor de Aion Logic platformen (sensor, switch, binary_sensor, device_tracker, calendar)."""
import asyncio
from datetime import timedelta
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import patch

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed, mock_restore_cache

from custom_components.aion_logic.const import (
    CONF_ALARM_PANEL,
    CONF_FAMILY_CALENDAR,
    CONF_GUARD_MODE,
    CONF_SMOKE_SENSORS,
    DOMAIN,
    GUARD_MODE_AUTONOMOUS,
    GUARD_MODE_DISABLED,
    GUARD_MODE_MANUAL,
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

    hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "Nacht Warmup", "raw_scenario": "nacht_warmup"})
    await hass.async_block_till_done()
    assert hass.states.get(bg_id).state == f"/{DOMAIN}_assets/nacht_warmup.jpg"

    hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "Early Woke Up", "raw_scenario": "early_woke_up"})
    await hass.async_block_till_done()
    assert hass.states.get(bg_id).state == f"/{DOMAIN}_assets/early_woke_up.jpg"
    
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
    ent_reg = er.async_get(hass)
    tracker_id = ent_reg.async_get_entity_id(
        "device_tracker", DOMAIN, f"{mock_config_entry.entry_id}_sensor.ble_sleutel_rssi_tracker"
    )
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
    
    # Interval tick binnen 180s (<180s) houdt tracker verbonden
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "home"

    platforms = [p for p in async_get_platforms(hass, DOMAIN) if p.domain == "device_tracker"]
    tracker_ent = platforms[0].entities[tracker_id]
    assert tracker_ent._is_valid_presence("not_home") is False
    await tracker_ent._async_handle_sensor_state_change(SimpleNamespace(data={"new_state": None}))

    # Unavailable wordt genegeerd tijdens geldige 180s window
    hass.states.async_set("sensor.ble_sleutel_rssi", "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "home"
    
    # Na 185s zonder update valt tracker terug op not_home
    future_time = dt_util.utcnow() + timedelta(seconds=185)
    with patch("homeassistant.util.dt.utcnow", return_value=future_time):
        async_fire_time_changed(hass, future_time)
        await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "not_home"

    # Expliciete 'off' zet tracker direct uit
    hass.states.async_set("sensor.ble_sleutel_rssi", "niet_numeriek")
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "not_home"

    assert hass.states.get(tracker_id).attributes.get("icon") == "mdi:bluetooth-off"
    
    hass.states.async_set("sensor.ble_sleutel_rssi", "-70")
    await hass.async_block_till_done()
    hass.states.async_set("sensor.ble_sleutel_rssi", "off")
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "not_home"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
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


async def test_learning_sensor_and_guardian_modes(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Brain keepalive/comfort/resultaten en Guardian manual/night-only/alarm."""
    hass.states.async_set("person.kyle", "not_home")
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0})
    await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_AUTONOMOUS,
            "guard_autonomous_night_only": True,
            CONF_ALARM_PANEL: "alarm_control_panel.huis",
        },
    )
    ent_reg = er.async_get(hass)
    brain_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_learning_status"
    )
    guardian_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_guardian_status"
    )
    assert brain_id and guardian_id
    assert hass.states.get(guardian_id).state == "Rust (Night-Only)"

    # Extern alarm triggered -> GEVAAR
    hass.states.async_set("alarm_control_panel.huis", "triggered")
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "GEVAAR"

    # Brain updates: Comfort -> Keepalive -> Geoptimaliseerd
    hass.bus.async_fire(
        "aion_logic_learning_update",
        {"feedback_message": "Aion Comfort (AI Uitgeschakeld)", "new_mpd": 30.0, "timestamp": "2026-12-09T06:00:00"},
    )
    await hass.async_block_till_done()
    assert hass.states.get(brain_id).state == "Aion Comfort"

    hass.bus.async_fire(
        "aion_logic_learning_update",
        {"status": "active_keepalive", "new_mpd": 32.0, "timestamp": "2026-12-09T06:05:00"},
    )
    await hass.async_block_till_done()
    assert hass.states.get(brain_id).state == "In Afwachting"

    hass.bus.async_fire(
        "aion_logic_learning_update",
        {"feedback_message": "Klaar", "new_mpd": 28.0, "timestamp": "2026-12-09T06:15:00"},
    )
    await hass.async_block_till_done()
    assert hass.states.get(brain_id).state == "Geoptimaliseerd (06:15)"
    
    # Reset extern alarm voordat Manual/Disabled modi worden getest
    hass.states.async_set("alarm_control_panel.huis", "disarmed")
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    # Check Manual en Disabled modes
    await _setup_aion(
        hass, mock_config_entry, options={CONF_GUARD_MODE: GUARD_MODE_MANUAL}
    )
    assert hass.states.get(guardian_id).state == "Stand-by"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    await _setup_aion(
        hass, mock_config_entry, options={CONF_GUARD_MODE: GUARD_MODE_DISABLED}
    )
    assert hass.states.get(guardian_id).state == "Uitgeschakeld"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_pause_switch_manual_off_and_area_discovery_binary_sensor(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test handmatig uitschakelen van Guard Pauze en Area Registry in binary_sensor."""
    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Bijkeuken")
    ent_reg = er.async_get(hass)
    lamp = ent_reg.async_get_or_create(
        "light", "test", "bijkeuken_lamp_uid", suggested_object_id="bijkeuken_lamp"
    )
    ent_reg.async_update_entity(lamp.entity_id, area_id=area.id)
    hass.states.async_set(lamp.entity_id, "on")

    await _setup_aion(
        hass,
        mock_config_entry,
        options={f"area_{area.id}": {"zone_name": "Bijkeuken"}},
    )
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )
    active_id = ent_reg.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{mock_config_entry.entry_id}_active_{area.id}"
    )
    assert hass.states.get(active_id).state == "on"

    await hass.services.async_call("switch", "turn_on", {"entity_id": pause_id}, blocking=True)
    await hass.services.async_call("switch", "turn_off", {"entity_id": pause_id}, blocking=True)
    assert hass.states.get(pause_id).state == "off"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_proxy_calendar_all_day_and_error_handling(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test hele-dag events (YYYY-MM-DD) en fouttolerantie in AionLogicProxyCalendar."""
    await _setup_aion(
        hass,
        mock_config_entry,
        options={CONF_FAMILY_CALENDAR: ["calendar.feestdagen", "calendar.kapot"]},
    )
    ent_reg = er.async_get(hass)
    cal_id = ent_reg.async_get_entity_id(
        "calendar", DOMAIN, f"{mock_config_entry.entry_id}_family_calendar_proxy"
    )
    now = dt_util.now()
    service_reg_cls = type(hass.services)
    orig_async_call = service_reg_cls.async_call

    async def _wrapped(self, domain, service, service_data=None, *args, **kwargs):
        if domain == "calendar" and service == "get_events" and service_data:
            target = service_data.get("entity_id")
            if target == "calendar.feestdagen":
                return {"calendar.feestdagen": {"events": [{"summary": "Vrije dag", "start": "2026-12-25", "end": "2026-12-26"}]}}
            if target == "calendar.kapot":
                raise RuntimeError("calendar offline")
        return await orig_async_call(self, domain, service, service_data, *args, **kwargs)

    with patch.object(service_reg_cls, "async_call", _wrapped):
        res = await hass.services.async_call(
            "calendar",
            "get_events",
            {"entity_id": cal_id, "start_date_time": now.isoformat(), "end_date_time": (now + timedelta(days=30)).isoformat()},
            blocking=True,
            return_response=True,
        )
    assert len(res[cal_id]["events"]) == 1
    assert res[cal_id]["events"][0]["summary"] == "Vrije dag"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_pause_switch_unload_cancels_timer_and_restore_entity(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dat async_will_remove_from_hass de pauzetimer opruimt en RestoreEntity werkt."""
    await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )
    guest_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guest_mode"
    )

    # Zet pause aan en unload direct zonder handmatige turn_off -> mag geen lingering timer geven
    await hass.services.async_call("switch", "turn_on", {"entity_id": pause_id}, blocking=True)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    mock_restore_cache(hass, [State(guest_id, "on")])
    await _setup_aion(hass, mock_config_entry)
    assert hass.states.get(guest_id).state == "on"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_pause_switch_double_on_and_calendar_parse_error(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test timer-reset bij herhaald turn_on op pause switch en parse-error in calendar."""
    await _setup_aion(
        hass,
        mock_config_entry,
        options={CONF_FAMILY_CALENDAR: ["calendar.mix"]},
    )
    ent_reg = er.async_get(hass)
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )
    cal_id = ent_reg.async_get_entity_id(
        "calendar", DOMAIN, f"{mock_config_entry.entry_id}_family_calendar_proxy"
    )
    await hass.services.async_call("switch", "turn_on", {"entity_id": pause_id}, blocking=True)
    await hass.services.async_call("switch", "turn_on", {"entity_id": pause_id}, blocking=True)

    now = dt_util.now()
    service_reg_cls = type(hass.services)
    orig_async_call = service_reg_cls.async_call

    async def _wrapped(self, domain, service, service_data=None, *args, **kwargs):
        if domain == "calendar" and service == "get_events" and service_data and service_data.get("entity_id") == "calendar.mix":
            return {
                "calendar.mix": {
                    "events": [
                        {"summary": "Kapot"},
                        {"summary": "Geldig", "start": (now + timedelta(hours=1)).isoformat(), "end": (now + timedelta(hours=2)).isoformat()},
                    ]
                }
            }
        return await orig_async_call(self, domain, service, service_data, *args, **kwargs)

    with patch.object(service_reg_cls, "async_call", _wrapped):
        res = await hass.services.async_call(
            "calendar",
            "get_events",
            {"entity_id": cal_id, "start_date_time": now.isoformat(), "end_date_time": (now + timedelta(days=1)).isoformat()},
            blocking=True,
            return_response=True,
        )
    assert [e["summary"] for e in res[cal_id]["events"]] == ["Geldig"]
    assert hass.states.get(cal_id).attributes.get("message") == "Geldig"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_guardian_all_branches_and_device_tracker_edge_cases(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test Guardian Anchor Guard, Nacht/Alarm/Pauze/Manueel en device_tracker edge cases."""
    hass.states.async_set("person.kyle", "not_home")
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": "ongeldig"})
    await _setup_aion(
        hass,
        mock_config_entry,
        options={
            CONF_GUARD_MODE: GUARD_MODE_AUTONOMOUS,
            "home_wifi_ssid": "ThuisSSID",
            "wifi_tracker_sensors": ["sensor.kyle_wifi"],
            "presence_sensors": ["sensor.ble_tag"],
            "area_wk": {"window_sensors": ["binary_sensor.raam_wk"]},
        },
    )
    ent_reg = er.async_get(hass)
    guardian_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_guardian_status"
    )
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )
    master_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_master"
    )
    guest_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guest_mode"
    )

    # Anchor Guard via Wi-Fi SSID -> Veilig; Nacht/Alarm scenario -> Bewaakt/GEVAAR
    hass.states.async_set("sensor.kyle_wifi", "ThuisSSID")
    hass.states.async_set("sensor.ble_tag", "home")
    hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "Nacht", "raw_scenario": "nacht"})
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "Bewaakt (Nacht)"

    hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "Alarm", "raw_scenario": "alarm"})
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "GEVAAR!"

    # Guest mode + pause switch
    await hass.services.async_call("switch", "turn_on", {"entity_id": guest_id}, blocking=True)
    await hass.services.async_call("switch", "turn_on", {"entity_id": pause_id}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "Gepauzeerd (15m)"

    # Fallback pad in _get_switch_state wanneer switch niet in entity_registry staat
    await hass.services.async_call("switch", "turn_off", {"entity_id": pause_id}, blocking=True)    
    ent_reg.async_remove(pause_id)
    hass.states.async_set("switch.aion_guard_fallback_guard_pause", "on")
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "Gepauzeerd (15m)"    
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    # Manual mode met master switch ON -> Bewaakt (Manueel)
    await _setup_aion(hass, mock_config_entry, options={CONF_GUARD_MODE: GUARD_MODE_MANUAL})
    await hass.services.async_call("switch", "turn_on", {"entity_id": master_id}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(guardian_id).state == "Bewaakt (Manueel)"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    # ImportError fallback in device_tracker testen en herstellen
    import custom_components.aion_logic.device_tracker as dt_mod
    fake_dt = SimpleNamespace(ScannerEntity=object, const=SimpleNamespace(SourceType=SimpleNamespace(BLUETOOTH_LE="bluetooth_le")))
    try:
        with patch.dict(sys.modules, {"homeassistant.components.device_tracker": fake_dt, "homeassistant.components.device_tracker.const": fake_dt.const}):
            reloaded = importlib.reload(dt_mod)
            assert reloaded.AionTagTracker(hass, "e1", "sensor.t").mac_address is None
    finally:
        importlib.reload(dt_mod)


async def test_wave1_pause_restore_timer_guardian_away_alarm_and_brain_readonly(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Wave 1 regressietest: Pause restore auto-off, Guardian GEVAAR bij afwezigheid, Brain ReadOnlyDict."""
    hass.states.async_set("person.kyle", "not_home")
    await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    pause_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_pause"
    )
    brain_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_learning_status"
    )
    guardian_id = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_config_entry.entry_id}_guardian_status"
    )
    master_id = ent_reg.async_get_entity_id(
        "switch", DOMAIN, f"{mock_config_entry.entry_id}_guard_master"
    )
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    # Herstel pause als 'on' en brain als 'Aion Comfort' (ReadOnlyDict attributes)
    mock_restore_cache(
        hass,
        [
            State(pause_id, "on"),
            State(brain_id, "Aion Comfort", {"feedback_message": "Aion Comfort (AI Uitgeschakeld)"}),
        ],
    )
    await _setup_aion(hass, mock_config_entry)
    assert hass.states.get(pause_id).state == "on"

    real_sleep = asyncio.sleep
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        # Na 15m moet herstelde pauze automatisch uitgaan
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15, seconds=1))
        await hass.async_block_till_done()
        assert hass.states.get(pause_id).state == "off"

        # Brain active_keepalive na restore mag geen ReadOnlyDict TypeError geven; ontbrekende timestamp geeft --:--
        hass.bus.async_fire("aion_logic_learning_update", {"status": "active_keepalive", "new_mpd": 30.0, "timestamp": "2026-12-10T06:00:00"})
        await hass.async_block_till_done()
        assert hass.states.get(brain_id).state == "In Afwachting"
        hass.bus.async_fire("aion_logic_learning_update", {"feedback_message": "Klaar", "new_mpd": 29.0, "timestamp": None})
        await hass.async_block_till_done()
        assert hass.states.get(brain_id).state == "Geoptimaliseerd (--:--)"

        # Guardian moet GEVAAR! tonen tijdens afwezigheid (autonomous) en in manual mode met master ON
        hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "INBRAAK ALARM", "raw_scenario": "inbraak_alarm"})
        await hass.async_block_till_done()
        assert hass.states.get(guardian_id).state == "GEVAAR!"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    await _setup_aion(hass, mock_config_entry, options={CONF_GUARD_MODE: GUARD_MODE_MANUAL})
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await hass.services.async_call("switch", "turn_on", {"entity_id": master_id}, blocking=True)
        await hass.async_block_till_done()
        hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "INBRAAK ALARM", "raw_scenario": "inbraak_alarm"})
        await hass.async_block_till_done()
        assert hass.states.get(guardian_id).state == "GEVAAR!"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_wave3_device_area_binary_sensor_non_numeric_tracker_and_calendar(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Wave 3 regressietest: device-area binary_sensor, niet-numerieke aanwezigheidstracker, naive/ongoing calendar."""
    mock_config_entry.add_to_hass(hass)
    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Garageruimte")
    dev_reg = dr.async_get(hass)
    dev = dev_reg.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={("matter", "garage_lamp_dev")}
    )
    dev_reg.async_update_device(dev.id, area_id=area.id)
    ent_reg = er.async_get(hass)
    lamp = ent_reg.async_get_or_create(
        "light", "matter", "garage_lamp_uid", suggested_object_id="garage_lamp", device_id=dev.id
    )
    hass.states.async_set(lamp.entity_id, "on")
    hass.states.async_set("binary_sensor.mmwave_hal", "on")

    await _setup_aion(
        hass,
        mock_config_entry,
        options={
            f"area_{area.id}": {"zone_name": "Garageruimte"},
            "presence_sensors": ["binary_sensor.mmwave_hal"],
            CONF_FAMILY_CALENDAR: ["calendar.mix_tz"],
        },
    )
    active_id = ent_reg.async_get_entity_id("binary_sensor", DOMAIN, f"{mock_config_entry.entry_id}_active_{area.id}")
    tracker_id = ent_reg.async_get_entity_id("device_tracker", DOMAIN, f"{mock_config_entry.entry_id}_binary_sensor.mmwave_hal_tracker")
    cal_id = ent_reg.async_get_entity_id("calendar", DOMAIN, f"{mock_config_entry.entry_id}_family_calendar_proxy")
    assert hass.states.get(active_id).state == "on"
    assert hass.states.get(tracker_id).state == "home"

    hass.states.async_set("binary_sensor.mmwave_hal", "clear")
    await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "not_home"

    now = dt_util.now()
    ongoing_start_naive = (now - timedelta(minutes=15)).replace(tzinfo=None).isoformat(timespec="seconds")
    ongoing_end_naive = (now + timedelta(minutes=45)).replace(tzinfo=None).isoformat(timespec="seconds")
    all_day = (now + timedelta(days=1)).date().isoformat()
    all_day_end = (now + timedelta(days=2)).date().isoformat()

    service_reg_cls = type(hass.services)
    orig_async_call = service_reg_cls.async_call

    async def _wrapped(self, domain, service, service_data=None, *args, **kwargs):
        if domain == "calendar" and service == "get_events" and service_data and service_data.get("entity_id") == "calendar.mix_tz":
            return {
                "calendar.mix_tz": {
                    "events": [
                        {"summary": "Hele Dag", "start": all_day, "end": all_day_end},
                        {"summary": "Lopend Overleg", "start": ongoing_start_naive, "end": ongoing_end_naive},
                    ]
                }
            }
        return await orig_async_call(self, domain, service, service_data, *args, **kwargs)

    platforms = [p for p in async_get_platforms(hass, DOMAIN) if p.domain == "calendar"]
    with patch.object(service_reg_cls, "async_call", _wrapped):
        await platforms[0].entities[cal_id].async_update()
    assert platforms[0].entities[cal_id].event.summary == "Lopend Overleg"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_p2_platform_refinements(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Regressietest P2: Config-switches gefilterd, steady-state radar >180s, calendar browse guard, background fallback."""
    from homeassistant.const import EntityCategory
    mock_config_entry.add_to_hass(hass)
    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Wasplaats")
    ent_reg = er.async_get(hass)
    cfg_sw = ent_reg.async_get_or_create(
        "switch", "zigbee", "wasplaats_child_lock", suggested_object_id="wasplaats_child_lock"
    )
    ent_reg.async_update_entity(cfg_sw.entity_id, area_id=area.id, entity_category=EntityCategory.CONFIG)
    lamp = ent_reg.async_get_or_create(
        "light", "zigbee", "wasplaats_lamp", suggested_object_id="wasplaats_lamp"
    )
    ent_reg.async_update_entity(lamp.entity_id, area_id=area.id)
    hass.states.async_set(cfg_sw.entity_id, "on")
    hass.states.async_set(lamp.entity_id, "off")
    hass.states.async_set("binary_sensor.hal_radar", "on")

    await _setup_aion(
        hass,
        mock_config_entry,
        options={
            f"area_{area.id}": {"zone_name": "Wasplaats"},
            "presence_sensors": ["binary_sensor.hal_radar"],
            CONF_FAMILY_CALENDAR: ["calendar.gezin"],
        },
    )
    active_id = ent_reg.async_get_entity_id("binary_sensor", DOMAIN, f"{mock_config_entry.entry_id}_active_{area.id}")
    tracker_id = ent_reg.async_get_entity_id("device_tracker", DOMAIN, f"{mock_config_entry.entry_id}_binary_sensor.hal_radar_tracker")
    bg_id = ent_reg.async_get_entity_id("sensor", DOMAIN, f"{mock_config_entry.entry_id}_background_url")
    cal_id = ent_reg.async_get_entity_id("calendar", DOMAIN, f"{mock_config_entry.entry_id}_family_calendar_proxy")

    # Config-switch op 'on' mag ruimte NIET als actief markeren
    assert hass.states.get(active_id).state == "off"

    # Steady-state radar blijft 'home' na >180s zonder nieuwe event-updates
    future_time = dt_util.utcnow() + timedelta(seconds=240)
    with patch("homeassistant.util.dt.utcnow", return_value=future_time):
        async_fire_time_changed(hass, future_time)
        await hass.async_block_till_done()
    assert hass.states.get(tracker_id).state == "home"

    # Alarm- en slash-scenario's mappen naar bestaande achtergronden zonder 404
    hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "INBRAAK ALARM", "raw_scenario": "🚨 INBRAAK ALARM"})
    await hass.async_block_till_done()
    assert hass.states.get(bg_id).state == f"/{DOMAIN}_assets/nacht-koud.jpg"
    hass.bus.async_fire("aion_logic_scenario_update", {"scenario": "Dag - Mild/Warm", "raw_scenario": "dag_mild_warm"})
    await hass.async_block_till_done()
    assert hass.states.get(bg_id).state == f"/{DOMAIN}_assets/dag-mild-warm.jpg"

    # Bladeren in verre toekomst vervuilt _next_event niet
    now = dt_util.now()
    service_reg_cls = type(hass.services)
    orig_async_call = service_reg_cls.async_call
    async def _wrapped(self, domain, service, service_data=None, *args, **kwargs):
        if domain == "calendar" and service == "get_events" and service_data and service_data.get("entity_id") == "calendar.gezin":
            return {"calendar.gezin": {"events": [{"summary": "Toekomst", "start": (now + timedelta(days=40)).isoformat(), "end": (now + timedelta(days=41)).isoformat()}]}}
        return await orig_async_call(self, domain, service, service_data, *args, **kwargs)

    platforms = [p for p in async_get_platforms(hass, DOMAIN) if p.domain == "calendar"]
    with patch.object(service_reg_cls, "async_call", _wrapped):
        await platforms[0].entities[cal_id].async_get_events(hass, now + timedelta(days=35), now + timedelta(days=45))
    assert platforms[0].entities[cal_id].event is None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
