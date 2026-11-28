# Anafarta GCS — Standalone MAVLink Migration: Complete Build Spec (Agent Handoff)

> **This is a self-contained work order for an AI coding agent.** It contains the full
> analysis, the exact contract being replaced, and a phase-by-phase implementation plan
> with concrete file/function references and code skeletons. You should not need any
> other context to execute it.

---

## 0. MISSION & HARD CONSTRAINTS

**Goal:** Convert `0-customizations/anafarta_pyqt_conn/` from a GUI that depends on
**Mission Planner (MP)** for all aircraft telemetry/commands into a **standalone GCS
that talks directly to the aircraft over UDP using MAVLink (pymavlink)**. Every existing
feature must keep working — the ones that went through MP now go straight to the autopilot;
the ones that went to the "YKI" companion system stay exactly as they are.

**Autopilot:** ArduPlane (fixed-wing ArduPilot). Mode names are ArduPlane mode strings
(MANUAL, FBWA, AUTO, RTL, LOITER, GUIDED, CRUISE, TAKEOFF, …).

**Connection:** user-configurable connection string in the UI (pymavlink `mavutil`
formats: `udpin:0.0.0.0:14550`, `udpout:<ip>:<port>`, `tcp:<ip>:<port>`, `COMx` + baud).
Default `udpin:0.0.0.0:14550`.

**HUD:** full Mission-Planner-grade native HUD (artificial horizon + tapes + status block
+ STATUSTEXT message feed + connection-loss warning), drawn locally from MAVLink telemetry.

### Rules you MUST follow
1. **Edit ONLY files inside `0-customizations/anafarta_pyqt_conn/`.**
2. **Never touch** `0-customizations/anafarta_pyqt/` (the original) or any Mission Planner
   C# code (`MainV2.cs`, `GCSViews/AnafartaOverlay.cs`, `GCSViews/FlightData.cs`,
   `GCSViews/FlightPlanner.cs`, …). Those are reference only.
3. **Do not change the YKI / ykiGorev integration** (see §3). It is unrelated to MP.
4. Preserve the existing `EventBus` signal names and the `OwnAircraft` dataclass contract —
   they are the seam the whole UI is built on. Extend, don't rename.

---

## 1. CURRENT ARCHITECTURE (how it works today)

The PyQt GUI never touches the airframe. MP owns the real MAVLink link and acts as a
JSON-over-UDP bridge on loopback:

```
Aircraft ──MAVLink── Mission Planner ──JSON/UDP── PyQt GUI
                          │  37005  own telemetry + waypoints  → PyQt (IN)
                          │  37666  rendered HUD JPEG stream    → PyQt (IN)
                          └  38004  commands + overlay snapshot ← PyQt (OUT)
```

No widget reads a socket directly. Telemetry enters via `udp_listener.py`, lands in
`AppState`, and is published through `EventBus` PyQt signals. Commands are published as
dicts on `event_bus.mp_command_send` and serialized to UDP by `unified_broadcaster.py`.

**These three MP flows are the ONLY things being replaced.**

---

## 2. THE MP CONTRACT (what to reproduce with MAVLink)

### 2a. Telemetry IN — MP → PyQt, UDP port 37005, flat JSON @ 10 Hz
Produced by `MainV2.cs::TrySendAnfOwnStateUdp` (reference). Consumed by
`anafarta_pyqt_conn/udp_listener.py::_handle_own_packet`.

```json
{ "lat":.., "lon":.., "alt":.., "yaw":0-360, "pitch":.., "roll":..,
  "wind_dir":0-360, "wind_speed":.., "mode":"AUTO", "groundspeed":.., "airspeed":..,
  "waypoints":[ {"seq":,"cmd":,"frame":,"current":,"lat":,"lon":,"alt":,
                 "param1":,"param2":,"param3":,"param4":} ] }
```
Mapped into the `OwnAircraft` dataclass (`data_types.py`) and emitted as
`event_bus.own_aircraft_updated(OwnAircraft)`. The `waypoints` array is emitted as
`event_bus.waypoints_updated(list[dict])`.

### 2b. HUD video IN — MP → PyQt, UDP port 37666, raw JPEG ~25 FPS
Produced by `MainV2.cs::TrySendHudStream`. Consumed by `hud_widget.py` (just blits JPEGs).
**No MAVLink equivalent** — must be replaced by a locally-rendered HUD (§Phase 4).

### 2c. Commands OUT — PyQt → MP, UDP port 38004, JSON
All emitted through `event_bus.mp_command_send(dict)`; serialized by
`unified_broadcaster.py::_send_mp_command`. MP decodes them in
`GCSViews/AnafartaOverlay.cs::ParsePacket` (reference) and calls real MAVLink.

| `mp_command_send` dict | Emitted from | MP MAVLink action | pymavlink replacement |
|---|---|---|---|
| `{"command":"arm"}` | quick_actions_section.py:209, map_plus_window.py:1301 | `doARM(true)` | `COMPONENT_ARM_DISARM` p1=1 |
| `{"command":"disarm"}` | quick_actions_section.py:207, map_plus_window.py:1304 | `doARM(false)` | `COMPONENT_ARM_DISARM` p1=0 |
| `{"command":"set_mode","mode":"<STR>"}` | quick_actions_section.py:195, map_plus_window.py:1288 | `setMode(str)` | `set_mode(mode_mapping()[mode])` |
| `{"command":"change_speed","speed":<m/s>}` | quick_actions_section.py:199, map_plus_window.py:1298 | `DO_CHANGE_SPEED(p1=0,p2=speed)` | `MAV_CMD_DO_CHANGE_SPEED` p1=0,p2=speed |
| `{"command":"change_alt","alt":<m>}` | quick_actions_section.py:203, map_plus_window.py:1293 | `DO_CHANGE_ALTITUDE(p1=alt,p2=GLOBAL_RELATIVE_ALT)` | `MAV_CMD_DO_CHANGE_ALTITUDE` p1=alt,p2=3 |
| `{"command":"go_wp","wp":<seq>}` | map_plus_window.py:1580 (GO WP), :1648 (LAND) | `DO_SET_MISSION_CURRENT(wp)` +200ms+ `setMode("AUTO")` | same sequence |
| `{"command":"read_wp"}` | map_plus_window.py:1697 | `mav_mission.download()` → fills wp cache (returned to PyQt on next 37005 packet) | mission **download** protocol → emit `waypoints_updated` directly |
| `{"command":"upload_mission","items":[...]}` | map_plus_window.py:757 | `mav_mission.upload()` + `DO_SET_HOME(items[0])` | mission **upload** protocol + DO_SET_HOME |

**`items[]` element format** (already produced by `mission_params.py` / `map_plus_window._on_prepare`):
`{ "frame":int, "cmd":int, "param1":.., "param2":.., "param3":.., "param4":.., "lat":.., "lon":.., "alt":.. }`
(maps 1:1 to `MISSION_ITEM_INT`; lat/lon → ×1e7 int).

### 2d. Overlay snapshot OUT — PyQt → MP, UDP 38004, JSON @ 10 Hz
`unified_broadcaster.py::_build_mp_payload` sends own/enemies/hss/cone/modes so MP can draw
them on its own map. **This is display-only and has no aircraft effect → delete it entirely.**
Standalone has its own map.

---

## 3. WHAT TO LEAVE 100% UNTOUCHED (the YKI / companion side, NOT Mission Planner)

These are a separate air-defense / YOLO-follow companion system. They do **not** go through
MP and must not change:

| Path | Port | Direction | Code |
|---|---|---|---|
| Enemy + HSS + QR telemetry | UDP 37004 | IN | `udp_listener.py::_handle_enemy_packet` |
| Unified broadcast (MOD_MESAJI, virtual PID, YOLO, TARGET_ID, QR) | UDP 37003 | OUT | `unified_broadcaster.py::_build_yki_payload` / `_broadcast_once` |
| Real PID / servo PWM `{channel,pwm}` | UDP 37007 | OUT | `servo_sender.py`, `real_pid_section.py` |
| ykiGorev control (GET_TARGETS, SET, PRESET, ENABLE_HSS…) | TCP 5555 | both | `yki_tcp_client.py` |
| Video stream | UDP 5425 | IN | `video_manager.py` |
| Tile cache proxy | HTTP 8088 | local | `caching_tile_server.py` |

> Note: `real_pid_section.py` / `servo_sender.py` send RC channel PWM to **YKI (37007)**, not
> the autopilot. `intikal_tuning_section.py` talks to **YKI TCP (5555)**. `virtual_pid_section.py`
> feeds the **YKI broadcast (37003)**. None of these are autopilot params → leave them alone.

---

## 4. TARGET ARCHITECTURE — the seam

Introduce one new module, **`vehicle_link.py`** (class `VehicleLink`), that is a drop-in peer of
`UdpListener`'s own-path + the MP half of `UnifiedBroadcaster`, wired through the **same EventBus
signals**:

```
Aircraft ──MAVLink/UDP── VehicleLink ──(same EventBus signals)── unchanged UI
   IN : decode MAVLink → OwnAircraft → event_bus.own_aircraft_updated / waypoints_updated
   OUT: subscribe event_bus.mp_command_send(dict) → encode MAVLink command
```

Because the UI's contract is the **`OwnAircraft` dataclass** and the **command dict schema**
(not the wire format), no command-emitting widget and no telemetry-consuming widget needs to
change. We only swap the two I/O endpoints behind the EventBus.

---

## 5. PYMAVLINK REFERENCE (use these exact mappings)

```python
from pymavlink import mavutil
import math, time

conn = mavutil.mavlink_connection(conn_string, source_system=gcs_sysid, autoreconnect=True)
conn.wait_heartbeat(timeout=…)          # sets conn.target_system / conn.target_component
msg = conn.recv_match(blocking=True, timeout=1.0)
t = msg.get_type()
```

### Telemetry message → `OwnAircraft` field
| MAVLink msg | Fields → OwnAircraft / HUD |
|---|---|
| `GLOBAL_POSITION_INT` | `lat=lat/1e7`, `lon=lon/1e7`, `alt=relative_alt/1000.0`, heading=`hdg/100` |
| `ATTITUDE` | `roll=deg(roll)`, `pitch=deg(pitch)`, `yaw=deg(yaw)%360` |
| `VFR_HUD` | `airspeed`, `groundspeed`, `alt`, climb=`climb`, throttle=`throttle`, heading=`heading` |
| `HEARTBEAT` | `mode=mavutil.mode_string_v10(msg)`, armed=`bool(base_mode & MAV_MODE_FLAG_SAFETY_ARMED)` |
| `WIND` (ArduPilot, id 168) | `wind_dir=direction%360`, `wind_speed=speed` |
| `SYS_STATUS` | batt: `voltage_battery/1000` V, `current_battery/100` A, `battery_remaining` % |
| `GPS_RAW_INT` | `fix_type`, `satellites_visible`, hdop=`eph/100` |
| `STATUSTEXT` | `severity` (0=emerg…7=debug), `text` → HUD message feed |
| `EKF_STATUS_REPORT`, `VIBRATION` | optional HUD detail |

### Command encode
```python
M = mavutil.mavlink
def cmd(c, p1=0,p2=0,p3=0,p4=0,p5=0,p6=0,p7=0):
    conn.mav.command_long_send(conn.target_system, conn.target_component, c, 0, p1,p2,p3,p4,p5,p6,p7)

# arm/disarm
cmd(M.MAV_CMD_COMPONENT_ARM_DISARM, 1)   # or 0
# set_mode
mapping = conn.mode_mapping(); conn.set_mode(mapping[mode_str.upper()])
# change_speed (match MP: p1=0, p2=speed)
cmd(M.MAV_CMD_DO_CHANGE_SPEED, 0, float(speed))
# change_alt (match MP: p1=alt, p2=GLOBAL_RELATIVE_ALT=3)
cmd(M.MAV_CMD_DO_CHANGE_ALTITUDE, float(alt), float(M.MAV_FRAME_GLOBAL_RELATIVE_ALT))
# go_wp
cmd(M.MAV_CMD_DO_SET_MISSION_CURRENT, int(wp)); time.sleep(0.2)
conn.set_mode(conn.mode_mapping()["AUTO"])
# DO_SET_HOME (match MP: p1=0 use-specified, p5=lat, p6=lon, p7=0)
cmd(M.MAV_CMD_DO_SET_HOME, 0,0,0,0, float(home_lat), float(home_lon), 0)
```

### Mission UPLOAD (proven pattern — see `mission/old algo` in this folder)
```python
conn.mav.mission_count_send(conn.target_system, conn.target_component, len(items), 0)
# RX thread fills req_q from MISSION_REQUEST / MISSION_REQUEST_INT (.seq), ack_holder from MISSION_ACK
expected = 0
while ack is None and not timed_out:
    seq = req_q.popleft()           # blocking-ish
    if seq < expected: continue     # skip retransmits (avoid INVALID_SEQUENCE)
    it = items[seq]
    conn.mav.mission_item_int_send(
        conn.target_system, conn.target_component, seq,
        it["frame"], it["cmd"], 0, 1,
        float(it["param1"]), float(it["param2"]), float(it["param3"]), float(it["param4"]),
        int(it["lat"]*1e7), int(it["lon"]*1e7), float(it["alt"]), 0)
    expected = seq + 1
# then DO_SET_HOME with items[0] if valid
```

### Mission DOWNLOAD → rebuild the 37005 `waypoints[]` shape
```python
conn.mav.mission_request_list_send(conn.target_system, conn.target_component, 0)
count = (MISSION_COUNT).count
wps = []
for i in range(count):
    conn.mav.mission_request_int_send(conn.target_system, conn.target_component, i, 0)
    m = (MISSION_ITEM_INT for seq i)
    wps.append({"seq":m.seq,"cmd":m.command,"frame":m.frame,"current":m.current,
                "lat":m.x/1e7,"lon":m.y/1e7,"alt":m.z,
                "param1":m.param1,"param2":m.param2,"param3":m.param3,"param4":m.param4})
conn.mav.mission_ack_send(conn.target_system, conn.target_component, 0, 0)
state.waypoints = wps
event_bus.waypoints_updated.emit(wps)     # standalone must emit explicitly (MP did it via 37005)
```

### On-connect stream rates (MP did this automatically)
```python
for msg_id, hz in [(M.MAVLINK_MSG_ID_ATTITUDE,10),(M.MAVLINK_MSG_ID_GLOBAL_POSITION_INT,10),
                   (M.MAVLINK_MSG_ID_VFR_HUD,10),(M.MAVLINK_MSG_ID_SYS_STATUS,2),
                   (M.MAVLINK_MSG_ID_GPS_RAW_INT,2)]:
    cmd(M.MAV_CMD_SET_MESSAGE_INTERVAL, msg_id, int(1e6/hz))
# fallback for older firmware: conn.mav.request_data_stream_send(t, tc, M.MAV_DATA_STREAM_ALL, 10, 1)
```

### Threading model (important)
- One **RX thread**: `recv_match` loop, dispatch by type, update an `OwnAircraft` accumulator,
  emit `own_aircraft_updated` throttled to ~10 Hz. Also fills `mission_req_q` / `ack_holder`
  and emits HUD signals (battery/gps/statustext/link).
- **Emitting PyQt signals from the RX thread is fine** — Qt uses a queued connection across
  threads (the existing `UdpListener` already emits from its own thread).
- Simple commands (arm/mode/speed/alt) send directly; guard `conn.mav.*` sends with a `Lock`.
- `read_wp` / `upload_mission` are multi-step → run in a short-lived **worker thread** that
  coordinates with the RX thread via `mission_req_q` (deque) + `ack_holder` (dict). Do NOT block
  the Qt main thread.
- Heartbeat-timeout monitor (e.g. no HEARTBEAT for >3 s) → emit `link_changed(False)`.

---

## 6. IMPLEMENTATION PHASES

> Build incrementally; the app must run after each phase. Add `pymavlink` to
> `anafarta_pyqt_conn/requirements.txt` first.

> **DURUM (2026-06-30):** Faz 0/1/2/3/4/5 KOD OLARAK TAMAM ✅.
> Faz 4 (HUD) bugün tamamlandı — native QPainter PFD, tüm MP JPEG bağımlılığı kalktı.
> Doğrulananlar: tüm dosyalar derleniyor, tüm MAVLink sabit/fonksiyonları
> pymavlink 2.4.49'da mevcut, VehicleLink yaşam döngüsü (start/stop/restart)
> çalışıyor, telemetri çözümleme uçtan uca PASS, HUD import PASS.
> Henüz canlı test edilmedi: komut gönderimi, mission upload/download handshake,
> ve HUD görsel doğrulaması (SITL/uçak ile koşulması gerekiyor).

### ✅ Phase 0 — dependency + `vehicle_link.py` skeleton — DONE
- `requirements.txt`: add `pymavlink`.
- New `vehicle_link.py`: `class VehicleLink(QObject)` with
  `__init__(self, state, event_bus, conn_string, gcs_sysid=255)`, `start()`, `stop()`,
  `close()`, a `_rx_loop()` thread, GCS-heartbeat sender, target sys/comp discovery, and the
  heartbeat-timeout monitor. Expose `connected`/`link_changed(bool)` signal.
- Register in shutdown registry (mirror how `broadcaster`/`listener` are handled in `main.py`).

### ✅ Phase 1 — Telemetry IN (replace 37005) — DONE
- In `vehicle_link.py` RX loop, build `OwnAircraft` from the messages in §5 and call
  `state.set_own_aircraft(own)` + `event_bus.own_aircraft_updated.emit(own)` (exact contract of
  `udp_listener._handle_own_packet`). Throttle emit to ~10 Hz.
- `udp_listener.py`: **remove the own-path** — delete `_handle_own_packet`, the `own_sock`,
  `_open_socket(own_port)` usage, `own_port` handling, and the own branch in `_loop`. **Keep
  `_handle_enemy_packet` and the enemy socket (37004) intact.** Update `rebind_ports` to only
  manage `enemy_port`. (Simplest: make `own_port` optional/ignored.)
- `main.py`: construct `VehicleLink` and `listener` (enemy-only); start both.
- **Verify:** with ArduPlane SITL (`sim_vehicle.py -v ArduPlane --out udp:127.0.0.1:14550`,
  link `udpin:0.0.0.0:14550`), the map aircraft icon, footer, and altitude side widget update.

### ✅ Phase 2 — Commands OUT (replace 38004 commands) — DONE (canlı test bekliyor)
- `VehicleLink.__init__`: `event_bus.mp_command_send.connect(self._on_command)`. Implement
  `_on_command(dict)` per the §2c / §5 mapping for arm/disarm/set_mode/change_speed/change_alt.
- `unified_broadcaster.py`: **remove** `self.event_bus.mp_command_send.connect(...)` (line ~21),
  the `_send_mp_command` method, the `_build_mp_payload` method, and the `mp_out` send inside
  `_broadcast_once` (lines ~182-184 + the debug text referencing MP). **Keep** `_build_yki_payload`,
  the YKI `sendto` (37003 + optional test), the `qr_saved` hookup, and the 100 ms timer.
- **Verify:** Quick Actions + MAP+ buttons (arm, mode, alt, speed) take effect in SITL
  (watch MAVProxy / `STATUSTEXT`).

### ✅ Phase 3 — Mission (read_wp / go_wp / upload_mission) — DONE (canlı test bekliyor)
- Extend `_on_command` for `read_wp`, `go_wp`, `upload_mission` using the §5 protocols. Run
  `read_wp` and `upload_mission` in a worker thread; coordinate with RX thread via
  `mission_req_q` + `ack_holder` (the `mission/old algo` pattern, already in this folder).
- `read_wp` must `emit waypoints_updated` itself (MP used to bounce it back on 37005).
- **Verify:** MAP+ WRITE uploads (count correct in SITL); READ pulls waypoints onto the map;
  GO WP / LAND set current + AUTO.

### ✅ Phase 4 — Native HUD (replace 37666) — DONE (2026-06-30)
> `hud_widget.py` komple yeniden yazıldı — artık JPEG UDP stream yok, tüm HUD
> `QPainter` ile native çiziliyor. Telemetri `EventBus` sinyallerinden geliyor:
> `own_aircraft_updated`, `link_changed`, `statustext`.

Rewrite `hud_widget.py` as a `QWidget` that paints with `QPainter` (no more JPEG socket):
- ✅ Artificial horizon (roll/pitch from ATTITUDE) + pitch ladder + roll arc.
- ✅ Tapes: airspeed (sol), altitude (sağ), heading (alt).
- ✅ Status block: flight mode + ARMED/DISARMED, battery V/%, GPS fix + sat count.
- ✅ **STATUSTEXT message feed** (severity-colored, scrolling) — son 8 mesaj.
- ✅ **Connection-loss banner:** kırmızı yanıp sönen "BAĞLANTI YOK / NO LINK".
- ✅ GS, climb rate, wind, throttle % göstergeleri horizon alanına overlay.
- ✅ `map_plus_window.py` HUD inşası güncellendi: `HUDWidget(state, event_bus)`.
- ✅ `main.py` known ports'tan `hud_stream_port` ve `own_listen_port` çıkarıldı.

### ✅ Phase 5 — Connection config UI + settings — DONE
- `app_state.py`: add `self.mav_conn_string = "udpin:0.0.0.0:14550"` and
  `self.mav_source_system = 255`; load/save them in `load()`/`save()`. Retire MP keys
  (`mp_out_ip/port`, `own_listen_port`, `hud_stream_port`) — keep reading them harmlessly for
  back-compat but stop using them. **Keep all YKI keys** (37003/37004, `test_*`).
- `config/settings.json`: add `mav_conn_string`, `mav_source_system`; MP keys can stay (ignored).
- `communication_section.py`: replace the "Qt ← MP RX" (own_listen) and "Qt → MP TX" (mp_tx)
  rows with a **MAVLink connection string field + Connect/Disconnect button + sys/comp + link
  status dot**. Keep the YKI TCP row and YKI TX row. Update `_apply_ports`/`apply_state`
  accordingly (emit the conn string instead of `own_listen_port`/`mp_tx_port`).
- `control_window.py`: `CommunicationSection(...)` is constructed at lines 77-82 and
  `_apply_ports` lives at 758-786 — repoint them to `VehicleLink` connect/reconfigure instead of
  `udp_listener.rebind_ports(own_port=…)`. Keep the enemy rebind. The mode-button sync code is
  unrelated and stays.
- `main.py`: instantiate `VehicleLink(state, event_bus, state.mav_conn_string,
  state.mav_source_system)`; register it for shutdown; pass it where the GUI needs to trigger
  connect/disconnect (ControlWindow already receives `listener`; add `vehicle_link` similarly).
- **Verify:** changing the connection string in the UI reconnects; sys/comp + link dot reflect
  reality; settings persist across restart.

---

## 7. FILE-LEVEL CHANGE LIST (all under `anafarta_pyqt_conn/`)

**NEW**
- ✅ `vehicle_link.py` — the entire MAVLink link (RX telemetry, TX commands, mission, HUD signals).

**MODIFY**
- ✅ `requirements.txt` — add `pymavlink`.
- ✅ `udp_listener.py` — remove own-path (37005); keep enemy/HSS (37004).
- ✅ `unified_broadcaster.py` — remove MP command handler + `_build_mp_payload` + mp_out send;
  keep YKI broadcast.
- ⬜ `hud_widget.py` — rewrite as telemetry-driven native HUD (drop 37666 JPEG). **(ERTELENDİ)**
- ✅ `data_types.py` — extend `OwnAircraft` with HUD/telemetry fields (armed/heading/climb/throttle/
  battery_*/gps_fix_type/satellites_visible).
- ✅ `event_bus.py` — add `statustext` and `link_changed` signals (keep all existing).
- ✅ `app_state.py` — add MAVLink conn settings (`mav_conn_string`, `mav_source_system`); MP keys
  kept for back-compat but unused.
- ✅ `config/settings.json` — add `mav_conn_string`, `mav_source_system`.
- ✅ `communication_section.py` — MP-port rows → MAVLink connection controls (conn string + sysid +
  Connect/Disconnect + status dot); YKI rows kept.
- ✅ `control_window.py` — wire VehicleLink (`vehicle_link` constructor param; `_mav_connect`/
  `_mav_disconnect`; `link_changed`→status dot; `_apply_ports` trimmed to enemy+yki).
- ✅ `main.py` — construct/start/register `VehicleLink`; connect `mp_command_send`→`on_command`;
  listener becomes enemy-only.

**DO NOT CHANGE (consume EventBus/AppState — already contract-stable)**
`map_plus_window.py`, `quick_actions_section.py`, `map_window.py`, `map_plus_window.py`,
`mode_manager.py`, `tracking_backend.py`, `cone_math.py`, `geo_math.py`, `mission_params.py`,
`footer_bar.py`, `altitude_side_widget.py`, `map_layers/*`.

**FULLY LOCAL / YKI — ZERO CHANGE**
`video_manager.py`, `video_section.py`, `video_popup.py`, `caching_tile_server.py`, `prefetch.py`,
`yki_tcp_client.py`, `enemy_section.py`, `enemy_list_widget.py`, `hss_control_widget.py`,
`qr_param_section.py`, `qr_param_window.py`, `qr_slider_widget.py`, `script_tabs.py`,
`toggle_section.py`, `virtual_pid_section.py`, `real_pid_section.py`, `servo_sender.py`,
`intikal_tuning_section.py`, `broadcast_section.py`, `comms_center_section.py`, `log_view.py`,
`overlay_buttons.py`, `shutdown.py`, `paths.py`, `theme/`, `udp_port_monitor.py`.

---

## 7b. WAYPOINT GÖSTERİM STRATEJİSİ (link'i yormamak için) ✅
MAVLink telemetrisinde sürekli waypoint akışı YOK (MP eskiden 37005'te gönderiyordu).
Sürekli READ ile indirmek linki yorar. Bu yüzden harita WP'leri **yerel model**den çizilir:
- **WRITE** (`map_plus_window._on_write`): hazırlanan `_prepared_items` hem uçağa yüklenir
  (`upload_mission`) hem de `state.waypoints` + `_last_wps_sent`'e yazılıp `_on_waypoints_updated`
  ile haritaya çizilir → **READ gerekmeden** yazılan mission görünür.
- **QR_MISSION_PLAN değişimi** (YKI'dan, edit modunda DEĞİLken): mevcut
  `_merge_qr_mission_plan` akışı seq 6-10 WP'lerini otomatik replace eder (state.waypoints
  dolu olduğu için çalışır).
- **READ** (`read_wp`): yalnızca isteğe bağlı "uçaktakini doğrula/çek" — tek seferlik, sürekli
  değil. `prepare_mission` çıktısı = `setWaypoints`/upload formatıyla birebir aynı (seq, cmd,
  frame, current, lat, lon, alt, param1-4) olduğu için dönüşüm gerekmez.

## 8. GOTCHAS / NOTES
- **Mode strings** are ArduPlane-specific; use `conn.mode_mapping()` (firmware-reported map),
  not a hardcoded table. For the HEARTBEAT→string direction use `mavutil.mode_string_v10(msg)`.
- **`change_alt`** uses `GLOBAL_RELATIVE_ALT` (frame value 3) exactly as MP did.
- **`read_wp`** must emit `waypoints_updated` itself; there is no 37005 packet to carry it back.
- **`DO_SET_HOME`** after upload uses `items[0]` (home) with p1=0 (use specified lat/lon).
- **Mission upload** must skip retransmitted/old `seq` requests (`seq < expected`) or ArduPlane
  rejects with INVALID_SEQUENCE — see `mission/old algo`.
- **Stream rates:** without `SET_MESSAGE_INTERVAL`/`request_data_stream`, the autopilot may not
  push ATTITUDE/VFR_HUD fast enough; MP requested these implicitly.
- **Link liveness:** today "connected" was implied by 37005 traffic; standalone must watch
  HEARTBEAT and drive the HUD banner + footer status from `link_changed`.
- **Threading:** never run mission up/down on the Qt main thread; guard `conn.mav` sends with a
  lock; emit signals (Qt marshals to main thread automatically).
- **`OwnAircraft.yaw`** is normalized `% 360`; `wind_dir` too — keep that.

---

## 9. END-TO-END VERIFICATION
1. ArduPlane SITL: `sim_vehicle.py -v ArduPlane --out udp:127.0.0.1:14550`; set link
   `udpin:0.0.0.0:14550`, Connect.
2. **Telemetry:** map icon moves; footer/altitude/HUD live; pull link → "NO LINK" + footer red.
3. **Commands:** arm/disarm, mode change, change_alt, change_speed visible in MAVProxy.
4. **Mission:** WRITE → correct count in SITL; READ → waypoints on map; GO WP/LAND → correct
   seq + AUTO.
5. **HUD:** horizon tracks attitude; battery/GPS/EKF/mode/STATUSTEXT shown.
6. **Regression:** YKI enemy/HSS/QR, video, tiles, servo/real-PID, ykiGorev TCP all still work
   (these files were untouched).
7. **Side-by-side:** run original `anafarta_pyqt` + MP next to the standalone build and confirm
   identical telemetry/command behavior.
```
```

> Reference files (read-only, do not edit): `MainV2.cs` (telemetry sender + 37666),
> `GCSViews/AnafartaOverlay.cs` (command → MAVLink contract),
> `anafarta_pyqt_conn/mission/old algo` (proven pymavlink mission upload).
