# Shared web UI foundation

Installed apps, manager mode and the built-in launcher build their browser UI
on a common set of CSS tokens, components, icons and JavaScript helpers.
Manager mode and the launcher are treated as special core surfaces and use the
same shared CSS, navigation, topbar, auth flow, dialog handling and JS flows as
installed apps. The foundation remains optional for third-party apps: apps
that link its assets keep their own routes, data and layouts, and may use only
the pieces that help them. The built-in apps, manager and launcher are the
reference consumers of the shared navigation, topbar, profile menu and auth
flow.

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
| Sign in | `.mc-login-screen`, `.mc-login-frame`, `.mc-login-brand`, `.mc-login-copy`, `.mc-login-form`, `.mc-login-foot`, `.mc-login-decoration`, `.mc-horizon-line`, `.mc-login-note`, `.mc-login-custom`, `.mc-login-single` |
| App shell | `.mc-shell`, `.mc-sidebar`, `.mc-brand`, `.mc-nav`, `.mc-nav-item`, `.mc-nav-icon`, `.mc-nav-badge`, `.mc-nav-rule`, `.mc-sidebar-foot`, `.mc-workspace`, `.mc-topbar`, `.mc-topbar-left`, `.mc-topbar-mark`, `.mc-topbar-crumb`, `.mc-topbar-actions` |
| Navigation | Single `.mc-sidebar` renders as the full sidebar, tablet icon rail and mobile bottom navigation. Items accept `data-nav`, badges, optional icons and separators. The footer slot is hidden on compact and mobile layouts. |
| Topbar and profile | `.mc-theme-cycle`, `.mc-account`, `.mc-profile`, `.mc-profile-dot`, `.mc-menu-panel`, `.mc-menu-item`, `.mc-menu-item-warn` |
| Page and panels | `.mc-view`, `.mc-page-head`, `.mc-page-actions`, `.mc-section-head`, `.mc-panel`, `.mc-panel-head`, `.mc-panel-title`, `.mc-panel-sub`, `.mc-panel-body`, `.mc-panel-foot`, `.mc-toolbar`, `.mc-toolbar-group`, `.mc-toolbar-search`, `.mc-toolbar-select`, `.mc-toolbar-spacer`, `.mc-toolbar-note`, `.mc-status-row`. `.mc-panel-body` is a vertical stack with a 12px gap between direct children, so cards, data lists and notes do not touch. |
| Buttons | `.mc-btn` with `.mc-btn-primary`, `.mc-btn-secondary`, `.mc-btn-ghost`, `.mc-btn-soft`, `.mc-btn-ink`, `.mc-btn-danger`, `.mc-btn-solid`, `.mc-btn-sm`, `.mc-btn-lg`, `.mc-btn-icon`, `.mc-btn-wide`; `.mc-icon-btn`, `.mc-link-btn` |
| Forms | `.mc-field`, `.mc-field-label`, `.mc-hint`, `.mc-field-help`, `.mc-field-error`, `.mc-form-error`, `.mc-form-grid`, `.mc-cols-3`, `.mc-cols-4`, `.mc-span-2`, `.mc-span-3`, `.mc-span-all`, `.mc-input-group`, `.mc-input-with-action`, `.mc-input-action`, `.mc-check`, `.mc-switch-field`, `.mc-switch`, `.mc-switch-copy`, `.mc-form-actions` |
| Data | `.mc-divider`, `.mc-badge` with `.mc-badge-ok`, `.mc-badge-warn`, `.mc-badge-pending`, `.mc-badge-danger`, `.mc-badge-info`, `.mc-badge-signal`, `.mc-badge-mono`; `.mc-banner`, `.mc-empty-state` with `.compact` and `.inline`, `.mc-data-list`, `.mc-copy-row`, `.mc-tag-row`, `.mc-meter` with `.ok`, `.warn`, `.danger`, `.info`; `.mc-progress-line`, `.mc-stat-band`, `.mc-stat-card`, `.mc-stat-value`, `.mc-stat-note`, `.mc-table-wrap`, `.mc-table`, `.mc-avatar` |
| Actions and state | `.mc-save-bar`, `.mc-save-copy`, `.mc-save-count`, `.mc-save-note`, `.mc-save-actions`; `.mc-restart-notice`, `.mc-restart-copy`, `.mc-restart-actions` |
| Overlays | `dialog.mc-dialog`, `.mc-dialog-form`, `.mc-dialog-head`, `.mc-dialog-body`, `.mc-dialog-foot`, `.mc-dialog-copy`, `.mc-confirm-points`, `.mc-dialog-busy`, `.mc-reboot-overlay`, `.mc-reboot-card`, `.mc-toast-stack`, `.mc-toast` |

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
| `configure(options)` | Override `sessionPath`, `managerPath`, `rebootPath`, `iconsPath`, `managerPort`, `launcherPort` and `managerRedirectMs` |
| `request(path, options)` / `api` | Fetch wrapper for JSON, text or blob responses; supports `method`, `body`, `headers`, `signal`, `timeout`, `allowUnauthorized`, `onUnauthorized`, `raw` and `responseType` |
| `session()`, `login(password)`, `logout()` | Shared session endpoints with configurable path and 401 handling |
| `managerMode()`, `reboot()`, `launcherUrl(options)` | Standard lifecycle requests and launcher URL helper |
| `setUnauthorizedHandler(fn)` | Optional callback for authenticated requests that return 401 |
| `auth.*` | Namespace for the same session and configuration helpers |
| `themeControl.init()`, `.apply(pref)`, `.get()`, `.onChange(fn)` | Theme management and cycle button updates |
| `topbar(options)` | Render the optional standard topbar, theme cycle button and profile menu; returns controller methods |
| `nav(options)` | Render the responsive sidebar and bottom navigation with brand, items, badges, separators and footer slot; returns controller methods |
| `authScreen(options)` | Render only the shared sign-in screen for apps that manage auth themselves |
| `authFlow(options)` | Own startup, preflight, session, login, sign-out, 401 expiry, boot/error states, custom setup state and dialog cleanup |
| `dialog(options)`, `confirm(options)` | Shared promise-based native dialog for custom content, buttons, validation and form submission, plus confirmation wrapper |
| `openDialog(target)`, `closeDialog(target, value)`, `closeAllDialogs(value)` | Helpers for static native dialog markup and active dialog cleanup |
| `restartNotice(options)` | Shared restart-required notice below the topbar with Later and Restart actions and topbar indicator sync |
| `saveBar(options)`, `unsaved(options)` | Shared save bar renderer and dirty-state guard with `beforeunload` and leave confirmation |
| `showOverlay(eyebrow, title, message)`, `hideOverlay()` | Shared blocking reboot/status overlay |
| `icon(name, options)` | Return an inline SVG referencing `/mcmpy-icons.svg` |
| `toast(message, kind, options)` | Create a toast in a shared stack; kinds are `error`, `ok` or empty |
| `copy(value, options)` | Clipboard copy with fallback and optional toast |
| `poll(fn, intervalMs, options)` | Non-overlapping polling with visibility pause, backoff, `run()` and `stop()` |
| `enhance()` | Install delegated handlers for menus, copy buttons and dialog open/close attributes |
| `format.*` | `bytes`, `number`, `duration`, `uptime`, `relativeTime`, `dateTime`, `date`, `shortDateTime`, `time` |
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
profile menu. The profile menu contains `Open launcher`, `Restart station`,
`Return to manager` and `Sign out`. Manager mode passes `showLauncher: false`
and `showManager: false`, so its profile menu has Restart station and Sign out
only. The launcher passes `showLauncher: false`, so its profile menu has
Restart station, Return to manager and Sign out.

Options:

| Option | Purpose |
|---|---|
| `mount`, `appName` | Target element or selector, and the app name shown on the left |
| `showTheme`, `showProfile` | Hide the theme cycle button or profile menu if an app needs a custom layout |
| `showLauncher`, `showRestart`, `showManager`, `showSignOut` | Select which profile menu items are available (`showLauncher` defaults on for apps) |
| `launcherLabel`, `restartLabel`, `managerLabel`, `signOutLabel` | Override profile item labels |
| `onLauncher`, `onRestart`, `onSignOut`, `onManager` | Optional app handlers replacing the shared action flow |
| `restartMessage`, `restartPoints` | Confirmation text or a function returning bullet points for restart |
| `managerRedirectMs`, `managerPort` | Delay and manager port used after `Return to manager`; defaults are 7000 ms and port 80 |
| `launcherPort` | Launcher port used by `Open launcher`; default 80 |

Without callback overrides, the helper confirms and performs station restart
with the shared overlay and reconnect polling, confirms and calls manager mode
then redirects to the manager once the reboot window passes, and signs out or
reloads for sign-out.

The returned controller exposes `setSignOutVisible(bool)`,
`setRestartNeeded(bool)`, `launcher()`, `restart()`, `manager()` and `close()`.
Built-in apps use `setSignOutVisible` to match auth state and
`setRestartNeeded` to mark the profile button and Restart item when saved
changes need a reboot. Manager mode and the launcher use the same helper and
shared CSS as apps.

### Shared navigation

`McmpyUI.nav` renders one `.mc-sidebar` element that CSS turns into the full
sidebar on desktop, the compact icon rail on tablet and the bottom navigation
on mobile. Apps mount it with an empty element:

```html
<div id="app" class="mc-shell">
  <aside id="mcNav"></aside>
  <div class="mc-workspace">
    <header id="mcTopbar"></header>
    <main id="view" class="mc-view"></main>
  </div>
</div>
```

```javascript
var nav = McmpyUI.nav({
  mount: "#mcNav",
  brand: { app: "My App", subtitle: "Local console", href: "#/home" },
  label: "Primary navigation",
  items: [
    { id: "home", label: "Home", href: "#/home", icon: "home" },
    { id: "items", label: "Items", href: "#/items", badge: "0", badgeMuted: true },
    { rule: true },
    { id: "settings", label: "Settings", href: "#/settings" }
  ],
  onSelect: function (item, event) { /* optional link guard */ },
  footer: function (element) { /* optional custom footer */ }
});
nav.setActive("home");
nav.setBadge("items", 4, { muted: true });
```

Items with `href` render links; items without one render buttons and call
`onSelect` or the item's `onSelect`. Icons can be shared sprite names, inline
markup or a function returning markup, or omitted. Badges update through
`setBadge(id, value, { muted, hidden })`. `setActive(id)` updates classes and
`aria-current`. Rules render separators on desktop and are hidden on mobile.
Items marked `mobile: false` stay out of the bottom navigation, and overflow
scrolls instead of crushing labels. `footer` accepts HTML, a DOM node or a
callback; custom footers are intended for the full sidebar and stay hidden on
compact and mobile layouts. The component adds `.mc-has-nav` to the body and
`data-mc-nav` to the shell so shared padding, toast and save-bar offsets apply
only when navigation is present. Apps without navigation, such as Stats, use
the shell and workspace without it. The controller also exposes `element`,
`footerElement` and `setFooter(content)`.

### Shared auth flow

`McmpyUI.authFlow` owns the common authentication lifecycle. Apps opt in and
call `start()` once:

```javascript
var auth = McmpyUI.authFlow({
  app: "#app",
  boot: { text: "Connecting to station" },
  login: {
    brand: { app: "My App" },
    eyebrow: "Protected station",
    title: "Sign in to continue",
    description: "Enter the shared web password.",
    note: { label: "MY APP", text: "Served entirely by the device." }
  },
  preflight: async function (flow) { /* optional gate */ },
  onEnter: async function (session) { await loadState(); startTimers(); },
  onLeave: function (reason) { stopTimers(); clearState(); },
  onSession: function (session) { topbar.setSignOutVisible(!!(session && session.auth_required)); }
});
auth.start();
```

The flow renders the shared boot, error and login screens and owns session
checks, password validation, reveal toggle, busy state, error display, login,
sign-out, session-expiry handling and dialog cleanup. On entry it calls
`onEnter(session)` and reveals `app`; on sign-out or a 401 it calls
`onLeave(reason)` and hides the app. Apps stop timers, streams and views in
`onLeave` and keep polling setup in `onEnter`. `preflight(flow)` can return
`false` after calling `flow.showCustom(...)` for a custom pre-auth screen;
manager first-run setup uses this to render its password form in the same auth
layout. The flow sets the shared 401 handler, so app request wrappers do not
add `onUnauthorized` login handling. Controller methods are `start()`,
`retry()`, `signOut()`, `showLogin(message)`, `showCustom(options)`,
`isAuthenticated()`, `expire()` and `session()`. `authScreen(options)` exposes
the same sign-in screen alone for apps that keep their own lifecycle.

### Shared dialogs

`McmpyUI.dialog(options)` creates a native `<dialog class="mc-dialog">` and
returns a promise for the chosen value. `McmpyUI.confirm(options)` is the
standard confirmation wrapper. Static dialogs can still use the shared markup
and `openDialog`/`closeDialog` or `data-mc-dialog-open`/`data-mc-dialog-close`.

Common options are `eyebrow`, `title`, `subtitle`, `message`, `points`, `body`
(HTML, a DOM node or a function), `buttons` (`label`, `value`, `variant`,
`validate`, `dismiss`, `submit`), `onSubmit(form, context, event)`,
`onMount(dialog, close, context)`, `dismissValue`, `dismissible`, `showClose`
and `submitLabel`/`cancelLabel`. Form dialogs support async submission, busy
locking, validation errors returned as strings, thrown errors and custom
buttons. Dialogs dismiss on Escape, backdrop click or the close control when
allowed, focus the first field or primary action, restore focus and register
with `closeAllDialogs`, which the auth flow calls when the session ends.
Manager modal code uses this helper through a small adapter; apps use it
directly and keep only app-specific dialog content.

### Restart notice and unsaved changes

`McmpyUI.restartNotice({ topbar, onRestart })` renders the shared restart banner
below the topbar, with notes, Later and Restart actions. `show(notes, force)`,
`setNeeded(needed, notes)`, `dismiss()` and `hide()` update it; it synchronises
the topbar restart indicator when a topbar controller is supplied. Later hides
the banner while the profile dot remains the compact reminder.

`McmpyUI.saveBar(options)` renders the shared sticky save bar and exposes
`show()`, `hide()`, `setCount(value)` and `setNote(title, detail)`.
`McmpyUI.unsaved({ onChange, title, message, confirmLabel, cancelLabel })`
tracks dirty state, updates save bars through `onChange`, installs the
`beforeunload` guard and offers `confirmLeave(overrides)` using the shared
dialog. Callers decide when a draft is dirty and still own their save logic.
Restart and sign-out stay immediate; the guard covers in-app navigation and
browser unload.

### Page formatting helpers

Shared formatting classes cover toolbars (`mc-toolbar` and its groups, search
and select modifiers), status rows (`mc-status-row` with `mc-badge`), banners
(`mc-banner` with `mc-banner-warn`, `mc-banner-info`, `mc-banner-danger`),
empty states (`mc-empty-state` with `compact` and `inline`), panels, data lists
and meters. `McmpyUI.format` provides `bytes(value, { units, digits, signed })`,
`number`, `duration`, `uptime`, `relativeTime(epoch, nowSeconds)`, `dateTime`,
`date`, `shortDateTime(epoch, { year, seconds })` and `time(epoch, { seconds })`.
Domain-specific formatters stay in the app.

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

- Every built-in app and manager uses the shared nav and topbar helpers. The
  single nav element provides the sidebar, tablet rail and mobile bottom bar;
  custom footer content stays in the sidebar footer slot. The topbar shows only
  the app mark and name on the left and the theme cycle button plus profile menu
  on the right. Keep context controls and status in page content instead of
  topbar chips or connection indicators.
- Every built-in app and manager uses the shared auth flow for login, sign-out,
  session expiry and boot/error states, and the shared dialog helpers for
  modals and confirmations. Do not add private login, logout, 401 or
  modal/backdrop implementations.
- Restart-required changes use the shared restart notice and restart flow;
  unsaved app drafts use the shared save bar, dirty-state guard and leave
  confirmation.
- The profile menu is the single home for Open launcher (apps only), Restart
  station, Return to manager (apps and launcher) and Sign out when auth is
  enabled. Returning to manager redirects to the manager UI automatically
  after the reboot window.
- Use icon plus text for top-level, primary, form submit, infrequent or
  ambiguous actions. Use icon-only buttons with `aria-label` and `title` for
  repeated card and row actions and for common toolbar utilities. Bordered card
  actions use `.mc-btn.mc-btn-sm.mc-btn-icon` with semantic variants; dense row
  utilities use `.mc-icon-btn`.
- Manager mode and the launcher are special core surfaces: keep their
  page-specific layouts in `manager/` and `launcher/`, but use the same shared
  CSS, navigation, topbar, auth flow, dialog handling, restart notice, unsaved
  guard and action flows as installed apps.

## Manager mode

Manager links the same assets and icons, uses the same tokens, navigation,
topbar, auth flow, dialog handling, restart notice and session client as
installed apps, including the same profile menu with `Open launcher` and
`Return to manager` omitted. Its storage, heap and version footer is a custom
nav footer slot. Manager-specific layout, files, editor, firmware and hardware
screens stay in `manager/` and build on the shared foundation. Manager mode
serves the shared asset routes itself, using the frozen copies from
`_webui_assets`, and redirects the browser to the launcher after rebooting
into enabled apps.

## Launcher

The built-in launcher lives in `launcher/` and is frozen into firmware
alongside manager assets. It serves a read-only springboard on port `80` while
enabled apps run, using the shared nav, topbar, auth flow, dialogs, formatters
and tokens. Its two nav items are **Applications** (the default home, showing
only cards for successfully started apps) and **Station** (a separate
read-only board, firmware, uptime and network summary). Apps with a manifest
`port` get an Open link, headless apps show a No web UI badge, and the page
refreshes manually or when the tab becomes visible without polling or SSE.
Manager mode and the launcher never run together. The launcher shares
`_webui_assets` and the same session cookie as manager and apps, with a
version footer in its nav slot.

## Extending the foundation

- Add a shared component when at least two consumers need the same
  domain-neutral behaviour and it can be expressed with tokens.
- Keep app-specific visuals in app CSS with local classes and shared tokens.
- Keep navigation, auth, dialog, restart and unsaved flows in `webui/`; extend
  their options or slots instead of forking a manager or app copy.
- Add helpers as explicit methods without automatic page side effects.
- Keep assets offline. `tools/build_webui_assets.py` rejects external CDN
  markers when generating the frozen module.
