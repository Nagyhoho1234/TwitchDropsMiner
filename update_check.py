from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

import aiohttp

from auto_update import installation, cleanup_completed, new_stage, prepare_update
from translate import _
from version import FORK_VERSION

if TYPE_CHECKING:
    from twitch import Twitch
    from constants import JsonType

logger = logging.getLogger("TwitchDrops")
REPOSITORY = "Nagyhoho1234/TwitchDropsMiner"
RELEASES_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASE_PAGE = f"https://github.com/{REPOSITORY}/releases"
UPDATE_USER_AGENT = f"TwitchDropsMiner/{FORK_VERSION}"
INITIAL_DELAY: float = 15
CHECK_INTERVAL: float = 60 * 60


def _release_number(tag: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"v(\d+)-fork\.(\d+)", tag)
    return (int(match[1]), int(match[2])) if match else None


def _is_newer(remote_tag: str, local_tag: str) -> bool:
    remote = _release_number(remote_tag)
    local = _release_number(local_tag)
    # Unknown formats must never trigger arbitrary installs or downgrade loops.
    return remote is not None and local is not None and remote > local


async def _download(
    session: aiohttp.ClientSession, asset: JsonType, tag: str, stage: Path,
    proxy: str | None,
) -> Path:
    url = asset["browser_download_url"]
    prefix = f"{RELEASE_PAGE}/download/{quote(tag, safe='')}/"
    if not isinstance(url, str) or not url.startswith(prefix):
        raise ValueError("Asset URL does not belong to this fork release")
    digest = asset.get("digest") or ""
    if not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        raise ValueError("Release asset has no GitHub SHA-256 digest")
    expected_size = asset["size"]
    if not isinstance(expected_size, int) or expected_size <= 0:
        raise ValueError("Invalid release asset size")
    archive = stage / ("download.exe" if asset["name"].endswith(".exe") else "download.zip")
    checksum = hashlib.sha256()
    size = 0
    async with session.get(url, proxy=proxy, timeout=aiohttp.ClientTimeout(total=900)) as response:
        response.raise_for_status()
        with archive.open("wb") as output:
            async for block in response.content.iter_chunked(256 * 1024):
                size += len(block)
                if size > expected_size:
                    raise ValueError("Downloaded asset exceeds release size")
                checksum.update(block)
                output.write(block)
    if size != expected_size or checksum.hexdigest() != digest[7:].lower():
        raise ValueError("Release download failed size/SHA-256 verification")
    return archive


async def check_for_update(twitch: Twitch) -> None:
    stage: Path | None = None
    try:
        if twitch.pending_update is not None or twitch.gui.close_requested:
            return
        installed = installation()
        if installed is not None:
            cleanup_completed(installed[0])
        proxy = str(twitch.settings.proxy) or None
        # Dedicated session: Twitch cookies and authentication never reach GitHub.
        async with aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            headers={"User-Agent": UPDATE_USER_AGENT, "Accept": "application/vnd.github+json"},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as session:
            async with session.get(RELEASES_URL, proxy=proxy) as response:
                response.raise_for_status()
                data: JsonType = await response.json()
            if data.get("draft") or data.get("prerelease"):
                return
            tag = data.get("tag_name")
            if not isinstance(tag, str) or not _is_newer(tag, FORK_VERSION):
                return
            message = _("gui", "update", "available").format(version=tag)
            release_url = f"{RELEASE_PAGE}/tag/{quote(tag, safe='')}"
            twitch.print(f"{message}\n{release_url}")
            twitch.gui.tray.notify(message, "Update Available")
            if not twitch.settings.auto_update:
                return
            if installed is None:
                twitch.print(_("gui", "update", "manual"))
                return
            target, kind, asset_name = installed
            try:
                failure = json.loads((target.parent / "update-error.txt").read_text(encoding="utf8"))
            except (OSError, ValueError):
                failure = {}
            if failure.get("target") == str(target) and failure.get("tag") == tag:
                # A failed install must not create a restart/download loop.
                twitch.print(_("gui", "update", "failed"))
                return
            assets = {asset["name"]: asset for asset in data.get("assets", [])
                      if asset.get("state") == "uploaded"}
            asset = assets.get(asset_name)
            if asset is None and kind == "windows":
                # Earlier fork releases uploaded a direct exe instead of the CI ZIP.
                asset = assets.get("Twitch.Drops.Miner.by.DevilXD.exe")
            if asset is None:
                twitch.print(_("gui", "update", "missing_package"))
                return
            stage = new_stage(target)
            twitch.print(_("gui", "update", "downloading").format(version=tag))
            archive = await _download(session, asset, tag, stage, proxy)
            preparation = asyncio.create_task(asyncio.to_thread(
                prepare_update, stage, archive, target, kind, tag,
            ))
            try:
                request = await asyncio.shield(preparation)
            except asyncio.CancelledError:
                # Do not remove staging while the extraction thread still writes to it.
                await preparation
                raise
            # Settings may have changed while the download was in progress.
            if (not twitch.settings.update_check or not twitch.settings.auto_update
                    or twitch.gui.close_requested):
                return
            twitch.print(_("gui", "update", "restarting").format(version=tag))
            twitch.pending_update = request
            stage = None  # The exit helper now owns this staging directory.
            twitch.gui.close()
    except Exception:
        logger.warning("Update check/install preparation failed", exc_info=True)
        twitch.print(_("gui", "update", "failed"))
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)


async def update_check_loop(twitch: Twitch) -> None:
    await asyncio.sleep(INITIAL_DELAY)
    while not twitch.gui.close_requested:
        if twitch.settings.update_check:
            await check_for_update(twitch)
        await asyncio.sleep(CHECK_INTERVAL)
