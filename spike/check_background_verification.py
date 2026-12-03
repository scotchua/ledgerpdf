"""Run a verification command while checking the app never takes macOS focus.

Dev checks use a private, ad-hoc-signed background-only Electron.app clone. The
original Electron distribution and packaged LedgerPDF.app are never modified.
"""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from AppKit import NSWorkspace, NSWorkspaceDidActivateApplicationNotification
from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop
from Quartz import (CGWindowListCopyWindowInfo, kCGNullWindowID,
                    kCGWindowListOptionOnScreenOnly, kCGWindowOwnerPID,
                    kCGWindowLayer)

APP = Path(__file__).resolve().parents[1] / "app"
ORIGINAL = (APP / "node_modules/electron/dist/Electron.app").resolve()


def _run(*args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs)


def _path(url):
    return Path(url.path()).resolve() if url else None


def _matches(application, bundle, executable):
    return bool(application and (
        _path(application.bundleURL()) == bundle or
        _path(application.executableURL()) == executable))


def _entitlements(source):
    result = subprocess.run(
        ["/usr/bin/codesign", "-d", "--entitlements", ":-", str(source)],
        capture_output=True)
    if result.returncode:
        raise RuntimeError("Could not inspect Electron signing entitlements")
    raw = result.stdout.strip()
    if not raw:
        return None
    try:
        parsed = plistlib.loads(raw)
    except Exception as exc:
        raise RuntimeError("Electron signing entitlements were unreadable") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("Electron signing entitlements were invalid")
    return parsed


@contextmanager
def private_background_electron():
    if not ORIGINAL.is_dir():
        raise RuntimeError("Build the app first; Electron.app is missing")
    with TemporaryDirectory(prefix="wpt-electron-background-", dir="/private/tmp") as scratch:
        root = Path(scratch)
        dist = root / "dist"
        dist.mkdir()
        clone = dist / "Electron.app"
        copied = False
        for command in (("/bin/cp", "-cR"), ("/bin/cp", "-R")):
            try:
                _run(*command, str(ORIGINAL), str(clone))
                copied = True
                break
            except subprocess.CalledProcessError:
                shutil.rmtree(clone, ignore_errors=True)
        if not copied:
            raise RuntimeError("Could not prepare a private Electron test runtime")
        info = clone / "Contents/Info.plist"
        with info.open("rb") as stream:
            settings = plistlib.load(stream)
        settings["LSBackgroundOnly"] = True
        with info.open("wb") as stream:
            plistlib.dump(settings, stream)

        sign = ["/usr/bin/codesign", "--force", "--deep", "--sign", "-"]
        entitlements = _entitlements(ORIGINAL)
        if entitlements:
            entitlements_file = root / "entitlements.plist"
            with entitlements_file.open("wb") as stream:
                plistlib.dump(entitlements, stream)
            sign += ["--entitlements", str(entitlements_file)]
        try:
            _run(*sign, str(clone))
            _run("/usr/bin/codesign", "--verify", "--deep", "--strict", str(clone))
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("Private Electron signing failed verification") from exc
        with info.open("rb") as stream:
            if plistlib.load(stream).get("LSBackgroundOnly") is not True:
                raise RuntimeError("Private Electron is not background-only")
        executable = (clone / "Contents/MacOS/Electron").resolve()
        if not executable.is_file() or executable == (ORIGINAL / "Contents/MacOS/Electron").resolve():
            raise RuntimeError("Private Electron executable was not isolated")
        env = {**os.environ, "ELECTRON_EXEC_PATH": str(executable),
               "ELECTRON_OVERRIDE_DIST_PATH": str(dist)}
        try:
            resolved = _run("node", "-e", "process.stdout.write(require('electron'))",
                            cwd=APP, env=env).stdout
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("Private Electron module resolution failed") from exc
        if Path(resolved).resolve() != executable:
            raise RuntimeError("Electron module did not resolve to the private executable")
        print(f"Verified private background Electron: {executable}", flush=True)
        yield clone.resolve(), executable, env


def monitor(command, bundle, executable, env, original=None):
    workspace = NSWorkspace.sharedWorkspace()
    if original and any(_matches(item, original, (original / "Contents/MacOS/Electron").resolve())
                        for item in workspace.runningApplications()):
        raise RuntimeError("Original Electron is running; isolated check refused")
    signals = {"activations": 0, "visible_window": False, "unexpected_original": False}
    seen = set()
    start = time.monotonic()
    original_executable = ((original / "Contents/MacOS/Electron").resolve() if original else None)

    def activated(note):
        application = note.userInfo().get("NSWorkspaceApplicationKey")
        if _matches(application, bundle, executable):
            signals["activations"] += 1
            print(f"Foreground activation: test PID {application.processIdentifier()} "
                  f"at +{time.monotonic() - start:.2f}s", flush=True)
        elif original and _matches(application, original, original_executable):
            signals["unexpected_original"] = True
            print(f"Unexpected original Electron activation: PID {application.processIdentifier()} "
                  f"at +{time.monotonic() - start:.2f}s", flush=True)

    center = workspace.notificationCenter()
    observer = center.addObserverForName_object_queue_usingBlock_(
        NSWorkspaceDidActivateApplicationNotification, None, None, activated)
    child = None
    last_frontmost = None
    try:
        child = subprocess.Popen(command, cwd=APP, env=env)
        while child.poll() is None:
            frontmost = workspace.frontmostApplication()
            if _matches(frontmost, bundle, executable):
                signals["activations"] += 1
                pid = frontmost.processIdentifier()
                if pid != last_frontmost:
                    print(f"Foreground test PID {pid} at +{time.monotonic() - start:.2f}s", flush=True)
                last_frontmost = pid
            else:
                last_frontmost = None
            running = {item.processIdentifier() for item in workspace.runningApplications()
                       if _matches(item, bundle, executable)}
            seen.update(running)
            if original and any(_matches(item, original, original_executable)
                                for item in workspace.runningApplications()):
                signals["unexpected_original"] = True
            if running:
                windows = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID) or []
                if any(w.get(kCGWindowOwnerPID) in running and w.get(kCGWindowLayer) == 0 for w in windows):
                    signals["visible_window"] = True
            NSRunLoop.currentRunLoop().runMode_beforeDate_(
                NSDefaultRunLoopMode, NSDate.dateWithTimeIntervalSinceNow_(0.05))
    finally:
        center.removeObserver_(observer)
    print(f"macOS observed {len(seen)} test app process(es) PIDs {sorted(seen)}, "
          f"{signals['activations']} foreground activation(s), visible test window: "
          f"{signals['visible_window']}, unexpected original Electron: "
          f"{signals['unexpected_original']}", flush=True)
    return child.returncode or int(not seen or signals["activations"] or
                                   signals["visible_window"] or signals["unexpected_original"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packaged", action="store_true", help="Observe built LedgerPDF.app")
    parser.add_argument("--prepare-only", action="store_true", help="Verify private runtime without launching")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command and not args.prepare_only:
        parser.error("Supply the verification command.")
    if args.packaged:
        if args.prepare_only:
            parser.error("--prepare-only applies only to dev Electron")
        arch = {"x86_64": "x64"}.get(platform.machine(), platform.machine())
        bundle = (APP / "release" / f"mac-{arch}" / "LedgerPDF.app").resolve()
        if not bundle.is_dir():
            parser.error(f"Build the app first. Missing {bundle}")
        return monitor(args.command, bundle, (bundle / "Contents/MacOS/LedgerPDF").resolve(), os.environ.copy())
    with private_background_electron() as (bundle, executable, env):
        if args.prepare_only:
            return 0
        return monitor(args.command, bundle, executable, env, ORIGINAL)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Background verification refused: {exc}", file=sys.stderr)
        sys.exit(2)
