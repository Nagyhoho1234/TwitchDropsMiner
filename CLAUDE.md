# Project Instructions

Fork of [DevilXD/TwitchDropsMiner](https://github.com/DevilXD/TwitchDropsMiner) — bridge fork,
QoL + fixes on top of upstream, not long-term maintained. Public fork:
https://github.com/Nagyhoho1234/TwitchDropsMiner (`fork` remote). Upstream is `origin`.

**Read [DEVELOPMENT.md](DEVELOPMENT.md) before touching fork-specific code** — it's the full
engineering handoff: event-bus architecture, event catalog, watch transports + rotation
watchdog, feature modules (webhooks.py/update_check.py/headless.py), the translation `#`-marker
system, build/verify/release steps, release history, and upstream engagement tracking. This
file only covers what a session needs before it even opens that doc.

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
- Release flow (bump `FORK_VERSION` in `version.py`, changelog entry, commit, rebuild, verify,
  `git push fork master`, `gh release create`) is documented in DEVELOPMENT.md §7 — follow it,
  don't improvise a different process.
- **A release isn't done until it has all 6 platform builds** (Windows, macOS, Linux
  PyInstaller+AppImage × x86_64/aarch64), not just the Windows exe built locally. v16-fork.8
  shipped Windows-only at first and had to be patched after the fact — trigger/confirm CI (§7
  step 6) and pull the rest over from the `dev-build` pre-release (§7 step 8) as part of every
  release, not as an afterthought.
- Never commit secrets: `dist/cookies.jar`, `dist/settings.json`, `env310/`, `env314/`, `dist/`
  are git-ignored local-only — keep it that way.

## Verification before shipping

```
env310\Scripts\python -c "import py_compile,glob; [py_compile.compile(f,doraise=True) for f in glob.glob('*.py')]"
env310\Scripts\python -c "import twitch, gui, headless, webhooks, update_check"
env310\Scripts\python -c "import sys; sys.modules['tkinter']=None; import headless"
env310\Scripts\python check_progress.py   # independent server-side progress check — trust this over the GUI
```

## CI

`.github/workflows/ci.yml` ("Build") builds Windows/macOS/Linux (PyInstaller + AppImage,
x86_64+aarch64) and refreshes a rolling `dev-build` pre-release on the fork. As of 2026-07-25 it
had never fired on any push to `fork/master` (0 runs across 8 releases) despite
`on: push: branches: [master]`; a manual `gh workflow run Build --repo
Nagyhoho1234/TwitchDropsMiner --ref master` ran clean. Not yet confirmed whether push-triggered
runs fire on their own — check on the next push and update this note.
