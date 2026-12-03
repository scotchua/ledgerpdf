"""Launch this checkout's Electron dev app without showing or activating a window.

The caller owns the returned process and must close it. Use with the repository's
check_background_verification.py monitor for an OS-level visibility assertion.
"""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import errno
import os
import signal
import socket
import subprocess
import time
import urllib.request

from playwright.sync_api import sync_playwright


@contextmanager
def hidden_test_directory(prefix: str):
    directory = TemporaryDirectory(prefix=prefix)
    try:
        yield Path(directory.name)
    finally:
        # A finishing Chromium helper can add a file during profile removal.
        deadline = time.monotonic() + 3
        while True:
            try:
                directory.cleanup()
                break
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop_test_browser(proc, browser_pid):
    """Wait for both npm and the Electron process that owns the hidden window."""
    def browser_in_group():
        if browser_pid is None:
            return False
        try:
            return os.getpgid(browser_pid) == proc.pid
        except ProcessLookupError:
            return False

    for sig, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 5)):
        if proc.poll() is not None and not browser_in_group():
            return
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if proc.poll() is not None and not browser_in_group():
                return
            time.sleep(0.05)
    raise RuntimeError("The isolated Electron test process did not exit")


@contextmanager
def hidden_electron(app: Path, binder: Path | None, userdata: Path, extra_env: dict[str, str] | None = None):
    """Yield a Playwright page attached by isolated CDP; stop only our process group."""
    cdp_port = free_port()
    # electron-vite uses Vite's 5173 default. Refuse a port collision instead of
    # silently sharing an unrelated dev server or creating a visible second app.
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 5173)) == 0:
            raise RuntimeError("Vite port 5173 is occupied; run this check when it is free")
    # These private, disposable profiles must never prompt to save a fixture at exit.
    env = {**os.environ, "WPT_DEV_CLOSE_DIALOG_HOLD_MS": "0",
           "WPT_DEV_CLOSE_DIALOG_RESPONSE": "discard", **(extra_env or {}), "WPT_DEV_USERDATA": str(userdata),
           "WPT_DEV_SHOW_WINDOW": "0",
           "ELECTRON_ENABLE_LOGGING": "1"}
    env.pop("WPT_DEV_REOPEN", None)
    if binder is not None:
        env["WPT_DEV_REOPEN"] = str(binder)
    log_path = userdata.parent / "electron.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w") as log:
      browser_pid = None
      proc = subprocess.Popen(
          ["npm", "run", "dev", "--", "--remoteDebuggingPort", str(cdp_port)],
          cwd=app, env=env, stdout=log, stderr=subprocess.STDOUT,
          text=True, start_new_session=True,
      )
      try:
        endpoint = f"http://127.0.0.1:{cdp_port}"
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Electron exited early ({proc.returncode})")
            try:
                with urllib.request.urlopen(endpoint + "/json/version", timeout=1) as response:
                    if response.status == 200:
                        break
            except (OSError, TimeoutError):
                time.sleep(0.2)
        else:
            raise RuntimeError("Timed out waiting for isolated Electron CDP")
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(endpoint)
            try:
                cdp = browser.new_browser_cdp_session()
                try:
                    processes = cdp.send("SystemInfo.getProcessInfo")["processInfo"]
                    pid, = [p["id"] for p in processes if p["type"] == "browser"]
                    if os.getpgid(pid) != proc.pid:
                        raise RuntimeError("The attached Electron browser is outside our test process group")
                    browser_pid = pid
                finally:
                    cdp.detach()
                pages = [page for context in browser.contexts for page in context.pages]
                if len(pages) != 1:
                    raise RuntimeError(f"Expected one hidden app page, found {len(pages)}")
                yield pages[0]
            finally:
                browser.close()
      finally:
          stop_test_browser(proc, browser_pid)
          if proc.returncode not in (0, -signal.SIGTERM):
              print(log_path.read_text()[-8000:])
