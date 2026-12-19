# Fork Development Guide

Engineering reference for the changes this fork adds on top of
[DevilXD/TwitchDropsMiner](https://github.com/DevilXD/TwitchDropsMiner) `master`.
Read this before modifying fork features. For the user-facing change list see
[CHANGELOG.md](CHANGELOG.md); for release history see the bottom of this file.

---

## 1. Design backbone: the internal event bus

Every fork feature is a **decoupled subscriber** on a tiny event bus living on the
`Twitch` class (`twitch.py`). This is deliberate: it keeps features separable so any
one can be upstreamed or removed without touching the others.

```python
twitch.on_event(name, callback)   # register; callback gets event data as kwargs
twitch.emit_event(name, **data)   # fire; sync callbacks called directly,
                                  # coroutine callbacks scheduled as tasks
```

- `emit_event` wraps each callback in `try/except` — a broken listener can never crash
  mining. Coroutine tasks are strong-referenced in `self._event_tasks` (asyncio only
  weak-refs tasks, so this prevents mid-flight GC).
- Subscriptions are registered **once per process**, all inside `Twitch.__init__`
  (and `WebhookNotifier.__init__`, itself constructed there). The `Twitch` instance
  survives `ReloadRequest`, so listeners are never re-registered → no duplicate-handler
  multiplication across reloads.

### Event catalog

| Event | Data (kwargs) | Emitted from |
|-------|---------------|--------------|
| `drop_claimed` | `drop` | claim paths in `twitch.py` |
| `campaign_discovered` | `campaign` | `fetch_inventory` (first fetch silent, see `_known_campaigns`) |
| `campaign_finished` | `campaign` | claim paths |
| `mining_stalled` | `minutes`, `transport` | `_on_watch_health` (5 minutes); transport rotation fallback (once per stall) |
| `transport_rotated` | `old`, `new` | `_rotate_watch_transport` |
| `mining_recovered` | `transport` | `_watch_loop` recovery branches |
| `login_required` | — | auth flow in `twitch.py` |
| `watch_minute` | `confirmed`, `transport`, `unconfirmed_minutes` | end of every `_watch_loop` cycle (playlist: ~20s; fallback: ~59s) |

**Adding an event:** emit it at the producer site with `self.emit_event("name", **data)`,
document it in the `Twitch.__init__` comment block and in the table above, then subscribe
where needed.

---

## 2. Watch transports & the self-healing watchdog

Twitch has silently stopped counting one watch-event transport twice in 2026
(#1038: Spade→GQL; #1099: GQL→Spade). The fork makes the transport swappable and
self-healing.

- **Transports** (`constants.py: WATCH_TRANSPORTS = ("playlist", "spade", "gql")`):
  - `playlist` — HEAD on every HTTPS HLS media segment (~20-second cadence), upstream
    default since October 2026.
  - `spade` — POST `minute-watched` to the Spade endpoint (~59-second fallback cadence).
  - `gql` — `sendSpadeEvents` mutation (~59-second fallback cadence).
- **Dispatch** (`channel.py: Channel.send_watch`): picks the transport by
  `twitch._watch_transport_idx`. All transport sends are exception-contained so a failing
  transport can never kill the critical `_watch_loop`.
- **Watchdog** (`twitch.py: _watch_loop` + `_rotate_watch_transport`): counts consecutive
  elapsed minutes where watch events are sent, a drop is earnable, but **no server-confirmed
  progress** occurs. "Confirmed" = a websocket `drop-progress` increase OR `CurrentDrop` GQL
  showing a minute increase. Locally-estimated ("bumped") minutes deliberately don't count.
  After `WATCH_TRANSPORT_SWITCH_MINUTES` (15) dead minutes it rotates. The counter uses
  monotonic elapsed time, not send cycles; server queries occur at least once per minute
  even if zero-delta reports keep the display timer running.
- **Bounded rotation (detectability):** rotation is capped to a **single pass**
  (`_rotations_since_stall`). It tries each alternate transport once; if none restores
  progress it requests a full session reconnect. `Twitch.run` supervises the main loop
  alongside `_session_health`, cancels and awaits failed/stalled work, then recreates
  the HTTP/auth/websocket/channel state. Repeated automatic reconnects are spaced by
  fifteen minutes; manual reloads remain immediate. `_rotations_since_stall` resets
  whenever real progress is confirmed or a new session starts.

Hourly token validation uses the existing login flow without clearing a valid login
while its check is in flight. Rejected tokens return to authorization. Playlist errors
discard the cached playback URL. The health supervisor also detects watch cycles stuck
for ten minutes and inventory refreshes stuck for ninety minutes; login waits are exempt.

The watchdog is also what powers the trust indicators and stall webhooks (via the
`watch_minute` / `mining_stalled` / `mining_recovered` events).

---


### Persistent progress warnings and session logs

`_on_watch_health` records the first unconfirmed minute and pins a status label in
`ConsoleOutput`, outside its scrolling 5,000-line text buffer. After
`MINING_WARNING_MINUTES` (5), `mining_stalled` emits once. Its latch and the pinned
status survive reconnects and transport/channel changes. Only actual confirmed
progress clears them. Recovery is logged and printed, with no tray pop-up.
The existing 15-minute transport fallback remains unchanged.

`CampaignProgress.update_verification` retains the last indicator when a playlist
cycle has neither fresh confirmation nor an unconfirmed minute. This keeps the green
checkmark visible between confirmations. An unconfirmed minute changes it to yellow;
`clear_verification` clears it when the active drop display is cleared.

`main.py` enables INFO session files by default in
`logs/tdm_<startup-timestamp>_<pid>.log` (local timestamp with microseconds).
Each launch has separate files; each session retains its active file and up to five
5 MiB rotations. Older session files are preserved. `--no-log` disables the file
handler; explicit debug flags still enable detailed records.
`Twitch.print` logs output with `output_only=True`; GUI/headless log handlers filter
that marker to avoid printing the same message twice, and retain the requested
console verbosity. Warnings and recovery are recorded independently of verbosity.
The updater preserves the logs directory with the other state files.

## 3. Feature modules (self-contained new files)

| File | Feature | Wiring |
|------|---------|--------|
| `webhooks.py` | `WebhookNotifier` — Discord webhook alerts (claims, new/finished campaigns, **stall/recover/login** alerts). Debounced: login 30 min, rotation 1 h (monotonic clock). | Constructed in `Twitch.__init__`; subscribes to the bus. |
| `update_check.py` | Startup + hourly stable-release check vs `FORK_VERSION`, isolated HTTP session, digest-checked download and staging. | Task owned by `main`, survives Twitch reloads and GUI error states; cancelled before final state save. |
| `auto_update.py` | Package selection/extraction and a standard-library-only exit helper. Waits for shutdown, preserves state, replaces the app, retains a backup and restarts. | Early `--apply-update` handling before GUI imports; helper launched by `main` after saving. |
| `headless.py` | `HeadlessGUIManager` — drop-in for `gui.GUIManager` with **zero tkinter**, for servers/Pi. Console output, device-code login. | `Twitch.__init__` picks it when `settings.headless` (`--headless`); `gui`/tkinter imported lazily only in GUI mode. |
| `check_progress.py` | Standalone read-only verifier: queries Inventory GQL with `dist/cookies.jar`, prints server-side drop minutes. **Not** bundled into the exe. | Run manually: `env310\Scripts\python check_progress.py` |

---

## 4. GUI additions (`gui.py`)

All in the existing tkinter GUI, all strings via `_(...)`:
- **Trust indicators** (`CampaignProgress`): server-verified ✔/⚠ line + active watch method,
  driven by the `watch_minute` event; `Verify` button in Help tab → `twitch.verify_drop_progress`.
- **ETAs**: drop finish clock-time (`CampaignProgress`) + per-campaign "≈ Xh Ym left"
  (`InventoryOverview`).
- **Session summary** (`GUIManager` main tab): drops/minutes/campaigns via `SessionStats` +
  `update_session_stats`.
- **This Week tab** (`WeeklyPicker`): weekly campaign picker (adopted from upstream PR #1100,
  fully localized). Refreshed from `fetch_inventory`.
- **Window geometry memory** (`GUIManager`): save on close / restore on start, multi-monitor
  safe, via `settings.window_geometry` (uses `root.geometry()` getter for Windows round-trip).
- **Settings checkboxes**: `update_check`, `auto_update`, `skip_unfinishable`; webhook URL entry + Test button.

Output pane (`ConsoleOutput`) is capped at `MAX_LINES = 5000` to bound multi-week memory.

### Image and view lifetime

- `ImageCache` no longer retains decoded PIL originals. It closes them after creating
  the Tk display image and saves artwork within a 144 × 144 bounding box. Existing
  full-resolution disk entries are resized when read, retaining their mapping.
  Expiry cleanup remains startup-only; unused legacy files are not bulk-converted.
- `InventoryOverview.add_campaign` requests rendering instead of downloading artwork
  inside the inventory-fetch task. `resume` starts a single renderer only when the
  inventory tab is visible and the window is not minimized. The view retains render
  task references until completion.
- Leaving the tab or minimizing destroys inventory rows, cancels rendering and calls
  `ImageCache.release_memory` after destroying image-bearing labels. Restore rebuilds
  only the visible tab from `Twitch.inventory`.
- `GUIManager` handles both tray actions and root Map/Unmap events for taskbar
  minimization. `WeeklyPicker.release` keeps checkbox values without retaining row
  widgets or campaign references.
- `InventoryOverview.clear` returns cancelled render tasks; `Twitch.shutdown` awaits
  them before closing the HTTP session. Headless inventory clearing remains a no-op.


---

## 5. Settings (`settings.py`)

Added fields (in `SettingsFile`, `default_settings`, and the `Settings` annotations):

| Field | Default | Notes |
|-------|---------|-------|
| `webhook_url` | `""` | Discord webhook, plaintext (not a secret worth encrypting locally) |
| `update_check` | `True` | Startup/hourly checks; toggle in Settings → General |
| `auto_update` | `True` | Install and restart packaged clients automatically; depends on `update_check` |
| `window_geometry` | `""` | `"WxH+X+Y"` string |
| `skip_unfinishable` | `False` | toggle in Settings → General |
| `headless` | (args only) | resolved from `--headless` via `Settings.__getattr__`, no file field |

`json_save` (`utils.py`) now `flush()`+`fsync()`s before the atomic rename (upstream #1042).

---

## 6. Translations (`translate.py` + `lang/*.json`)

- **`English.json` is the source of truth.** In dev mode `translate.py` regenerates it from
  `default_translation` on import — so **add new keys to `default_translation` in `translate.py`**
  (both the `TypedDict` and the value), then import once to regenerate `English.json`.
- **Fallback:** missing keys in any language are backfilled from English by `merge_json`
  (`utils.py`), so a missing key **cannot** crash — it just shows English.
- **`#` unreviewed marker:** machine-translated strings end with a trailing ` #`
  (punctuation-aware: before a trailing `": "`). English and Hungarian are human-reviewed and
  carry **no** marker. To graduate a string: fix it and drop the `#`.
- **21 languages** bundled. Helper `.claude/apply_translations.py` applied the machine batch
  with placeholder-parity validation (never overwrites existing human strings).
- **Always verify** after editing: key-set parity and `{placeholder}` parity vs English for
  every language (the apply script does this; see §7).

---

## 7. Build, verify, release

### Local delivery status — 2026-10-13

The Windows single-file, windowed executable was rebuilt successfully from the final
source using the existing python.org Python 3.10.11 environment and PyInstaller 6.21.0:

`env310/Scripts/python.exe -m PyInstaller --clean --noconfirm build.spec`

Output: `dist/Twitch Drops Miner (by DevilXD).exe`, packaged as `v16-fork.9`.
The final rebuild includes both the persistent green checkmark and memory changes.
The user subsequently reported that it seems to be working.

This is a local build, not a published release. No commit, push, tag or GitHub release
was made during this work. No automated test suite, independent live Twitch check,
RAM profile, 5–7 day soak run, or packaged updater exercise was performed. macOS and
Linux builds were not run locally. The copied deployed application used for diagnosis
was left unchanged.


### Build (Windows)
```bash
python -m venv env310                       # MUST be python.org Python 3.10 (matches upstream CI)
env310/Scripts/pip install -r requirements.txt pyinstaller
env310/Scripts/pyinstaller build.spec       # → dist/Twitch Drops Miner (by DevilXD).exe
```
**⚠ Do NOT build with a Conda/Anaconda Python.** PyInstaller silently omits the Tcl/Tk DLLs and
the exe dies with `DLL load failed while importing _tkinter`. (Python 3.14 is verified working
too — see `env314/` and upstream #1081 — but releases stay on 3.10 until upstream bumps.)

### Verify before shipping
```bash
# compile + import every module
env310/Scripts/python -c "import py_compile,glob; [py_compile.compile(f,doraise=True) for f in glob.glob('*.py')]"
env310/Scripts/python -c "import twitch, gui, headless, webhooks, update_check"
# headless must not import tkinter
env310/Scripts/python -c "import sys; sys.modules['tkinter']=None; import headless"
# EN/HU key + placeholder parity (adapt the snippet in git history / apply_translations.py)
# smoke run + independent server-side check
env310/Scripts/python check_progress.py
```
For substantial changes, run an adversarial review (a `code-reviewer` subagent) and, for new
UI strings, a Hungarian/native linguistic review — that's the workflow used throughout.

### Release

The stable-release path is now handled by the existing Build workflow. These are release
instructions, not actions performed by an editing session.

1. Bump `FORK_VERSION` in `version.py` and add the changelog entry. Use a monotonically
   increasing tag such as `v16-fork.9`; the tag must exactly match the packaged version.
2. Perform the build and runtime checks above when execution is authorized. Test a
   packaged upgrade on each supported platform before publishing an updater change.
3. Commit with identity `Nagyhoho1234 <Nagyhoho1234@users.noreply.github.com>` and push
   the release commit to `fork/master`.
4. Tag that same commit and push the version tag to the personal fork:
   `git tag v16-fork.9`, then `git push fork v16-fork.9`.
5. The tag-triggered Build workflow checks the version, builds all six platform packages,
   creates a draft, uploads all six, then publishes it as the latest stable release.
   Confirm GitHub Actions is enabled on the fork and the tagged run succeeds. A failed
   build leaves no published partial release; a failed upload leaves a resumable draft.
6. Updater-enabled packaged clients discover the stable release at startup or within an
   hour while running. They verify GitHub's asset digest, stage a matching package,
   save state, exit and restart. Existing clients before fork.9 still need a manual upgrade.

The six asset names are `Twitch.Drops.Miner.Windows.zip`, `Twitch.Drops.Miner.MacOS.zip`,
and `Twitch.Drops.Miner.Linux.{PyInstaller,AppImage}-{x86_64,aarch64}.zip`.
The macOS build uses the existing runner architecture; the installer checks that the
binary supports the client's architecture before replacing anything.

Normal master pushes and manual Build runs still refresh only the `dev-build` prerelease,
which clients never auto-install. Do not overwrite a published stable release in place:
publish a new version tag. The stable publish job refuses to overwrite an existing
non-draft release.

The same mechanism works with manually uploaded stable releases: use the exact asset
names and a matching embedded `FORK_VERSION`, upload every platform package to a draft,
then publish. Never package cookies, settings or local cache into a release.


---

## 8. How to make common changes

- **New notification / feature reacting to a mining event** → subscribe on the bus in
  `Twitch.__init__` (or in `WebhookNotifier` for a Discord message). If the trigger doesn't
  exist yet, add an event (§1).
- **New setting** → add to `settings.py` (3 places) + a translation key + a GUI checkbox
  mirroring `update_check`/`skip_unfinishable` (and a headless no-op if relevant).
- **New user-visible string** → `translate.py` `default_translation` + `TypedDict`, regenerate
  `English.json`, add to other langs (or leave English fallback + `#`).
- **Touch the watch loop** → re-read §2; the loop is `@task_wrapper(critical=True)` so an
  unhandled exception terminates the miner. Keep all new I/O exception-contained.
- **Headless parity** → any new external `gui.<x>` access must have a matching
  `HeadlessGUIManager` member, or headless AttributeErrors at runtime.

---

## 9. Release history

| Tag | Summary |
|-----|---------|
| v16-fork.1 | July-2026 Spade watch fix (#1099), transport watchdog, Hungarian |
| v16-fork.2 | Event bus, Discord webhooks + stall alerts, trust indicators, update check, ETAs, session summary, This Week tab (#1100) |
| v16-fork.3 | Headless mode (#17), new-campaign alerts (#767), window memory (#146/#1092), skip-unfinishable (#955); fixes #110/#1042; Python 3.14 verified (#1081) |
| v16-fork.4 | Security & stability hardening (two adversarial reviews) |
| v16-fork.5 | All fork features localized in all 21 languages (`#` = unreviewed) |
| v16-fork.6 | Bounded transport rotation (detectability hardening) |
| v16-fork.7 | `GameDirectory` GQL persisted-query hash update (matches upstream `7f09d3a`) |
| v16-fork.8 | Wayland/Linux UI-freeze fix (cherry-picked `3aec843`, validated on WSL2/WSLg); native Polish/Chinese `invalidate`-button translations |
| v16-fork.9 (unreleased) | October Twitch fixes, automatic updates, session recovery, tray startup, timestamped logs, persistent progress warnings/checkmark and reduced image retention; Windows rebuilt 2026-10-13, user reports working |

## 10. Upstream engagement (relationship: track master, prefer upstream fixes, MIT)

- **PR [#1103](https://github.com/DevilXD/TwitchDropsMiner/pull/1103)** — Hungarian translation. **Merged** upstream 2026-07-11.
- **Issue [#1099](https://github.com/DevilXD/TwitchDropsMiner/issues/1099)** — watchdog design offered + detectability Q answered. DevilXD shipped his own independent Spade fix (`4148c71`, same day as our PR); issue still open upstream as of 2026-07-21 pending his confirmation.
- **Issue [#1081](https://github.com/DevilXD/TwitchDropsMiner/issues/1081)** — Python 3.14-on-Windows verification reported; no reply yet.
- **PR [#1102](https://github.com/DevilXD/TwitchDropsMiner/pull/1102)** — our Spade fix; **closed unmerged** — DevilXD had already written his own equivalent fix (`4148c71`) before seeing ours.
- Upstream compatibility changes through `f693b0ca41301ac2282f3978713479efebe0490e`
  (2026-10-09) are ported in the fork.9 working tree. This is a source port, not a merge
  of upstream commit history. The local Windows rebuild is user-reported working
  (2026-10-13); no independent live Twitch verification or multi-day soak was run.

When upstream ships an official fix, `git pull` and prefer DevilXD's version; the fork features
are decoupled subscribers, so each can be re-offered as a focused PR on request.
