# MAX! Cube Manager

The app provides the MAX! Cube Manager web interface inside Home Assistant.
Home Assistant ingress handles authentication; the app does not open a port on
the host or require a separate login.

The app keeps one TCP connection open to the Cube and refreshes thermostat
status over that connection. If the Cube or network closes it, the app reconnects
on the next operation.

## Setup

1. Copy this project folder into Home Assistant's `local_apps` folder, for
   example as `local_apps/max_cube_manager`.
2. Set **MAX! Cube address** to the Cube's IPv4 address or host name in the app
   configuration. The app uses the bridged network and does not rely on UDP
   broadcast discovery.
3. Keep **MAX! Cube port** at `62910` unless the Cube uses a different port.
4. **Automatically restore Auto mode** is enabled by default. It switches
   thermostats left in Manual mode back to Auto at the configured interval
   (default: one hour). A failed or partially applied reset creates a Home
   Assistant persistent notification. Each run is also recorded in the app
   log. Disable it to keep thermostats in Manual mode.
5. Optionally enable **Debug logging** to include HTTP request metadata and
   MAX! Cube operation timings and error details in the app log.
6. Optionally enable **Sync thermostat names from MAX! Cube** to make Cube
   thermostat and room name changes replace the corresponding Home Assistant
   device and entity names. This is disabled by default.
7. Optionally enable **Auto-discover Cube after connection refused**. After a
   refused Cube connection, the companion Home Assistant integration searches
   for the Cube from Home Assistant Core and retries every 10 minutes until it
   is found, then updates the app's active Cube address and saves it to the
   app's configuration so it survives restarts. This is disabled by default
   and requires the companion integration version 0.2.9 or newer to be
   installed and running.
8. Save the configuration, start the app, and open its web interface.

Restart the app after changing its configuration.

Debug logging does not include request bodies or raw Cube packets.

## Features

- View thermostats grouped by room.
- Rename rooms and thermostats, and move thermostats between rooms.
- View and edit each thermostat's weekly schedule.
- View current and target temperatures and adjust a room's target.
- Selecting Auto immediately applies the active scheduled temperature; Manual
  retains the current target.
- Pair thermostats using the Cube's pairing button.
- Forget a thermostat from its options menu after confirming the action. Its
  Home Assistant entities are not deleted automatically.

Radiator valves may not report a measured current temperature. In that case the
interface displays **Not reported**.

## Home Assistant climate entities

The app's web interface does not itself register devices in Home Assistant.
Install the companion integration through HACS by adding
`https://github.com/LechStaniszewski/eq3-server` as a custom repository of type
**Integration**. Alternatively, copy `custom_components/max_cube_manager` into
Home Assistant's `config/custom_components/max_cube_manager` directory. Restart
Home Assistant and the app. The app announces itself to Home Assistant, which
offers a setup confirmation under **Settings → Devices & services**. If
discovery is unavailable, add the integration manually and enter the app's
internal hostname shown by Home Assistant (its full App ID with underscores
replaced by hyphens).

The integration creates a Home Assistant climate entity for each thermostat
already paired with the Cube. Newly paired thermostats are discovered
automatically during the next status refresh (within about one minute).
Each thermostat also has a valve-position percentage sensor, a mode sensor,
and binary sensors for low battery, thermostat error, panel lock, and radio
connectivity. Temperature and Auto/Manual mode can be controlled from Home
Assistant. The add-on must be running so the integration can reach its internal
API. The Cube device also has a **Connection mode** select: **Persistent**
keeps one TCP connection open and refreshes status over it; **Ad hoc** opens
and closes a connection for each operation. The change applies immediately
and requires app version 0.1.39 or newer.

The Cube device also has a **Devices requiring maintenance** diagnostic sensor.
Its state is the number of registered thermostats missing from, or reporting a
radio-link error in, three consecutive successful status refreshes; its
`devices` attribute lists their names, addresses, and reason. The list persists
across restarts. A persistent notification links to the maintenance dashboard
when a thermostat meets this threshold and is dismissed when it returns. The
sensor is attached to the Cube gateway device; add it to a card on the
maintenance dashboard to display the list there. Once a missing thermostat
meets that threshold, its **Thermostat error** binary sensor turns on and
remains available until the thermostat returns.

Climate entity names use `room_name device_name`; when the Cube thermostat name
matches its room name, the entity name uses only `room_name`. Enabling name sync
also overwrites custom Home Assistant device and entity names when the Cube
names change, and updates the climate entity ID to match the room/device name.
Automations and scripts that use the previous entity ID may need updating.

## Internal Cube message API

In Home Assistant app mode, an HTTP API listens on port `62910` inside the app
network. The port is not mapped to the Home Assistant host. Other apps and
Home Assistant Core can send a single MAX! Cube protocol line:

```http
POST /api/cube/message
Content-Type: application/json

{"message":"m:01,block"}
```

The response contains the first reply line from the Cube:

```json
{"reply":"A:accepted"}
```

The companion integration also uses `GET /api/state` and thermostat setpoint
and mode commands on this internal API.

Send requests to `http://<app-id>:62910/api/cube/message` from the Home
Assistant internal network. The app ID is shown in the Supervisor app list.
Messages must be 1–1024 printable ASCII bytes; line breaks are rejected. Only
trusted Home Assistant apps should be able to access this unauthenticated
internal endpoint.

## Troubleshooting

- Confirm the Cube address is correct and reachable from the Home Assistant
  host.
- Check the app's log for Cube connection errors.
- If the page cannot reach the app API, the status beside the title now shows
  the HTTP status or request error.
- The app accepts web traffic only from Home Assistant's Supervisor ingress
  proxy. It intentionally does not expose a standalone network port.
