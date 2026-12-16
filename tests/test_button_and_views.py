"""Tests voor button.py en de HTTP API views (SimulationView & DiagnoseView)."""
import asyncio
import json
import os
import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import async_mock_service

from custom_components.aion_logic import AionLogicDashboardView, AionLogicDiagnoseView, AionLogicSimulationView
from custom_components.aion_logic.const import DOMAIN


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
    return hass.data[DOMAIN][entry.entry_id]


async def test_dashboard_install_button_creates_and_overwrites_file(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test dashboard-installer knop (nieuw, overschrijven en foutpad)."""
    await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    btn_id = ent_reg.async_get_entity_id(
        "button", DOMAIN, f"{mock_config_entry.entry_id}_install_dashboard"
    )
    assert btn_id is not None

    notif_calls = async_mock_service(hass, "persistent_notification", "create")

    # Eerste installatie
    await hass.services.async_call("button", "press", {"entity_id": btn_id}, blocking=True)
    dest_file = os.path.join(
        hass.config.path(), ".storage", "aion_logic-dashboard-code.txt"
    )
    legacy_file = os.path.join(
        hass.config.path(), "custom_components", DOMAIN, "www", "aion_logic-dashboard-code.txt"
    )    
    assert os.path.exists(dest_file)
    assert not os.path.exists(legacy_file)
    assert "aion_logic_install_dashboard" in notif_calls[0].data["notification_id"]
    assert "/api/aion_logic/dashboard_code?token=" in notif_calls[0].data["message"]

    # Beveiligde download view: 403 zonder/met fout token, 200 met geldig token
    dash_view = AionLogicDashboardView(hass.data[DOMAIN][mock_config_entry.entry_id])
    bad_resp = await dash_view.get(SimpleNamespace(query={"token": "ongeldig"}))
    assert bad_resp.status == 403
    valid_token = next(iter(hass.data[DOMAIN]["_dashboard_tokens"].keys()))
    ok_resp = await dash_view.get(SimpleNamespace(query={"token": valid_token}))
    assert ok_resp.status == 200
    assert "views:" in ok_resp.text    

    # Tweede installatie triggert overschrijf-waarschuwing
    await hass.services.async_call("button", "press", {"entity_id": btn_id}, blocking=True)
    assert "overschreven" in notif_calls[1].data["message"]

    os.remove(dest_file)
    not_found_resp = await dash_view.get(SimpleNamespace(query={"token": valid_token}))
    assert not_found_resp.status == 404
    
    # Lege Cloud YAML triggert foutmelding
    mock_api_client.build_dashboard = AsyncMock(return_value={"dashboard_yaml": ""})
    await hass.services.async_call("button", "press", {"entity_id": btn_id}, blocking=True)
    assert notif_calls[2].data["notification_id"] == "aion_logic_install_error"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_theme_install_and_simulation_buttons(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test thema-installer knop en simulatieknoppen."""
    await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    theme_btn = ent_reg.async_get_entity_id(
        "button", DOMAIN, f"{mock_config_entry.entry_id}_install_theme"
    )
    sim_btn = ent_reg.async_get_entity_id(
        "button", DOMAIN, f"{mock_config_entry.entry_id}_sim_fire"
    )
    assert theme_btn and sim_btn

    reload_calls = async_mock_service(hass, "frontend", "reload_themes")
    notif_calls = async_mock_service(hass, "persistent_notification", "create")

    await hass.services.async_call("button", "press", {"entity_id": theme_btn}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": theme_btn}, blocking=True)
    assert len(reload_calls) == 2
    assert "overschreven" in notif_calls[1].data["message"]

    real_sleep = asyncio.sleep
    mock_api_client.trigger_main_logic.reset_mock()
    with patch("custom_components.aion_logic.asyncio.sleep", side_effect=lambda *_: real_sleep(0)):
        await hass.services.async_call("button", "press", {"entity_id": sim_btn}, blocking=True)
        await hass.async_block_till_done()

    called_payload = mock_api_client.trigger_main_logic.call_args[0][0]
    assert called_payload["simulation"] == "fire"
    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_simulation_and_diagnose_http_views(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test AionLogicSimulationView (200 & 500) en AionLogicDiagnoseView."""
    coordinator = await _setup_aion(
        hass,
        mock_config_entry,
        options={
            "weather_entity": "weather.home",
            "person_entities": ["person.kyle"],
            "travel_time_sensor": "sensor.reistijd_werk",
        },
    )
    hass.states.async_set("weather.home", "sunny")
    hass.states.async_set("sensor.reistijd_werk", "unavailable")

    sim_view = AionLogicSimulationView(coordinator)
    ok_req = SimpleNamespace(
        json=AsyncMock(
            return_value={
                "simulation": "live_comms_test",
                "sensors": {"outdoor_temp": -5.0},
                "context_overlay": {"trigger_entity_id": "binary_sensor.raam_voor"},
            }
        )
    )
    resp = await sim_view.post(ok_req)
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["success"] is True

    bad_req = SimpleNamespace(json=AsyncMock(side_effect=ValueError("invalid json")))
    err_resp = await sim_view.post(bad_req)
    assert err_resp.status == 500

    diag_view = AionLogicDiagnoseView(coordinator)
    diag_resp = await diag_view.get(None)
    assert diag_resp.status == 200
    report = json.loads(diag_resp.text)
    assert report["status"] == "issue"
    check_names = {c["name"] for c in report["checks"]}
    assert "Licentie Code" in check_names
    assert "Aion Cloud Link" in check_names
    assert "Remote Toegang" in check_names

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_button_error_and_missing_dirs_plus_diagnose_cloud_states(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Test button foutpaden (ontbrekend thema, OSError) en DiagnoseView Nabu Casa staten."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    ent_reg = er.async_get(hass)
    dash_btn = ent_reg.async_get_entity_id(
        "button", DOMAIN, f"{mock_config_entry.entry_id}_install_dashboard"
    )
    theme_btn = ent_reg.async_get_entity_id(
        "button", DOMAIN, f"{mock_config_entry.entry_id}_install_theme"
    )
    notif_calls = async_mock_service(hass, "persistent_notification", "create")

    # Verwijder doelmap zodat os.makedirs tak wordt geraakt, forceer daarna OSError bij open/copy
    storage_dir = os.path.join(hass.config.path(), ".storage")
    if os.path.exists(storage_dir):
        shutil.rmtree(storage_dir)
    await hass.services.async_call("button", "press", {"entity_id": dash_btn}, blocking=True)
    assert os.path.exists(storage_dir)

    with patch("builtins.open", side_effect=OSError("disk full")):
        await hass.services.async_call("button", "press", {"entity_id": dash_btn}, blocking=True)
    assert notif_calls[-1].data["notification_id"] == "aion_logic_install_error"

    with patch("custom_components.aion_logic.button.os.path.exists", return_value=False):
        await hass.services.async_call("button", "press", {"entity_id": theme_btn}, blocking=True)
    assert notif_calls[-1].data["notification_id"] == "aion_logic_install_error"

    with patch("custom_components.aion_logic.button.shutil.copy2", side_effect=OSError("readonly")):
        await hass.services.async_call("button", "press", {"entity_id": theme_btn}, blocking=True)
    assert notif_calls[-1].data["notification_id"] == "aion_logic_install_error"

    # DiagnoseView met cloud component in verschillende statussen
    diag_view = AionLogicDiagnoseView(coordinator)
    try:
        hass.config.components.add("cloud")
        for cloud_obj, expected in (
            (SimpleNamespace(is_logged_in=True, is_connected=True), "Verbonden (Nabu Casa)"),
            (SimpleNamespace(is_logged_in=True, is_connected=False), "Ingelogd (Niet verbonden)"),
            (SimpleNamespace(is_logged_in=False, is_connected=False), "Aanwezig (Niet ingelogd)"),
        ):
            hass.data["cloud"] = cloud_obj
            resp = await diag_view.get(None)
            checks = {c["name"]: c["value"] for c in json.loads(resp.text)["checks"]}
            assert checks["Remote Toegang"] == expected
    finally:
        if "cloud" in hass.config.components:
            hass.config.components.remove("cloud")
        hass.data.pop("cloud", None)

    await hass.config_entries.async_unload(mock_config_entry.entry_id)


async def test_wave4_diagnose_view_cloud_link_fail_states(
    hass: HomeAssistant, mock_config_entry, mock_api_client
):
    """Wave 4 regressietest: DiagnoseView rapporteert warning/error bij Cloud _fail_count > 0."""
    coordinator = await _setup_aion(hass, mock_config_entry)
    diag_view = AionLogicDiagnoseView(coordinator)

    coordinator._fail_count = 1
    resp_warn = await diag_view.get(None)
    checks_warn = {c["name"]: c for c in json.loads(resp_warn.text)["checks"]}
    assert checks_warn["Aion Cloud Link"]["status"] == "warning"

    coordinator._fail_count = 3
    resp_err = await diag_view.get(None)
    checks_err = {c["name"]: c for c in json.loads(resp_err.text)["checks"]}
    assert checks_err["Aion Cloud Link"]["status"] == "error"
    assert "Noodloop" in checks_err["Aion Cloud Link"]["value"]

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
