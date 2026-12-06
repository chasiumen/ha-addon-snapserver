# Snapserver HA Addon

## RULE: Verify from source. Never assume.

**Do not state anything about how snapcast, Home Assistant, Music Assistant, the Supervisor
API, or Windows behaves unless it has been read from the actual source, config, or official
docs in this session.** Not from memory, not from "how it usually works", not from plausible
inference. If it hasn't been verified, either verify it before answering or say plainly that
it is unverified — and label a hypothesis as a hypothesis, never as a finding.

**Why:** this project spans five codebases that each behave differently from the obvious
expectation. Every confident guess made here has been wrong, and each one cost real debugging
time chasing the wrong thing:

| Assumed | Actually |
|---|---|
| `-s "Headphones"` selects a device by name | `-s` substring-matches `desc.name`, which WASAPI sets to the endpoint **GUID**; the friendly name goes in `desc.description`. Name matching never works. |
| Addon restart failed because Supervisor returned partial options and wiped the config | Disproved by the addon log — every option was present and correct both restarts. |
| The 2 failing `test_config.sh` checks were long-standing | An **uncommitted working-tree regression** in `run.sh`; the committed code was correct. |
| Playback resumes on its own after a sample-format change | User had to click play repeatedly; MA rejects commands during its provider reload window. |
| The whole `snapserver_control` dropdown feature is inert for MA audio | **Codec and buffer both work.** `stream_manager.cpp` fills missing URI keys from the global config, and `bufferMs` has no per-stream override at all. Only `sampleformat` is overridden, because MA always writes it explicitly. |
| MA's web UI is on port 8094 (from the addon's `ingress_port`) | 8095. 8094 is ingress-only. |
| HA's stored `music_assistant` integration URL is safe to reuse for a Bearer-token API call | It's frequently the port-8094 ingress-only listener, which has **no Bearer-token fallback at all** (`auth_middleware.py get_authenticated_user`) — every token, however valid, is rejected there. Caught by a real user hitting it live; see `docs/PLAN_ma_sampleformat.md` §9. |

**How to apply:**
- Read the actual file. `gh api repos/<owner>/<repo>/contents/<path> --jq '.content' | base64 -d`
  works for upstream repos and has been reliable here; `gh search` is not available with this token.
- Cite what was checked — file and line, or the tag/version — so a claim can be re-checked later.
  Pin to the version actually deployed (this addon installs snapcast **v0.35.0**; MA ships its
  own **0.34.0**).
- Prefer the user's own logs over any reasoning about what "should" happen. They are ground truth
  and have overturned several confident conclusions in this project.
- When a previous statement turns out wrong, correct it plainly and move on. Do not restate a
  limitation as if it were a finished answer when the user is asking for it to be fixed.

## Goal
Create a Home Assistant Snapserver addon. The user wants to stream audio from Navidrome (via Music Assistant on HA) to a Windows PC's speakers using Snapcast.

## Why
- Existing community Snapserver addons are broken or abandoned:
  - **Art-Ev/addon-snapserver** — last release Nov 2024, build fails on newer HA Supervisor (open issue #21)
  - **EvTheFuture/hassio-addon-snapcast** — abandoned since Aug 2022
- User does not want to manually install snapserver via package manager outside HA's framework (not portable)

## Architecture
```
Navidrome -> Music Assistant (HA) -> Snapserver (addon) -> Snapclient (Windows PC speakers)
```

## Addon Design Decisions
- **Three components:**
  - Snapserver (always on, core)
  - Snapweb (toggleable via config bool) — browser-based client control UI on port 1780
  - Librespot (toggleable via config bool) — Spotify Connect via snapserver's built-in librespot:// source
- Use Alpine edge packages: snapcast-server 0.35.0, librespot 0.8.0
- Snapweb 0.9.3 downloaded from https://github.com/snapcast/snapweb/releases (not available as Alpine package)
- Base image: ghcr.io/hassio-addons/base:16.3.2 (Alpine-based, includes bashio)
- Support amd64 and aarch64 architectures
- Librespot has NO pre-built binaries on GitHub — must use Alpine package

## Addon File Structure
```
repo-root/
├── repository.yaml          # HA addon repo metadata
├── README.md
├── CLAUDE.md                # This file — project context and plans
├── snapserver/
│   ├── config.yaml          # Addon metadata, ports, options schema
│   ├── Dockerfile           # Alpine-based, installs snapserver + librespot + snapweb
│   ├── run.sh               # Reads HA config, conditionally starts components
│   ├── icon.png             # 256x256
│   └── README.md
```

## Config Options to Expose in HA UI
- `librespot_enabled` (bool)
- `snapweb_enabled` (bool)
- `codec` (flac/pcm/opus/vorbis)
- `buffer_ms` (int, default 1000)
- `librespot_name` (str, Spotify device name)

## Ports
- 1704/tcp — Snapcast protocol (client connections)
- 1705/tcp — Snapcast control
- 1780/tcp — Snapweb UI / JSON-RPC API
- 4953-5153/tcp — TCP audio input streams (Music Assistant dynamically creates streams in this range)

## Windows Client Setup
- Download `snapclient.exe` from https://github.com/snapcast/snapcast/releases
- Run: `snapclient.exe -h <HA-server-ip>`
- Auto-start via `clients/windows/start_snapclient.vbs` (Startup folder) or NSSM

### Verified snapclient behaviour on Windows (read from snapcast v0.35.0 source)

**It dies on a default-device change, by design gap.** `client/player/wasapi_player.cpp`
registers no `IMMNotificationClient`, has no `OnDefaultDeviceChanged`, and no
`AUDCLNT_E_DEVICE_INVALIDATED` recovery. Every HRESULT goes through `CHECK_HR`, which does
`LOG(FATAL)` + `throw SnapException`. The player runs as `playerThread_ = thread(&Player::worker,
this)` (`player.cpp:114`) with no try/catch at the thread entry, so the exception escapes the
thread function and hits `std::terminate()` — the whole process aborts. There is **no** in-process
recovery and no auto-switch option; external supervision is the only fix. WASAPI is also the only
real backend in the Windows build (`HAS_WASAPI`), so no `--player` swap avoids it.

**`-s` matches the endpoint GUID, not the friendly name.** `convertToDevice()` sets
`desc.name = utf8_encode(id)` (the endpoint GUID) and `desc.description = <friendly name>`;
`getPcmDevice()` (`snapclient.cpp:98-112`) tries the value as an integer index first, then falls
back to a substring match on `dev.name` — i.e. the GUID. So `-s "Headphones"` never matches.
`-l` prints `idx: <GUID>` then the friendly name on the following line.

**Numeric indices are unstable**, because the list comes from
`EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE, ...)` — active devices only, so indices shift as
devices come and go.

**A bad `-s` fails silently on Windows.** No match leaves `idx == -1`; the "PCM device not found"
log is compiled out (`#if defined(HAS_ALSA)`) and its `exit()` is commented out, then
`devices->Item(idx - 1, &device)` runs **unchecked** and the null device is dereferenced
immediately after. Result: an instant crash with no diagnostic.

**Consequence for switching outputs:** with `-s` omitted, snapclient binds to whatever
`GetDefaultAudioEndpoint(eRender, eConsole)` returns *at start*, and that is re-resolved on every
start. So supervise + restart gives automatic device following for free, at the cost of a few
seconds of silence. Pinning two instances by GUID with `--instance 1`/`--instance 2` (ids `MAC` and
`MAC#2`) is the alternative when both outputs should stay live and be selected from HA; MA
registers one player per snapclient (`_ids_map` in its snapcast provider), and the addon's
`send_to_muted = false` means muting really does stop audio to a client.

## HA Integration Side
- Install built-in **Snapcast integration** in HA, point at localhost:1704
- In **Music Assistant**, add Snapcast player provider pointing at Snapserver

## Related Repo
- The Navidrome HA integration lives at ha-music-assistant (separate repo)

## Validation
- 51 tests pass (bash tests/test_config.sh)
- Verified Alpine edge has all packages at correct versions
- Verified snapserver.conf section names match official docs ([tcp-control], [tcp-streaming],
  [stream]) — re-confirmed against the v0.35.0 tag; an uncommitted working-tree edit currently
  breaks them (see ISSUE 3)
- Verified librespot:// is a built-in snapserver source type (no separate pipe/process needed)
- Verified snapweb must be downloaded from GitHub releases (not an Alpine package)

## Resolved Issues

### ISSUE 1: Missing Music Assistant control script — FIXED
**Problem:** MA sends `Stream.AddStream` referencing `controlscript=control.py` which must exist at `/usr/share/snapserver/plug-ins/control.py`.

**Fix:** Bundled control.py from `music-assistant/server` repo (`music_assistant/providers/snapcast/control.py`). Inlined the `format_ip_for_url` helper to avoid depending on the full MA package. Added `python3` and `shortuuid` to Dockerfile.

### ISSUE 2: TCP port range for Music Assistant streams — FIXED
**Problem:** MA uses ports 4953-5153 dynamically; only 4953 was exposed.

**Fix:** Already resolved — `host_network: true` makes all ports available without mapping.

### ISSUE 3: uncommitted run.sh edit broke the snapserver.conf sections — OPEN
**Problem:** the **working tree** (not the committed code) replaces `[tcp-control]` with `[tcp]`
and deletes the `[tcp-streaming]` block entirely. Checked against `server/etc/snapserver.conf`
at tag **v0.35.0** — the exact version the addon installs — the real sections are
`[tcp-control]` (port 1705) and `[tcp-streaming]` (port 1704). There is no `[tcp]`.

`git diff snapserver/run.sh` shows the committed version was correct; this is an uncommitted
local regression, which is why `tests/test_config.sh` reports 66/68 instead of 68/68. The
tests are right.

**Impact today:** low but real. Upstream defaults both sections to `enabled = true` on their
standard ports, so 1704 and 1705 are open anyway — which is why clients still connect and why
the client-status integration works. But both blocks are now dead config: the addon controls
neither port, and any future attempt to move or disable them will silently do nothing.

**Fix:** `git checkout snapserver/run.sh`, or re-apply `[tcp-control]` / `[tcp-streaming]` by
hand if some other part of that edit was wanted. Deliberately not done as part of the
client-status work: it is someone's uncommitted change, and editing run.sh forces an addon
rebuild and restart that drops every client mid-stream.

Note `snapserver/config.yaml` also has an uncommitted edit (`buffer_ms: int` →
`int(500,10000)`), which looks intentional and correct — it matches the documented range.

### ISSUE 4: "Deprecated use of the Supervisor API token" repair — FIXED
**Problem:** on HA 2026.12 the Supervisor raised this repair for
`/addons/24c8c63c_snapserver/info`. `supervisor.py` read `SUPERVISOR_TOKEN` and called the
Supervisor over TCP itself. Core now talks to the Supervisor over a Unix socket, and Core's token
over TCP is still accepted but reported (supervisor `api/middleware/security.py` @ 2026.12.0,
`token_validation` → `_report_tcp_api_request`); removal is slated for 2027.6.0.

**Fix:** `supervisor.py` wraps HA's own client, `homeassistant.components.hassio.get_supervisor_client`
(core `hassio/handler.py` @ 2026.12.0), via aiohasupervisor's `addons.addon_info` /
`set_addon_options(AddonsOptions(config=...))` / `restart_addon`. The manifest depends on `hassio`.
Minimum HA is 2024.11.0 (`hacs.json`): aiohasupervisor 0.1.0 in HA 2024.10 has no
`set_addon_options`. `tests/test_supervisor.py` covers the call shapes and error mapping.

## Planned: Server-Side Audio Quality Controls via HA Entities

### Goal
Expose Snapserver audio quality settings as HA entities so users can adjust codec, sample format, and buffer from the HA UI or automations — without going to the addon config page.

### Architecture
This requires a **companion HA integration** (separate from the addon) that communicates with the Snapserver addon.

```
HA UI / Automation → Snapserver Integration (custom_components/snapserver_control/)
  → Reads/writes addon config via Supervisor API
  → Restarts addon when settings change
```

### Entities to Create

| Entity Type | Entity | Values | Notes |
|---|---|---|---|
| `select` | `select.snapserver_codec` | flac, pcm, opus, vorbis | Changing restarts snapserver |
| `select` | `select.snapserver_sampleformat` | 44100:16:2, 48000:16:2, 96000:24:2, etc. | Preset list + custom option |
| `number` | `number.snapserver_buffer` | 500-5000 ms | Changing restarts snapserver |
| `select` | `select.snapserver_channels` | Stereo (2), Mono (1) | Derived from sampleformat |

### Implementation Approach

**Option A: Companion HA integration (recommended)**
- New repo or folder: `custom_components/snapserver_control/`
- Uses HA Supervisor API to read/write addon options: `POST /addons/24c8c63c_snapserver/options`
- Uses HA Supervisor API to restart addon: `POST /addons/24c8c63c_snapserver/restart`
- Creates select/number entities that reflect current addon config
- On entity change → update addon config → restart addon
- Warning: restart drops all client connections for a few seconds

**Option B: Snapserver JSON-RPC API**
- Snapserver has a JSON-RPC API on port 1705
- Some settings can be changed at runtime via `Server.SetProperty` or `Stream.SetStream`
- Limited: codec and sampleformat may require restart anyway
- Advantage: no addon restart for supported settings

**Option C: Custom services only (simplest)**
- Register services like `snapserver.set_codec(codec)`, `snapserver.set_quality(preset)`
- No entities, just callable services
- Can be used in automations and scripts
- Least UI-friendly but fastest to implement

### Recommended: Start with Option C, evolve to Option A
1. First implement custom services (quick, useful for automations)
2. Then add select/number entities that call those services
3. Investigate JSON-RPC for runtime changes without restart

### Implementation Steps
1. Create `custom_components/snapserver_control/` integration
2. Config flow: auto-detect Snapserver addon by slug
3. Register services: `set_codec`, `set_sampleformat`, `set_buffer`
4. Services read current addon config via Supervisor API, update, restart
5. Add select/number entities that wrap the services
6. Tests for service calls and entity state

### Caveat
Changing codec/sampleformat/buffer **restarts snapserver**, which temporarily disconnects all clients (1-3 seconds). The integration should warn the user or require confirmation for changes that trigger a restart.

## Implemented: Client Status Monitoring in the Dashboard

### Problem
When `snapclient.exe` on the Windows host dies — most often because Windows switched the
default output device (line-out → headphones) — nothing on the HA side indicates it. The
Music dashboard keeps showing a playing queue while no audio reaches the speakers, and the
only way to notice is to walk to the PC. We need a visible, at-a-glance indication of each
Snapcast client's connection state, plus state an automation can trigger a notification off.

### Verified protocol facts
Checked against upstream `badaix/snapcast` `doc/json_rpc_api/control.md`:

- The control API is **JSON-RPC 2.0 over a raw TCP socket on port 1705**, messages are
  **newline-delimited JSON (ndjson)**. `[tcp] enabled = true` is hardcoded in `run.sh`, so
  this transport is always available.
- There is also a WebSocket / POST endpoint at port 1780 `/jsonrpc`, but that lives behind
  `[http] enabled = ${SNAPWEB_ENABLED}` — it disappears if the user turns off Snapweb.
  **Therefore: use TCP 1705, not 1780.**
- `Server.GetStatus` returns `result.server.groups[].clients[]`, each client being:
  ```json
  {"config":{"instance":1,"latency":0,"name":"","volume":{"muted":false,"percent":74}},
   "connected":true,
   "host":{"arch":"x86_64","ip":"127.0.0.1","mac":"00:21:6a:7d:74:fc","name":"T400","os":"Linux Mint 17.3"},
   "id":"00:21:6a:7d:74:fc",
   "lastSeen":{"sec":1488026416,"usec":135973},
   "snapclient":{"name":"Snapclient","protocolVersion":2,"version":"0.10.0"}}
  ```
- A dead client is **not** removed from the server's state — it stays in `GetStatus` with
  `connected: false` and a frozen `lastSeen`. This is exactly the signal we need.
- The server **pushes** `Client.OnConnect` / `Client.OnDisconnect` notifications carrying the
  full client object, plus `Server.OnUpdate` for structural changes. So this can be genuine
  `local_push` (the manifest already claims that iot_class).
- `Server.DeleteClient` removes a stale client permanently (needed when a NIC/MAC changes and
  a ghost client would otherwise sit disconnected on the dashboard forever).

### Architecture
```
Snapserver addon (host network, TCP 1705)
        │  ndjson JSON-RPC: Server.GetStatus + pushed Client.On* notifications
        ▼
snapserver_control/rpc.py         ← persistent connection, reconnect w/ backoff
        ▼
snapserver_control/coordinator.py ← DataUpdateCoordinator, {client_id: ClientState}
        ├── binary_sensor.py  per-client connectivity  (automations, history)
        ├── sensor.py         per-client last-seen + summary sensor with clients[] attr
        └── www/snapcast-clients-card.js  ← renders off the summary sensor's attribute
```

Only the companion integration changes. **No addon rebuild** — port 1705 is already exposed
in `snapserver/config.yaml`, so the running stream is never interrupted by this work.

### Transport design
`rpc.py` holds one long-lived asyncio TCP connection:

- `asyncio.open_connection(host, 1705)`, read with `readuntil(b"\n")`, one JSON object per line.
- Requests get an incrementing int `id`; responses are matched to a pending-future map.
- Lines with no `id` are notifications → dispatched to a callback on the coordinator.
- On connect: issue `Server.GetStatus` for a full baseline, then live on notifications.
- Re-issue `Server.GetStatus` every 60s as a resync safety net (cheap, catches missed pushes).
- On read error / EOF: mark server offline, reconnect with backoff (1s → 60s, capped).
- **`rpc.py` imports nothing from Home Assistant.** That keeps it unit-testable standalone
  against a fake ndjson server (see Test plan).

Push updates state instantly; a client that dies shows red within a second or two rather
than at the next poll tick.

### Entity model

| Platform | Entity (example) | State | Notes |
|---|---|---|---|
| `binary_sensor` | `binary_sensor.<client>_connected` | `client.connected` | `device_class: connectivity`, one per client, added dynamically |
| `sensor` | `sensor.<client>_last_seen` | `client.lastSeen.sec` → UTC datetime | `device_class: timestamp`, so the UI shows "12 minutes ago" |
| `sensor` | `sensor.snapserver_clients_connected` | count of connected clients | Carries the full `clients[]` list as an attribute — the card reads this |
| `binary_sensor` | `binary_sensor.snapserver_control_connection` | RPC connection up | Distinguishes "server down" from "client down" |
| `sensor` | `sensor.snapserver_stream_status` | `streams[0].status` (idle/playing) | Distinguishes "nothing playing" from "client dead" |

Attributes on each per-client connectivity sensor: `ip`, `mac`, `host_name`, `os`, `arch`,
`snapclient_version`, `latency_ms`, `volume_percent`, `muted`, `group_id`, `stream_id`,
`instance`, `last_seen`.

Naming and identity:
- Display name = `config.name` if non-empty, else `host.name`, else the client id.
- `unique_id` = `f"{entry_id}_{client_id}_connected"`; `client_id` is the MAC, or `MAC#instance`
  for a second snapclient on the same host — stable across reconnects.
- Each client becomes its own **HA device** (`identifiers={(DOMAIN, client_id)}`,
  `via_device` → the existing Snapserver device), so connectivity + last-seen group together
  and the existing codec/buffer entities stay on the parent Snapserver device.

Availability rule: when the RPC connection is down, per-client entities keep their last known
state and are **not** marked unavailable — only `binary_sensor.snapserver_online` goes off.
Marking everything unavailable would make "server restarted" look identical to "client died".

### Frontend card
`www/snapcast-clients-card.js`, registered in `__init__.py` the same way the Navidrome cards
are (`async_register_static_paths` + `add_extra_js_url`) — see
`ha-music-assistant/custom_components/navidrome/__init__.py:154-171` for the pattern to copy.

The card reads **one** entity, `sensor.snapserver_clients`, and renders its `clients[]`
attribute — the same shape as the Navidrome queue card reading `tracks[]`. That avoids the
card having to query the entity registry to discover clients.

```yaml
type: custom:snapcast-clients-card
entity: sensor.snapserver_clients_connected
title: Speakers
```

One row per client: status dot (green connected / red disconnected), display name,
`192.168.1.42 · v0.31.0` as subtext, and on the right either `Connected` or
`Last seen 12m ago`. Clicking a row opens the more-info dialog for that client's binary
sensor — the summary sensor includes each client's `entity_id`, resolved via the entity
registry (`er.async_get(hass).async_get_entity_id(...)` by unique_id), so the card needs no
registry access of its own. Styling matches the existing dark cards; HTML is escaped through
the same `esc()` helper the Navidrome cards use (client names and hostnames are attacker-
influenced text, so this is not optional).

### Config flow changes
- Add `rpc_host` (default `127.0.0.1`) and `rpc_port` (default `1705`) to the config flow.
  `127.0.0.1` works because the addon runs with `host_network: true` and HA Core is
  host-networked on HAOS; the field exists as an escape hatch for supervised installs where
  it isn't.
- Add an **options flow** so host/port can be corrected without deleting the config entry.
- Existing config entries have neither key — read with `entry.options.get(..., default)` so
  they keep working untouched. No migration needed.

### New service
`snapserver_control.delete_client` → `Server.DeleteClient`, to purge a ghost client that will
never reconnect (MAC change, decommissioned machine). Registered alongside the existing three
services, with matching `services.yaml` / `strings.json` / `translations/en.json` entries —
note the test suite asserts `strings.json` and `translations/en.json` are byte-identical.

### Failure modes to handle explicitly
| Case | Expected behavior |
|---|---|
| Snapserver addon stopped / restarting | `snapserver_online` off, client entities hold last state, reconnect loop retries with backoff |
| Config entry unloaded / HA shutdown | Reader task cancelled and socket closed cleanly — no orphan task, no "Task was destroyed" warnings |
| Client reconnects with same MAC | Existing entity flips back on; no duplicate entity created |
| Brand-new client appears while running | Entities created dynamically without a reload |
| Malformed / partial line on the socket | Log at debug, skip the line, keep the connection |
| `lastSeen.sec == 0` (never seen) | Report `None` rather than 1970-01-01 |

### Test plan
Extends `tests/test_companion.sh` (structural, matching existing style) with checks that the
new files exist, that `PLATFORMS` includes `BINARY_SENSOR`/`SENSOR`, that the card is
registered, and that the new service appears in all three strings files.

Adds one genuinely functional test, `tests/test_rpc.py` — runnable with plain `python3`, no
Home Assistant install required, which is why `rpc.py` is kept HA-free:
1. Spin up a fake ndjson server on an ephemeral localhost port.
2. Assert the client sends well-formed `Server.GetStatus` and parses the documented response
   into the expected client dicts.
3. Push a `Client.OnDisconnect` notification and assert the parsed state flips to disconnected.
4. Kill the fake server and assert the client reconnects rather than raising.

### Implementation order (all steps done)
1. `rpc.py` + `tests/test_rpc.py` — get the protocol layer right and proven first.
2. `const.py` additions, `coordinator.py`.
3. `binary_sensor.py`, `sensor.py`, `PLATFORMS` wiring in `__init__.py`.
4. `config_flow.py` host/port + options flow.
5. `delete_client` service + the three strings files.
6. `www/snapcast-clients-card.js` + static path registration.
7. Extend `tests/test_companion.sh`; README section with the card YAML and an example
   "notify me if the client has been down 2 minutes" automation.

### As built — deviations from the plan
- Added `entity.py` holding the shared `SnapserverEntity` / `SnapclientEntity` bases, rather
  than repeating device wiring in both platforms.
- Added `tests/test_coordinator.py` (7 tests). Home Assistant isn't installed in this repo's
  dev environment, so it stubs `DataUpdateCoordinator` and imports `coordinator.py` under a
  synthetic package name to avoid executing the HA-heavy `__init__.py`. It proves the merge
  logic, **not** that the integration loads inside HA — that remains unverified here and is
  only exercised by installing it on the real HA instance.
- The card re-renders on a 30s timer as well as on state change, because "last seen 3m ago"
  goes stale on its own with no state update to trigger a repaint.
- `tests/test_companion.sh` probes each Python candidate by running it, because on Windows
  `python3` resolves to the Microsoft Store stub, which exits non-zero without running.

### Out of scope (host-side, worth doing separately)
This surfaces *when* to restart the client; it does not stop the client from dying. Two
mitigations on the Windows host, outside this repo:
- `snapclient.exe -s <device>` to pin the output device so a default-device change is ignored.
- Run it under NSSM (or a Scheduled Task with restart-on-failure) so it self-recovers.

## Implemented: HACS Installability for the Companion Integration

### Problem
`custom_components/snapserver_control/` could only be installed by manually copying the folder
onto the HA box — no update mechanism, no versioning.

### Fix
Added `hacs.json` at the repo root, matching the `ha-music-assistant` repo's pattern. This repo
now serves two independent HA discovery systems from the same tree:

- **Supervisor Add-on Store** reads `repository.yaml` + the `snapserver/` folder (unchanged).
- **HACS** reads `hacs.json` + `custom_components/snapserver_control/` (already at repo root
  with a valid `manifest.json`, so no restructuring was needed).

Neither system inspects the other's files, so they coexist without conflict. In HACS, this repo
must be added **twice** — once as an Add-on Store repository (already done), once as a HACS
custom repository under category **Integration** — because they're separate registrations even
though the URL is identical.

### Verified — no conflict with the official HA `snapcast` integration
Checked `home-assistant/core`'s `homeassistant/components/snapcast/` source directly (not from
memory):
- Domain is `snapcast` (core) vs `snapserver_control` (ours) — no collision.
- Core's integration is a pure controller: it uses the `snapcast` PyPI library to open its own
  JSON-RPC connection to an existing Snapserver on the same control port (1705) our `rpc.py`
  uses. Snapserver's control API is designed for multiple simultaneous controllers (Snapweb,
  mobile apps, HA, etc. all connect concurrently already), so two more persistent connections is
  normal, not a resource conflict. Confirmed via <https://www.home-assistant.io/integrations/snapcast/>:
  it explicitly "does not run a Snapcast server itself... connects to an already-running
  Snapserver instance."
- Core creates only `media_player.snapcast_client_*` entities and registers no HA devices
  (checked `entity.py` and `media_player.py`) — no entity_id or device_registry overlap with
  our per-client `binary_sensor`/`sensor` entities and devices.
- The addon's bundled `control.py` (from Music Assistant's own Snapcast provider) is unrelated
  to all of this — it's a per-stream playback-control bridge launched by snapserver itself, not
  a server, and not something either integration talks to.

### Not done
No GitHub releases/tags exist yet (`git tag -l` is empty), so HACS will track the default
branch rather than showing a real version number. Cutting releases (e.g. `v0.3.0` for the addon,
a `snapserver_control-vX.Y.Z` tag for the integration) would clean this up but wasn't requested.

## Implemented: MA-Backed Sample-Format Control

The sample-format dropdown currently writes the addon's `[stream]` default, which Music
Assistant overrides per-stream — so it has no audible effect (codec and buffer DO work; see
the verified table in the rule section). The fix reworks `select.snapserver_sample_format`
to write Music Assistant's provider config via MA's `POST /api` (admin long-lived token
required — the auto-minted HA token lacks `CONFIG_PROVIDERS_WRITE`), with verify-after-write
and best-effort auto-resume of playback.

**Implemented per [docs/PLAN_ma_sampleformat.md](docs/PLAN_ma_sampleformat.md)** (the plan's
ground-truth table holds the file:line citations for every behavioral claim). As built:
`ma_client.py` (HA-free MA API client: instance lookup, get_value, merge-save with 90s timeout,
no-op-save write probe, verify-after-write, apply_sampleformat), `resume.py` (best-effort
auto-resume of playing MA players after the provider reload), `select.py` split (codec →
Supervisor+restart, sampleformat → MA, entity unique_id preserved), config flow `ma` step with
skip option + options-flow fields, reworked `set_sampleformat` service, 16-bit-only options.
Suites: test_ma_client.py (18), test_entities.py (19), test_companion.sh 92 checks.

Who owns which audio setting: codec = addon config (MA omits codec= from its stream URI),
buffer = addon config (server-global, no per-stream override), sampleformat = MA provider
config (MA bakes it into its Stream.AddStream URI).

## Status
Addon includes MA control script and config descriptions. Server-side audio quality controls
and client status monitoring are both shipped in the `snapserver_control` companion
integration, which is now installable via HACS as well as manual copy. The sample-format
entity is reworked to write Music Assistant's provider config (the only place the value is
honored) — implemented per docs/PLAN_ma_sampleformat.md and **verified live on the user's HA
instance (2026-08-29)**, addon-log evidence for every claim:

- Entity write → MA re-added its stream at the chosen format, both directions
  (`Stream.AddStream(...sampleformat=96000:16:2...)` at 01:51:45 and 02:00:13; back to
  48000:16:2 at 02:05:40). The addon process never restarted.
- Auto-resume: teardown 02:05:36.0 → AddStream 02:05:40.4 → playing 02:05:40.5 — **4.5 s
  hands-off recovery** (vs. 45 s + a manual play press when the same change was made in MA's
  own UI, which bypasses resume.py). Faster than the 8-12 s estimate because MA's reload runs
  inside the save request, so players are already re-registered when the resume task first
  polls; the user's idle_threshold=1000 shortens the drain too.
- External-server mode on: MA's built-in snapserver bind-race spam gone, and MA stopped
  attaching `controlscript=` to its stream URI — the cross-container control.py socket-error
  spam is gone as a side effect, as predicted.
- The old "mono" option confirmed cosmetic by the user's own experiment: hand-adding
  `48000:16:1` back to SAMPLEFORMAT_OPTIONS and selecting it put `48000:16:2` on the wire
  (select.py parses only the rate; MA hardcodes channels=2). It also created a silent no-op
  (rate unchanged → MA's short-circuit → no reload, no log line), which cost a debugging
  round. Mono for the user's mono-only bass amp is handled by the Windows system-wide "Mono
  audio" toggle on the client machine — the right layer for it. If mono-on-the-wire is ever
  really needed, the path is an upstream MA patch (channels config entry through
  `snapcast_stream_format()`); snapserver itself accepts `:1` fine.

**Tests:** `tests/test_companion.sh` 76/76 pass (this runs the two Python suites, 18 tests,
as its last section). `tests/test_config.sh` 66/68 — the 2 failures come from an uncommitted
edit to `snapserver/run.sh` (ISSUE 3), not from the client-status work.

**Not verified locally:** Home Assistant is not installed in this dev environment, so the
HA-facing modules (`__init__.py`, platforms, `config_flow.py`, `entity.py`) are syntax-checked
and structurally tested but have never been imported against a real HA runtime. First install
on the live instance is the real test.
