"""Ondersteuning voor Aion Logic BTHome Tag Trackers (Geoptimaliseerd voor BLE-only)."""
import logging
from datetime import timedelta

try:
    from homeassistant.components.device_tracker import BaseScannerEntity
except ImportError:
    from homeassistant.components.device_tracker import ScannerEntity as BaseScannerEntity
from homeassistant.components.device_tracker.const import SourceType
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
import homeassistant.util.dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass, entry, async_add_entities):
    """Stelt de Aion device trackers in uitsluitend voor fysieke BLE-tags."""
    presence_sensors = entry.options.get("presence_sensors", [])
    
    if not presence_sensors:
        return

    entities = []
    for sensor_id in presence_sensors:
        entities.append(AionTagTracker(hass, entry.entry_id, sensor_id))
    
    if entities:
        async_add_entities(entities)
        _LOGGER.debug(f"Aion Logic heeft {len(entities)} ScannerEntities aangemaakt voor BLE tags.")

class AionTagTracker(BaseScannerEntity):
    """Een dedicated Device Tracker voor BLE Tags (180s stale beveiliging)."""
    
    def __init__(self, hass, entry_id, source_entity_id):
        self.hass = hass
        self._entry_id = entry_id
        self._source_entity_id = source_entity_id
        self._is_connected = False
        self._attr_unique_id = f"{entry_id}_{source_entity_id}_tracker"
        self._last_strong_signal = None
        
        clean_name = source_entity_id.split('.')[-1].replace('_', ' ').title()
        self._attr_name = f"Aion {clean_name}"

    @property
    def unique_id(self) -> str | None:
        """Gebruik stabiele unieke ID zodat de tracker in de entity registry verschijnt."""
        return self._attr_unique_id

    @property
    def mac_address(self) -> str | None:
        """Niet vereist voor pure state-mapping, vereist door base class."""
        return None
    

    @property
    def source_type(self):
        """BTHome tags worden gecategoriseerd as Bluetooth LE trackers."""
        return SourceType.BLUETOOTH_LE
        
    @property
    def is_connected(self):
        """Geeft True (Thuis) of False (Afwezig) terug."""
        return self._is_connected

    @property
    def icon(self):
        """Visuele feedback op basis van bluetooth-verbinding."""
        return "mdi:bluetooth-connect" if self._is_connected else "mdi:bluetooth-off"

    async def async_added_to_hass(self):
        """Registreer listeners zodra de entiteit is toegevoegd aan HA."""
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._source_entity_id], self._async_handle_sensor_state_change
            )
        )
        
        # Controleer elke 10 seconden actief op een 'bevroren' status (de 180s stale timer)
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._async_check_stale_state, timedelta(seconds=10)
            )
        )

        # Evalueer huidige status bij opstarten zodat aanwezige tags/sensoren niet koud op not_home starten
        init_state = self.hass.states.get(self._source_entity_id)
        if init_state and self._is_valid_presence(init_state.state):
            self._last_strong_signal = dt_util.utcnow()        
        
        # Doe direct een eerste check bij het opstarten
        await self._async_check_stale_state(dt_util.utcnow())
        
    def _is_valid_presence(self, state_str):
        """Filtert ongeldige statussen en negeert extreem zwakke RSSI signalen."""
        if not state_str:
            return False
        clean = str(state_str).strip().lower()
        if clean in (STATE_UNAVAILABLE, STATE_UNKNOWN, "off", "false", "not_home", "clear", "none"):
            return False
        if clean in ("on", "home", "connected", "true", "detected"):
            return True            
        try:
            # Versoepeld naar -125.0 zodat het allereerste uiterste signaal bij thuiskomst direct telt
            if float(clean) < -125.0:
                return False
        except ValueError:
            # Als het onverhoopt geen getal/RSSI is, markeren we het als ongeldig voor deze BLE-tracker
            return False
        return True
        
    async def _async_handle_sensor_state_change(self, event):
        """Wordt getriggerd bij ELKE wijziging van de tag."""
        new_state = event.data.get("new_state")
        
        if not new_state:
            return
            
        # 1. Harde uitschakeling ALLEEN bij expliciete UIT-status
        if str(new_state.state).strip().lower() in ("off", "false", "not_home", "clear"):
            self._update_connection(False)
            return

        # 2. Zwak signaal of Unavailable? Negeren (Laat de 180s stale timer zijn werk doen)
        if new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) or not self._is_valid_presence(new_state.state):
            return
            
        # 3. Valide signaal ontvangen: update geheugen en zet onmiddellijk AAN
        self._last_strong_signal = dt_util.utcnow()
        self._update_connection(True)

    async def _async_check_stale_state(self, now):
        """Check of we de 180 seconden timeout hebben bereikt zonder updates."""
        state_obj = self.hass.states.get(self._source_entity_id)
        
        if state_obj and state_obj.state in ("off", "false", "not_home"):
            self._update_connection(False)
            return

        if state_obj and str(state_obj.state).strip().lower() in ("on", "home", "connected", "true", "detected"):
            self._last_strong_signal = now
            self._update_connection(True)
            return
        
        # Timeout van 180 seconden conform de 'consider_home' filosofie
        if self._last_strong_signal and (now - self._last_strong_signal).total_seconds() < 180:
            self._update_connection(True)
        else:
            self._update_connection(False)

    def _update_connection(self, is_connected):
        """Update de interne status en push deze DIRECT naar Home Assistant core."""
        if self._is_connected != is_connected:
            self._is_connected = is_connected
            status_text = "THUIS (Verbonden)" if is_connected else "AFWEZIG (Verbroken)"
            _LOGGER.info(f"🏷️ BLE Tag '{self._attr_name}' ({self._source_entity_id}) status is nu: {status_text}")            
            # Geforceerde en onmiddellijke status update naar Home Assistant core (geen vertraging meer!)
            self.async_schedule_update_ha_state()
