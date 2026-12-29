# Trail

Shared party wagon survival game for a MeshCore channel on port `8800`.

The Trail app owns one headless `Companion` and a configured game channel.
The channel is the public story and spectator feed. A bounded roster joins the
wagon party; active seats submit one action per round while watchers follow the
story and queue for the next round. Game progress, supplies and roster persist
under `/config/apps/trail/state.json`; round timers, submitted actions and
activity are RAM-only. No internet access is required.

Use the shared web password and `mcmpy_session` cookie from manager mode on
`http://<device-ip>:8800/`. Use **Return to manager** from the sidebar.

## Setup

1. Install and enable Trail in manager mode.
2. Configure shared WiFi in manager mode if you want the web UI reachable from
   other devices.
3. Open `http://<device-ip>:8800/` and sign in.
4. Add the channel to use under **Channels**, then select it in **Settings**
   together with sender name, active seats and round interval.
5. Share the channel name with players. They join and act with short channel
   commands.

## Channel commands

Messages are matched as single-word commands, case-insensitive, from the
channel sender name. Direct messages and messages with extra words are
ignored.

| Command | Who | Effect |
| --- | --- | --- |
| `join` | anyone | Add sender to the active seats or waiting queue |
| `leave` | joined players | Leave the party and free a seat |
| `go` | active players | Travel toward the destination this round |
| `rest` | active players | Recover one health this round |
| `hunt` | active players | Spend one ammo for 4 to 9 food |
| `forage` | active players | Gather 1 to 4 food |
| `status` | anyone | Short status line, limited by a per-sender cooldown |
| `help` | anyone | Short command list, limited by a global cooldown |

Only active players can submit `go`, `rest`, `hunt` or `forage`, and each
active player gets one action per round. Watchers and waiting players see the
round digest on the channel; their action attempts are ignored. The bot's own
sender name and station name are ignored to avoid loops. Join, leave, help and
status notices and round digests are sent as `<sender_name>: <text>` on the
game channel and fit the MeshCore 160-byte channel budget. Long digests are
trimmed, never split.

## Rounds and party rotation

The first `join` starts the journey and schedules the first round one round
interval later. The round interval is 30 to 86400 seconds (default 300). The
game has up to 12 active seats and up to 24 joined players. When more players
are joined than there are active seats, the party roster rotates by one seat
at each round boundary: one active player moves to the waiting queue and the
next queued player becomes active for the next round. When the party fits in
the active seats, nobody is rotated out.

Each round consumes food per active player and resolves submitted actions with
a deterministic game RNG. Travel advances the wagon; a random trail hazard can
cost food or health, heal slightly or add medicine. At 0 health the journey
fails; at the target distance the journey succeeds. A finished journey posts a
final digest and ignores further join or action commands until the operator
starts a new journey from the web UI (**Start new journey** resets supplies,
distance, day and phase while keeping the joined party).

Missed rounds are skipped rather than caught up in a burst, so a reboot or a
long pause never floods the channel. `status` and `help` are bounded by short
cooldowns to limit channel traffic. Game actions and round state are cleared on
reboot; persisted roster and progress resume with a fresh round timer.

## Web UI

The offline web UI uses the shared field console style and bundled local
fonts. It shows:

- **Overview**: journey progress, day, phase, supplies, health, rounds, next
  round countdown, active seats, waiting queue, pending actions, last digest,
  **Start new journey** and the command summary.
- **Channels**: add and remove hashtag or private channels with write-only
  private keys.
- **Activity**: bounded RAM-only list of joins, leaves, accepted actions,
  spectator attempts, notices, round digests and errors.
- **Settings**: node and sender name, game channel, active seats (1 to 12),
  round interval, shared radio settings and **Return to manager**.

## Validation and limits

- The app is covered by `tests/test_trail.py` and
  `tests/mpy_trail_smoke.py`; it requires no C kernel or board changes.
- Channel sender names are not authenticated. Anyone able to send on the
  channel can claim a display name, so treat the roster as a party game, not
  an identity system.
- Only one game and one channel run per app instance. There is no online
  scoreboard or persistence of activity history across restarts.
- Simulated devices validate commands, rounds, persistence and the web API.
  On-air channel behavior still requires validation on the target board.
