# AI Chat

AI Chat is a standalone mcmpy app that runs a headless channel companion backed
by an OpenAI-compatible model endpoint. One shared headless `Companion` owns the
radio identity and exactly one configured channel. It never advertises, exposes
no BLE or TCP companion endpoint, ignores direct messages and registers no
remote commands. The model decides when to speak through tool calls and sends
messages under the configured bot name.

The web UI and JSON API listen on port `8600` and use the shared WiFi settings,
hostname and manager-managed web password. Open `http://<device-ip>:8600/`
after enabling the app.

## Setup

1. Install and enable AI Chat in manager mode. The manifest declares
   `"network": "required"`, so the app holds a WiFi session while it runs,
   including under device power saving. Disable the app to stop the hold.
2. Configure shared WiFi in manager mode. The app uses the device network and
   the same web password as manager and the other apps.
3. Open `http://<device-ip>:8600/` and sign in with the shared password
   (non-browser clients can use `Authorization: Bearer <token>`).
4. On **Bot**, choose a bot name and personality and configure one hashtag or
   private channel. Set the private channel key if needed. Keys are write-only
   and are never returned by the API. Set an optional public `#region` for
   outgoing channel responses (blank sends unscoped; incoming messages are not
   filtered by region) and pick the path hash width, defaulting to 2-byte hops.
5. On **Model**, set an OpenAI-compatible endpoint, model name, optional API key
   and sampling limits. OpenRouter and a local `llama-server` are common
   choices. **Test connection** sends one minimal request with the tool schemas
   to verify the URL, key and tool-calling compatibility without saving the
   form or posting to the channel.
6. On **Behavior**, adjust the pacing, hourly cap, wake range and retry delay if
   the defaults do not fit the channel. Use **Status** to pause, inspect last
   errors and model usage, read the private notes, see the pending wake-up and
   forget the conversation.

The **Status** page is read-only apart from pause and forget controls; it is
not a message composer or transcript browser.

## Model turns and tools

Every message on the configured channel is recorded in the bounded transcript
and queued. Messages arriving together are batched for a short quiet window
(2 seconds) and sent to the model in one request. A failed message-triggered
request gets one retry after the configured delay. Wake-up requests are not
retried. One request runs at a time and a slow endpoint does not block the
radio or device loop.

The app uses one non-streaming chat completions request per turn with three
function tools and `tool_choice: "auto"`:

- `send_message(text)` posts one short plain-text message to the configured
  channel as the configured bot name. Not calling it means stay silent. Plain
  assistant prose is private reasoning and is never posted. Only the first
  `send_message` call in a response is honored.
- `set_wakeup(minutes, reason)` asks the app to call the model again after a
  relative delay even when nobody writes. `minutes = 0` cancels the pending
  wake-up. There is one pending wake-up; another call replaces it. Positive
  delays are clamped to the configured minimum and maximum. Wake-ups use
  relative time from device uptime only, live in RAM and are dropped on reboot
  because the device clock is not trusted for absolute time. The model can
  choose to schedule another wake during a later channel turn.
- `update_memory(notes)` replaces the model's private memory notes. Omitting
  the call keeps existing notes. Notes are capped at 1,500 characters and are
  shown read-only on **Status**. Memory is never posted to the channel.

The fixed system prompt explains that the bot is an AI, that people use the
channel mainly to talk with it while other humans sometimes talk among
themselves, that it should read the room and not reply to everything, that
messages are short plain text on a slow shared radio, that replies should stay
short, that sender names are unauthenticated display labels, that mentioning
someone uses the MeshCore form `@[Name]`, and how memory, wake-ups and tools
work. Only bot name, personality, region and path hash width are tunable; the
rest of the prompt stays in code.

If a newer channel message arrives while a model request is in flight, the
response is discarded and the newer message batch is evaluated again with the
full recent context. Stale actions are never posted. Pausing also discards an
in-flight result, ignores incoming channel messages without recording them,
stops model calls and clears any pending wake-up while keeping transcript,
memory notes and configuration.

## Message limits and guardrails

MeshCore channel messages are limited to 160 bytes including the `Name: `
sender prefix. AI Chat sends at most one message per response. The body is
strictly under 140 UTF-8 bytes and is further limited by the sender prefix.
Responses automatically include MeshCore mentions for the sender or senders of
the messages in the turn, in the form `@[Sender]`, unless the model already
included a mention. Mention tags count toward the body byte limit, and the
per-turn tool schema and prompt reserve those bytes so the model gets the exact
remaining budget and is told to target roughly 80 to 100 bytes. If a reply is
still over budget, the app asks the model once for a shorter reply; if it is
still too long, the text is truncated safely at a UTF-8/word boundary before
sending and the last request records `truncated`. The current bot name is
always present in the prompt and `send_message` tool description.

Outgoing messages obey the persisted **Behavior** settings:

| Setting | Default | Range |
|---|---:|---:|
| Minimum reply delay | 10 seconds | 0 to 3600 |
| Minimum gap between sends | 20 seconds | 0 to 3600 |
| Maximum messages per hour | 30 | 1 to 60 |
| Minimum wake-up delay | 1 minute | 1 to 1440 minutes |
| Maximum wake-up delay | 24 hours | 1 to 10080 minutes |
| Retry delay after a failed request | 30 seconds | 0 to 600 (0 disables) |

A response is queued for transmit no sooner than the minimum reply delay after
the latest incoming message in the turn. That delay is passed to the kernel
outbound queue so it does not block the app or radio loop. A reply that arrives
inside the minimum gap or after the hourly cap is skipped and recorded in
status counters; it is never queued for late delivery. Errors are shown in the
UI and redacted of secrets. No error text is posted to the channel.

## Model endpoint

AI Chat accepts any OpenAI-compatible `POST /chat/completions` endpoint with
tool calling. Enter a base URL such as an API root or a full chat completions
URL; the app appends `/chat/completions` when needed. The API key is optional
for local servers and is sent as `Authorization: Bearer <key>` when set.

TLS certificate and hostname verification is on by default. Turning it off is
an explicit choice marked in the UI. Plain HTTP is allowed for a trusted local
server such as `llama-server` and is marked as unencrypted. Requests use the
SDK async HTTP client (`net.http_request`), so slow responses do not block the
radio loop. Response bodies are capped and request timeouts are configurable
from 5 to 120 seconds.

## Memory and context

Fixed conservative limits keep flash and small local model context windows
bounded:

- Transcript: newest 100 entries or 32 KB of JSON, whichever is tighter.
- Private memory notes: up to 1,500 characters, maintained by the model.
- Prompt context budget: 5,000 characters total across the system prompt and
  user message. New channel messages have priority, then memory notes, then as
  much recent history as fits.

Entries store the current boot label and uptime seconds, so ages such as
`2m ago` are relative to the current boot and do not use the device wall clock.
Entries kept from an earlier boot are labeled `earlier` with no age claim.
**Forget conversation** clears the transcript, memory notes, pending messages
and pending wake-up. It does not change bot, channel, model or behavior
settings. Changing a configured channel also keeps transcript and memory notes
while clearing pending messages and wake-ups.

## Storage and privacy

- Configuration, including the API key and private channel key, is stored in
  `/config/apps/aichat/state.json` as plain JSON on device flash.
- The transcript and model notes are stored in
  `/config/apps/aichat/memory.json`, bounded by the limits above.
- The headless station node config lives under the app's private config
  directory. The station has contact auto-add disabled and ignores built-in RF
  request/control replies; path hash mode and optional public region are
  persisted there. Pending wakes, timers, last request info and counters are
  RAM-only.
- The API key and channel key are write-only in the UI and are never returned
  by `/api/state` or other routes, never included in model prompts, and are
  redacted from error messages. The app itself has no tools that read files or
  secrets.
- Channel context and memory notes are sent to the configured model endpoint.
  Choose a provider or local server whose privacy matches the channel.

## Files and tests

The app is a standalone package under `apps/aichat/` with `main.py`, `ai.py`
and `memory.py` modules plus offline shared-foundation UI assets. It requires
the shared async HTTP helpers in `mcmpy.net` and no C kernel changes. Build the
board image that provides the SDK, then package the app normally with
`tools/package_app.py apps/aichat`.

CPython tests in `tests/test_aichat.py` cover configuration validation, shared
authentication, secret redaction, transcript and note budgets, tool calls,
pacing, retries, stale replies, wake-ups, persistence and model requests
against a fake local endpoint. `tests/mpy_aichat_smoke.py` runs the app on the
MicroPython unix port. `tests/test_net_http.py` and
`tests/mpy_net_http_smoke.py` cover the shared async HTTP helper. These are
simulated host tests; real radio, on-air pacing and ESP32 TLS memory use remain
for hardware validation.
