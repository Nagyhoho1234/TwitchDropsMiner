# Project Instructions

Fork of [DevilXD/TwitchDropsMiner](https://github.com/DevilXD/TwitchDropsMiner) — bridge fork,
QoL + fixes on top of upstream, not long-term maintained. Public fork:
https://github.com/Nagyhoho1234/TwitchDropsMiner (`fork` remote). Upstream is `origin`.

**Read [DEVELOPMENT.md](DEVELOPMENT.md) before touching fork-specific code** — it's the full
engineering handoff: event-bus architecture, event catalog, watch transports + rotation
watchdog, feature modules (webhooks.py/update_check.py/headless.py), the translation `#`-marker
system, build/verify/release steps, release history, and upstream engagement tracking. This
file only covers what a session needs before it even opens that doc.

## Current local state — 2026-10-13

`v16-fork.9` remains unreleased. The Windows executable in
`dist/Twitch Drops Miner (by DevilXD).exe` was rebuilt successfully with
`env310/Scripts/python.exe -m PyInstaller --clean --noconfirm build.spec`
(Python 3.10.11, PyInstaller 6.21.0). The user reports that it seems to be working.

Included changes: October upstream Twitch compatibility through `99d12fd` (including
Chrome 156 / Android `31.8.0` UAs and `zendriver` browser login for GUI, with OAuth
device-code fallback retained for `--headless`), updates from the personal
GitHub fork for packaged clients, long-session recovery, tray-first startup,
timestamped session logs, one tray warning per uninterrupted stall, a persistent
Kimenet notice until confirmed recovery, a green checkmark retained between
confirmation events, and thumbnail-only caching with heavy views released when hidden.

No measured RAM reduction, multi-day stability result, automated test result or
packaged updater test is available. No macOS/Linux build or release publication was
performed in this session. See [DEVELOPMENT.md](DEVELOPMENT.md#local-delivery-status--2026-10-13)
for the delivery record. The diagnostic copy of the deployed application was not modified.

## Hard rules

- **Git identity for commits/pushes to this repo MUST be `Nagyhoho1234
  <Nagyhoho1234@users.noreply.github.com>`** — never the global git identity (real name/email).
  Use `git -c user.name=... -c user.email=...` per-command, don't change global config.
- **Don't build with a Conda/Anaconda `python`** (e.g. ArcGIS Pro's). PyInstaller silently
  drops Tcl/Tk DLLs and the exe dies with `DLL load failed while importing _tkinter`. Always
  build from `env310\` (python.org Python 3.10, matches upstream CI).
- **Before rebuilding the exe, check if it's already running**
  (`tasklist //FI "IMAGENAME eq Twitch Drops Miner*"`) — PyInstaller can't overwrite a running
  exe. Ask before killing a live mining session; relaunch it after rebuilding if you stopped it.
- **When upstream ships its own fix for something this fork patches, prefer upstream's version**
  — check `git fetch origin && git log master..origin/master` for what's new, diff against our
  equivalent, and only port what's genuinely missing (see DEVELOPMENT.md §10 for the tracked
  upstream threads).
- Release flow is documented in DEVELOPMENT.md §7: bump `FORK_VERSION`, update the
  changelog, perform authorized checks, then publish the matching version tag to the
  personal fork. The tag workflow assembles and publishes the stable release.
  A local rebuild or source push alone does not deploy an update to clients.
- **A release isn't done until it has all 6 platform builds** (Windows, macOS, Linux
  PyInstaller+AppImage × x86_64/aarch64), not just the Windows exe built locally. v16-fork.8
  shipped Windows-only at first and had to be patched after the fact. Use the current
  stable-tag workflow (§7), which waits for all six builds before publishing.
- Never commit secrets: `dist/cookies.jar`, `dist/settings.json`, `env310/`, `env314/`, `dist/`
  are git-ignored local-only — keep it that way.

## Verification before shipping

Run these workloads only when execution or testing is explicitly requested. A
documentation update does not authorize builds, tests, launches or publication.
For authorized Windows commands, use the console-free launcher described in the
user's AGENTS instructions; do not open flashing PowerShell/cmd windows.

```
env310\Scripts\python -c "import py_compile,glob; [py_compile.compile(f,doraise=True) for f in glob.glob('*.py')]"
env310\Scripts\python -c "import twitch, gui, headless, webhooks, update_check"
env310\Scripts\python -c "import sys; sys.modules['tkinter']=None; import headless"
env310\Scripts\python check_progress.py   # independent server-side progress check — trust this over the GUI
```

## CI

The current `.github/workflows/ci.yml` ("Build") defines Windows, macOS and Linux
(PyInstaller + AppImage, x86_64/aarch64) packages. Master pushes and manual builds
refresh the rolling `dev-build` prerelease. Stable version tags use a separate job
that waits for all six packages, uploads them to a draft, then publishes it for
updater-enabled clients. The embedded `FORK_VERSION` must match the tag.

Historical observation (2026-07-25): push-triggered runs had not fired across the first
eight fork releases; a manual Build run succeeded. The new stable-tag workflow and
automatic trigger behavior were not exercised during the 2026-10-13 local rebuilds.
