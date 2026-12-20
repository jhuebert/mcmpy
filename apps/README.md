# Example apps

These are ordinary MicroPython modules. The primary way to build a node is
the node API in [docs/examples.md](../docs/examples.md); the modules here are
the classic `Supervisor`/active-`Runtime` app style (loaded by
`mcmpy.supervisor` and using `Config` handles via `.get()`).

The simple node API handles companion networking behind the scenes:
`Companion(cfg, port=5000, ble=True)` starts TCP/BLE automatically (defaults
are `port=None, ble=False`), and `net.configure(...)` brings up WiFi STA/AP at
boot. The companion apps below are legacy app-style equivalents and are not
needed for normal nodes.

| App | Shows | Notes |
|---|---|---|
| `filter_demo.py` | synchronous gate + `Config` + command | drop weak packets before forwarding |
| `bot.py` | RX handler + `mesh.reply` + config | raw-custom payloads; group-text crypto is roadmap |
| `scheduler_demo.py` | `@mesh.every` core timer + config | heartbeat raw packet |
| `mqtt_bridge.py` | HA discovery + MQTT event publishing skeleton | attach an `umqtt` client from `main.py` |
| `companion_tcp.py` | MeshCore companion binary protocol over TCP | off by default; enable with `set companion.enabled true`; admin gates CLI extension; optional TLS/ACL/idle-timeout; one companion connection total (TCP xor BLE) |
| `companion_ble.py` | MeshCore companion binary protocol over BLE (NUS service) | off by default; enable with `set ble.enabled true`; requires `ubluetooth`/connected image; dormant while a TCP companion is connected |
| `webrepl.py` | stock MicroPython WebREPL (ESP32 connected image) | off by default; set `webrepl.password` then enable; full Python access over network |

Example `main.py` using the node API (see docs/examples.md for the full
battery/filter/bot/observer/HA/web examples):

```python
import mcmpy as mesh
from mcmpy import radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)
cfg = mesh.RepeaterConfig("rpt")
rpt = mesh.Repeater(cfg)
if cfg.is_empty():
    rpt.name("repeater")
    rpt.add_channel("#test")
mesh.run_with_repl()
```

The classic `apps/*.py` modules can still be loaded through
`mcmpy.supervisor.Supervisor`, which executes them inside an active
`Runtime` context so module-level `@mesh.*` decorators/configs attach to that
runtime.

Configuration is exposed automatically over the CLI/companion command bridge:

```text
> apps
filter.min_snr = -12.0 (float)
mqtt.topic = meshcore/events (str)
> set mqtt.topic home/mesh
ok mqtt.topic = home/mesh
> get mqtt.topic
home/mesh
> mqtt
detached
```

In the CPython simulator, import an app inside the node's runtime context so
its decorators and `Config` attach to that node:

```python
import importlib, sys
from mcmpy.sim import VirtualMesh

sim = VirtualMesh()
node = sim.add_node("node1")
with node:
    sys.modules.pop("apps.bot", None)
    import apps.bot
```
