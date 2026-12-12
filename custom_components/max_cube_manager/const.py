"""Constants for the MAX! Cube Manager integration."""

from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "max_cube_manager"
API_PORT = 62910
CONNECTION_MODE_PERSISTENT = "persistent"
CONNECTION_MODE_AD_HOC = "ad_hoc"
CONNECTION_MODES = {CONNECTION_MODE_PERSISTENT, CONNECTION_MODE_AD_HOC}
CUBE_DISCOVERY_RETRY_INTERVAL = timedelta(minutes=10)
MAINTENANCE_DASHBOARD_URL = "http://homeassistant.local:8123/maintenance"
UPDATE_INTERVAL = timedelta(seconds=60)
PLATFORMS = [
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
]
