from __future__ import annotations

# import an additional thing for proper PyInstaller freeze support
from multiprocessing import freeze_support


if __name__ == "__main__":
    freeze_support()
    import io
    import os
    import sys
    import signal
    import asyncio
    import logging
    import platform
    from datetime import datetime
    from logging.handlers import RotatingFileHandler
    import argparse
    import warnings
    import traceback
    from typing import NoReturn, TYPE_CHECKING

    from auto_update import handle_update_command, launch_update
    handle_update_command()

    # NOTE: tkinter must not be imported in headless mode - servers usually don't have it
    # available at all. The flag has to be peeked at before the parser is even constructed,
    # because the GUI parser requires tkinter for its message boxes.
    HEADLESS: bool = "--headless" in sys.argv[1:]
    if not HEADLESS:
        import tkinter as tk
        from tkinter import messagebox

    import truststore
    truststore.inject_into_ssl()

    from translate import _
    from twitch import Twitch
    from settings import Settings
    from update_check import update_check_loop
    from version import __version__, FORK_VERSION
    from exceptions import CaptchaRequired
    from utils import lock_file, resource_path, set_root_icon
    from constants import LOGGING_LEVELS, SELF_PATH, FILE_FORMATTER, LOG_PATH, LOCK_PATH

    if TYPE_CHECKING:
        from _typeshed import SupportsWrite

    warnings.simplefilter("default", ResourceWarning)

    # import tracemalloc
    # tracemalloc.start(3)

    if sys.version_info < (3, 10):
        raise RuntimeError("Python 3.10 or higher is required")

    # Suppress X11 Input Method registration on Linux to prevent
    # XWayland/Mutter lockups during heavy Tkinter layout updates.
    if sys.platform.startswith("linux") and "XMODIFIERS" not in os.environ:
        os.environ["XMODIFIERS"] = "@im=none"

    # NOTE: only used in GUI mode - headless mode uses a plain console parser instead
    class Parser(argparse.ArgumentParser):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self._message: io.StringIO = io.StringIO()

        def _print_message(self, message: str, file: SupportsWrite[str] | None = None) -> None:
            self._message.write(message)
            # print(message, file=self._message)

        def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
            try:
                super().exit(status, message)  # sys.exit(2)
            finally:
                messagebox.showerror("Argument Parser Error", self._message.getvalue())

    class ParsedArgs(argparse.Namespace):
        _verbose: int
        _debug_ws: bool
        _debug_gql: bool
        log: bool
        tray: bool
        dump: bool
        headless: bool

        # TODO: replace int with union of literal values once typeshed updates
        @property
        def logging_level(self) -> int:
            return LOGGING_LEVELS[min(self._verbose, 4)]

        @property
        def debug_ws(self) -> int:
            """
            If the debug flag is True, return DEBUG.
            If the main logging level is DEBUG, return INFO to avoid seeing raw messages.
            Otherwise, return NOTSET to inherit the global logging level.
            """
            if self._debug_ws:
                return logging.DEBUG
            elif self._verbose >= 4:
                return logging.INFO
            return logging.NOTSET

        @property
        def debug_gql(self) -> int:
            if self._debug_gql:
                return logging.DEBUG
            elif self._verbose >= 4:
                return logging.INFO
            return logging.NOTSET

    # handle input parameters
    parser: argparse.ArgumentParser
    if HEADLESS:
        # console mode: the default parser output (stdout/stderr) works just fine
        parser = argparse.ArgumentParser(
            SELF_PATH.name,
            description="A program that allows you to mine timed drops on Twitch.",
        )
    else:
        # NOTE: parser output is shown via message box
        # we also need a dummy invisible window for the parser
        root = tk.Tk()
        root.overrideredirect(True)
        root.withdraw()
        set_root_icon(root, resource_path("icons/pickaxe.ico"))
        root.update()
        parser = Parser(
            SELF_PATH.name,
            description="A program that allows you to mine timed drops on Twitch.",
        )
    parser.add_argument("--version", action="version", version=f"v{__version__}")
    parser.add_argument("-v", dest="_verbose", action="count", default=0)
    visibility = parser.add_mutually_exclusive_group()
    visibility.add_argument("--tray", dest="tray", action="store_true", default=True,
                            help="start in the system tray (default)")
    visibility.add_argument("--window", dest="tray", action="store_false",
                            help="show the main window on startup")
    log_options = parser.add_mutually_exclusive_group()
    log_options.add_argument("--log", dest="log", action="store_true", default=True,
                             help="save a timestamped session log (default)")
    log_options.add_argument("--no-log", dest="log", action="store_false",
                             help="disable session log files")
    parser.add_argument("--dump", action="store_true")
    parser.add_argument(
        "--headless", action="store_true", help="run without any GUI (console output only)"
    )
    # undocumented debug args
    parser.add_argument(
        "--debug-ws", dest="_debug_ws", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--debug-gql", dest="_debug_gql", action="store_true", help=argparse.SUPPRESS
    )
    args = parser.parse_args(namespace=ParsedArgs())
    # load settings
    try:
        settings = Settings(args)
    except Exception:
        settings_error = (
            f"There was an error while loading the settings file:\n\n{traceback.format_exc()}"
        )
        if HEADLESS:
            print(settings_error, file=sys.stderr)
        else:
            messagebox.showerror("Settings error", settings_error)
        sys.exit(4)
    if not HEADLESS:
        # dummy window isn't needed anymore
        root.destroy()
        del root
    # get rid of unneeded objects
    del parser

    # client run
    async def main():
        # set language
        try:
            _.set_language(settings.language)
        except ValueError:
            # this language doesn't exist - stick to English
            pass

        # Keep file diagnostics at INFO by default without flooding the GUI.
        if settings.logging_level > logging.DEBUG:
            logging.getLogger().addHandler(logging.NullHandler())
        logger = logging.getLogger("TwitchDrops")
        logger.setLevel(min(settings.logging_level, logging.INFO))
        if settings.log:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf8",
            )
            handler.setFormatter(FILE_FORMATTER)
            logger.addHandler(handler)
        logging.getLogger("TwitchDrops.gql").setLevel(settings.debug_gql)
        logging.getLogger("TwitchDrops.websocket").setLevel(settings.debug_ws)
        logger.info(
            "Session started: version=%s upstream=%s Python=%s platform=%s pid=%s "
            "headless=%s tray=%s timezone=%s",
            FORK_VERSION, __version__, platform.python_version(), sys.platform,
            os.getpid(), settings.headless, settings.tray,
            datetime.now().astimezone().strftime("%z"),
        )

        exit_status = 0
        client = Twitch(settings)
        if settings.log:
            client.print(_("gui", "logging", "session_file").format(path=LOG_PATH))
        # Keep updates available across reloads, login failures and a terminated miner.
        update_task = asyncio.create_task(update_check_loop(client))
        loop = asyncio.get_running_loop()

        def log_async_error(_loop, context) -> None:
            exc = context.get("exception")
            logger.error(
                "Async task failure: %s", context.get("message", "Unknown error"),
                exc_info=(type(exc), exc, exc.__traceback__) if exc is not None else None,
            )

        loop.set_exception_handler(log_async_error)
        if sys.platform == "linux":
            loop.add_signal_handler(signal.SIGINT, lambda *_: client.gui.close())
            loop.add_signal_handler(signal.SIGTERM, lambda *_: client.gui.close())
        elif settings.headless:
            # NOTE: loop.add_signal_handler isn't supported outside of unix platforms,
            # so handle Ctrl+C (and console termination) via the signal module instead
            def _signal_close(*_args) -> None:
                loop.call_soon_threadsafe(client.gui.close)
            signal.signal(signal.SIGINT, _signal_close)
            signal.signal(signal.SIGTERM, _signal_close)
        try:
            await client.run()
        except CaptchaRequired:
            logger.error("Mining stopped: interactive login/CAPTCHA required")
            exit_status = 1
            client.prevent_close()
            client.print(_("error", "captcha"))
        except Exception:
            logger.exception("Mining stopped with a fatal error")
            exit_status = 1
            client.prevent_close()
            client.print("Fatal error encountered:\n")
            client.print(traceback.format_exc())
        finally:
            if sys.platform == "linux":
                loop.remove_signal_handler(signal.SIGINT)
                loop.remove_signal_handler(signal.SIGTERM)
            elif settings.headless:
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
            client.print(_("gui", "status", "exiting"))
            await client.shutdown()
        if not client.gui.close_requested:
            # user didn't request the closure
            client.gui.tray.change_icon("error")
            client.print(_("status", "terminated"))
            client.gui.status.update(_("gui", "status", "terminated"))
            # notify the user about the closure
            client.gui.grab_attention(sound=True)
            if settings.headless:
                # there's no window to keep open for the user to read the error from -
                # the console output persists on its own, so just request the closure
                client.gui.close()
        await client.gui.wait_until_closed()
        update_task.cancel()
        await asyncio.gather(update_task, return_exceptions=True)
        # save the application state
        # NOTE: we have to do it after wait_until_closed,
        # because the user can alter some settings between app termination and closing the window
        client.save(force=True)
        if client.pending_update is not None:
            try:
                launch_update(client.pending_update)
            except Exception:
                logger.exception("Could not launch update installer")
                client.print(_("gui", "update", "failed"))
                exit_status = 1
        client.gui.stop()
        client.gui.close_window()
        logger.info("Session ended: exit_status=%s update_pending=%s",
                    exit_status, client.pending_update is not None)
        sys.exit(exit_status)

    try:
        # use lock_file to check if we're not already running
        success, file = lock_file(LOCK_PATH)
        if not success:
            # already running - exit
            sys.exit(3)

        asyncio.run(main())
    except Exception:
        logging.getLogger("TwitchDrops").exception("Application startup/shutdown failure")
        raise
    finally:
        file.close()
        logging.shutdown()
