# Example app packages

Focused starter packages live here as normal installable apps. They use the
same manifest and `setup(app)` entry point as premier apps under `apps/` but
are intentionally minimal examples and are not included in release app bundles.

| Directory | Example |
|---|---|
| `repeater/` | Minimal MeshCore repeater using `app.Repeater(...)` |
| `companion_ble/` | BLE companion using `app.Companion(..., ble=True)` |
| `companion_tcp/` | TCP companion on port `5000` using shared WiFi settings |
| `python_cli/` | Admin-only persistent MicroPython eval/exec CLI command |

Copy one to a new directory, edit `app.json` and `main.py`, then package it:

```bash
cp -r examples/repeater my_repeater
tools/package_app.py my_repeater
```

See [apps/README.md](../apps/README.md) for the manifest, `AppContext`,
packaging and shared service conventions. `python_cli` demonstrates arbitrary
code execution over an admin companion CLI; only enable it on trusted networks.
