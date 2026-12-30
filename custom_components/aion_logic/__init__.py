"""De Aion Logic® Integratie"""
import logging
import asyncio
import os
import base64
from typing import Any
from collections import deque
from datetime import time, timedelta 
import json

from homeassistant.core import HomeAssistant, callback, CoreState, Context
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    Platform, ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN,
    EVENT_HOMEASSISTANT_STARTED
)
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.template import Template 
from homeassistant.helpers.entity_registry import (
    async_get as async_get_entity_registry,
    EntityRegistry,
)
import homeassistant.util.dt as dt_util

from .const import DOMAIN, CONF_ACTIVATION_CODE, CONF_ENERGY_SENSOR, CONF_ENERGY_TAG, CONF_DRIVER_1_NAME, CONF_DRIVER_1_SENSOR, CONF_DRIVER_1_TRIGGER, CONF_DRIVER_1_NOTIFY, CONF_DRIVER_2_NAME, CONF_DRIVER_2_SENSOR, CONF_DRIVER_2_TRIGGER, CONF_DRIVER_2_NOTIFY, CONF_LS_COMING_HOME_ON, CONF_LS_COMING_HOME_SCENE, CONF_LS_COMING_HOME_BRIGHTNESS, CONF_LS_COMING_HOME_AUTO, CONF_LS_LEAVING_HOME_OFF, CONF_LS_LEAVING_HOME_SCENE, CONF_LS_LEAVING_HOME_AUTO, CONF_LS_NIGHT_OFF, CONF_LS_NIGHT_OFF_SCENE, CONF_LS_NIGHT_ON, CONF_LS_NIGHT_ON_SCENE, CONF_LS_NIGHT_ON_BRIGHTNESS, CONF_LS_NIGHT_AUTO, CONF_LS_MORNING_ON, CONF_LS_MORNING_SCENE, CONF_LS_MORNING_BRIGHTNESS, CONF_LS_MORNING_AUTO, CONF_LS_SUN_CHECK, CONF_ALARM_PANEL, CONF_DEFENSE_LIGHTS, CONF_DEFENSE_SPEAKERS, CONF_SMOKE_SENSORS, CONF_FIRE_LIGHTS, CONF_FIRE_SHUTTERS, CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS, GUARD_MODE_MANUAL, GUARD_MODE_DISABLED, CONF_SAFETY_NET_MODE, SAFETY_NET_AWAY_ONLY, SAFETY_NET_AWAY_AND_NIGHT, SAFETY_NET_DISABLED, CONF_SECURITY_NOTIFY, CONF_EMERGENCY_CONTACTS, CONF_ALARM_MSG, CONF_CENTRAL_VENT, CONF_ENABLE_HUMIDITY, CONF_ZONE_VENT, CONF_HUMIDITY_SENSOR, CONF_ENABLE_NIGHT_VENT, CONF_FAMILY_CALENDAR, CONF_EARLY_BIRD_SENSORS, CONF_EARLY_BIRD_WINDOW, GHOST_WINDOW_SECONDS, CONF_PERIMETER_SENSORS, CONF_PERIMETER_COOLDOWN, SYSTEM_CORE_BASIC, SYSTEM_CORE_PRO, CONF_CH_RELAY_ENTITY, CONF_CH_SETPOINT_ENTITY, CONF_CH_ENABLE_ENTITY, CONF_CH_EMITTER_TYPE, CONF_CH_FLOW_TEMP_SENSOR, CONF_CH_RETURN_TEMP_SENSOR, CONF_CH_MODULATION_SENSOR, CONF_CH_PRESSURE_SENSOR, CONF_CH_FLAME_SENSOR, CONF_CH_FAULT_SENSOR, CONF_FALLBACK_CH_SETPOINT
from .api import AionLogicApiClient, ApiAuthError, ApiConnectionError, ApiTimeoutError

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SWITCH, Platform.CALENDAR, Platform.DEVICE_TRACKER]

async def async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Wordt aangeroepen wanneer de opties worden bijgewerkt."""
    _LOGGER.debug(f"Aion Logic opties bijgewerkt, herlaad listeners...")
    coordinator: AionLogicCoordinator = hass.data[DOMAIN].get(entry.entry_id)
    if coordinator:
        if getattr(coordinator, "_skip_next_options_reload", False):
            coordinator._skip_next_options_reload = False
            base_data = {k: v for k, v in entry.data.items() if k != CONF_ACTIVATION_CODE}
            coordinator.options = {**base_data, **entry.options}
            return

        old_areas = {k for k in coordinator.options if k.startswith(("area_", "zone_"))}
        new_areas = {k for k in entry.options if k.startswith(("area_", "zone_"))}
        platform_keys = ("presence_sensors", CONF_FAMILY_CALENDAR, CONF_SMOKE_SENSORS, CONF_ALARM_PANEL)
        platform_changed = (old_areas != new_areas) or any(
            coordinator.options.get(k) != entry.options.get(k) for k in platform_keys
        )
        if platform_changed:
            await hass.config_entries.async_reload(entry.entry_id)
            return
        
        await coordinator.update_options(entry.options)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Zet Aion Logic op vanuit een config entry."""
    
    _LOGGER.info("Aion Logic v3.3.0 (Stable Node) aan het laden...")
    
    api_client = AionLogicApiClient(
        entry.data.get(CONF_ACTIVATION_CODE), 
        async_get_clientsession(hass)
    )
    coordinator = AionLogicCoordinator(hass, entry, api_client)
    
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator
    if "_views_registered" not in hass.data[DOMAIN]:
        sim_view = AionLogicSimulationView(coordinator)
        diag_view = AionLogicDiagnoseView(coordinator)
        dash_view = AionLogicDashboardView(coordinator)
        hass.http.register_view(sim_view)
        hass.http.register_view(diag_view)
        hass.http.register_view(dash_view)
        hass.data[DOMAIN]["_views_registered"] = (sim_view, diag_view, dash_view)
    else:
        sim_view, diag_view, dash_view = hass.data[DOMAIN]["_views_registered"]
        sim_view.coordinator = coordinator
        diag_view.coordinator = coordinator
        dash_view.coordinator = coordinator

    entry.async_on_unload(entry.add_update_listener(async_options_updated))
    
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    
    # Correcte Async registratie voor static paths
    static_path = os.path.join(hass.config.path(f"custom_components/{DOMAIN}/www"))
    await hass.http.async_register_static_paths([
        StaticPathConfig(f"/{DOMAIN}_assets", static_path, cache_headers=True)
    ])
    legacy_dash = os.path.join(static_path, "aion_logic-dashboard-code.txt")
    if os.path.exists(legacy_dash):
        try: await hass.async_add_executor_job(os.remove, legacy_dash)
        except OSError: pass    
    _LOGGER.info(f"Assets geregistreerd op URL: /{DOMAIN}_assets")

    # Injecteer het autonome JavaScript bestand voor de dynamische achtergrond
    try:
        add_extra_js_url(hass, f"/{DOMAIN}_assets/aion_background.js")
    except KeyError:
        _LOGGER.debug("Frontend component nog niet actief; extra JS-url registratie overgeslagen.")
        
    async def _start_aion_logic(_):
        """Wordt uitgevoerd zodra HA volledig is opgestart."""
        _LOGGER.info("Home Assistant is volledig gestart. Aion Logic activeert nu zijn triggers.")
        await coordinator.setup_listeners()
        # Clean sweep bij start
        await coordinator.async_trigger_main_logic()

    if hass.state == CoreState.running:
        await _start_aion_logic(None)
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _start_aion_logic)
    
    _LOGGER.info("Aion Logic setup voltooid (in wachtstand tot volledige start).")
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Verwijder een Aion Logic config entry."""
    _LOGGER.debug("Aion Logic aan het verwijderen...")
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    
    coordinator: AionLogicCoordinator = hass.data[DOMAIN].get(entry.entry_id)
    if coordinator:
        coordinator.cleanup_listeners()
    
    if unload_ok:
        if DOMAIN in hass.data and entry.entry_id in hass.data[DOMAIN]:
            hass.data[DOMAIN].pop(entry.entry_id)

    _LOGGER.debug("Aion Logic succesvol verwijderd.")
    return unload_ok


class AionLogicCoordinator:
    """De "Motor" van Aion Logic."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api_client: AionLogicApiClient):
        self.hass = hass
        self.entry = entry
        self.api_client = api_client
        base_data = {k: v for k, v in entry.data.items() if k != CONF_ACTIVATION_CODE}
        self.options = {**base_data, **entry.options}
        self._listeners = []
        self._entity_registry: EntityRegistry | None = None
        self._is_running = False
        self._boost_window = None 
        self._last_weather_temp = None 
        self._active_simulation = None
        self._needs_sync = True
        self._motion_timers = {}
        self._window_timers = {}
        self._perimeter_timers = {}
        self._departure_timers = {}
        self._pending_timers = []        
        
        # --- GHOST BOUNCE & RESTART PROTECTION ---
        self._startup_time = dt_util.utcnow()
        self._person_departure_time = {}
        self._person_departure_fuzzy = {}
        
        # --- DEAD MAN'S SWITCH ---
        self._fail_count = 0 
        self._fail_threshold = 3
        self._action_lock = asyncio.Lock()
        self._last_climate_cmd = {}
        self._last_climate_cmd_time = {}
        self._aion_context_ids = deque(maxlen=200)
        self._trigger_has_user_id = False
        self._last_room_temps = {}        

    async def _async_extract_camera_media(self, camera_entity, timeout_live=4.0, ignore_time_limit=False):
        """Haalt het beste beeld van de camera (Live of Media Source) als base64."""
        import base64, os, subprocess, time
        from homeassistant.components.camera import async_get_image
        from homeassistant.components import media_source
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        # 1. Probeer EERST de in-memory Live Snapshot (gefilterd op dummy's > 15KB)
        if camera_entity:
            try:
                try:
                    await asyncio.wait_for(
                        self.hass.services.async_call("camera", "turn_on", {"entity_id": camera_entity}, blocking=True),
                        timeout=2.0
                    )
                except Exception: pass
                
                image_bytes = await asyncio.wait_for(async_get_image(self.hass, camera_entity, timeout=timeout_live), timeout=timeout_live+1.0)
                if image_bytes and image_bytes.content and len(image_bytes.content) > 15000:
                    def _encode_live(): return base64.b64encode(image_bytes.content).decode('utf-8')
                    return await self.hass.async_add_executor_job(_encode_live)
            except Exception as e:
                _LOGGER.debug(f"Camera Reflex Live genegeerd (Slaapstand of error): {e}")

        # 2. PROXY FALLBACK: Entity Picture (Beste voor Cloud/Batterij camera's)
        if camera_entity:
            try:
                state = self.hass.states.get(camera_entity)
                if state:
                    entity_picture_url = state.attributes.get("entity_picture")
                    if entity_picture_url:
                        _LOGGER.debug(f"Camera Reflex Proxy: URL Gevonden: {entity_picture_url}")
                        
                        from homeassistant.helpers.network import get_url
                        try:
                            base_url = get_url(self.hass, prefer_internal=True)
                        except Exception:
                            is_ssl = getattr(self.hass.config, "api", None) and getattr(self.hass.config.api, "use_ssl", False)
                            port = getattr(self.hass.config.api, "port", 8123) if getattr(self.hass.config, "api", None) else 8123
                            base_url = f"{'https' if is_ssl else 'http'}://127.0.0.1:{port}"
                            
                        if entity_picture_url.startswith("/"):
                            url = f"{base_url.rstrip('/')}{entity_picture_url}"
                        else:
                            url = entity_picture_url
                            
                        _LOGGER.debug(f"Camera Reflex Proxy: Fetching van interne URL: {url}")
                        session = async_get_clientsession(self.hass)
                        
                        async with session.get(url, ssl=False, timeout=timeout_live) as resp:
                            if resp.status == 200:
                                proxy_bytes = await resp.read()
                                _LOGGER.debug(f"Camera Reflex Proxy: Succes, grootte is {len(proxy_bytes)} bytes")
                                if proxy_bytes and len(proxy_bytes) > 8000:
                                    def _encode_proxy(): return base64.b64encode(proxy_bytes).decode('utf-8')
                                    return await self.hass.async_add_executor_job(_encode_proxy)
                                else:
                                    _LOGGER.debug(f"Camera Reflex Proxy: Snapshot te klein ({len(proxy_bytes)} bytes). Valt door naar fallback 3.")
                            else:
                                _LOGGER.debug(f"Camera Reflex Proxy: Fout bij ophalen, HTTP status: {resp.status}")
            except Exception as e:
                _LOGGER.debug(f"Fout bij Entity Picture Proxy: {e}")

        # 3. HYBRID FALLBACK: Media Source (Voor Cloud & Lokale proxy media)
        try:
            _LOGGER.debug("Start Media Source Fallback (Stap 3)...")
            
            # --- FAIL-FAST: Google Nest Indoor/Outdoor Beperking ---
            if camera_entity:
                ent_reg = async_get_entity_registry(self.hass)
                cam_ent = ent_reg.async_get(camera_entity)
                if cam_ent and cam_ent.platform == "nest":
                    cam_name = (cam_ent.original_name or "").lower()
                    is_doorbell = "doorbell" in camera_entity.lower() or "deurbel" in camera_entity.lower() or "doorbell" in cam_name or "deurbel" in cam_name
                    if not is_doorbell:
                        _LOGGER.warning(f"📸 Camera Reflex: Nest Indoor/Outdoor gedetecteerd ({camera_entity}). API levert geen videoclips. Fail-Fast geactiveerd.")
                        return None            
            media_root = await media_source.async_browse_media(self.hass, None)
            target_item = None
            if media_root and media_root.children:
                _LOGGER.debug(f"Media root gevonden met {len(media_root.children)} hoofdmappen.")
                for child in media_root.children:
                    _LOGGER.debug(f"Gevonden integratie-map: {child.media_content_id}")
                    if "nest" in child.media_content_id.lower() or "ezviz" in child.media_content_id.lower() or "ring" in child.media_content_id.lower():
                        _LOGGER.debug(f"✅ Cloud map match gevonden: {child.media_content_id}")
                        camera_folder = await media_source.async_browse_media(self.hass, child.media_content_id)
                        if camera_folder and camera_folder.children:
                            cam_dev_id = ""
                            cam_slug = camera_entity.split(".")[1].lower() if camera_entity else ""
                            if camera_entity:
                                ent_reg = async_get_entity_registry(self.hass)
                                cam_ent = ent_reg.async_get(camera_entity)
                                if cam_ent and cam_ent.device_id: cam_dev_id = cam_ent.device_id.lower()
                             
                            def _sort_key(x):
                                title = getattr(x, 'title', '')
                                return title.split('@')[-1].strip() if '@' in title else title
                            
                            for sub_folder in camera_folder.children:
                                sub_id = sub_folder.media_content_id.lower()
                                sub_title = getattr(sub_folder, 'title', '').lower()
                                
                                if (cam_dev_id and cam_dev_id in sub_id) or (cam_slug in sub_id) or (cam_slug in sub_title):
                                    if getattr(sub_folder, 'can_expand', False):
                                        event_folder = await media_source.async_browse_media(self.hass, sub_folder.media_content_id)
                                        if event_folder and event_folder.children:
                                            target_item = sorted(event_folder.children, key=_sort_key, reverse=True)[0]
                                            _LOGGER.debug(f"Geverifieerde video gevonden voor {camera_entity}: {target_item.title}")
                                            break
                            if target_item:
                                break
                        else:
                            _LOGGER.debug(f"De map {child.media_content_id} bevatte geen media.")
            else:
                _LOGGER.debug("Geen media root mappen gevonden in HA.")                                
            
            if target_item:
                resolved = await media_source.async_resolve_media(self.hass, target_item.media_content_id, None)
                file_url = resolved.url
                _LOGGER.debug(f"Media Source URL resolved: {file_url}")
                
                # Optie A: Cloud Integratie Proxy URL (e.g. /api/nest/...)
                if file_url.startswith("/api/"):
                    _LOGGER.debug("Start Optie A: Download via interne HA API")
                    users = await self.hass.auth.async_get_users()
                    user = next((u for u in users if u.is_admin and u.is_active and u.refresh_tokens), None)
                    
                    if not user:
                        _LOGGER.error("Geen admin gebruiker met refresh_token gevonden. Kan interne API niet aanroepen.")
                    else:
                        refresh_token = list(user.refresh_tokens.values())[0]
                        token = self.hass.auth.async_create_access_token(refresh_token)
                        
                        session = async_get_clientsession(self.hass)
                        
                        from homeassistant.helpers.network import get_url
                        try:
                            base_url = get_url(self.hass, prefer_internal=True)
                        except Exception:
                            is_ssl = getattr(getattr(self.hass.config, "api", None), "use_ssl", False)
                            port = getattr(getattr(self.hass.config, "api", None), "port", 8123)
                            base_url = f"{'https' if is_ssl else 'http'}://127.0.0.1:{port}"
                        url = f"{base_url.rstrip('/')}{file_url}"
                        _LOGGER.debug(f"Video ophalen van: {url}")
                        
                        async with session.get(url, headers={"Authorization": f"Bearer {token}"}, ssl=False, timeout=10) as resp:
                            _LOGGER.debug(f"Media fetch HTTP status: {resp.status}")
                            if resp.status == 200:
                                media_data = await resp.read()
                                _LOGGER.debug(f"Video gedownload: {len(media_data)} bytes")
                                
                                if "mp4" in target_item.title.lower() or file_url.lower().endswith(".mp4") or "video" in resp.headers.get("Content-Type", ""):
                                    def _extract_from_bytes():
                                        import tempfile
                                        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
                                            tf.write(media_data)
                                            temp_path = tf.name
                                        try:
                                            cmd = ['ffmpeg', '-y', '-i', temp_path, '-ss', '00:00:00', '-vframes', '1', '-q:v', '2', '-c:v', 'mjpeg', '-f', 'image2', 'pipe:1']
                                            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
                                            if res.returncode == 0 and res.stdout:
                                                _LOGGER.debug(f"FFmpeg succes! Framegrootte is {len(res.stdout)} bytes")
                                                return base64.b64encode(res.stdout).decode('utf-8')
                                            else:
                                                _LOGGER.error(f"FFmpeg faalde met returncode {res.returncode}")                                                
                                        finally:
                                            if os.path.exists(temp_path): os.remove(temp_path)
                                        return None
                                    return await self.hass.async_add_executor_job(_extract_from_bytes)
                                else:
                                    def _encode_api(): return base64.b64encode(media_data).decode('utf-8')
                                    return await self.hass.async_add_executor_job(_encode_api)

                # Optie B: Lokaal bestand (e.g. Frigate, Generic)
                absolute_path = file_url
                if file_url.startswith("/media/"):
                    absolute_path = self.hass.config.path("media", file_url.replace("/media/", "", 1))
                    
                def _extract_local_media():
                    if os.path.exists(absolute_path):
                        if not ignore_time_limit and (time.time() - os.path.getmtime(absolute_path)) > 600:
                            return None
                        
                        if absolute_path.lower().endswith('.mp4'):
                            cmd = ['ffmpeg', '-y', '-i', absolute_path, '-ss', '00:00:00', '-vframes', '1', '-q:v', '2', '-c:v', 'mjpeg', '-f', 'image2', 'pipe:1']
                            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
                            if res.returncode == 0 and res.stdout:
                                return base64.b64encode(res.stdout).decode('utf-8')
                        else:
                            with open(absolute_path, "rb") as f:
                                return base64.b64encode(f.read()).decode('utf-8')
                    return None
                    
                return await self.hass.async_add_executor_job(_extract_local_media)
        except Exception as ex:
            _LOGGER.error(f"Fout bij Media Source fallback: {ex}")
            
        return None
    
    @callback
    def cleanup_listeners(self) -> None:
        _LOGGER.debug(f"Opschonen van {len(self._listeners)} listeners...")
        for remove_listener in self._listeners:
            remove_listener()
        self._listeners = []
        for timer_remove in self._motion_timers.values():
            if timer_remove:
                timer_remove()
        self._motion_timers = {}
        for timer_remove in self._window_timers.values():
            if timer_remove:
                timer_remove()
        self._window_timers = {}
        for timer_remove in self._departure_timers.values():
            if timer_remove:
                timer_remove()
        self._departure_timers = {}
        for timer_remove in self._pending_timers:
            if timer_remove:
                timer_remove()
        self._pending_timers = []        
        self._perimeter_timers = {}

    async def update_options(self, new_options: dict) -> None:
        base_data = {k: v for k, v in self.entry.data.items() if k != CONF_ACTIVATION_CODE}
        self.options = {**base_data, **new_options}
        self._needs_sync = True
        self.cleanup_listeners()
        self._last_weather_temp = None 
        await self.setup_listeners()
        await self.async_trigger_main_logic()

    async def async_handle_person_state_trigger(self, event):
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        entity_id = event.data.get('entity_id')

        if not new_state or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN): return

        # Bepaal dynamische Ghost Window (15 min nachts, minimaal 5 min overdag tegen Deep Sleep)
        scenario_state = self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state(f"sensor.{DOMAIN}_scenario") or ""
        eff_ghost_window = 900 if "nacht" in scenario_state.lower() or "slapen" in scenario_state.lower() else max(300, GHOST_WINDOW_SECONDS)

        
        state_changed = (old_state is None) or (old_state.state != new_state.state)
        if state_changed:
            # --- Ghost Bounce Tracker ---
            if old_state and new_state.state != "home" and old_state.state == "home":
                
                # --- ⚓ ANCHOR GUARD: Blokkeer valse GPS hops als Wi-Fi of BLE Tag nog thuis is ---
                is_anchored = False
                anchor_source = "Onbekend"
                
                # 1. Check BLE Tags (presence_sensors)
                for tag in self.options.get("presence_sensors", []):
                    t_state_obj = self.hass.states.get(tag)
                    t_val = self._get_state(tag)
                    if str(t_val or "").strip().lower() in ["home", "on", "connected", "true", "detected"]: 
                        is_anchored = True
                        anchor_source = f"BLE Tag ({tag})"
                    elif t_val is not None and t_state_obj and t_state_obj.last_updated:
                        try:
                            if float(t_val) >= -125.0 and (dt_util.utcnow() - t_state_obj.last_updated).total_seconds() < GHOST_WINDOW_SECONDS:
                                is_anchored = True
                                anchor_source = f"BLE Tag RSSI ({tag})"
                        except (ValueError, TypeError): pass                        
                    
                # 2. Check Wi-Fi (wifi_tracker_sensors)
                home_ssid = str(self.options.get("home_wifi_ssid", "")).strip().lower()                
                for wifi in self.options.get("wifi_tracker_sensors", []):
                    w_state = self._get_state(wifi)
                    if w_state:
                        w_str = str(w_state).lower()
                        if w_str in ["home", "on", "connected", "true"] or (home_ssid and w_str == home_ssid): 
                            is_anchored = True
                            anchor_source = f"Wi-Fi ({wifi})"
                    
                if is_anchored:
                    _LOGGER.info(f"⚓ Anchor Guard: GPS vertrek van '{entity_id}' keihard geblokkeerd. {anchor_source} is nog thuis!")
                    return # Aborteer het vertrek volledig, huis blijft veilig op Thuis.
                # ---------------------------------------------------------------------------------                
                
                self._person_departure_time[entity_id] = dt_util.utcnow()

                # Check of dit een wazige GPS uitschieter is (bijv. Cell Tower > 80m)
                try: dep_gps = float(new_state.attributes.get("gps_accuracy", 0))
                except: dep_gps = 0.0
                self._person_departure_fuzzy[entity_id] = (dep_gps >= 80.0)
                                
                # --- Vertrek Debounce (Ghost Departure Guard) ---
                _LOGGER.debug(f"⏳ Mogelijke afwezigheid '{entity_id}' gedetecteerd. Wachten op bevestiging ({eff_ghost_window}s)...")
                
                async def verify_departure(_):
                    self._departure_timers.pop(entity_id, None)                    
                    current_state = self._get_state(entity_id)
                    if current_state != "home":
                        _LOGGER.info(f"🚶‍♂️ Vertrek geverifieerd voor '{entity_id}'. Trigger Hoofdlogica.")
                        
                        # Verplaats de Smart Snapshot Interruptie naar hier
                        if self._boost_window is not None:
                            all_persons = self.options.get("person_entities", [])
                            is_house_empty = all(self._get_state(p) != "home" for p in all_persons)
                            if is_house_empty:
                                _LOGGER.info(f"INTERRUPTIE: Laatste persoon ({entity_id}) vertrekt tijdens boost.")
                                self._boost_window = None
                                
                        await self.async_trigger_main_logic(event)
                    else:
                        _LOGGER.debug(f"👻 Ghost Departure geannuleerd voor '{entity_id}' (Was snel weer thuis).")

                if prev_dep_timer := self._departure_timers.pop(entity_id, None):
                    prev_dep_timer()                    
                from homeassistant.helpers.event import async_call_later
                self._departure_timers[entity_id] = async_call_later(self.hass, eff_ghost_window, verify_departure)
                return

            is_real_arrival = (new_state.state == "home" and old_state is not None and old_state.state != "home")

            if is_real_arrival:
                departed_at = self._person_departure_time.get(entity_id)
                if departed_at:
                    absence_duration = (dt_util.utcnow() - departed_at).total_seconds()
                    if absence_duration <= eff_ghost_window:
                        current_scenario = str(self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state(f"sensor.{DOMAIN}_scenario") or "").lower()
                        if "afwezig" in current_scenario or "alarm" in current_scenario:
                            _LOGGER.info(f"🔓 Ghost Bounce overschreven: Systeem stond op Afwezig/Alarm, snelle thuiskomst toegestaan voor '{entity_id}'.")
                        else:
                            _LOGGER.warning(f"🛡️ Ghost Bounce Guard: '{entity_id}' was slechts {int(absence_duration)}s weg. Cloud trigger geannuleerd (ghost-bounce).")
                            return
                
                reg = self._entity_registry or async_get_entity_registry(self.hass)
                guest_switch_id = reg.async_get_entity_id('switch', DOMAIN, f'{self.entry.entry_id}_guest_mode')
                if guest_switch_id:
                    current_guest_state = self.hass.states.get(guest_switch_id)
                    if current_guest_state and current_guest_state.state == "on":
                        _LOGGER.info(f"👥 Welkom Thuis! Gasten-modus automatisch gedeactiveerd door aankomst van {entity_id}.")
                        await self.hass.services.async_call("switch", "turn_off", {"entity_id": guest_switch_id})

            _LOGGER.info(f"SLIMME TRIGGER: Persoon '{entity_id}' status veranderd. Trigger Hoofdlogica.")
            await asyncio.sleep(0.5) 
            await self.async_trigger_main_logic(event) 
        else:
            _LOGGER.debug(f"SLIMME TRIGGER: Persoon '{entity_id}' status ongewijzigd ({new_state.state}). Trigger overgeslagen.")

    async def async_handle_smart_weather_trigger(self, event):
        await asyncio.sleep(5) 
        new_state_obj = event.data.get("new_state")
        if not new_state_obj or new_state_obj.state in (STATE_UNAVAILABLE, STATE_UNKNOWN): return 

        try:
            new_temp = float(new_state_obj.attributes.get("temperature", 99.0)) 
            last_temp = getattr(self, "_last_weather_temp", None)
            
            # Domme Edge: Trigger de Cloud alleen bij een weersverandering van 0.5°C of meer
            if last_temp is None or abs(new_temp - last_temp) >= 0.5:
                _LOGGER.info(f"SLIMME TRIGGER: Temperatuurverschuiving buiten ({new_temp}°C). Trigger Hoofdlogica.")
                self._last_weather_temp = new_temp 
                await self.async_trigger_main_logic(event) 
        except Exception: pass
        
    async def async_handle_energy_trigger(self, event):
        """Smart Edge Trigger: Voorkomt Cloud-spam bij P1 fluctuaties."""
        new_state_obj = event.data.get("new_state")
        if not new_state_obj or new_state_obj.state in (STATE_UNAVAILABLE, STATE_UNKNOWN): return
        
        try:
            new_power = float(new_state_obj.state)
            last_trigger = getattr(self, "_last_energy_trigger", None)
            now = dt_util.utcnow()
            
            # Rate-limit: Slechts 1x per 5 minuten de Cloud raadplegen bij hevig zonne-overschot of verbruik
            if last_trigger and (now - last_trigger).total_seconds() < 300:
                return
                
            # Trigger de cloud als we meer dan 500W verschil (positief of negatief afhankelijk van meter) zien
            if abs(new_power) > 500:
                self._last_energy_trigger = now
                _LOGGER.info(f"⚡ Smart Edge Energy: Aanzienlijk vermogen geregistreerd ({new_power}W). Cloud raadplegen...")
                await self.async_trigger_main_logic(event)
        except Exception: pass
    
    async def async_handle_motion_trigger(self, event):
        """Lokale, razendsnelle Smart Edge afhandeling van bewegingssensoren."""
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        
        if not new_state or new_state.state in ("unknown", "unavailable"): return
        
        is_event = entity_id.startswith("event.")
        eff_state = "off"
        
        if is_event:
            # Event domeinen veranderen hun status naar een tijdstempel bij activatie
            if old_state and new_state.state != old_state.state:
                eff_state = "on"
            else:
                return
        else:
            # Ondersteuning voor "detected" (Frigate/Ezviz) naast standaard "on"
            if new_state.state not in ("on", "off", "detected", "clear"): return
            eff_state = "on" if new_state.state in ("on", "detected") else "off"

        # 1. Zoek bij welke zone deze sensor hoort
        target_zone_id = None
        zone_config = None
        for key, cfg in self.options.items():
            if (key.startswith("area_") or key.startswith("zone_")) and isinstance(cfg, dict):
                if entity_id in cfg.get("motion_sensors", []):
                    target_zone_id = key
                    zone_config = cfg
                    break
        
        if not target_zone_id or not zone_config: return
        motion_lights = zone_config.get("motion_lights", [])
        safety_net_enabled_global = (
            self.options.get(CONF_SAFETY_NET_MODE, SAFETY_NET_AWAY_ONLY) != SAFETY_NET_DISABLED
            and self._get_internal_switch_state("safety_net", "on") == "on"
        )
        is_security_motion = safety_net_enabled_global and (
            zone_config.get("enable_safety_net", False) or zone_config.get("is_night_origin", False)
        )
        if not motion_lights and not is_security_motion: return

        if eff_state == "on" and is_security_motion:
            guard_mode = self.options.get(CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS)
            if guard_mode != GUARD_MODE_DISABLED:
                self._perimeter_timers[f"cloud_{entity_id}"] = dt_util.utcnow()
                self.hass.async_create_task(self.async_trigger_main_logic(event))
        if not motion_lights: return
        
        # 2. BEWEGING GEDETECTEERD (Licht Direct AAN)
        if eff_state == "on":
            if cancel_timer := self._motion_timers.get(target_zone_id):
                cancel_timer()
                self._motion_timers[target_zone_id] = None
                
            # Check of we het licht ook daadwerkelijk AAN mogen zetten
            if zone_config.get("motion_auto_on", True):
                allow_turn_on = True
                if zone_config.get("motion_only_when_dark", False):
                    sun_state = self._get_state("sun.sun")
                    sun_elev = float(self._get_state_attr("sun.sun", "elevation", 0) or 0)
                    is_dark = (sun_state == "below_horizon") or (sun_elev < 4.0)
                    if not is_dark:
                        allow_turn_on = False
                        _LOGGER.debug(f"☀️ Beweging in {target_zone_id}, maar het is daglicht. Auto-AAN overgeslagen.")
                
                if allow_turn_on:
                    # Check scenario voor helderheid (Nacht = zacht)
                    scenario = str(self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state("sensor.aion_logic_scenario") or "").lower()
                    brightness = self.options.get("ls_night_on_brightness", 15) if ("nacht" in scenario or "slapen" in scenario) else 100
                        
                    # --- ZIGBEE SPAM FILTER (Local Smart Valve) ---
                    # Voorkom mesh-flood door enkel lampen aan te sturen die daadwerkelijk uit staan of een verkeerde helderheid hebben.
                    lights_to_turn_on = []
                    for l in motion_lights:
                        state_obj = self.hass.states.get(l)
                        if not state_obj or state_obj.state != "on":
                            lights_to_turn_on.append(l)
                        elif l.startswith("light.") and state_obj.attributes.get("brightness"):
                            current_bright = int((state_obj.attributes.get("brightness") / 255) * 100)
                            if abs(current_bright - brightness) > 5:
                                lights_to_turn_on.append(l)

                    if lights_to_turn_on:
                        _LOGGER.debug(f"🏃‍♂️ Beweging in {target_zone_id} ({entity_id}). Licht AAN ({brightness}%).")
                        lights = [e for e in lights_to_turn_on if e.startswith("light.")]
                        switches = [e for e in lights_to_turn_on if e.startswith("switch.")]
                        if lights: await self.hass.services.async_call("light", "turn_on", {"entity_id": lights, "brightness_pct": brightness}, blocking=False)
                        if switches: await self.hass.services.async_call("homeassistant", "turn_on", {"entity_id": switches}, blocking=False)
                    else:
                        _LOGGER.debug(f"🏃‍♂️ Beweging in {target_zone_id} ({entity_id}). (Licht was al correct aan, commando overgeslagen).")
            else:
                _LOGGER.debug(f"🏃‍♂️ Beweging in {target_zone_id} ({entity_id}). Timer gepauzeerd (Auto-AAN is uitgeschakeld).")

            guard_mode = self.options.get(CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS)
            if guard_mode != GUARD_MODE_DISABLED:
                now = dt_util.utcnow()
                last_cloud = self._perimeter_timers.get(f"cloud_{entity_id}")
                if not last_cloud or (now - last_cloud).total_seconds() > 60:
                    self._perimeter_timers[f"cloud_{entity_id}"] = now
                    self.hass.async_create_task(self.async_trigger_main_logic(event))                

            if is_event:
                delay_minutes = int(zone_config.get("motion_timer", 2))
                _LOGGER.debug(f"⏳ Event trigger {entity_id}. Auto-Off timer direct gestart ({delay_minutes} min).")
                
                async def _turn_off_lights_event(_):
                    _LOGGER.info(f"💡 Event-Timer verlopen voor {target_zone_id}. Licht UIT.")
                    await self.hass.services.async_call("homeassistant", "turn_off", {"entity_id": motion_lights}, blocking=False)
                    self._motion_timers[target_zone_id] = None
                    
                from homeassistant.helpers.event import async_call_later
                self._motion_timers[target_zone_id] = async_call_later(self.hass, delay_minutes * 60, _turn_off_lights_event)
                            
        # 3. GEEN BEWEGING MEER (Start Uitschakel-Timer)
        elif eff_state == "off":
            # Zeker weten dat ALLE sensoren in deze ruimte 'off' zijn
            if any(str(self._get_state(m_id) or "").lower() in ("on", "detected") for m_id in zone_config.get("motion_sensors",[]) if m_id != entity_id): return

            if cancel_timer := self._motion_timers.get(target_zone_id):
                cancel_timer()
                    
            delay_minutes = int(zone_config.get("motion_timer", 2))
            _LOGGER.debug(f"⏳ Geen beweging meer in {target_zone_id}. Licht gaat uit over {delay_minutes} min.")
            
            async def _turn_off_lights(_):
                _LOGGER.info(f"💡 Timer verlopen voor {target_zone_id}. Licht UIT.")
                await self.hass.services.async_call("homeassistant", "turn_off", {"entity_id": motion_lights}, blocking=False)
                self._motion_timers[target_zone_id] = None
            
            from homeassistant.helpers.event import async_call_later
            self._motion_timers[target_zone_id] = async_call_later(self.hass, delay_minutes * 60, _turn_off_lights)

    async def _manage_google_maps_api(self, _):
        travel_sensor = self.options.get("travel_time_sensor")
        if not travel_sensor: return 
        
        should_update = (self._get_internal_switch_state("coming_home") == "on")
        
        if should_update:
            _LOGGER.debug(f"Aion Logic Travel Manager: Trigger update voor {travel_sensor} (Onderweg naar huis is AAN).")
            await self.hass.services.async_call("homeassistant", "update_entity", {"entity_id": travel_sensor})

    async def async_check_interval(self, now):
        """Check of we in de monitor-periode zitten voor proactieve start."""
        if self._boost_window or self._is_running: # Sla over als we al bezig zijn
            return 

        target_str = self.options.get("proactive_target_time", "06:00:00")
        try: 
            target_time = time.fromisoformat(target_str)
        except ValueError: 
            target_time = time(6, 0)
        
        local_now = dt_util.as_local(now)

        # Monitor venster: 4 uur voor doeltijd
        start_monitor_hour = (target_time.hour - 4) % 24 
        current_hour = local_now.hour
        
        in_window = False
        if start_monitor_hour < target_time.hour: 
            in_window = start_monitor_hour <= current_hour < target_time.hour
        else: 
            in_window = current_hour >= start_monitor_hour or current_hour < target_time.hour

        # Extra veiligheid: Nooit proactief checken tussen 08:00 en 20:00 (Overdag rust)
        if 8 <= current_hour < 20:
            in_window = False

        if in_window:
            await self.async_check_proactive_start()

    async def _async_handle_notification_action(self, event):
        action = event.data.get("action")
        if action == "AION_GOING_HOME_YES":
            _LOGGER.info("🚗 Gebruiker bevestigt rit naar huis via notificatie.")
            
            # Zoek de interne switch en zet aan
            entity_reg = async_get_entity_registry(self.hass)
            if entity_id := entity_reg.async_get_entity_id("switch", DOMAIN, f"{self.entry.entry_id}_coming_home"):
                await self.hass.services.async_call("switch", "turn_on", {"entity_id": entity_id})
        
        elif action == "AION_ALARM_DISMISS":
            _LOGGER.info("🔕 ALARM: Gebruiker zet alarm uit via notificatie.")

            services = []
            sec_notify = self.options.get("security_notify_service")
            if isinstance(sec_notify, str):
                services.extend([s.strip() for s in sec_notify.split(',') if s.strip()])
            elif isinstance(sec_notify, list):
                services.extend([str(s).strip() for s in sec_notify if s and str(s).strip()])                
            # Ook hier drivers eruit gehaald voor het netjes wissen van notificaties
            
            for svc in set(services):
                if not svc: continue
                svc_name = svc if svc.startswith("notify.") else f"notify.{svc}"
                domain, service = svc_name.split(".", 1)
                
                try:
                    await self.hass.services.async_call(
                        domain, service, 
                        {"message": "clear_notification", "data": {"tag": "aion_security_alert"}}, 
                        blocking=False
                    )
                except Exception as e:
                    _LOGGER.debug(f"Kon notificatie niet wissen voor {svc_name}: {e}")
            
            # We activeren de 'Guard Pause' switch -> Cloud stopt het alarm
            entity_reg = async_get_entity_registry(self.hass)
            if entity_id := entity_reg.async_get_entity_id("switch", DOMAIN, f"{self.entry.entry_id}_guard_pause"):
                await self.hass.services.async_call("switch", "turn_on", {"entity_id": entity_id})
              
        elif action == "AION_ARM_SYSTEM":
            _LOGGER.info("🛡️ Gebruiker schakelt alarm in via vertrek-notificatie.")
            entity_reg = async_get_entity_registry(self.hass)
            if entity_id := entity_reg.async_get_entity_id("switch", DOMAIN, f"{self.entry.entry_id}_guard_master"):
                await self.hass.services.async_call("switch", "turn_on", {"entity_id": entity_id})

                # UX FIX: Bevestiging sturen en de oude waarschuwing netjes overschrijven
                services = []
                sec_notify = self.options.get("security_notify_service")
                if isinstance(sec_notify, str):
                    services.extend([s.strip() for s in sec_notify.split(',') if s.strip()])
                elif isinstance(sec_notify, list):
                    services.extend(sec_notify)
                
                for svc in set(services):
                    if not svc: continue
                    svc_name = svc if svc.startswith("notify.") else f"notify.{svc}"
                    n_domain, n_service = svc_name.split(".", 1)
                    try:
                        await self.hass.services.async_call(
                            n_domain, n_service, 
                            {
                                "title": "🛡️ Beveiliging Actief",
                                "message": "Aion Guardian is succesvol ingeschakeld en waakt over uw woning.",
                                "data": {"tag": "aion_night_reminder"} # Overschrijf specifiek de nacht-reminder op andere telefoons
                            }, 
                            blocking=False
                        )
                    except Exception: pass        

        elif action == "AION_EARLY_BIRD_CANCEL":
            _LOGGER.info("😴 Gebruiker slaapt verder. Early Bird wordt geannuleerd.")
            self._cancel_early_bird_flag = True
            await self.async_trigger_main_logic(event)
            
        elif action == "AION_VACATION_YES":
            _LOGGER.info("🏖️ Gebruiker bevestigt Vakantiemodus via notificatie.")
            self._vacation_override = True
            await self.async_trigger_main_logic(event)

        elif action == "AION_DISABLE_NIGHT_ONLY":
            _LOGGER.info("🛡️ Gebruiker schakelt Night-Only uit voor continue bewaking tijdens afwezigheid.")
            new_options = {**self.entry.options}
            new_options["guard_autonomous_night_only"] = False
            self._skip_next_options_reload = True
            self.hass.config_entries.async_update_entry(self.entry, options=new_options)
            await self.async_trigger_main_logic(event)
                    
        elif action == "AION_DISARM_SYSTEM":
            _LOGGER.info("🔓 Gebruiker schakelt alarm uit via ontwaak-notificatie.")
            entity_reg = async_get_entity_registry(self.hass)
            if entity_id := entity_reg.async_get_entity_id("switch", DOMAIN, f"{self.entry.entry_id}_guard_master"):
                await self.hass.services.async_call("switch", "turn_off", {"entity_id": entity_id})
                
            services = []
            sec_notify = self.options.get("security_notify_service")
            if isinstance(sec_notify, str): services.extend([s.strip() for s in sec_notify.split(',') if s.strip()])
            elif isinstance(sec_notify, list): services.extend(sec_notify)
            for svc in set(services):
                if not svc: continue
                svc_name = svc if svc.startswith("notify.") else f"notify.{svc}"
                n_domain, n_service = svc_name.split(".", 1)
                try:
                    await self.hass.services.async_call(n_domain, n_service, {"message": "clear_notification", "data": {"tag": "aion_morning_reminder"}}, blocking=False)
                except: pass        

        elif action == "AION_REMINDER_SNOOZE":
            _LOGGER.info("⏳ Gebruiker stelt alarm-actie 30 minuten uit.")
            
            # Wis de melding direct op ALLE andere telefoons om dubbele acties te voorkomen
            services = []
            sec_notify = self.options.get("security_notify_service")
            if isinstance(sec_notify, str): services.extend([s.strip() for s in sec_notify.split(',') if s.strip()])
            elif isinstance(sec_notify, list): services.extend(sec_notify)
            for svc in set(services):
                if not svc: continue
                svc_name = svc if svc.startswith("notify.") else f"notify.{svc}"
                n_domain, n_service = svc_name.split(".", 1)
                for tag_to_clear in ["aion_night_reminder", "aion_morning_reminder"]:
                    try:
                        await self.hass.services.async_call(n_domain, n_service, {"message": "clear_notification", "data": {"tag": tag_to_clear}}, blocking=False)
                    except: pass

            from homeassistant.helpers.event import async_call_later
            snooze_handle = None            
            async def _send_snoozed_reminder(_):
                if snooze_handle in self._pending_timers:
                    self._pending_timers.remove(snooze_handle)                
                _LOGGER.info("⏳ Snooze timer verlopen. Trigger Hoofdlogica voor reminder.")
                self._snooze_reminder_flag = True
                await self.async_trigger_main_logic()
            snooze_handle = async_call_later(self.hass, 1800, _send_snoozed_reminder)
            self._pending_timers.append(snooze_handle)

        elif action == "AION_BATTERY_SNOOZE":
            _LOGGER.info("Gebruiker stelt batterijwaarschuwing 7 dagen uit.")
            services = []
            sec_notify = self.options.get("security_notify_service")
            if isinstance(sec_notify, str):
                services.extend([s.strip() for s in sec_notify.split(',') if s.strip()])
            elif isinstance(sec_notify, list):
                services.extend(sec_notify)
            for svc in set(services):
                if not svc: continue
                svc_name = svc if svc.startswith("notify.") else f"notify.{svc}"
                n_domain, n_service = svc_name.split(".", 1)
                try:
                    await self.hass.services.async_call(n_domain, n_service, {"message": "clear_notification", "data": {"tag": "aion_battery_warning"}}, blocking=False)
                except Exception: pass
            self._snooze_battery_flag = True
            await self.async_trigger_main_logic(event)

        elif action and action.startswith("AION_CANCEL_OVERRIDE"):
            cancel_zone = action.split(":", 1)[1].strip() if ":" in action else "ALL"
            _LOGGER.info(f"Thermostaat-override geannuleerd via notificatie voor: {cancel_zone}")
            for key, zone_cfg in self.options.items():
                if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                    if cancel_zone in ("ALL", key):
                        for ce in zone_cfg.get("climate_entities", []):
                            self._last_climate_cmd.pop((ce, "set_hvac_mode"), None)
                            self._last_climate_cmd.pop((ce, "set_manual_mode_setpoint"), None)
                            self._last_climate_cmd.pop((ce, "set_temperature"), None)
                            self._last_climate_cmd_time.pop(ce, None)
            self._cancel_override_zone = cancel_zone
            await self.async_trigger_main_logic(event)
    
    async def setup_listeners(self) -> None:
        _LOGGER.debug("Registreren van Aion Logic triggers...")
        self._entity_registry = async_get_entity_registry(self.hass)
        
        if person_entities := self.options.get("person_entities", []):
            _LOGGER.debug(f"Listener voor SLIMME Personen-trigger: {person_entities}")
            self._listeners.append(async_track_state_change_event(self.hass, person_entities, self.async_handle_person_state_trigger))

        if weather_entity := self.options.get("weather_entity"):
            _LOGGER.debug(f"Listener voor Slimme Weer-trigger: {weather_entity}")
            self._listeners.append(async_track_state_change_event(self.hass, [weather_entity], self.async_handle_smart_weather_trigger))
        
        early_bird_sensors = self.options.get(CONF_EARLY_BIRD_SENSORS, [])
        if early_bird_sensors:
            async def async_handle_early_bird(event):
                new_state = event.data.get("new_state")
                old_state = event.data.get("old_state")
                entity_id = event.data.get("entity_id")
                
                is_valid = False
                if new_state:
                    if entity_id.startswith("event."):
                        if old_state and new_state.state != old_state.state: is_valid = True
                    elif new_state.state in ("on", "home", "true"): is_valid = True
                        
                if is_valid:
                    _LOGGER.info(f"🌅 Early Bird Sensor '{entity_id}' geactiveerd. Cloud raadplegen...")
                    await self.async_trigger_main_logic(event)

            self._listeners.append(
                async_track_state_change_event(
                    self.hass, early_bird_sensors, async_handle_early_bird
                )
            )
            
        if perimeter_sensors := self.options.get(CONF_PERIMETER_SENSORS, []):
            async def async_handle_perimeter(event):
                new_state = event.data.get("new_state")
                entity_id = event.data.get("entity_id")
                
                # Negatieve check pakt "on", "true", "detected", "person_detected" etc.
                if not new_state or str(new_state.state).lower() in ("unavailable", "unknown", "off", "false", "idle", "none", ""): return
                
                cooldown_mins = int(self.options.get(CONF_PERIMETER_COOLDOWN, 15))
                now = dt_util.utcnow()
                last_trigger = self._perimeter_timers.get(entity_id)
                
                if cooldown_mins > 0 and last_trigger and (now - last_trigger).total_seconds() < (cooldown_mins * 60):
                    _LOGGER.debug(f"📹 Perimeter sensor {entity_id} genegeerd (Cooldown actief).")
                    return
                    
                self._perimeter_timers[entity_id] = now
                _LOGGER.info(f"📹 Perimeter sensor {entity_id} geactiveerd. Cloud raadplegen...")
                await self.async_trigger_main_logic(event)

            _LOGGER.debug(f"Listener geregistreerd voor Perimeter Sensoren: {len(perimeter_sensors)} sensoren.")
            self._listeners.append(async_track_state_change_event(self.hass, perimeter_sensors, async_handle_perimeter))            
        
        triggers = []
        # Main switches
        for switch_key in ["coming_home", "guest_mode", "guard_pause", "guard_master", "safety_net"]:
            if uid := self._entity_registry.async_get_entity_id("switch", DOMAIN, f"{self.entry.entry_id}_{switch_key}"):
                triggers.append(uid)
        
        if e := self.options.get("wifi_tracker_sensors"): triggers.extend(e)
            
        if wp_doorbell := self.options.get("wall_panel_doorbell_sensor"):
            triggers.append(wp_doorbell)            
            
        if triggers:
            self._listeners.append(async_track_state_change_event(self.hass, triggers, self.async_trigger_main_logic))

        if wp_motion := self.options.get("wall_panel_motion_sensor"):
            async def async_handle_wp_motion(event):
                new_state = event.data.get("new_state")
                if new_state and new_state.state in ["on", "detected", "true"]:
                    await self.async_trigger_main_logic(event)
            self._listeners.append(async_track_state_change_event(self.hass, [wp_motion], async_handle_wp_motion))            

        # Dynamic Window Sensors
        window_sensors = []
        motion_sensors = []
        climate_sensors = []
        for key, zone_cfg in self.options.items():
            if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                if s := zone_cfg.get("window_sensors"): window_sensors.extend(s)
                if m := zone_cfg.get("motion_sensors"): motion_sensors.extend(m)
                if c := zone_cfg.get("climate_entities"): climate_sensors.extend(c)    
        
        if window_sensors:
            self._listeners.append(async_track_state_change_event(self.hass, list(set(window_sensors)), self.async_trigger_main_logic))

        if motion_sensors:
            _LOGGER.debug(f"Listener geregistreerd voor Lokale Smart Edge (Beweging): {len(motion_sensors)} sensoren.")
            self._listeners.append(async_track_state_change_event(self.hass, list(set(motion_sensors)), self.async_handle_motion_trigger))
            
            # --- ZHA IKEA Vallhorn / Stateless Sensor Patch ---
            async def async_handle_zha_event(event):
                device_id = event.data.get("device_id")
                command = event.data.get("command")
                if not device_id or not command: return
                
                matching_entities =[
                    ent.entity_id for ent in self._entity_registry.entities.values() 
                    if ent.device_id == device_id and ent.entity_id in motion_sensors
                ]
                
                if not matching_entities: return
                
                eff_state = None
                if command in ["on_with_timed_off", "on"]:
                    eff_state = "on"
                elif command == "off":
                    eff_state = "off"
                elif command == "attribute_updated":
                    args = event.data.get("args", {})
                    if isinstance(args, dict) and args.get("attribute_name") == "on_off":
                        eff_state = "on" if args.get("value") == 1 else "off"

                if eff_state:
                    class DummyState:
                        def __init__(self, state): self.state = state
                    class DummyEvent:
                        def __init__(self, eid, state): self.data = {"entity_id": eid, "new_state": DummyState(state)}
                    
                    for eid in matching_entities:
                        await self.async_handle_motion_trigger(DummyEvent(eid, eff_state))
                        
            self._listeners.append(self.hass.bus.async_listen("zha_event", async_handle_zha_event))

        if climate_sensors:
            async def async_handle_climate_trigger(event):
                old_state = event.data.get("old_state")
                new_state = event.data.get("new_state")
                if not old_state or not new_state:
                    return
                if old_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    return
                ev_ctx = getattr(event, "context", None)
                if ev_ctx and getattr(ev_ctx, "id", None) in self._aion_context_ids:
                    return                    

                old_cur = old_state.attributes.get("current_temperature")
                new_cur = new_state.attributes.get("current_temperature")
                if (old_cur is None) != (new_cur is None):
                    return
                old_temp = old_state.attributes.get("temperature")
                new_temp = new_state.attributes.get("temperature")
                temp_changed = (new_temp is not None and old_temp != new_temp)
                mode_changed_off = (old_state.state != new_state.state) and (old_state.state == "off" or new_state.state == "off")
                if not temp_changed and not mode_changed_off:
                    return
                if temp_changed and not mode_changed_off and old_temp is None and old_state.state != "off":                    
                    return
                await self.async_trigger_main_logic(event)
            
            _LOGGER.debug(f"Listener geregistreerd voor Thermostaten (Manuele Override): {len(climate_sensors)} sensoren.")
            self._listeners.append(async_track_state_change_event(self.hass, list(set(climate_sensors)), async_handle_climate_trigger))        

        try:
            night_start_obj = dt_util.dt.time.fromisoformat(self.options.get("night_start_time", "23:00:00"))
        except ValueError:
            night_start_obj = time(23, 0)
        self._listeners.append(async_track_time_change(self.hass, self.async_trigger_main_logic, hour=night_start_obj.hour, minute=night_start_obj.minute, second=0))
        self._listeners.append(async_track_time_change(self.hass, self.async_trigger_main_logic, hour=4, minute=59, second=59))
        
        # --- Reminder Triggers (T-5 min) ---
        try:
            night_str = self.options.get("night_start_time", "23:00:00")
            night_time = dt_util.dt.time.fromisoformat(night_str)
            n_dt = dt_util.now().replace(hour=night_time.hour, minute=night_time.minute, second=0) - timedelta(minutes=5)
            self._listeners.append(async_track_time_change(self.hass, self.async_trigger_main_logic, hour=n_dt.hour, minute=n_dt.minute, second=0))
        except Exception: pass

        try:
            target_str = self.options.get("proactive_target_time", "06:00:00")
            morn_t = dt_util.dt.time.fromisoformat(target_str)
            m_dt = dt_util.now().replace(hour=morn_t.hour, minute=morn_t.minute, second=0) - timedelta(minutes=5)
            self._listeners.append(async_track_time_change(self.hass, self.async_trigger_main_logic, hour=m_dt.hour, minute=m_dt.minute, second=0))
        except Exception: pass

        target_str = self.options.get("proactive_target_time", "06:00:00")
        try: 
            target_time = dt_util.dt.time.fromisoformat(target_str)
            self._listeners.append(async_track_time_change(self.hass, self.async_trigger_main_logic, hour=target_time.hour, minute=target_time.minute, second=0))
        except ValueError: 
            pass

        zone_times = set()
        for key, zone_cfg in self.options.items():
            if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                for t_key in ("day_start", "night_start"):
                    if t_val := zone_cfg.get(t_key):
                        try:
                            zt = dt_util.dt.time.fromisoformat(t_val)
                            zone_times.add((zt.hour, zt.minute))
                        except ValueError:
                            pass
        for z_hour, z_min in zone_times:
            self._listeners.append(async_track_time_change(self.hass, self.async_trigger_main_logic, hour=z_hour, minute=z_min, second=0))        

        self._listeners.append(async_track_time_interval(self.hass, self.async_trigger_main_logic, dt_util.dt.timedelta(minutes=10)))
        self._listeners.append(async_track_time_interval(self.hass, self.async_check_interval, timedelta(minutes=5)))
        self._listeners.append(self.hass.bus.async_listen("mobile_app_notification_action", self._async_handle_notification_action))
        
        if self.options.get("travel_time_sensor"):
            self._listeners.append(async_track_time_interval(self.hass, self._manage_google_maps_api, timedelta(minutes=5)))

        # Driver sensors
        driver_sensors = []
        if s1 := self.options.get(CONF_DRIVER_1_SENSOR): driver_sensors.append(s1)
        if s2 := self.options.get(CONF_DRIVER_2_SENSOR): driver_sensors.append(s2)
        if driver_sensors:
            self._listeners.append(async_track_state_change_event(self.hass, driver_sensors, self.async_trigger_main_logic))
            
        # Smart Edge P1 Listener
        if p1_sensor := self.options.get("p1_meter_sensor"):
            _LOGGER.debug(f"Listener voor P1 Meter geregistreerd: {p1_sensor}")
            self._listeners.append(async_track_state_change_event(self.hass, [p1_sensor], self.async_handle_energy_trigger))

        # Externe Ruimtetemperatuur Listener (Drempel >= 0.2 C tegen Cloud-spam)
        room_temp_sensors = [
            zone_cfg.get("current_temp_sensor")
            for key, zone_cfg in self.options.items()
            if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict) and zone_cfg.get("current_temp_sensor")
        ]
        if room_temp_sensors:
            async def async_handle_room_temp_trigger(event):
                entity_id = event.data.get("entity_id")
                new_state = event.data.get("new_state")
                if not new_state or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    return
                try:
                    new_val = float(new_state.state)
                except (ValueError, TypeError):
                    return
                last_val = self._last_room_temps.get(entity_id)
                if last_val is None or round(abs(new_val - last_val), 2) >= 0.2:
                    self._last_room_temps[entity_id] = new_val
                    await self.async_trigger_main_logic(event)

            self._listeners.append(async_track_state_change_event(self.hass, list(set(room_temp_sensors)), async_handle_room_temp_trigger))

        # Ketel Foutcode Listener (Directe trigger bij ketelstoring)
        if fault_sensor := self.options.get(CONF_CH_FAULT_SENSOR):
            async def async_handle_boiler_fault(event):
                new_state = event.data.get("new_state")
                if new_state and new_state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    await self.async_trigger_main_logic(event)
            self._listeners.append(async_track_state_change_event(self.hass, [fault_sensor], async_handle_boiler_fault))            

        # --- LOKALE LIFE-SAFETY TRIGGERS (Brand & Extern Alarm) ---
        safety_triggers =[]
        if smoke_sensors := self.options.get(CONF_SMOKE_SENSORS,[]):
            safety_triggers.extend(smoke_sensors)
        if alarm_panel := self.options.get(CONF_ALARM_PANEL):
            safety_triggers.append(alarm_panel)
            
        if safety_triggers:
            async def async_handle_safety(event):
                new_state = event.data.get("new_state")
                entity_id = event.data.get("entity_id")
                if not new_state or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN): return
                
                # Brand Check
                if entity_id in self.options.get(CONF_SMOKE_SENSORS,[]):
                    if new_state.state in ["on", "unsafe", "smoke", "detected"]:
                        await self._trigger_local_emergency("fire")
                        await self.async_trigger_main_logic(event) # Laat cloud de pushberichten doen
                        
                # Extern Alarm Check
                elif entity_id == self.options.get(CONF_ALARM_PANEL):
                    if new_state.state == "triggered":
                        await self._trigger_local_emergency("intrusion")
                        await self.async_trigger_main_logic(event)

            _LOGGER.debug(f"Listener geregistreerd voor Local Life-Safety: {len(safety_triggers)} sensoren.")
            self._listeners.append(async_track_state_change_event(self.hass, safety_triggers, async_handle_safety))

        _LOGGER.debug("Alle listeners zijn geregistreerd.")

    def _get_internal_switch_state(self, switch_type: str, default: str = "off") -> str:
        entity_reg = self._entity_registry
        if not entity_reg: return default
        unique_id = f"{self.entry.entry_id}_{switch_type}"
        entity_id = entity_reg.async_get_entity_id("switch", DOMAIN, unique_id)
        if entity_id: return self._get_state(entity_id) or default
        return default

    def _get_state(self, entity_id: str) -> str | None:
        if not entity_id: return None
        state = self.hass.states.get(entity_id)
        if state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN): return state.state
        return None

    def _get_state_attr(self, entity_id: str, attr: str, default: Any = None) -> Any:
        if not entity_id: return default
        state = self.hass.states.get(entity_id)
        return state.attributes.get(attr) if state and state.attributes.get(attr) is not None else default

    def _get_travel_time_minutes(self, entity_id: str) -> float | None:
        """Haalt de reistijd op uit een sensor (Waze/Google Maps) als float."""
        if not entity_id: return None
        state = self.hass.states.get(entity_id)
        if not state or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE): return None
        
        try:
            clean_value = state.state.replace(',', '.').strip()
            import re
            numeric_part = re.match(r"^-?\d+(?:\.\d+)?", clean_value)
            
            if numeric_part:
                return float(numeric_part.group())
        except (ValueError, TypeError):
            pass
            
        _LOGGER.debug(f"Aion Travel Manager: Sensor {entity_id} bevat geen bruikbare numerieke waarde: {state.state}")
        return None

    def _build_main_logic_payload(self, trigger_entity_id: str | None = None, force_config: bool = False) -> dict:
        """Bouwt de payload voor de Cloud Logic."""
        
        target_prefix = self._boost_window.get("target_prefix", "woonkamer") if self._boost_window else "woonkamer" 
        current_indoor_temp = 18.0
        
        friendly_names = {}
        
        config_data = {k: v for k, v in self.options.items() if k.startswith("temp_") or k.startswith("driver_")}
        config_data["fallback_temp"] = self.options.get("fallback_temp", 18.0)
        config_data["minutes_per_degree"] = self.options.get("minutes_per_degree", 30.0)
        config_data["proactive_target_time"] = self.options.get("proactive_target_time", "06:00:00")
        config_data["night_start_time"] = self.options.get("night_start_time", "23:00:00")
        config_data["enable_night_vent"] = self.options.get(CONF_ENABLE_NIGHT_VENT, False)

        config_data["lifestyle"] = {
            "coming_home_on": self.options.get(CONF_LS_COMING_HOME_ON, []),
            "coming_home_brightness": self.options.get(CONF_LS_COMING_HOME_BRIGHTNESS, 100),
            "coming_home_scene": self.options.get(CONF_LS_COMING_HOME_SCENE),
            "coming_home_auto": self.options.get(CONF_LS_COMING_HOME_AUTO, []),
            "leaving_home_off": self.options.get(CONF_LS_LEAVING_HOME_OFF, []),
            "leaving_home_scene": self.options.get(CONF_LS_LEAVING_HOME_SCENE),
            "leaving_home_auto": self.options.get(CONF_LS_LEAVING_HOME_AUTO, []),
            "night_off": self.options.get(CONF_LS_NIGHT_OFF, []),
            "night_off_scene": self.options.get(CONF_LS_NIGHT_OFF_SCENE),
            "night_on": self.options.get(CONF_LS_NIGHT_ON, []),
            "night_on_brightness": self.options.get(CONF_LS_NIGHT_ON_BRIGHTNESS, 20),
            "night_on_scene": self.options.get(CONF_LS_NIGHT_ON_SCENE),
            "night_auto": self.options.get(CONF_LS_NIGHT_AUTO, []),
            "morning_on": self.options.get(CONF_LS_MORNING_ON, []),
            "morning_brightness": self.options.get(CONF_LS_MORNING_BRIGHTNESS, 100),
            "morning_scene": self.options.get(CONF_LS_MORNING_SCENE),
            "morning_auto": self.options.get(CONF_LS_MORNING_AUTO, []),
            "ls_sun_check": self.options.get(CONF_LS_SUN_CHECK, True)
        }
        config_data["safety"] = {
            "guard_mode": self.options.get(CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS),
            "alarm_panel_entity": self.options.get(CONF_ALARM_PANEL),
            "guard_autonomous_night_only": self.options.get("guard_autonomous_night_only", False),
            "safety_net_mode": self.options.get(CONF_SAFETY_NET_MODE, SAFETY_NET_AWAY_ONLY),
            "defense_lights": self.options.get(CONF_DEFENSE_LIGHTS, []),
            "defense_speakers": self.options.get(CONF_DEFENSE_SPEAKERS, []),
            "defense_sirens": self.options.get("defense_sirens", []),
            "security_notify_service": self.options.get(CONF_SECURITY_NOTIFY, ""),
            "emergency_contacts": self.options.get(CONF_EMERGENCY_CONTACTS, ""),
            "smoke_sensors": self.options.get(CONF_SMOKE_SENSORS, []),
            "fire_lights": self.options.get(CONF_FIRE_LIGHTS, []),
            "fire_shutters": self.options.get(CONF_FIRE_SHUTTERS, []),
            "ghost_shutters": [
                c for c in (self.options.get(CONF_FIRE_SHUTTERS) or [])
                if (
                    (self._get_state_attr(c, "device_class") or "").lower() not in ("garage", "gate")
                    and not any(w in str(c).lower() for w in ("garage", "gate", "poort"))
                )
            ],            
            "early_bird_sensors": self.options.get(CONF_EARLY_BIRD_SENSORS, []),
            "early_bird_window": self.options.get(CONF_EARLY_BIRD_WINDOW, 60),
            CONF_PERIMETER_SENSORS: self.options.get(CONF_PERIMETER_SENSORS, []),
            "enable_ghost_occupancy": self.options.get("enable_ghost_occupancy", False),
            "call_resident_on_alarm": self.options.get("call_resident_on_alarm", True),
            "call_after_seconds": self.options.get("call_after_seconds", 15),
            "escalation_after_seconds": self.options.get("escalation_after_seconds", 30),
            "immediate_call_travel_time_minutes": self.options.get("immediate_call_travel_time_minutes", 60)
        }
        
        config_data["energy_management"] = {
            "p1_meter_sensor": self.options.get("p1_meter_sensor"),
            "solar_kwp": self.options.get("solar_kwp", 0.0),
            "solar_orientation": self.options.get("solar_orientation", "zuid"),
            "boiler_entity": self.options.get("boiler_entity")
        }

        config_data["core_link"] = {
            "ch_relay_entity": self.options.get(CONF_CH_RELAY_ENTITY),
            "ch_setpoint_entity": self.options.get(CONF_CH_SETPOINT_ENTITY),
            "ch_enable_entity": self.options.get(CONF_CH_ENABLE_ENTITY),
            "ch_emitter_type": self.options.get(CONF_CH_EMITTER_TYPE, "radiatoren"),
        }        
        
        config_data["Auto"] = {
            "alarm_message": self.options.get(CONF_ALARM_MSG, "")
        }

        for key in self.options:
            if key.startswith("sp_") or key.startswith("wall_panel_"): config_data[key] = self.options[key]

        nu = dt_util.now()

        # Persons
        persons_data = {}
        for entity_id in self.options.get("person_entities", []):
            state_obj = self.hass.states.get(entity_id)
            if state_obj:
                # --- Ghost Bounce & HA Restart Protection ---
                eff_last_changed = state_obj.last_changed
                
                # 1. Restart Check (Minder dan 5 min uptime)
                is_recent_restart = (dt_util.utcnow() - getattr(self, '_startup_time', dt_util.utcnow())).total_seconds() < 300
                
                # 2. Bounce Check (Minder dan 5 min weg geweest)
                departed_at = self._person_departure_time.get(entity_id)
                is_fuzzy_dep = getattr(self, "_person_departure_fuzzy", {}).get(entity_id, False)
                is_bounce = False
                
                # --- Ghost Window ---
                eff_state = state_obj.state
                is_ghost_masked = False
                scenario_state = self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state(f"sensor.{DOMAIN}_scenario") or ""
                eff_ghost_window = 900 if "nacht" in scenario_state.lower() or "slapen" in scenario_state.lower() else max(300, GHOST_WINDOW_SECONDS)
                 
                # Haal rauwe GPS nauwkeurigheid op voor de Cloud
                try: gps_acc = float(state_obj.attributes.get("gps_accuracy", 0))
                except: gps_acc = 0.0
                
                if eff_state != "home" and departed_at:
                    if (dt_util.utcnow() - departed_at).total_seconds() < (eff_ghost_window - 2):
                        _LOGGER.debug(f"👻 Ghost Window actief voor {entity_id}: Tussentijdse payload forceert status naar 'home'.")
                        eff_state = "home"
                        is_ghost_masked = True
                        
                if departed_at and state_obj.state == "home":
                    # Dynamische bounce-limiet: 30 minuten bij slechte GPS, 5 minuten bij goede GPS
                    bounce_limit = 1800 if is_fuzzy_dep else 300
                    if (dt_util.utcnow() - departed_at).total_seconds() < bounce_limit:
                        scenario_state = str(self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state(f"sensor.{DOMAIN}_scenario") or "").lower()
                        if "afwezig" not in scenario_state and "alarm" not in scenario_state:
                            is_bounce = True
                        
                if is_recent_restart or is_bounce or is_ghost_masked:
                    if is_bounce: _LOGGER.debug(f"👻 Ghost Bounce genegeerd voor {entity_id}")
                    if is_recent_restart: _LOGGER.debug(f"🔄 Restart False-Positive genegeerd voor {entity_id}")
                # ---------------------------------------------------------

                persons_data[entity_id] = {
                    "state": eff_state,
                    "last_changed": eff_last_changed.isoformat() if eff_last_changed else None,
                    "gps_accuracy": gps_acc,
                    "is_bounce": is_bounce,
                    "is_restart": is_recent_restart,
                    "is_ghost_masked": is_ghost_masked
                }                
        
        persons_home = any(p.get("state") == "home" for p in persons_data.values())
        if self._get_internal_switch_state("guest_mode") == "on": persons_home = True

        # Learning Logic
        simulated_time_str = nu.strftime('%H:%M:%S')
        active_boost_start = None
        active_boost_start_temp = None
        
        if self._boost_window:
             # 1. Zodra we voorbij de starttijd zijn, sturen we continu de startdata mee.
            if nu >= self._boost_window["start"]:
                active_boost_start = self._boost_window["start"].strftime('%Y-%m-%dT%H:%M:%S')
                active_boost_start_temp = self._boost_window.get("start_temp")
                target_prefix = self._boost_window.get("target_prefix", "woonkamer")
                
                if persons_home and nu < self._boost_window["end"]:
                    simulated_time_str = self._boost_window["end"].strftime('%H:%M:%S')
                    
            # 2. Time-out beveiliging (Voor trage kamers die hun doel onmogelijk halen)
            if nu >= self._boost_window["end"] + timedelta(hours=2):
                _LOGGER.info("Boost cyclus time-out (2 uur na doel). Snapshot geforceerd beëindigd.")
                self._boost_window = None
                active_boost_start = None
            
            # 3. Interruptie door vertrek
            elif trigger_entity_id in self.options.get("person_entities",[]) and not persons_home:
                _LOGGER.info("INTERRUPTIE: Laatste persoon vertrekt. Snapshot beëindigd.")
                self._boost_window = None
        # Context
        context_data = {
            "current_time": simulated_time_str,
            "real_time": nu.strftime('%H:%M:%S'),
            "is_time_simulated": (simulated_time_str != nu.strftime('%H:%M:%S')), 
            "trigger_entity_id": trigger_entity_id,
            "timezone": str(dt_util.DEFAULT_TIME_ZONE),
            "language": getattr(self.hass.config, "language", "nl"),
            "country": getattr(self.hass.config, "country", "BE"),            
            "boost_start_time": active_boost_start,
            "boost_start_temp": active_boost_start_temp,
            "boost_target_prefix": target_prefix,
            "previous_scenario": self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or "unknown",
            "previous_scenario_display": self._get_state("sensor.aion_logic_scenario"),
            "is_recent_restart": (nu - getattr(self, '_startup_time', nu)).total_seconds() < 300,
            "is_executing_actions": self._action_lock.locked(),
            "trigger_has_user_id": getattr(self, "_trigger_has_user_id", False),
        }

        if context_data["is_time_simulated"]:
            if not getattr(self, '_pre_sim_scenario', None):
                self._pre_sim_scenario = context_data.get("previous_scenario")
        else:
            if getattr(self, '_pre_sim_scenario', None):
                context_data["previous_scenario"] = self._pre_sim_scenario
                self._pre_sim_scenario = None
                _LOGGER.debug("🌅 Simulatie beëindigd: Uitgestelde Lifestyle transitie geactiveerd!")
                
        if getattr(self, "_cancel_early_bird_flag", False):
            context_data["cancel_early_bird"] = True
            self._cancel_early_bird_flag = False
        else:
            context_data["cancel_early_bird"] = False

        if getattr(self, "_vacation_override", False):
            context_data["vacation_confirmed"] = True
            self._vacation_override = False
            
        if getattr(self, "_snooze_reminder_flag", False):
            context_data["snooze_reminder"] = True
            self._snooze_reminder_flag = False

        if getattr(self, "_snooze_battery_flag", False):
            context_data["snooze_battery"] = True
            self._snooze_battery_flag = False            

        if cancel_zone := getattr(self, "_cancel_override_zone", None):
            context_data["cancel_override_zone"] = cancel_zone
            self._cancel_override_zone = None
        
        weather_entity = self.options.get("weather_entity")
        outdoor_temp = float(self._get_state_attr(self.options.get("weather_entity"), "temperature", 15.0) or 15.0)
        outdoor_humidity = float(self._get_state_attr(weather_entity, "humidity", 50.0) or 50.0)
        sun_elevation = float(self._get_state_attr("sun.sun", "elevation", 0))

        # 6. Energie Status (Advanced Version)
        energy_sensor = self.options.get(CONF_ENERGY_SENSOR)
        energy_tag = self.options.get(CONF_ENERGY_TAG, "low")
        is_energy_cheap = False
        
        if energy_sensor:
            current_val = self._get_state(energy_sensor)
            # Vergelijk lowercase strings voor robuustheid
            if current_val and str(current_val).lower() == str(energy_tag).lower():
                is_energy_cheap = True
                _LOGGER.debug(f"⚡ Energie is GOEDKOOP! ({current_val} == {energy_tag})")
            else:
                _LOGGER.debug(f"⚡ Energie is normaal ({current_val} != {energy_tag})")

        # --- WI-FI TRACKER LOGICA ---
        home_ssid = str(self.options.get("home_wifi_ssid", "")).strip().lower()
        is_wifi_connected = False
        active_wifi = []
        for wifi_ent in self.options.get("wifi_tracker_sensors", []):
            w_state = self._get_state(wifi_ent)
            if w_state:
                w_str = str(w_state).lower()
                if w_str in ["home", "on", "connected", "true"] or (home_ssid and w_str == home_ssid):
                    is_wifi_connected = True
                    active_wifi.append(wifi_ent)
        

        # 7. Driver Profiles
        active_drivers = []
        if s1 := self.options.get(CONF_DRIVER_1_SENSOR):
            _LOGGER.debug(
                f"🚗 Driver 1 Check: {self.options.get(CONF_DRIVER_1_NAME)} | "
                f"Sensor: {s1} | Status: {self._get_state(s1)} | "
                f"Verwachte Trigger: {self.options.get(CONF_DRIVER_1_TRIGGER)}"
            )
            active_drivers.append({
                "id": "driver_1", "name": self.options.get(CONF_DRIVER_1_NAME),
                "sensor_state": self._get_state(s1), "trigger_value": self.options.get(CONF_DRIVER_1_TRIGGER),
                "notify_service": self.options.get(CONF_DRIVER_1_NOTIFY)
            })

        if s2 := self.options.get(CONF_DRIVER_2_SENSOR):
            _LOGGER.debug(
                f"🚗 Driver 2 Check: {self.options.get(CONF_DRIVER_2_NAME)} | "
                f"Sensor: {s2} | Status: {self._get_state(s2)} | "
                f"Verwachte Trigger: {self.options.get(CONF_DRIVER_2_TRIGGER)}"
            )
            active_drivers.append({
                "id": "driver_2", "name": self.options.get(CONF_DRIVER_2_NAME),
                "sensor_state": self._get_state(s2), "trigger_value": self.options.get(CONF_DRIVER_2_TRIGGER),
                "notify_service": self.options.get(CONF_DRIVER_2_NOTIFY)
            })

        # Climate Zones Payload - CRUCIAAL: Stuur _all_climate_entities mee
        climate_zones_data = {}
        for key, value in self.options.items():
            if (key.startswith("area_") or key.startswith("zone_")) and isinstance(value, dict):
                current_temp_zone = None
                target_temp_zone = None
                hvac_mode_zone = None
                trv_internal_temp = None                
                clim_ents = value.get("climate_entities", [])
                
                if sensor := value.get("current_temp_sensor"):
                    val = self._get_state(sensor)
                    if val not in [None, STATE_UNKNOWN, STATE_UNAVAILABLE]:
                        try: current_temp_zone = float(val)
                        except (ValueError, TypeError): pass
                if clim_ents:
                    val = self._get_state_attr(clim_ents[0], "current_temperature")
                    if val is not None: 
                        try:
                            trv_internal_temp = float(val)
                            if current_temp_zone is None:
                                current_temp_zone = trv_internal_temp
                        except: pass
                        
                if clim_ents:
                    target_val = self._get_state_attr(clim_ents[0], "temperature")
                    if target_val is not None:
                        try: target_temp_zone = float(target_val)                        
                        except: pass
                    hvac_mode_zone = self._get_state(clim_ents[0])

                last_cmd_age_sec = None
                if clim_ents:
                    now_utc_cmd = dt_util.utcnow()
                    ages = [
                        (now_utc_cmd - self._last_climate_cmd_time[ce]).total_seconds()
                        for ce in clim_ents
                        if ce in self._last_climate_cmd_time
                    ]
                    if ages:
                        last_cmd_age_sec = round(min(ages), 1)
                
                climate_zones_data[key] = {
                    "lookup_prefix": value.get("lookup_prefix"),
                    "current_temp": current_temp_zone,
                    "trv_internal_temp": trv_internal_temp,
                    "target_temp": target_temp_zone,
                    "hvac_mode": hvac_mode_zone,
                    "last_cmd_age_sec": last_cmd_age_sec,
                    "window_sensors": value.get("window_sensors", []),
                    "motion_sensors": value.get("motion_sensors", []),
                    "enable_safety_net": value.get("enable_safety_net", False),
                    "is_night_origin": value.get("is_night_origin", False),                    
                    "lighting_entities": value.get("lighting_entities", []),
                    "zone_ventilation": value.get("zone_ventilation"),
                    "humidity_sensor": value.get("humidity_sensor"),
                    "humidity_state": self._get_state(value.get("humidity_sensor")),
                    "schedule": value.get("schedule") or {
                        "day_start": value.get("day_start"),
                        "night_start": value.get("night_start"),
                    },
                    "enable_boost": value.get("enable_boost", True),
                    "is_reference": value.get("is_reference", False),
                    "climate_child_lock": value.get("climate_child_lock", False),
                    "_all_climate_entities": value.get("climate_entities", [])
                }

        ref_temps = [z["current_temp"] for z in climate_zones_data.values() if z.get("is_reference") and z.get("current_temp") is not None]
        zone_temps = [z["current_temp"] for z in climate_zones_data.values() if z.get("current_temp") is not None]
        if ref_temps:
            current_indoor_temp = float(ref_temps[0])
        elif zone_temps:
            current_indoor_temp = float(zone_temps[0])                

        raw_speakers = self.options.get(CONF_DEFENSE_SPEAKERS, [])
        def_speakers = raw_speakers if isinstance(raw_speakers, list) else [raw_speakers]
        speaker_vols = {s: self._get_state_attr(s, "volume_level") for s in def_speakers if s and self._get_state_attr(s, "volume_level") is not None}
        
        # Final Payload
        payload = {
            "context": context_data,
            "sensors": {
                "systeem_keuze": self.options.get("systeem_keuze_direct", "Ambisense/MyPyllant"),
                "outdoor_temp": outdoor_temp,
                "outdoor_humidity": outdoor_humidity,
                "energy_cheap": is_energy_cheap,
                "guard_pause": self._get_internal_switch_state("guard_pause"),   
                "guard_master": self._get_internal_switch_state("guard_master"),
                "safety_net": self._get_internal_switch_state("safety_net", "on"),
                "gasten_aanwezig": self._get_internal_switch_state("guest_mode"),
                "onderweg_naar_huis": self._get_internal_switch_state("coming_home"),
                "current_indoor_temp": current_indoor_temp,
                "active_drivers": active_drivers,
                "travel_time_minutes": self._get_travel_time_minutes(self.options.get("travel_time_sensor")),
                "sun_state": self._get_state("sun.sun") or "above_horizon",
                "sun_elevation": sun_elevation,
                "central_ventilation_unit": self.options.get(CONF_CENTRAL_VENT),
                "central_vent_state": self._get_state(self.options.get(CONF_CENTRAL_VENT)),
                "humidity_control_enabled": self.options.get("enable_humidity_control", True),
                "speaker_volumes": speaker_vols,
                "wifi_connected": is_wifi_connected,
                "active_wifi_trackers": active_wifi
            }, 
            "persons": persons_data,
            "climate_zones": climate_zones_data,
            "needs_sync": self._needs_sync,
            "friendly_names": friendly_names,
            "guard_mode": self.options.get(CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS),
        }

        if p1_sensor := self.options.get("p1_meter_sensor"):
            payload["sensors"]["p1_power"] = self._get_state(p1_sensor)
        if boiler := self.options.get("boiler_entity"):
            payload["sensors"]["boiler_temp"] = self._get_state_attr(boiler, "current_temperature")
            payload["sensors"]["boiler_target_temp"] = self._get_state_attr(boiler, "temperature")
            payload["sensors"]["boiler_state"] = self._get_state(boiler)

        if self.options.get("systeem_keuze_direct") in (SYSTEM_CORE_BASIC, SYSTEM_CORE_PRO):
            def _get_float_state(eid):
                v = self._get_state(eid)
                if v is None: return None
                try: return float(v)
                except (ValueError, TypeError): return None

            payload["sensors"]["boiler_telemetry"] = {
                "flow_temp": _get_float_state(self.options.get(CONF_CH_FLOW_TEMP_SENSOR)),
                "return_temp": _get_float_state(self.options.get(CONF_CH_RETURN_TEMP_SENSOR)),
                "modulation": _get_float_state(self.options.get(CONF_CH_MODULATION_SENSOR)),
                "pressure": _get_float_state(self.options.get(CONF_CH_PRESSURE_SENSOR)),
                "flame": self._get_state(self.options.get(CONF_CH_FLAME_SENSOR)),
                "fault": self._get_state(self.options.get(CONF_CH_FAULT_SENSOR)),
                "relay_state": self._get_state(self.options.get(CONF_CH_RELAY_ENTITY)),
                "enable_state": self._get_state(self.options.get(CONF_CH_ENABLE_ENTITY)),
                "setpoint_state": _get_float_state(self.options.get(CONF_CH_SETPOINT_ENTITY)),
            }        
        
        if self._needs_sync or force_config:
            payload["config"] = config_data
            _LOGGER.debug("Aion Logic: Full Config toegevoegd aan payload (Sync Mode).")

        # Injectie: Simulatie (TEST MODE)
        if self._active_simulation:
            payload["simulation"] = self._active_simulation
            _LOGGER.warning(f"⚠️ Aion Logic draait in SIMULATIE modus: {self._active_simulation}")
        
        # Injecties (Statussen toevoegen aan sensors lijst)
        if smoke_list := config_data["safety"].get("smoke_sensors", []):
            for e_id in smoke_list: payload["sensors"][e_id] = self._get_state(e_id)
        if alarm_id := config_data["safety"].get("alarm_panel_entity"):
             payload["sensors"][alarm_id] = self._get_state(alarm_id)
        if wp_motion := self.options.get("wall_panel_motion_sensor"):
             payload["sensors"][wp_motion] = self._get_state(wp_motion)
        if wp_doorbell := self.options.get("wall_panel_doorbell_sensor"):
             payload["sensors"][wp_doorbell] = self._get_state(wp_doorbell)
        if perim_list := config_data["safety"].get(CONF_PERIMETER_SENSORS, []):
            for e_id in perim_list: payload["sensors"][e_id] = self._get_state(e_id)

        # --- LOW BATTERY INJECTIE (Alleen op heartbeat) ---
        if not trigger_entity_id:
            low_bats = []
            for state in self.hass.states.async_all():
                if state.attributes.get("device_class") == "battery":
                    if state.domain == "sensor":
                        try:
                            if float(state.state) < 15.0:
                                low_bats.append(state.name)
                        except ValueError:
                            pass
                    elif state.domain == "binary_sensor" and state.state == "on":
                        low_bats.append(state.name)
            payload["sensors"]["low_batteries"] = low_bats
                
        for zone_data in self.options.values():
            if isinstance(zone_data, dict) and "window_sensors" in zone_data:
                for w in zone_data["window_sensors"]:
                    state_obj = self.hass.states.get(w)
                    if state_obj:
                        payload["sensors"][w] = self._get_state(w)
                        if state_obj.last_changed:
                            payload["sensors"][f"{w}_last_changed"] = state_obj.last_changed.isoformat()
                    else:
                        payload["sensors"][w] = None
            if isinstance(zone_data, dict) and "motion_sensors" in zone_data:
                for m in zone_data["motion_sensors"]:
                    state_obj = self.hass.states.get(m)
                    if state_obj:
                        payload["sensors"][m] = state_obj.state
                        if state_obj.last_changed:
                            payload["sensors"][f"{m}_last_changed"] = state_obj.last_changed.isoformat()
                    else:
                        payload["sensors"][m] = "off"

        # --- FRIENDLY NAMES INJECTIE ---
        friendly_names = {}
        
        # 1. De Trigger zelf (meest belangrijk)
        if trigger_entity_id:
             if state := self.hass.states.get(trigger_entity_id):
                 friendly_names[trigger_entity_id] = state.name

        # 2. Alle Raamsensoren (Voor scan loops)
        for zone_cfg in self.options.values():
            if isinstance(zone_cfg, dict) and "window_sensors" in zone_cfg:
                for w_id in zone_cfg["window_sensors"]:
                    if w_id not in friendly_names:
                        if state := self.hass.states.get(w_id):
                            friendly_names[w_id] = state.name
            if isinstance(zone_cfg, dict) and "motion_sensors" in zone_cfg:
                for m_id in zone_cfg["motion_sensors"]:
                    if m_id not in friendly_names:
                        if state := self.hass.states.get(m_id):
                            friendly_names[m_id] = state.name
                            
        # 3. Rookmelders & Alarm (Naam toevoegen)
        if smokes := config_data["safety"].get("smoke_sensors", []):
             for s_id in smokes:
                 if state := self.hass.states.get(s_id): friendly_names[s_id] = state.name
        
        # <--- TOEVOEGING: Alarm Paneel Naam
        if alarm_id := config_data["safety"].get("alarm_panel_entity"):
             if state := self.hass.states.get(alarm_id): friendly_names[alarm_id] = state.name

        if wp_motion := self.options.get("wall_panel_motion_sensor"):
             if state := self.hass.states.get(wp_motion): friendly_names[wp_motion] = state.name

        if wp_doorbell := self.options.get("wall_panel_doorbell_sensor"):
             if state := self.hass.states.get(wp_doorbell): friendly_names[wp_doorbell] = state.name
             
        if perimeters := config_data["safety"].get(CONF_PERIMETER_SENSORS, []):
             for p_id in perimeters:
                 if state := self.hass.states.get(p_id): friendly_names[p_id] = state.name                 
                                
        payload["friendly_names"] = friendly_names     

        return payload
        
    # --- Aangepaste Simulatie Methode in __init__.py ---
    async def async_run_simulation(self, sim_type: str):
        """Voert een simulatie-trigger uit met een 'Dead Man's Switch'."""
        _LOGGER.info(f"🧪 Test Simulatie gestart via frontend: {sim_type}")
        
        self._active_simulation = sim_type
        try:
            # We voegen een harde timeout toe op de trigger zelf
            await asyncio.wait_for(self.async_trigger_main_logic(), timeout=35.0)
        except asyncio.TimeoutError:
            _LOGGER.error(f"🚨 Simulatie '{sim_type}' liep vast! Cloud reageerde niet binnen 35s.")
        except Exception as e:
            _LOGGER.error(f"🚨 Onverwachte fout tijdens simulatie: {e}")
        finally:
            self._active_simulation = None
            self._is_running = False  # Forceer de motor weer naar 'vrij'
            _LOGGER.debug("🧠 Simulatie-vlaggen succesvol gereset.")

    async def _execute_actions(self, actions: list, climate_zones_payload: dict):
        """Voert de acties uit met een interne lock tegen Vaillant 429 spam."""
        async with self._action_lock:
            return await self._execute_actions_locked(actions, climate_zones_payload)

    async def _execute_actions_locked(self, actions: list, climate_zones_payload: dict):        
        """Voert de acties uit (Clean Architecture v2.3.7)."""
        _LOGGER.debug(f"Uitvoeren van {len(actions)} acties ontvangen van Aion Logic API...")
        
        def _sort_actions(act):
            svc = act.get("service", "")
            if isinstance(svc, str) and (svc.startswith(("climate.", "mypyllant.", "water_heater.", "number.")) or act.get("force_keepalive")): 
                return 1
            return 0
        actions = sorted(actions, key=_sort_actions)

        executed_count = 0
        is_local_climate = self.options.get("systeem_keuze_direct", "Ambisense/MyPyllant") in ("Zigbee/Lokaal", SYSTEM_CORE_BASIC, SYSTEM_CORE_PRO)
        climate_cooldown_sec = 15 if is_local_climate else 45
        climate_pacing_sec = 0.5 if is_local_climate else 3.0
        mode_changed_entities = set()
        
        for action in actions:
            try:
                service = action.get("service")
                # Validatie: Sla ongeldige services of 'delay' (als string) over
                if not service or "." not in service:
                    if service == "delay": # Special case
                        sec = action.get("data", {}).get("seconds", 1)
                        await asyncio.sleep(sec)
                    elif service == "wall_panel_popup":
                        data = action.get("data", {})
                        wp_device = data.get("device")
                        d_path = data.get("doorbell_path")
                        def_path = data.get("default_path")
                        if wp_device and d_path and def_path:
                            d_domain, d_service = wp_device.split(".", 1)
                        
                            # 1. Wek het scherm                          
                            await self.hass.services.async_call(d_domain, d_service, {"message": "command_screen_on"}, blocking=False)
                            await asyncio.sleep(2.0)
                            # 2. Helderheid
                            await self.hass.services.async_call(d_domain, d_service, {"message": "command_screen_brightness_level", "data": {"command": 255}}, blocking=False)
                            await asyncio.sleep(1.0)
                            # 3. Navigeer
                            await self.hass.services.async_call(d_domain, d_service, {"message": "command_webview", "data": {"command": d_path}}, blocking=False)

                            from homeassistant.helpers.event import async_call_later
                            reset_handle = None                            
                            async def _reset_panel(_):
                                if reset_handle in self._pending_timers:
                                    self._pending_timers.remove(reset_handle)                                
                                await self.hass.services.async_call(d_domain, d_service, {"message": "command_webview", "data": {"command": def_path}}, blocking=False)
                            reset_handle = async_call_later(self.hass, 60, _reset_panel)
                            self._pending_timers.append(reset_handle)                         
                    continue

                domain, service_name = service.split('.', 1)
                data = action.get("data", {}) or {}
                
                # --- 1. NOTIFICATION TAGGING ---
                # Voorkomt stapelen van berichten op de telefoon
                if domain == "notify":
                    if "data" not in data: data["data"] = {}
                    if "tag" not in data["data"]: 
                        data["data"]["tag"] = "aion_status_update"

                # --- 2. INTERNE SWITCHES ---
                if internal_target := action.get("internal_target"):
                    unique_id = f"{self.entry.entry_id}_{internal_target}"
                    entity_id = self._entity_registry.async_get_entity_id("switch", DOMAIN, unique_id)
                    if entity_id:
                        try:
                            await asyncio.wait_for(
                                self.hass.services.async_call(domain, service_name, {"entity_id": entity_id}, blocking=True),
                                timeout=2.0
                            )
                        except asyncio.TimeoutError:
                            _LOGGER.warning(f"Timeout bij interne switch actie: '{entity_id}'")
                        executed_count += 1
                    continue

                # --- 3. ENTITY LOOKUP (Standaard Logica) ---
                target_entities = []
                entity_name_ref = action.get("entity")

                if "entity_id" in data:
                    target_entities = data["entity_id"] if isinstance(data["entity_id"], list) else [data["entity_id"]]
                elif "entity_id" in action:
                    target_entities = action["entity_id"] if isinstance(action["entity_id"], list) else [action["entity_id"]]                    
                elif entity_name_ref:
                    # Zoek in payload maps
                    if entity_name_ref in climate_zones_payload:
                        zone_data = climate_zones_payload.get(entity_name_ref)
                        target_entities = zone_data.get("_all_climate_entities", [])
                        if not target_entities and "light" in domain:
                            target_entities = zone_data.get("lighting_entities", [])
                    else:
                        # Scan prefixes
                        for zone_data in climate_zones_payload.values():
                            if zone_data.get("lookup_prefix") == entity_name_ref:
                                target_entities = zone_data.get("_all_climate_entities", [])
                                if not target_entities and "light" in domain:
                                    target_entities = zone_data.get("lighting_entities", [])
                                break
                        if not target_entities and "." in entity_name_ref:
                            target_entities = [entity_name_ref]

                if not target_entities:
                    if domain in ("notify", "persistent_notification"): # Meldingen zonder specifieke entiteit mogen door
                        await self.hass.services.async_call(domain, service_name, data, blocking=False)
                        executed_count += 1
                    continue

                # --- 4. UITVOERING MET SMART VALVE ---
                for ent_id in target_entities:
                    exec_domain = domain
                    exec_service = service_name
                    exec_data = data.copy()
                    exec_data["entity_id"] = ent_id

                    # TTS FIX (Taalcorrectie)
                    if domain == "tts" and exec_data.get("language") == "nl":
                        exec_data["language"] = "nl-NL"

                    # Media URL resolutie voor externe netwerkspeakers (Sonos / Cast / AirPlay)
                    if exec_domain == "media_player" and exec_service == "play_media":
                        m_id = exec_data.get("media_content_id")
                        if isinstance(m_id, str) and m_id.startswith("/"):
                            from homeassistant.helpers.network import get_url
                            try:
                                exec_data["media_content_id"] = f"{get_url(self.hass, prefer_internal=True).rstrip('/')}{m_id}"
                            except Exception: pass                        

                    # Fan vertaling
                    if service == "fan.set_percentage":
                        percentage = int(exec_data.get("percentage", 0) or 0)
                        if ent_id.startswith("switch."):
                            exec_service = "turn_on" if percentage > 0 else "turn_off"
                            exec_domain = "switch"
                            exec_data = {"entity_id": ent_id}
                        elif ent_id.startswith("select."):
                            sel_state = self.hass.states.get(ent_id)
                            opts = (sel_state.attributes.get("options") if sel_state else None) or []
                            if opts:
                                if percentage <= 0:
                                    keywords = ("off", "uit", "standby", "away", "afwezig")
                                elif percentage <= 35:
                                    keywords = ("low", "laag", "1", "eco", "auto", "night", "nacht")
                                elif percentage <= 70:
                                    keywords = ("medium", "midden", "mid", "2", "normal", "normaal")
                                else:
                                    keywords = ("high", "hoog", "3", "boost", "max")
                                chosen = next((o for o in opts if any(k in str(o).lower() for k in keywords)), None)
                                if chosen is None:
                                    idx = 0 if percentage <= 0 else (len(opts) - 1 if percentage > 70 else min(len(opts) - 1, 1))
                                    chosen = opts[idx]
                                exec_domain = "select"
                                exec_service = "select_option"
                                exec_data = {"entity_id": ent_id, "option": chosen}

                    # Hardware-Agnostische HVAC-mode fallback (bv. warmtepomp met enkel auto/heat_cool)
                    if exec_domain == "climate" and exec_service == "set_hvac_mode" and exec_data.get("hvac_mode") == "heat":
                        c_state = self.hass.states.get(ent_id)
                        hvac_modes = (c_state.attributes.get("hvac_modes") if c_state else None) or []
                        if hvac_modes and "heat" not in hvac_modes:
                            for alt_mode in ("heat_cool", "auto"):
                                if alt_mode in hvac_modes:
                                    exec_data["hvac_mode"] = alt_mode
                                    break

                    # --- Mypyllant Payload Formatter ---
                    if exec_domain == "mypyllant" and exec_service == "set_manual_mode_setpoint":
                        exec_data["entity_id"] = ent_id
                        if "setpoint" in exec_data:
                            exec_data["temperature"] = exec_data.pop("setpoint")
                        exec_data.pop("setpoint", None)

                    # Strip brightness_pct als het doelwit een domme switch is
                    if ent_id.startswith("switch."):
                        if "brightness_pct" in exec_data:
                            exec_data.pop("brightness_pct")
                        if exec_domain == "light":
                            exec_domain = "switch"

                    if exec_domain == "number" and exec_service == "set_value" and "value" in exec_data:
                        num_state = self.hass.states.get(ent_id)
                        if num_state:
                            val_f = float(exec_data["value"])
                            if (min_v := num_state.attributes.get("min")) is not None:
                                val_f = max(float(min_v), val_f)
                            if (max_v := num_state.attributes.get("max")) is not None:
                                val_f = min(float(max_v), val_f)
                            exec_data["value"] = round(val_f, 1)                            

                    # Smart Valve Check
                    should_act = True
                    state_obj = self.hass.states.get(ent_id)
                    if state_obj:
                        if exec_service == "set_hvac_mode" and exec_data.get("hvac_mode") == state_obj.state:
                            should_act = False
                        elif exec_service == "set_hvac_mode" and exec_data.get("hvac_mode") == "heat_cool" and state_obj.state == "heat" and not is_local_climate:
                            # MyPyllant staat na set_manual_mode_setpoint op 'heat'; overschrijven met 'heat_cool' herstelt ongewenst het ketel-klokprogramma
                            should_act = False                            
                        elif exec_service in ["set_manual_mode_setpoint", "set_temperature"]:
                            cur_t = state_obj.attributes.get("temperature")
                            tgt_t = exec_data.get("temperature")
                            if ent_id not in mode_changed_entities and cur_t is not None and tgt_t is not None and float(cur_t) == float(tgt_t):
                                if state_obj.state in ["heat", "heat_cool", "auto"]:
                                    should_act = False
                        elif exec_domain == "number" and exec_service == "set_value":
                            if state_obj.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                                try:
                                    if round(abs(float(state_obj.state) - float(exec_data["value"])), 2) < 0.2:
                                        should_act = False
                                except (ValueError, TypeError):
                                    pass                                    
                        elif exec_service in ["turn_on", "turn_off"]:
                            tgt_state = "on" if exec_service == "turn_on" else "off"
                            if state_obj.state == tgt_state and not (action.get("force_keepalive") and exec_service == "turn_on"):
                                if (
                                    exec_service == "turn_on"
                                    and ent_id.startswith("light.")
                                    and "brightness_pct" in exec_data
                                    and state_obj.attributes.get("brightness") is not None
                                ):
                                    cur_pct = int((state_obj.attributes.get("brightness") / 255) * 100)
                                    if abs(cur_pct - int(exec_data["brightness_pct"])) <= 5:
                                        should_act = False
                                else:
                                    should_act = False
                        # --- START MEDIA VALVE (Voorkomt Chromecast STOP errors) ---
                        elif exec_domain == "media_player":
                            if exec_service in ["media_stop", "media_pause"] and state_obj.state not in ["playing", "buffering"]:
                                should_act = False
                        # --- EINDE MEDIA VALVE ---

                    if should_act and exec_domain in ["climate", "mypyllant"] and exec_service in ["set_hvac_mode", "set_manual_mode_setpoint", "set_temperature"]:
                        cmd_val = exec_data.get("hvac_mode") if exec_service == "set_hvac_mode" else exec_data.get("temperature")
                        prev_cmd = self._last_climate_cmd.get((ent_id, exec_service))
                        if prev_cmd is not None:
                            prev_val, prev_ts = prev_cmd
                            if prev_val == cmd_val and (dt_util.utcnow() - prev_ts).total_seconds() < climate_cooldown_sec:
                                should_act = False
                                _LOGGER.debug(f"Climate Actuator Cooldown ({climate_cooldown_sec}s): Identiek commando '{exec_service}' ({cmd_val}) voor '{ent_id}' overgeslagen.")
                    
                    if should_act:
                        try:
                            # PRIO: Fire-and-forget om de loop vrij te houden, MAAR met rate-limit voor thermostaten
                            is_critical = exec_domain in ["climate", "mypyllant", "water_heater", "number"]
                            call_ctx = None
                            if is_critical:
                                call_ctx = Context()
                                self._aion_context_ids.append(call_ctx.id)                            
                            
                            if exec_domain == "media_player":
                                await self.hass.services.async_call(exec_domain, exec_service, exec_data, blocking=False)
                            else:
                                await self.hass.services.async_call(exec_domain, exec_service, exec_data, blocking=False, context=call_ctx)

                            if exec_domain in ["climate", "mypyllant"] and exec_service in ["set_hvac_mode", "set_manual_mode_setpoint", "set_temperature"]:
                                now_cmd_ts = dt_util.utcnow()
                                cmd_val = exec_data.get("hvac_mode") if exec_service == "set_hvac_mode" else exec_data.get("temperature")
                                if exec_service == "set_hvac_mode":
                                    mode_changed_entities.add(ent_id)                                    
                                    prev_mode = self._last_climate_cmd.get((ent_id, "set_hvac_mode"))
                                    if not prev_mode or prev_mode[0] != cmd_val:
                                        self._last_climate_cmd.pop((ent_id, "set_manual_mode_setpoint"), None)
                                        self._last_climate_cmd.pop((ent_id, "set_temperature"), None)
                                self._last_climate_cmd[(ent_id, exec_service)] = (cmd_val, now_cmd_ts)
                                self._last_climate_cmd_time[ent_id] = now_cmd_ts                            
                            executed_count += 1
                            if is_critical:
                                await asyncio.sleep(climate_pacing_sec) # ⏱️ API Rate Limiter: 3.0s tegen Vaillant 429 Too Many Requests
                        except Exception as e:
                            if exec_domain == "media_player" and exec_service in ["repeat_set", "media_stop", "media_pause", "turn_off"]:
                                _LOGGER.debug(f"🔉 Media actie '{exec_service}' op '{ent_id}' zacht genegeerd (Hardware limiet): {e}")
                            else:
                                raise

            except Exception as e:
                _LOGGER.error(f"FOUT tijdens uitvoeren actie '{action.get('service')}': {e}")
        
        return executed_count
    
    async def _activate_emergency_fallback(self):
        _LOGGER.warning("⚠️ Noodloop geactiveerd! Cloud onbereikbaar.")
        fallback_temp = self.options.get("fallback_temp", 20.0)
        systeem = self.options.get("systeem_keuze_direct", "Ambisense/MyPyllant")

        if self.hass.services.has_service("persistent_notification", "create"):
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "Aion Logic: Noodloop Actief",
                    "message": f"De Aion Cloud is tijdelijk onbereikbaar. Lokale noodtemperatuur ({fallback_temp}°C) is geactiveerd.",
                    "notification_id": "aion_emergency_fallback",
                },
                blocking=False,
            )
        any_zone_needs_heat = False
        has_readable_zone_temp = False            
        for key, zone_data in self.options.items():
            if key.startswith("area_") or key.startswith("zone_"):
                try:
                    z_temp = None
                    if r_sens := zone_data.get("current_temp_sensor"):
                        if (rv := self._get_state(r_sens)) is not None:
                            z_temp = float(rv)
                    elif clim_list := zone_data.get("climate_entities"):
                        if (cv := self._get_state_attr(clim_list[0], "current_temperature")) is not None:
                            z_temp = float(cv)
                    if z_temp is not None:
                        has_readable_zone_temp = True
                        if z_temp < float(fallback_temp):
                            any_zone_needs_heat = True
                except (ValueError, TypeError):
                    pass                
                try: 
                    for entity_id in zone_data.get("climate_entities", []):
                        call_ctx = Context()
                        self._aion_context_ids.append(call_ctx.id)
                        self._last_climate_cmd_time[entity_id] = dt_util.utcnow()                        
                        if systeem == "Ambisense/MyPyllant":
                            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": entity_id, "hvac_mode": "heat_cool"}, context=call_ctx)
                            await self.hass.services.async_call("mypyllant", "set_manual_mode_setpoint", {"entity_id": entity_id, "temperature": fallback_temp}, context=call_ctx)
                        else:
                            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": entity_id, "hvac_mode": "heat"}, context=call_ctx)
                            await self.hass.services.async_call("climate", "set_temperature", {"entity_id": entity_id, "temperature": fallback_temp}, context=call_ctx)
                except Exception: pass

        if not has_readable_zone_temp:
            any_zone_needs_heat = True
        if systeem == SYSTEM_CORE_BASIC:
            if relay_ent := self.options.get(CONF_CH_RELAY_ENTITY):
                try:
                    svc = "turn_on" if any_zone_needs_heat else "turn_off"
                    await self.hass.services.async_call("switch", svc, {"entity_id": relay_ent}, blocking=False)
                except Exception: pass
        elif systeem == SYSTEM_CORE_PRO:
            fallback_ch = float(self.options.get(CONF_FALLBACK_CH_SETPOINT, 35.0))
            if self.options.get(CONF_CH_EMITTER_TYPE) == "vloerverwarming":
                fallback_ch = min(fallback_ch, 38.0)
            if enable_ent := self.options.get(CONF_CH_ENABLE_ENTITY):
                try:
                    svc = "turn_on" if any_zone_needs_heat else "turn_off"
                    await self.hass.services.async_call("switch", svc, {"entity_id": enable_ent}, blocking=False)
                except Exception: pass
            if sp_ent := self.options.get(CONF_CH_SETPOINT_ENTITY):
                try:
                    if str(sp_ent).startswith("number."):
                        target_val = fallback_ch if any_zone_needs_heat else 0.0
                        if sp_state := self.hass.states.get(sp_ent):
                            if (min_v := sp_state.attributes.get("min")) is not None:
                                target_val = max(float(min_v), target_val)
                            if (max_v := sp_state.attributes.get("max")) is not None:
                                target_val = min(float(max_v), target_val)
                        await self.hass.services.async_call("number", "set_value", {"entity_id": sp_ent, "value": round(target_val, 1)}, blocking=False)
                    elif str(sp_ent).startswith("climate."):
                        await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": sp_ent, "hvac_mode": "heat" if any_zone_needs_heat else "off"}, blocking=False)
                        if any_zone_needs_heat:
                            await self.hass.services.async_call("climate", "set_temperature", {"entity_id": sp_ent, "temperature": fallback_ch}, blocking=False)
                except Exception: pass                    

    async def _trigger_local_emergency(self, emergency_type: str):
        """Voert kritieke levensreddende acties direct lokaal uit, zonder internet!"""
        _LOGGER.warning(f"🚨 LOKALE NOODSITUATIE GETRIGGERD: {emergency_type.upper()}")
        
        try:
            if emergency_type == "fire":
                # 1. Vluchtwegverlichting 100% AAN
                if fire_lights := self.options.get(CONF_FIRE_LIGHTS):
                    await self.hass.services.async_call("homeassistant", "turn_on", {"entity_id": fire_lights}, blocking=False)
                
                # 2. Vluchtweg Rolluiken OPEN
                if fire_shutters := self.options.get(CONF_FIRE_SHUTTERS):
                    await self.hass.services.async_call("cover", "open_cover", {"entity_id": fire_shutters}, blocking=False)
                
                # 3. Centrale Ventilatie UIT (Rookverspreiding voorkomen)
                if central_fan := self.options.get(CONF_CENTRAL_VENT):
                    await self.hass.services.async_call("homeassistant", "turn_off", {"entity_id": central_fan}, blocking=False)
                
                # 4. Verwarming UIT (Voorkom verspreiding via luchtstromen)
                for key, zone_data in self.options.items():
                    if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_data, dict):
                        if clim_ents := zone_data.get("climate_entities"):
                            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": clim_ents, "hvac_mode": "off"}, blocking=False)

                # 5. Core Link Ketel UIT (Brandveiligheid)
                systeem = self.options.get("systeem_keuze_direct", "Ambisense/MyPyllant")
                if systeem == SYSTEM_CORE_BASIC:
                    if relay_ent := self.options.get(CONF_CH_RELAY_ENTITY):
                        await self.hass.services.async_call("switch", "turn_off", {"entity_id": relay_ent}, blocking=False)
                elif systeem == SYSTEM_CORE_PRO:
                    if enable_ent := self.options.get(CONF_CH_ENABLE_ENTITY):
                        await self.hass.services.async_call("switch", "turn_off", {"entity_id": enable_ent}, blocking=False)
                    if sp_ent := self.options.get(CONF_CH_SETPOINT_ENTITY):
                        if str(sp_ent).startswith("number."):
                            sp_state = self.hass.states.get(sp_ent)
                            min_v = float(sp_state.attributes.get("min", 0)) if sp_state and sp_state.attributes.get("min") is not None else 0.0
                            await self.hass.services.async_call("number", "set_value", {"entity_id": sp_ent, "value": max(0.0, min_v)}, blocking=False)
                        elif str(sp_ent).startswith("climate."):
                            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": sp_ent, "hvac_mode": "off"}, blocking=False)                            

            elif emergency_type == "intrusion":
                # 1. Afschrikverlichting AAN
                if defense_lights := self.options.get(CONF_DEFENSE_LIGHTS):
                    await self.hass.services.async_call("homeassistant", "turn_on", {"entity_id": defense_lights}, blocking=False)
                
                # 2. Lokale Sirene AAN (Via media_player)
                if speakers := self.options.get(CONF_DEFENSE_SPEAKERS):
                    media_url = f"/{DOMAIN}_assets/sirene_battleship.mp3"
                    from homeassistant.helpers.network import get_url
                    try:
                        media_url = f"{get_url(self.hass, prefer_internal=True).rstrip('/')}{media_url}"
                    except Exception: pass                    
                    await self.hass.services.async_call("media_player", "volume_set", {"entity_id": speakers, "volume_level": 1.0}, blocking=False)
                    await self.hass.services.async_call("media_player", "play_media", {
                        "entity_id": speakers, 
                        "media_content_id": media_url, 
                        "media_content_type": "music"
                    }, blocking=False)
                    
                # 3. Dedicated Sirenes AAN
                if sirens := self.options.get("defense_sirens"):
                    await self.hass.services.async_call("siren", "turn_on", {"entity_id": sirens}, blocking=False)

        except Exception as e:
            _LOGGER.error(f"Fout bij uitvoeren lokale nood-actie: {e}")

    async def async_trigger_main_logic(self, *args):      
        _LOGGER.debug(f"Aion Logic Hoofdlogica getriggerd door: {args}")
        trigger_entity_id = None
        event = None
        new_state_obj = None
        if args and hasattr(args[0], "data"):
            event = args[0]
            trigger_entity_id = event.data.get("entity_id")
            new_state_obj = event.data.get("new_state")
            
        # --- 1. PRIORITY FAST-TRACK & DEBOUNCE ---
        is_presence_trigger = trigger_entity_id and (trigger_entity_id.startswith("person.") or trigger_entity_id.startswith("device_tracker."))
        is_priority_security_trigger = False
        if trigger_entity_id and not is_presence_trigger:
            if (
                trigger_entity_id in self.options.get(CONF_SMOKE_SENSORS, [])
                or trigger_entity_id == self.options.get(CONF_ALARM_PANEL)
                or trigger_entity_id in self.options.get(CONF_PERIMETER_SENSORS, [])
                or any(k in trigger_entity_id for k in ("guard_pause", "guard_master", "safety_net"))
            ):
                is_priority_security_trigger = True
            else:
                for key, zone_cfg in self.options.items():
                    if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                        if trigger_entity_id in zone_cfg.get("window_sensors", []):
                            is_priority_security_trigger = True
                            break
                        if (
                            (zone_cfg.get("enable_safety_net", False) or zone_cfg.get("is_night_origin", False))
                            and trigger_entity_id in zone_cfg.get("motion_sensors", [])
                        ):
                            is_priority_security_trigger = True
                            break        
        if is_presence_trigger:
            _LOGGER.debug(f"🏃 PRIORITY 1: Thuiskomst ({trigger_entity_id}) passeert de debounce!")
        elif is_priority_security_trigger:
            _LOGGER.debug(f"PRIORITY 1: Beveiligings-/veiligheidstrigger ({trigger_entity_id}) passeert de debounce.")            
        else:
            self._debounce_counter = getattr(self, "_debounce_counter", 0) + 1
            current_counter = self._debounce_counter
            await asyncio.sleep(1.5)
            if self._debounce_counter != current_counter:
                _LOGGER.debug("🚦 Debounce: Event samengevoegd met nieuwere trigger (Flapping voorkomen).")
                return            

        trigger_memory_state = new_state_obj.state if new_state_obj else "unknown"
        
        # 1. Bepaal Armed Status globaal (omhoog gehaald)
        is_armed = False
        guard_mode = self.options.get(CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS)
        if guard_mode == "manual" and self._get_internal_switch_state("guard_master") == "on":
            is_armed = True
        elif guard_mode == "autonomous":
            persons_home = any(self._get_state(p) == "home" for p in self.options.get("person_entities", []))
            if self._get_internal_switch_state("guest_mode") == "on": persons_home = True
            scenario_state = str(self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state(f"sensor.{DOMAIN}_scenario") or "").lower()
            if not persons_home or "nacht" in scenario_state or "slapen" in scenario_state:
                if not persons_home and self.options.get("guard_autonomous_night_only", False):
                    if self._get_internal_switch_state("guard_master") == "on":
                        is_armed = True
                    else:
                        sun_state = self._get_state("sun.sun")
                        try:
                            sun_elev = float(self._get_state_attr("sun.sun", "elevation", 0) or 0)
                        except Exception:
                            sun_elev = 0.0
                        is_dark = (sun_state == "below_horizon") or (sun_elev < 4.0)
                        is_armed = is_dark
                else:
                    is_armed = True
        
        # 2. Bepaal sensor type
        is_window_trigger = False
        is_motion_trigger = False
        is_entry_zone_trigger = False
        if trigger_entity_id:
            # Check zowel oude zones als nieuwe areas
            for key, zone_cfg in self.options.items():
                if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                    if trigger_entity_id in zone_cfg.get("window_sensors", []):
                        is_window_trigger = True
                        if zone_cfg.get("is_entry_zone", False):
                            is_entry_zone_trigger = True                        
                    if trigger_entity_id in zone_cfg.get("motion_sensors", []):
                        is_motion_trigger = True

        # 3. Inloopvertraging (Entry Delay) Shield
        if getattr(self, "_entry_delay_expires", None) and dt_util.utcnow() < self._entry_delay_expires:
            if is_armed and is_motion_trigger:
                _LOGGER.debug(f"⏳ Inloopvertraging actief. Beweging '{trigger_entity_id}' tijdelijk genegeerd als Cloud-trigger.")
                return

        if is_window_trigger:
            to_state = trigger_memory_state
            if to_state in [STATE_UNAVAILABLE, STATE_UNKNOWN]: return
            
            dev_class = self._get_state_attr(trigger_entity_id, "device_class")
            
            if dev_class == "vibration":
                _LOGGER.debug(f"Trillingssensor '{trigger_entity_id}' gedetecteerd. Debounce overgeslagen.")
            else:
                if not is_armed:
                    w_state_obj = self.hass.states.get(trigger_entity_id)
                    w_age = (dt_util.utcnow() - w_state_obj.last_changed).total_seconds() if (w_state_obj and w_state_obj.last_changed) else 40.0
                    if w_age < 38:
                        if prev_timer := self._window_timers.pop(trigger_entity_id, None):
                            prev_timer()
                        _LOGGER.debug(f"Raam-stabilisatie (40s) gestart voor '{trigger_entity_id}' (status: {to_state}, buiten alarm).")
                        from homeassistant.helpers.event import async_call_later
                        async def _delayed_window_check(_):
                            self._window_timers.pop(trigger_entity_id, None)
                            if self._get_state(trigger_entity_id) != to_state:
                                return
                            now_armed = False
                            gm = self.options.get(CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS)
                            if gm == "manual" and self._get_internal_switch_state("guard_master") == "on":
                                now_armed = True
                            elif gm == "autonomous":
                                p_home = any(self._get_state(p) == "home" for p in self.options.get("person_entities", []))
                                if self._get_internal_switch_state("guest_mode") == "on": p_home = True
                                s_state = str(self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state(f"sensor.{DOMAIN}_scenario") or "").lower()
                                if not p_home or "nacht" in s_state or "slapen" in s_state:
                                    if not p_home and self.options.get("guard_autonomous_night_only", False):
                                        if self._get_internal_switch_state("guard_master") == "on":
                                            now_armed = True
                                        else:
                                            sun_s = self._get_state("sun.sun")
                                            try: sun_e = float(self._get_state_attr("sun.sun", "elevation", 0) or 0)
                                            except Exception: sun_e = 0.0
                                            now_armed = (sun_s == "below_horizon") or (sun_e < 4.0)
                                    else:
                                        now_armed = True
                            if now_armed:
                                _LOGGER.debug(f"Raam-stabilisatie timer voor '{trigger_entity_id}' overgeslagen: systeem werd intussen gewapend.")
                                return
                            await self.async_trigger_main_logic(event)
                        self._window_timers[trigger_entity_id] = async_call_later(self.hass, 40, _delayed_window_check)
                        return
                
                if is_armed and to_state in ["on", "open"]:
                    if is_entry_zone_trigger:
                        self._entry_delay_expires = dt_util.utcnow() + timedelta(seconds=45)
                        await asyncio.sleep(45)
                    else:
                        _LOGGER.warning(f"🚨 Onmiddellijk alarm: Deur/raam '{trigger_entity_id}' geopend buiten Inloopzone!")

                current_state = self._get_state(trigger_entity_id)
                
                if current_state != to_state:
                    if is_armed and to_state in ["on", "open"]:
                        _LOGGER.debug(f"🚪 Deur '{trigger_entity_id}' weer dicht, maar systeem is Armed. Negeer sluiting, actie gepasseerd.")
                    else:
                        return         

        wait_cycles = 0
        is_presence = trigger_entity_id and (trigger_entity_id.startswith("person.") or trigger_entity_id.startswith("device_tracker."))
        max_cycles = 120 if (is_presence or is_priority_security_trigger) else 20
        while self._is_running and wait_cycles < max_cycles:
            await asyncio.sleep(0.5)
            wait_cycles += 1
            
        if self._is_running: 
            _LOGGER.warning(f"Aion Logic Cloud is te druk. Event ({trigger_entity_id}) overgeslagen om filevorming te voorkomen.")
            return

        self._is_running = True
        
        try:
            # --- START FASE A & B: SENSOR FUSION & CAMERA REFLEX ---
            level_2_intrusion = False
            snapshot_b64 = None
            snapshot_camera = None

            if self.options.get(CONF_GUARD_MODE) != GUARD_MODE_DISABLED and trigger_entity_id:
                # CHECK OF SYSTEEM GEWAPEND IS VOORDAT WE EEN SNAPSHOT MAKEN
                is_armed = False
                guard_mode = self.options.get(CONF_GUARD_MODE, GUARD_MODE_AUTONOMOUS)
                
                if guard_mode == "manual" and self._get_internal_switch_state("guard_master") == "on":
                    is_armed = True
                elif guard_mode == "autonomous":
                    persons_home = any(self._get_state(p) == "home" for p in self.options.get("person_entities", []))
                    if self._get_internal_switch_state("guest_mode") == "on": persons_home = True
                    scenario_state = str(self._get_state_attr(f"sensor.{DOMAIN}_scenario", "raw_scenario") or self._get_state(f"sensor.{DOMAIN}_scenario") or "").lower()
                    if not persons_home or "nacht" in scenario_state or "slapen" in scenario_state:
                        if not persons_home and self.options.get("guard_autonomous_night_only", False):
                            if self._get_internal_switch_state("guard_master") == "on":
                                is_armed = True
                            else:
                                sun_state = self._get_state("sun.sun")
                                try:
                                    sun_elev = float(self._get_state_attr("sun.sun", "elevation", 0) or 0)
                                except Exception:
                                    sun_elev = 0.0
                                is_dark = (sun_state == "below_horizon") or (sun_elev < 4.0)
                                is_armed = is_dark
                        else:
                            is_armed = True

                if is_armed:
                    safety_net_switch_on = self._get_internal_switch_state("safety_net", "on") == "on"
                    safety_net_mode = self.options.get(CONF_SAFETY_NET_MODE, SAFETY_NET_AWAY_ONLY)
                    persons_home_now = any(self._get_state(p) == "home" for p in self.options.get("person_entities", [])) or self._get_internal_switch_state("guest_mode") == "on"
                    if not safety_net_switch_on or safety_net_mode == SAFETY_NET_DISABLED:
                        layer_2_allowed = False
                    elif guard_mode == "manual":
                        layer_2_allowed = True
                    else:
                        layer_2_allowed = (safety_net_mode == SAFETY_NET_AWAY_AND_NIGHT) or (safety_net_mode == SAFETY_NET_AWAY_ONLY and not persons_home_now)                    
                    for key, zone_cfg in self.options.items():
                        if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                            windows = zone_cfg.get("window_sensors", [])
                            motions = zone_cfg.get("motion_sensors", [])
                            camera_entity = zone_cfg.get("camera_entity")
                            
                            if trigger_entity_id in windows or trigger_entity_id in motions:
                                # Kruisdetectie: Minimaal 1 raam open én minimaal 1 bewegingssensor actief
                                any_window_open = any(self._get_state(w) == "on" for w in windows)
                                
                                # STATE MEMORY: Als de deur intussen dicht is, maar wel de trigger was
                                if is_armed and is_window_trigger and trigger_memory_state in ["on", "open"] and trigger_entity_id in windows:
                                    any_window_open = True
                                any_motion_active = any(str(self._get_state(m) or "").lower() in ("on", "detected", "true") for m in motions)
                                if is_motion_trigger and trigger_entity_id in motions and str(trigger_memory_state).lower() not in ("off", "false", "clear", "idle", "none", "", "unavailable", "unknown"):
                                    any_motion_active = True
                                safety_net_enabled = zone_cfg.get("enable_safety_net", False) and layer_2_allowed
                                
                                if (any_window_open or safety_net_enabled) and any_motion_active:
                                    level_2_intrusion = True
                                    _LOGGER.warning(f"🚨 Sensor Fusion: Niveau 2 Inbraak in {zone_cfg.get('zone_name', 'Zone')}! Camera Reflex start...")
                                        
                                    if camera_entity:
                                        try:
                                            snapshot_b64 = await self._async_extract_camera_media(camera_entity, timeout_live=4.0)
                                            if snapshot_b64:
                                                snapshot_camera = camera_entity
                                                _LOGGER.info("📸 Camera Reflex: Beeld succesvol veiliggesteld.")
                                            else:
                                                _LOGGER.error("📸 Camera Reflex faalde volledig: Geen live beeld én geen media bron bestanden.")
                                        except Exception as e:
                                            _LOGGER.error(f"Fout bij Camera Reflex: {e}")
                                    else:
                                        _LOGGER.info("Geen camera gekoppeld. Niveau 2 payload zónder beeldverificatie.")
                                    break
            # --- EINDE FASE A & B ---
            ev_ctx = getattr(event, "context", None) if event else None
            self._trigger_has_user_id = bool(ev_ctx and getattr(ev_ctx, "user_id", None))            
            
            payload = self._build_main_logic_payload(trigger_entity_id=trigger_entity_id)
            
            # STATE MEMORY INJECTIE VOOR CLOUD
            if is_armed and is_window_trigger and trigger_memory_state in ["on", "open"]:
                payload["sensors"][trigger_entity_id] = trigger_memory_state
                _LOGGER.debug(f"State Memory: {trigger_entity_id} geforceerd naar '{trigger_memory_state}' voor de Cloud payload.")
            if is_motion_trigger and str(trigger_memory_state).lower() not in ("off", "false", "clear", "idle", "none", "", "unavailable", "unknown"):
                payload["sensors"][trigger_entity_id] = trigger_memory_state
                _LOGGER.debug(f"State Memory: Beweging '{trigger_entity_id}' geforceerd naar '{trigger_memory_state}' voor de Cloud payload.")                
            
            # Injecteer Level 2 & Camera info
            payload["sensors"]["level_2_intrusion"] = level_2_intrusion
            if snapshot_b64:
                payload["sensors"]["camera_reflex"] = {
                    "entity_id": snapshot_camera,
                    "base64_image": snapshot_b64
                }
            
            had_config = "config" in payload  # Controleer of de volledige configuratie in de payload zit
            
            response = await self.api_client.trigger_main_logic(payload)
            
            if response:
                # --- SYNC VALIDATIE ---
                if had_config:
                    self._needs_sync = False
                    _LOGGER.info("✅ Cloud synchronisatie voltooid.")

                # --- START AUTO-RECOVERY PATCH ---
                if response.get("error") == "missing_config_cache":
                    _LOGGER.warning("⚠️ Cloud cache leeg. Sync direct forceren en actie opnieuw proberen.")
                    self._needs_sync = True
                    
                    # SURGICAL PATCH: Voorkom oneindige loop, maar probeer 1x direct opnieuw
                    if not getattr(self, "_is_retrying_sync", False):
                        self._is_retrying_sync = True
                        self._is_running = False # Even vrijgeven voor de retry
                        await self.async_trigger_main_logic(*args)
                        self._is_retrying_sync = False
                    return
                # --- EINDE AUTO-RECOVERY PATCH ---
                
                if self._fail_count > 0:
                    self._fail_count = 0
                    await self.hass.services.async_call("persistent_notification", "dismiss", {"notification_id": "aion_emergency_fallback"})
                
                # --- 1. FAST-TRACK SCENARIO (Directe UI & Automatisering update) ---
                if scenario := response.get('scenario'):
                    self.hass.bus.async_fire("aion_logic_scenario_update", {
                        "scenario": scenario,
                        "raw_scenario": response.get("raw_scenario", scenario)
                    })
                    _LOGGER.info(f"🎯 Aion Logic Scenario gewijzigd naar: {scenario}")
                
                # --- 2. DECOUPLED ACTIONS (Voorkomt gijzeling van de main loop) ---
                if actions := response.get("actions"):
                    self.hass.async_create_task(self._execute_actions(actions, payload.get("climate_zones", {})))
                
                # --- SURGICAL UPDATE: ROBUUSTE LICENTIE FEEDBACK ---
                # We lezen het 'Paspoort' dat main.py nu meestuurt
                lic_info = response.get("license_info", {})
                has_security_confirmed = lic_info.get("has_security")
                has_ai_confirmed = lic_info.get("has_ai")

                # 1. SECURITY UPDATE (De Slotbewaarder)
                if has_security_confirmed is False:
                     # Forceer sensor naar disabled (Comfort Mode)
                     self.hass.bus.async_fire("aion_logic_security_update", {
                         "status": "disabled",
                         "display_state": "Comfort (Geen Guard)",
                         "threat_level": "Upgrade naar Guardian"
                     })
                elif has_security_confirmed is True:
                     # [CRUCIAAL] Stuur een "Unlock" signaal als we wel rechten hebben!
                     # Hierdoor springt sensor.py van het slot en berekent hij weer de echte status.
                     self.hass.bus.async_fire("aion_logic_security_update", {
                         "status": "active" 
                     })

                # 2. AI UPDATE (Het Brein)
                learning_result = response.get("learning_result")
                
                if learning_result:
                    self.hass.bus.async_fire("aion_logic_learning_update", learning_result)

                    # --- FIX: Stop de snapshot zodra Cloud succesvol heeft geleerd ---
                    if self._boost_window:
                        self._boost_window = None
                        _LOGGER.info("🧠 Neural Core heeft succesvol geleerd. Boost geheugen gewist.")
                     
                    # --- SAFETY FIX: MPD RESET ---
                    new_mpd_val = float(learning_result.get("new_mpd", 30.0))
                    if new_mpd_val >= 90.0 and self.options.get("minutes_per_degree", 30.0) >= 90.0:
                         _LOGGER.warning("🧠 Neural Core Reset: MPD zat vast op 90. Reset naar 30.")
                         new_mpd_val = 30.0
                         
                    new_options = {**self.entry.options}
                    new_options["minutes_per_degree"] = new_mpd_val
                    self._skip_next_options_reload = True
                    self.hass.config_entries.async_update_entry(self.entry, options=new_options)
                
                elif has_ai_confirmed is False:
                     # FORCEER COMFORT: AI staat uit
                     self.hass.bus.async_fire("aion_logic_learning_update", {
                         "feedback_message": "Aion Comfort (AI Uitgeschakeld)",
                         "new_mpd": self.options.get("minutes_per_degree", 30.0), 
                         "timestamp": dt_util.now().isoformat()
                     })

                elif has_ai_confirmed is True:
                     # [NIEUW] KEEPALIVE: AI staat aan, maar geen nieuw resultaat vandaag.
                     # We sturen een signaal om de sensor van 'Comfort' af te halen indien nodig.
                     self.hass.bus.async_fire("aion_logic_learning_update", {
                         "status": "active_keepalive",
                         "new_mpd": self.options.get("minutes_per_degree", 30.0),
                         "timestamp": dt_util.now().isoformat()
                     })

        except (ApiAuthError, ApiConnectionError, ApiTimeoutError) as e:
            self._fail_count += 1
            _LOGGER.warning(f"⚠️ Netwerk/Cloud fout ({e}). Fail count: {self._fail_count}")
            if self._fail_count >= self._fail_threshold: 
                await self._activate_emergency_fallback()
            else:
                # --- 2. AUTO-RETRY BIJ TRANSIENTE FOUTEN (Error 14) ---
                if not getattr(self, "_is_retrying_network", False):
                    _LOGGER.info("🔄 Transiente netwerkfout gedetecteerd. Automatische retry over 5 seconden...")
                    self._is_retrying_network = True
                    from homeassistant.helpers.event import async_call_later
                    retry_handle = None                    
                    async def _network_retry(_):
                        if retry_handle in self._pending_timers:
                            self._pending_timers.remove(retry_handle)                        
                        self._is_retrying_network = False
                        await self.async_trigger_main_logic(*args)
                    retry_handle = async_call_later(self.hass, 5, _network_retry)
                    self._pending_timers.append(retry_handle)
        except Exception as e:
            _LOGGER.exception(f"Onverwachte fout: {e}")
        finally:
            self._trigger_has_user_id = False
            await asyncio.sleep(1.5)
            self._is_running = False

    async def async_check_proactive_start(self, *args):
        if self._boost_window: return 
        try:
            base = self._build_main_logic_payload(force_config=True)
            payload = {
                "config": base["config"], 
                "sensors": base["sensors"],
                "climate_zones": base.get("climate_zones", {}),
                "context": base.get("context", {})
            }
            response = await self.api_client.trigger_proactive_start(payload)
            
            if t_str := response.get("calculated_start_time"):
                if response.get("info") == "Already warm enough.":
                    _LOGGER.info("🌡️ Doeltemperatuur reeds bereikt. Geen proactieve start (en geen leer-cyclus) nodig.")
                    return
                    
                worst_zone = response.get("worst_zone", "woonkamer")
                now_local = dt_util.now()
                vandaag = now_local.date()
                target_str = self.options.get("proactive_target_time", "06:00:00")

                if target_iso := response.get("target_iso"):
                    target_dt = dt_util.as_local(dt_util.parse_datetime(target_iso))
                else:
                    target_dt = dt_util.as_local(dt_util.dt.datetime.combine(vandaag, time.fromisoformat(target_str)))
                    if target_dt < now_local:
                        target_dt += timedelta(days=1)

                if start_iso := response.get("calculated_start_iso"):
                    start_dt = dt_util.as_local(dt_util.parse_datetime(start_iso))
                else:
                    start_dt = dt_util.as_local(dt_util.dt.datetime.combine(vandaag, time.fromisoformat(t_str)))
                    if (start_dt - now_local).total_seconds() > 43200:
                        start_dt -= timedelta(days=1)
                    elif (start_dt - now_local).total_seconds() < -43200:
                        start_dt += timedelta(days=1)
                
                # We slaan het verschil op in een variabele
                tijd_verschil = (start_dt - now_local).total_seconds()
                
                if tijd_verschil <= 0:
 
                     # --- NIEUW: Leg de starttemperatuur vast voor de KOUDSTE ruimte ---
                     start_temp = 18.0 # Fallback
                     
                     # Loop door zones om een geldige meting te vinden
                     for key, zone_cfg in self.options.items():
                         if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                             if zone_cfg.get("lookup_prefix", "").lower() == worst_zone.lower():
                                 if s := zone_cfg.get("current_temp_sensor"):
                                     if val := self._get_state(s):
                                         try: start_temp = float(val); break
                                         except: pass
                                 
                                 if clim_ents := zone_cfg.get("climate_entities"):
                                     if val := self._get_state_attr(clim_ents[0], "current_temperature"):
                                         try: start_temp = float(val); break
                                         except: pass
                     # -------------------------------------------

                     # Sla ECHTE start op in de window voor kloppende leertijd
                     echte_start = dt_util.now()
                     self._boost_window = {
                         "start": echte_start, 
                         "end": target_dt, 
                         "start_temp": start_temp, 
                         "target_prefix": worst_zone
                     }
                     
                     await self.async_trigger_main_logic()
                     _LOGGER.info(f"🚀 Proactieve Boost gestart! Berekend: {start_dt.strftime('%H:%M:%S')} -> Actueel: {echte_start.strftime('%H:%M:%S')}, Doel: {target_dt.strftime('%H:%M:%S')}, Temp: {start_temp}°C")
                
                # --- De Exact Timer Patch (Asynchrone Start) ---
                elif 0 < tijd_verschil <= 300:
                     
                     start_temp = 18.0 # Fallback
                     
                     for key, zone_cfg in self.options.items():
                         if (key.startswith("area_") or key.startswith("zone_")) and isinstance(zone_cfg, dict):
                             if zone_cfg.get("lookup_prefix", "").lower() == worst_zone.lower():
                                 if s := zone_cfg.get("current_temp_sensor"):
                                     if val := self._get_state(s):
                                         try: start_temp = float(val); break
                                         except: pass
                                 
                                 if clim_ents := zone_cfg.get("climate_entities"):
                                     if val := self._get_state_attr(clim_ents[0], "current_temperature"):
                                         try: start_temp = float(val); break
                                         except: pass

                     # We blokkeren de window nu al om dubbele interval-checks te voorkomen
                     self._boost_window = {
                         "start": start_dt, 
                         "end": target_dt, 
                         "start_temp": start_temp, 
                         "target_prefix": worst_zone
                     }
                     
                     from homeassistant.helpers.event import async_call_later
                     exact_handle = None                    
                     async def _exact_start(_):
                         if exact_handle in self._pending_timers:
                             self._pending_timers.remove(exact_handle)                         
                         await self.async_trigger_main_logic()
                         
                     exact_handle = async_call_later(self.hass, tijd_verschil, _exact_start)
                     self._pending_timers.append(exact_handle)
                     _LOGGER.info(f"⏳ Exact Timer: Proactieve start vastgezet op exacte seconde. Aftelklok: {int(tijd_verschil)} sec ({start_dt.strftime('%H:%M:%S')}).")
                # ----------------------------------------------------------

                elif tijd_verschil < 5400: 
                     # 'start_tijd_str' bestond niet, veranderd naar 't_str'
                     _LOGGER.debug(f"Nog even wachten. Start over {int(tijd_verschil/60)} minuten ({t_str}).")
                
        except (ApiAuthError, ApiConnectionError, ApiTimeoutError) as e:
            _LOGGER.warning(f"Kon proactive start niet checken: {e}")
        except Exception as e:
            _LOGGER.error(f"Onverwachte fout in proactive check: {e}")

    async def async_run_shadow_logic(self, override_data: dict) -> dict:
        """
        Voert de volledige logica keten uit, maar slaat de uitvoering over.
        Dit test: Data verzameling -> Payload bouw -> Cloud Comm -> Response Parsing.
        """
        # 1. Bouw de normale payload zoals het systeem nu draait
        real_payload = self._build_main_logic_payload(force_config=True)
        
        # 2. Pas overrides toe vanuit het Dashboard (Injectie)
        # Bv. Dashboard zegt: "Doe alsof outdoor_temp -5 is"
        sim_sensors = override_data.get("sensors", {})
        real_payload["sensors"].update(sim_sensors)
        
        if "config" in override_data:
            real_payload["config"].update(override_data["config"])

        if "context_overlay" in override_data:
            real_payload["context"].update(override_data["context_overlay"])
            trigger_id = override_data["context_overlay"].get("trigger_entity_id")
            if trigger_id:
                state = self.hass.states.get(trigger_id)
                if "friendly_names" not in real_payload: real_payload["friendly_names"] = {}
                real_payload["friendly_names"][trigger_id] = state.name if state else "Test Raamsensor"
                    
        # --- DYNAMISCHE SCENARIO INJECTIE (Doorgeefluik) ---
        is_live_comms = (override_data.get("simulation") == "live_comms_test")
        
        if is_live_comms:
            # Behoud de simulatie-vlag zodat de geüpdatete Cloud het correct afhandelt
            real_payload["simulation"] = "live_comms_test"
            
            for p_id in real_payload.get("persons", {}):
                real_payload["persons"][p_id]["state"] = "not_home"
            if "sensors" in real_payload:
                real_payload["sensors"]["gasten_aanwezig"] = "off"
                real_payload["sensors"]["guard_master"] = "on"
            real_payload["guard_mode"] = "manual"           
            
        elif "simulation" in override_data:
            real_payload["simulation"] = override_data["simulation"]
        else:
            real_payload["simulation"] = "SHADOW_RUN" # Fallback voor oude knoppen
            
        if "state_overlay" in override_data:
            real_payload["state_overlay"] = override_data["state_overlay"]

        if real_payload["sensors"].get("level_2_intrusion"):
            camera_reflex = real_payload["sensors"].get("camera_reflex", {})
            if camera_reflex.get("base64_image") == "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=":
                camera_entity = camera_reflex.get("entity_id")
                real_b64 = None
                
                if camera_entity:
                    real_b64 = await self._async_extract_camera_media(camera_entity, timeout_live=4.0, ignore_time_limit=True)
 
                if real_b64:
                    real_payload["sensors"]["camera_reflex"]["base64_image"] = real_b64
                else:
                    real_payload["sensors"]["camera_reflex"]["base64_image"] = None                    
        
        try:
            start_time = dt_util.now()
            response = await self.api_client.trigger_main_logic(real_payload)
            duration = (dt_util.now() - start_time).total_seconds()
            
            actions = response.get("actions", [])
            scenario = response.get("scenario", "Onbekend")

            if is_live_comms:
                safe_actions = [a for a in actions if a.get("service", "").startswith("notify.")]
                await self._execute_actions(safe_actions, real_payload.get("climate_zones", {}))
                        
            return {
                "success": True,
                "latency": duration,
                "scenario": scenario,
                "actions": actions,
                "payload_sent": real_payload,
                "learning_result": response.get("learning_result")
            }
            
        except Exception as e:
            return {
                "success": False,
                "error": str(e)
            }

class AionLogicSimulationView(HomeAssistantView):
    """API Endpoint voor Aion Command Center Shadow Runs."""
    url = "/api/aion_logic/shadow_run"
    name = "api:aion_logic:shadow_run"
    requires_auth = True

    def __init__(self, coordinator):
        self.coordinator = coordinator

    async def post(self, request):
        """Ontvangt een simulatieverzoek van het dashboard."""
        try:
            data = await request.json()
            _LOGGER.info("🧪 Shadow Run verzoek ontvangen van Aion Command Center.")
            
            result = await self.coordinator.async_run_shadow_logic(data)
            return self.json(result)
        except Exception as e:
            _LOGGER.error(f"Shadow Run Fout: {e}")
            return self.json({"error": str(e)}, status_code=500)

class AionLogicDashboardView(HomeAssistantView):
    """Beveiligde tijdelijke download-view voor het gegenereerde dashboard."""
    url = "/api/aion_logic/dashboard_code"
    name = "api:aion_logic:dashboard_code"
    requires_auth = False

    def __init__(self, coordinator):
        self.coordinator = coordinator

    async def get(self, request):
        import secrets
        from aiohttp import web
        tokens = self.coordinator.hass.data.get(DOMAIN, {}).get("_dashboard_tokens", {})
        token = request.query.get("token", "") if hasattr(request, "query") else ""
        expires_at = tokens.get(token)
        if not token or not expires_at or dt_util.utcnow().timestamp() > expires_at:
            return web.Response(text="Ongeldige of verlopen downloadlink. Genereer de template opnieuw.", status=403)
        private_path = self.coordinator.hass.config.path(".storage", "aion_logic-dashboard-code.txt")
        if not os.path.exists(private_path):
            return web.Response(text="Dashboard bestand niet gevonden.", status=404)
        def _read_dash():
            with open(private_path, "r", encoding="utf-8") as f:
                return f.read()
        content = await self.coordinator.hass.async_add_executor_job(_read_dash)
        return web.Response(
            text=content,
            content_type="text/plain",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

class AionLogicDiagnoseView(HomeAssistantView):
    """API Endpoint voor Health Checks."""
    url = "/api/aion_logic/diagnose"
    name = "api:aion_logic:diagnose"
    requires_auth = True

    def __init__(self, coordinator):
        self.coordinator = coordinator

    async def get(self, request):
        try:
            coordinator = self.coordinator
            hass = coordinator.hass
            
            # 1. Config Entry Ophalen
            entry = getattr(coordinator, "entry", getattr(coordinator, "config_entry", None))
            if not entry:
                return self.json({"status": "error", "error": "Geen ConfigEntry gevonden."})

            options = entry.options
            
            report = {
                "status": "healthy",
                "checks": [],
                "warnings": []
            }
            
            # --- LICENTIE STATUS ---
            # We tonen de code gemaskeerd voor debug doeleinden
            raw_code = entry.data.get(CONF_ACTIVATION_CODE, "")
            masked_code = f"{raw_code[:4]}...{raw_code[-4:]}" if len(raw_code) > 8 else "Onbekend"
            
            report["checks"].append({"name": "Licentie Code", "status": "ok", "value": masked_code})

            # --- CHECK 1: CORE ENTITEITEN (Dynamische Resolutie) ---
            entity_reg = async_get_entity_registry(hass)
            guest_id = entity_reg.async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_guest_mode")
            coming_id = entity_reg.async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_coming_home")
            
            core_entities = [
                (guest_id, "Guest Mode Switch"),
                (coming_id, "Coming Home Switch")
            ]

            for entity_id, label in core_entities:
                if not entity_id:
                    report["checks"].append({"name": label, "status": "error", "value": "Niet gevonden"})
                    report["warnings"].append(f"⚠️ Core Entiteit '{label}' ontbreekt in het register. Is de integratie goed gestart?")
                    report["status"] = "issue"
                    continue
                
                state = hass.states.get(entity_id)
                if state is None:
                    report["checks"].append({"name": label, "status": "error", "value": "Niet gevonden (State)"})
                    report["warnings"].append(f"⚠️ Core Entiteit '{entity_id}' ontbreekt in de state machine.")
                    report["status"] = "issue"
                elif state.state == "unavailable":
                    report["checks"].append({"name": label, "status": "warning", "value": "Unavailable"})
                    report["warnings"].append(f"⚠️ {label} is niet beschikbaar.")
                else:
                    report["checks"].append({"name": label, "status": "ok", "value": state.state})

            # --- CHECK 2: GECONFIGUREERDE SENSOREN ---
            if options:
                for key, val in options.items():
                    if isinstance(key, str) and isinstance(val, str) and len(val) > 2:
                        if "entity" in key or "sensor" in key:
                            if "input_boolean" in val: continue 

                            state = hass.states.get(val)
                            label = key.replace("_", " ").title()
                            
                            if state is None:
                                report["checks"].append({"name": label, "status": "error", "value": f"{val} (Mist)"})
                                report["warnings"].append(f"⚠️ Configuratiefout: '{val}' bestaat niet.")
                                report["status"] = "issue"
                            elif state.state in ["unavailable", "unknown"]:
                                report["checks"].append({"name": label, "status": "warning", "value": "Unavailable"})
                                report["warnings"].append(f"⚠️ Sensor '{val}' geeft geen data (Status: {state.state}). Check de bron-integratie.")
                                report["status"] = "issue"
                            else:
                                report["checks"].append({"name": label, "status": "ok", "value": f"{state.state}"})

            # --- CHECK 3: CLOUD & REMOTE VERBINDING ---
            # A. Aion Cloud Link
            if hasattr(coordinator, "api_client") and coordinator.api_client:
                fail_count = getattr(coordinator, "_fail_count", 0)
                fail_threshold = getattr(coordinator, "_fail_threshold", 3)
                if fail_count >= fail_threshold:
                    report["checks"].append({"name": "Aion Cloud Link", "status": "error", "value": f"Noodloop actief ({fail_count} fouten)"})
                    report["warnings"].append("Aion Cloud is tijdelijk onbereikbaar; lokale noodloop is actief.")
                    report["status"] = "issue"
                elif fail_count > 0:
                    report["checks"].append({"name": "Aion Cloud Link", "status": "warning", "value": f"Instabiel ({fail_count} fouten)"})
                    report["warnings"].append(f"Recente Cloud-verbindingsfouten gedetecteerd ({fail_count}).")
                    report["status"] = "issue"
                else:
                    report["checks"].append({"name": "Aion Cloud Link", "status": "ok", "value": "Verbonden"})
            else:
                report["checks"].append({"name": "Aion Cloud Link", "status": "error", "value": "Offline"})
                report["status"] = "issue"

            # B. Remote UI / Nabu Casa Check
            nabu_casa_status = "Niet gedetecteerd"
            nabu_casa_ok = False
            
            # Hier zat waarschijnlijk de fout: de 'try' moet een 'except' hebben
            if "cloud" in hass.config.components:
                try:
                    cloud_inst = hass.data.get("cloud")
                    if cloud_inst and cloud_inst.is_logged_in and cloud_inst.is_connected:
                        nabu_casa_status = "Verbonden (Nabu Casa)"
                        nabu_casa_ok = True
                    elif cloud_inst and cloud_inst.is_logged_in:
                        nabu_casa_status = "Ingelogd (Niet verbonden)"
                    else:
                        nabu_casa_status = "Aanwezig (Niet ingelogd)"
                except Exception:
                    nabu_casa_status = "Fout bij uitlezen"
            
            if nabu_casa_ok:
                report["checks"].append({"name": "Remote Toegang", "status": "ok", "value": nabu_casa_status})
            else:
                report["checks"].append({"name": "Remote Toegang", "status": "warning", "value": nabu_casa_status})
                report["warnings"].append("⚠️ Geen actieve Nabu Casa verbinding gedetecteerd. Mobiele app werkt mogelijk niet buitenshuis.")

            return self.json(report)

        except Exception as e:
            import traceback
            return self.json({
                "status": "error",
                "error": f"Diagnose Crash: {str(e)}",
                "warnings": [traceback.format_exc()]
            })
