# Shared web UI foundation

Installed apps and manager mode build their browser UI on a common set of CSS
tokens, components, icons and JavaScript helpers. Manager mode is treated as a
special app and uses the same shared CSS, topbar helper and JS flows as
installed apps. The foundation remains optional for third-party apps: apps
that link its assets keep their own routes, data, layouts and auth behaviour,
and may use only the pieces that help them. The built-in apps and manager are
the reference consumers of the shared topbar and profile menu.

Firmware builds freeze `webui/` into `_webui_assets`. `web.WebApp` and manager
mode serve the same files:

| Asset | Purpose |
|---|---|
| `/mcmpy-ui.css` | Tokens, themes, opt-in base styles, layout primitives and components |
| `/mcmpy-ui.js` | Optional browser helpers under `window.McmpyUI` |
| `/mcmpy-icons.svg` | Small generic icon sprite used by `McmpyUI.icon` |

The assets are fully offline. They contain no web fonts, external URLs, build
step or framework. Default typography uses native system sans and monospace
stacks.

## Opting in

```html
<html lang="en" data-mc-theme="light">
<head>
  <script src="/mcmpy-ui.js"></script>
  <script>McmpyUI.themeControl.init();</script>
  <link rel="stylesheet" href="/mcmpy-ui.css">
  <link rel="stylesheet" href="/style.css">
</head>
<body class="mc-app">
```

- `mc-app` opts into base typography, form control styling, focus rings and
  hidden handling. Loading the stylesheet without it only defines tokens and
  component classes.
- CSS names use the `mc-` prefix, including custom properties (`--mc-*`),
  classes (`mc-*`) and data attributes (`data-mc-*`). They can coexist with
  app and third-party CSS.
- `McmpyUI.themeControl.init()` resolves `system`, `light` or `dark`, stores
  the preference locally, updates `data-mc-theme` and updates theme cycle
  buttons. Apps that do not want the shared theme can set `data-mc-theme`
  themselves and skip `init`.
- App CSS loaded after the shared stylesheet can override components. Prefer
  overriding tokens or adding a local modifier class.

## Tokens and themes

All shared components read custom properties from `:root`. Override them
globally or inside a container.

| Group | Tokens |
|---|---|
| Fonts | `--mc-font-sans`, `--mc-font-mono` |
| Surfaces | `--mc-bg`, `--mc-sidebar`, `--mc-surface`, `--mc-surface-2`, `--mc-surface-3`, `--mc-surface-raised`, `--mc-input` |
| Text and lines | `--mc-ink`, `--mc-ink-2`, `--mc-ink-3`, `--mc-line`, `--mc-line-strong`, `--mc-selection` |
| Emphasis | `--mc-signal`, `--mc-signal-hover`, `--mc-signal-soft`, `--mc-signal-softer`, `--mc-signal-ink`, `--mc-signal-text` |
| Status | `--mc-ok`, `--mc-ok-soft`, `--mc-warn`, `--mc-warn-soft`, `--mc-danger`, `--mc-danger-soft`, `--mc-info`, `--mc-info-soft` |
| Shape and layout | `--mc-radius-sm`, `--mc-radius`, `--mc-radius-lg`, `--mc-radius-xl`, `--mc-topbar-h`, `--mc-sidebar-w`, `--mc-mobile-nav-h`, `--mc-control-h` |
| Data and media | `--mc-shadow`, `--mc-dialog-backdrop`, `--mc-chart-rx`, `--mc-chart-tx`, `--mc-avatar-1` to `--mc-avatar-5` |

`:root[data-mc-theme="dark"]` supplies the dark values. Theme preference is
stored per browser origin under `mcmpy:webui:theme`. Core text, status, button
and solid-fill pairs meet WCAG AA contrast in both themes.

Custom brand fonts are still possible. Self-host the font in the app, declare
its `@font-face` in app CSS and set `--mc-font-sans` or `--mc-font-mono`.

## Base primitives

Inside `mc-app`:

- Headings, paragraphs, links, buttons, form controls and selection inherit
  the token palette and system fonts.
- `hidden` works on elements that also have a component `display` rule.
- `.mc-muted`, `.mc-subtle`, `.mc-mono`, `.mc-eyebrow`, `.mc-nowrap`,
  `.mc-sr-only`, `.mc-hidden` cover common text and visibility needs.
- `.mc-icon` sizes inline sprite symbols. `[data-icon]` containers used by
  older icon helpers are sized as 17 pixel icons.
- `.mc-stack`, `.mc-row`, `.mc-grid-2`, `.mc-grid-3`, `.mc-grid-auto` and
  `.mc-tabs` / `.mc-tab` provide simple layout and navigation primitives.

## Components

| Area | Classes |
|---|---|
| Brand and boot | `.mc-brand-mark`, `.mc-topbar-mark`, `.mc-boot-mark`, `.mc-boot-screen` |
| Sign in | `.mc-login-screen`, `.mc-login-frame`, `.mc-login-brand`, `.mc-login-copy`, `.mc-login-form`, `.mc-login-foot`, `.mc-login-decoration`, `.mc-horizon-line`, `.mc-login-note` |
| App shell | `.mc-shell`, `.mc-sidebar`, `.mc-brand`, `.mc-nav`, `.mc-nav-item`, `.mc-nav-icon`, `.mc-nav-badge`, `.mc-sidebar-foot`, `.mc-workspace`, `.mc-topbar`, `.mc-topbar-left`, `.mc-topbar-mark`, `.mc-topbar-crumb`, `.mc-topbar-actions`, `.mc-mobile-nav`, `.mc-mobile-nav-item` |
| Topbar and profile | `.mc-theme-cycle`, `.mc-account`, `.mc-profile`, `.mc-profile-dot`, `.mc-menu-panel`, `.mc-menu-item`, `.mc-menu-item-warn` |
| Page and panels | `.mc-view`, `.mc-page-head`, `.mc-page-actions`, `.mc-section-head`, `.mc-panel`, `.mc-panel-head`, `.mc-panel-title`, `.mc-panel-sub`, `.mc-panel-body`, `.mc-panel-foot` |
| Buttons | `.mc-btn` with `.mc-btn-primary`, `.mc-btn-secondary`, `.mc-btn-ghost`, `.mc-btn-soft`, `.mc-btn-ink`, `.mc-btn-danger`, `.mc-btn-solid`, `.mc-btn-sm`, `.mc-btn-lg`, `.mc-btn-icon`, `.mc-btn-wide`; `.mc-icon-btn`, `.mc-link-btn` |
| Forms | `.mc-field`, `.mc-field-label`, `.mc-hint`, `.mc-field-help`, `.mc-field-error`, `.mc-form-error`, `.mc-form-grid`, `.mc-cols-3`, `.mc-cols-4`, `.mc-span-2`, `.mc-span-3`, `.mc-span-all`, `.mc-input-group`, `.mc-input-with-action`, `.mc-input-action`, `.mc-check`, `.mc-switch-field`, `.mc-switch`, `.mc-switch-copy`, `.mc-form-actions` |
| Data | `.mc-divider`, `.mc-badge` with `.mc-badge-ok`, `.mc-badge-warn`, `.mc-badge-pending`, `.mc-badge-danger`, `.mc-badge-info`, `.mc-badge-signal`, `.mc-badge-mono`; `.mc-banner`, `.mc-empty-state`, `.mc-data-list`, `.mc-copy-row`, `.mc-tag-row`, `.mc-meter`, `.mc-progress-line`, `.mc-stat-band`, `.mc-stat-card`, `.mc-stat-value`, `.mc-stat-note`, `.mc-table-wrap`, `.mc-table`, `.mc-avatar` |
| Overlays | `dialog.mc-dialog`, `.mc-dialog-form`, `.mc-dialog-head`, `.mc-dialog-body`, `.mc-dialog-foot`, `.mc-dialog-copy`, `.mc-confirm-points`, `.mc-reboot-overlay`, `.mc-reboot-card`, `.mc-toast-stack`, `.mc-toast` |

Component example:

```html
<section class="mc-panel">
  <div class="mc-panel-head">
    <div>
      <h2 class="mc-panel-title">Radio</h2>
      <p class="mc-panel-sub">Short explanation</p>
    </div>
    <span class="mc-badge mc-badge-ok">Ready</span>
  </div>
  <label class="mc-field">
    <span>Frequency (MHz)</span>
    <input id="frequency" type="number" step="0.001" value="869.618">
    <small class="mc-hint">Regional band setting</small>
  </label>
  <div class="mc-form-actions">
    <button type="button" class="mc-btn mc-btn-ghost">Cancel</button>
    <button type="submit" class="mc-btn mc-btn-primary">Save</button>
  </div>
</section>
```

Use `mc-form-grid` for multi-column forms. At narrow widths it collapses to
one column. Dialogs become bottom sheets below 640 pixels.

## JavaScript helpers

All helpers are explicit. Loading the script installs no timers, theme
handling or document listeners until the matching method is called.

| Member | Purpose |
|---|---|
| `configure(options)` | Override `sessionPath`, `managerPath`, `rebootPath`, `iconsPath`, `managerPort` and `managerRedirectMs` |
| `request(path, options)` / `api` | Fetch wrapper for JSON, text or blob responses; supports `method`, `body`, `headers`, `signal`, `timeout`, `allowUnauthorized`, `onUnauthorized`, `raw` and `responseType` |
| `session()`, `login(password)`, `logout()` | Shared session endpoints with configurable path and 401 handling |
| `managerMode()`, `reboot()` | Standard lifecycle requests |
| `setUnauthorizedHandler(fn)` | Optional callback for authenticated requests that return 401 |
| `auth.*` | Namespace for the same session and configuration helpers |
| `themeControl.init()`, `.apply(pref)`, `.get()`, `.onChange(fn)` | Theme management and cycle button updates |
| `topbar(options)` | Render the optional standard topbar, theme cycle button and profile menu; returns controller methods |
| `icon(name, options)` | Return an inline SVG referencing `/mcmpy-icons.svg` |
| `toast(message, kind, options)` | Create a toast in a shared stack; kinds are `error`, `ok` or empty |
| `copy(value, options)` | Clipboard copy with fallback and optional toast |
| `openDialog(target)`, `closeDialog(target, value)`, `confirm(options)` | Native dialog helpers |
| `poll(fn, intervalMs, options)` | Non-overlapping polling with visibility pause, backoff, `run()` and `stop()` |
| `enhance()` | Install delegated handlers for menus, copy buttons and dialog open/close attributes |
| `format.*` | `bytes`, `number`, `duration`, `relativeTime`, `dateTime` |
| `esc(value)` | HTML escaping |

Request errors carry `status`, `doc` and, for authenticated 401 responses,
`unauthorized`. A request timeout sets `timeout`.

### Declarative attributes

Call `McmpyUI.enhance()` once after the DOM is ready when using these:

```html
<button type="button" data-mc-copy="meshcore" data-mc-copy-label="Name copied">
  Copy
</button>
<button type="button" data-mc-dialog-open="detailsDialog">Details</button>
<dialog id="detailsDialog" class="mc-dialog">
  <form class="mc-dialog-form" method="dialog">
    <div class="mc-dialog-head"><h2>Details</h2></div>
    <div class="mc-dialog-body">Anything here</div>
    <div class="mc-dialog-foot">
      <button class="mc-btn mc-btn-primary" data-mc-dialog-close>Close</button>
    </div>
  </form>
</dialog>
```

### Shared topbar

The standard topbar is rendered by `McmpyUI.topbar`. Apps opt in by adding a
mount element and calling it once:

```html
<header id="mcTopbar"></header>
<script>
  McmpyUI.topbar({
    mount: "#mcTopbar",
    appName: "My App"
  });
</script>
```

The topbar has only the app mark and name on the left and two controls on the
right: a single theme cycle button (`system -> light -> dark -> system`) and a
profile menu. The profile menu contains `Restart station`, `Return to manager`
and `Sign out`. Manager mode calls the same helper with `showManager: false`,
so its profile menu has Restart station and Sign out only.

Options:

| Option | Purpose |
|---|---|
| `mount`, `appName` | Target element or selector, and the app name shown on the left |
| `showTheme`, `showProfile` | Hide the theme cycle button or profile menu if an app needs a custom layout |
| `showRestart`, `showManager`, `showSignOut` | Select which profile menu items are available |
| `restartLabel`, `managerLabel`, `signOutLabel` | Override profile item labels |
| `onRestart`, `onSignOut`, `onManager` | Optional app handlers replacing the shared action flow |
| `restartMessage`, `restartPoints` | Confirmation text or a function returning bullet points for restart |
| `managerRedirectMs`, `managerPort` | Delay and manager port used after `Return to manager`; defaults are 7000 ms and port 80 |

Without callback overrides, the helper confirms and performs station restart
with the shared overlay and reconnect polling, confirms and calls manager mode
then redirects to the manager once the reboot window passes, and signs out or
reloads for sign-out.

The returned controller exposes `setSignOutVisible(bool)`,
`setRestartNeeded(bool)`, `restart()`, `manager()` and `close()`. Built-in apps
use `setSignOutVisible` to match auth state and `setRestartNeeded` to mark the
profile button and Restart item when saved changes need a reboot. Manager mode
uses the same helper and shared CSS as apps.

### Polling

```javascript
var task = McmpyUI.poll(loadState, 2500, {
  immediate: true,
  pauseHidden: true,
  onError: function (error) { /* optional */ }
});
// Later:
task.stop();
```

Polling waits for each call to finish before scheduling the next one, pauses
while the tab is hidden and backs off after failures.

### Icons

The shared sprite contains generic actions only: close, copy, check, menu,
search, sun, moon, system, user, exit, sliders, plus, minus, chevrons,
refresh, lock, unlock, power, info, alert, external, logout, eye and eye-off.
Use it directly:

```html
<svg class="mc-icon" aria-hidden="true">
  <use href="/mcmpy-icons.svg#mc-close"></use>
</svg>
```

Domain icons such as radio, packet, chart, file and room symbols stay in the
app that owns them.

## Topbar and action conventions

- Every built-in app and manager uses the shared topbar helper: app mark and
  name on the left, theme cycle button and profile menu on the right. Keep
  context controls and status in page content instead of topbar chips or
  connection indicators.
- The profile menu is the single home for Restart station, Return to manager
  (apps only) and Sign out when auth is enabled. Returning to manager redirects
  to the manager UI automatically after the reboot window.
- Use icon plus text for top-level, primary, form submit, infrequent or
  ambiguous actions. Use icon-only buttons with `aria-label` and `title` for
  repeated card and row actions and for common toolbar utilities. Bordered card
  actions use `.mc-btn.mc-btn-sm.mc-btn-icon` with semantic variants; dense row
  utilities use `.mc-icon-btn`.
- Manager mode is a special app: keep its layout, files, editor, firmware and
  hardware screens in `manager/`, but use the same shared CSS, topbar helper,
  theme behavior, session client and action flows as installed apps.

## Manager mode

Manager links the same assets and icons, uses the same tokens, topbar helper,
theme behavior and session client as installed apps, including the same
profile menu with `Return to manager` omitted. Manager-specific layout, files,
editor, firmware and hardware screens stay in `manager/` and build on the
shared foundation. Manager mode serves the shared asset routes itself, using
the frozen copies from `_webui_assets`.

## Extending the foundation

- Add a shared component when at least two consumers need the same
  domain-neutral behaviour and it can be expressed with tokens.
- Keep app-specific visuals in app CSS with local classes and shared tokens.
- Add helpers as explicit methods without automatic page side effects.
- Keep assets offline. `tools/build_webui_assets.py` rejects external CDN
  markers when generating the frozen module.
