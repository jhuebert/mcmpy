# Example apps

These are ordinary MicroPython modules. On a device, put them in `/apps` and
import them from `main.py` before calling `mcmpy.run()`. Each one is small
enough to copy and modify.

| App | Shows | Notes |
|---|---|---|
| `filter_demo.py` | synchronous gate + `Config` + command | drop weak packets before forwarding |
| `bot.py` | RX handler + `mesh.reply` + config | raw-custom payloads; group-text crypto is roadmap |
| `scheduler_demo.py` | `@mesh.every` core timer + config | heartbeat raw packet |
| `mqtt_bridge.py` | HA discovery + MQTT event publishing skeleton | attach an `umqtt` client from `main.py` |
| `companion_tcp.py` | MeshCore companion binary protocol over TCP | off by default; enable with `set companion.enabled true`; admin gates CLI extension |

Example `main.py` on a connected ESP32 image:

```python
import mcmpy as mesh
import apps.filter_demo
import apps.bot
import apps.mqtt_bridge

mesh.add_channel("home", psk=b"replace-me")
mesh.run()
```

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
