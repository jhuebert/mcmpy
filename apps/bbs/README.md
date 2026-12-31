# BBS app

The BBS app turns an mcmpy `Companion` node into a direct-message bulletin
board with an operator web console. Its DM command surface follows the
MeshCore user experience of Supply Drop BBS: accounts and validation, public
and private rooms, paged reading and writing, Mail, profiles, blocking,
moderation and sysop administration. The console on port `8300` manages
accounts, rooms, public messages, access policy, live sessions and activity;
radio users keep reading and posting over MeshCore DMs. Mail contents remain
private between BBS accounts and are hidden from the web UI and API.

## Getting started

Install `bbs` from manager mode, enable it and reboot. Open
`http://<device-ip>:8300/` using the shared WiFi settings. The console uses
the shared manager-owned password and `mcmpy_session` single sign-on cookie,
or runs in open access with a visible warning when no password is set.

On the device the app creates a `Companion` node named `bbs`. Users add that
node's public key as a contact in their MeshCore client and send direct
messages to it. The first account registered on a fresh BBS becomes the Sysop
automatically.

Unknown senders receive a short welcome message with the registration and
login commands. The app never sends automatic adverts; make the BBS node
discoverable by sharing its public key, adding a contact manually, using
**Send chat advert now** in the console, or calling `send_advert()` from your
own app or script if you want a periodic advert.

## Web UI

The offline console shares the field-console layout, bundled Instrument Sans
and IBM Plex Mono fonts, day and night themes and **Return to manager** action
used by the other premier apps.

- **Overview**: account, room, post and session counts; BBS policy summary;
  node public key and contact usage; active radio sessions; recent activity.
- **Rooms**: create, edit and delete custom rooms and edit supported settings
  for built-in rooms. Browse, filter and delete messages in public rooms. Mail
  shows only its count, room settings and a privacy notice; its message list
  and delete routes are rejected.
- **Accounts**: search and filter by status or level; view safe account
  details; edit display name and permission level; validate, ban, suspend for
  1 to 5 days, reactivate, reset password and delete. Password resets return a
  one-time temporary password in a modal; it is never stored in the browser or
  audit feed.
- **Activity**: live radio sessions and a bounded, RAM-only operator audit feed
  with search, kind filters and clear action. See the privacy notes below.
- **Settings**: shared access and sign-in status, verification requirement,
  guest room, node identity, manual chat advert, read-only network state and
  **Return to manager**.

Signed-in operators have device Sysop authority in the console. This is
separate from BBS account passwords and DM logins. Five failed sign-ins lock
the console for 30 seconds. Signing out clears the shared cookie for manager
and every app in that browser.

Mail privacy is enforced by the API, not just hidden in the page:

- `GET /api/state` exposes only the aggregate Mail count and Mail room settings.
- `GET /api/rooms/2/messages` and Mail message deletion return HTTP 403.
- Mail sender, recipient, subject/body, message IDs and per-account unread
  counts are never returned to the browser.
- Audit entries for private Mail are generic count-level events only.

Sessions, prompts, drafts, activity entries, SSE cursors and sign-in rate
limits are RAM-only. Activity is capped at 64 entries, never records
passwords, drafts, workflow input, raw command text, message bodies or Mail
metadata, and clears on reboot. Sessions expose only account or anonymous
status, current room, prompt category, idle time and queued reply count.

## Commands

### Accounts

| Command | Action |
|---|---|
| `REGISTER <user> [password]` | Create an account and log in |
| `LOGIN <user> [password]` | Log in |
| `Q`, `LOGOUT`, `QUIT`, `EXIT`, `BYE` | Log out |
| `CANCEL`, `STOP` | Abort the current prompt or workflow |
| `WHOAMI` | Show your account level and current room |
| `PROFILE` | Change or clear your display name |
| `PASSWD` | Change your password |

Usernames are 3 to 32 lowercase-normalized characters from letters, digits,
`-` and `_`, and cannot start or end with `-` or `_`. `bbs` and `system` are
reserved. Passwords must be at least 8 characters.

`REGISTER <user> <password>` and `LOGIN <user> <password>` are one-shot forms
for lossy radio links. `REGISTER <user>` and `LOGIN <user>` start prompt
flows. Sending `REGISTER` or `LOGIN` again while at a registration or login
prompt restarts the flow, and `CANCEL` or `STOP` always aborts it.

The first account is a Sysop. Later accounts start as Unvalidated and can log
in, check `WHOAMI`, read help and log out until an Aide or Sysop runs
`V <username>`. With `OPENACCESS`, Unvalidated accounts are treated as Users
until `CLOSEACCESS` restores the requirement.

### Rooms, reading and posting

| Command | Action |
|---|---|
| `K` | List accessible rooms with unread markers and `[here]` |
| `C <name or id>` | Change room by name or real room ID |
| `M` | Go to the Mail room |
| `G` | Read unread here, or move to the next room with unread |
| `N` | Read new messages, 5 at a time |
| `F`, `F <id>` | Read forward from the oldest or a message ID |
| `R`, `R <id>` | Read newest-first or backward from a message ID |
| `S` | Scan message headers |
| `.FF` | Mark the room read and skip to the latest message |
| `E`, `E <text>` | Write in the current room, then confirm with `.` |
| `D <id>` | Delete a message |

Writing stages a draft and shows `Type . to send, C to cancel`. Sending `.`
posts it and sending `C` discards it. A repeated `.` or `C` replays the last
confirmation instead of posting twice. Inline `E text` is favored on radio
because it needs no extra prompt round trip; `E` alone walks through the body
prompt.

While reading one message at a time (`F`, `R`, `N` and jumps), single-key
shortcuts are active: `F` next, `R` previous, `F <id>` or `R <id>` jump,
`E` reply, `D` delete, `H` reading help and `X` exit reading mode. Any other
input exits reading mode. `R <id>` on a missing, blocked or unreadable ID
shows the nearest earlier message and a notice.

`K` uses each room's real ID and pages by byte budget with
`press K again for next page`. While the room list is active, enter a room
number to join it or `X` to cancel. Built-in rooms are Lobby (everyone),
Mail (Users and up), Aides (Aides and Sysops), Sysop (Sysops) and System
(Sysops; read-only for lower levels). A Sysop can create and delete custom
rooms.

### Mail

Mail is private: a message is visible only to its sender and recipient.
Messages from `bbs` are system notifications, such as new-user notices to
Sysops and validation notices to Users.

| Command | Action |
|---|---|
| `M` | Go to Mail |
| `E @user <text>` | Stage private mail to `<user>` |
| `E` | Prompt for recipient and body |
| `N`, `F`, `R`, `S` | Read new, forward, reverse or scan your mail |
| `D <id>` | Delete a mail message you sent or received |

Mail notifications appear as `You have N unread message(s). Reply 'M' to read.`
when you log in, auto-login or send your next command. The app does not push
unsolicited DMs.

### Users and blocking

| Command | Action |
|---|---|
| `W` | Show logged-in sessions and unauthenticated count |
| `U`, `U active`, `U banned` | List accounts |
| `U all` | List every account (Sysop only) |
| `SEARCH <query>` | Find accounts by substring (Aide and above) |
| `WHOIS <user>` | Show level, status, display name, join date and last login |
| `B <user>` | Toggle a block |
| `B +<user>` | Force block |
| `B -<user>` | Force unblock |

Blocked senders' messages are hidden from `N`, `F`, `R`, `S` and Mail while
the block is active. Reading advances over blocked messages so they are not
redelivered. Unblocking reports how many messages were already skipped past
and the oldest ID to read from if you want to catch up. Blocks persist in the
account record.

### Moderation and administration

| Command | Access | Action |
|---|---|---|
| `PENDING` | Aide | List active unvalidated accounts |
| `V <user>` | Aide | Validate a pending account |
| `BAN <user>` | Aide | Permanently ban an account |
| `TIMEOUT <user> <days>` | Aide | Suspend an account for 1 to 5 days |
| `UNBAN <user>` | Sysop | Lift a ban or suspension |
| `.AIDE <user>`, `.SYSOP <user>`, `.USER <user>` | Sysop | Change a validated account's level |
| `.C <name>` | Sysop | Create a room |
| `.DR <name>` | Sysop | Delete a custom room |
| `.DU <user>` | Sysop | Delete an account and free its username |
| `.PW <user>` | Sysop | Reset an account to a single-use temporary password |
| `.ER` | Aide | Edit the current room |
| `.EU <user>` | Aide | Edit a user's display name and level |
| `OPENACCESS`, `CLOSEACCESS` | Sysop | Toggle verification for Unvalidated accounts |
| `GUESTROOM <name>`, `GUESTROOM OFF` | Sysop | Confine Unvalidated accounts to one room |

Aides cannot ban, edit or delete equal or higher tiers and cannot promote to
Sysop. A Sysop cannot change or delete their own level, delete an equal or
higher tier, or demote the last Sysop. Account deletion purges the record so
the username and account slot can be reused; the user's messages remain until
deleted or evicted.

`BAN` and `TIMEOUT` end the user's sessions immediately. Login with a
temporary password from `.PW` forces a new password before completing.
Suspended accounts reactivate automatically when the timeout expires.

### Editing rooms and users

`.ER` prompts for the current room's fields, one per message:

1. Room name (custom rooms only; `-` keeps it)
2. Description (`-` keeps it, `clear` clears it)
3. Read-only (`yes` or `no`, `-` keeps it)
4. Minimum level (`unvalidated`, `user`, `aide` or `sysop`; custom rooms only)
5. Read order (`oldest` or `newest`; every room except Mail)

Built-in room names and minimum levels are fixed; their description, read-only
flag and read order (except Mail, which has no read order setting) can still be
edited. Aides may edit rooms.

`.EU <user>` prompts for the target's display name (`-` keeps it, `clear`
clears it) and permission level (`unvalidated`, `user`, `aide` or `sysop`; `-`
keeps it). Use `PROFILE` for your own display name.

### Help

`H` or `?` shows the quick command list for the current login state. `H all`
lists help topics. Topics are `H MAIL`, `H READ`, `H POST`, `H USERS`,
`H NAV`, `H ACCT`, `H AIDE` and `H SYSOP`. `H <command>` explains a command,
for example `H N`, `H BAN` or `H .PW`.

## Behavior notes

- Replies longer than one MeshCore DM are split into chunks of at most 156
  UTF-8 bytes on line or word boundaries. Chunks are sent one at a time,
  waiting for an ACK or a 5 second timeout, so `K`, `U`, `H`, scans and long
  messages arrive without overflowing the radio queue.
- Identical commands from the same sender within 10 seconds are ignored, so
  retransmitted `N`, `K` or other commands do not run twice. A bare `.` and a
  bare `C` are exempt so confirmation retries are idempotent.
- Authenticated sessions remember the sender's public key for 14 days as a
  node credential. The credential is refreshed while in active use and removed
  by `Q` or `LOGOUT`. Sessions, prompts, drafts and reading positions live in
  RAM only and are bounded; an idle session expires after 24 hours and drafts
  are lost on reboot. Logging in again is all that is needed after a logout,
  credential expiry or restart.
- Passwords are stored as salted SHA-256 hashes and never returned by the web
  API. A temporary password from `.PW` or the console's password reset is shown
  once and must be changed at the next DM login.
- The BBS node is configured to auto-add chat adverts so senders enter its
  contact table. If the kernel contact table reaches its 100-contact limit, the
  app removes the oldest contact not bound to a registered account before
  adding a new chat node. There are no automatic adverts; use **Send chat
  advert now** in the console or call `send_advert()` on the BBS node when you
  want it advertised.
- The web console can act on any account when more than one active Sysop
  exists, but it never allows demoting, banning, suspending or deleting the
  last active Sysop. It applies the same room limits, message caps and live
  session cleanup as the DM commands.

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-bbs-2.1.0.zip`. Enable it, restart, then open
`http://<device-ip>:8300/`. Package a local checkout with:

```bash
tools/package_app.py apps/bbs
```

The bundle compiles `main.py` to `main.mpy` and compresses `index.html`,
`style.css` and `app.js`. Static responses carry ETags and
`Cache-Control: public, no-cache`, so browsers revalidate unchanged assets with
`304 Not Modified`. The app has no C kernel changes and needs no board image
rebuild.

## API summary

All routes are JSON except static files and SSE. When the shared password is
set, every `/api/*` route except `/api/session` requires the shared session
cookie (or an `Authorization: Bearer <token>` header from a non-browser client).

- `GET/POST/DELETE /api/session`
- `GET /api/state`
- `GET /api/rooms/<id>/messages` (public rooms only; HTTP 403 for Mail)
- `DELETE /api/rooms/<id>/messages/<message_id>` (public rooms only)
- `POST /api/rooms`, `PUT/DELETE /api/rooms/<id>`
- `PUT/DELETE /api/users/<id>`
- `POST /api/users/<id>/validate`, `/ban`, `/unban`, `/timeout` (body
  `{"days": 1..5}`), `/password-reset`
- `POST /api/policy` (body may contain `require_verify` and/or `guest_room`)
- `POST /api/advert`, `POST /api/manager`
- `GET/DELETE /api/activity`, `GET /api/events` (SSE)

## Limits and storage

State is bounded to fit on-device flash and RAM:

| Limit | Value |
|---|---:|
| Accounts | 32 |
| Rooms (including 5 built-in) | 12 |
| Messages per public room | 24 |
| Mail messages (all accounts) | 64 |
| Message body | 512 bytes |
| Blocks per account | 8 |
| Concurrent RAM sessions | 16 |
| RAM activity entries | 64 |

When a room or Mail reaches its message cap, the oldest message is evicted
first. Mail is capped as one shared mailbox, so eviction is oldest across all
Mail, not per recipient.

Persistent files use `mcmpy.storage` atomic JSON writes:

- `/config/apps/bbs/state.json`: accounts, password hashes, rooms, access
  policy, blocks and read pointers, node credential bindings and counters.
- `/config/apps/bbs/msgs/<room_id>.json`: one message list per room, with
  room ID `2` holding Mail. Only the room being changed is rewritten.

Old toy `posts.json` data from earlier versions is ignored; this version
starts with a fresh state layout.
