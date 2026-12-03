"""Run a LedgerPDF verification command and detect macOS foreground activation.

Usage from the repository root:
    engine/.venv/bin/python spike/check_background_verification.py npm run verify:inspectors
    engine/.venv/bin/python spike/check_background_verification.py --packaged npm run verify:package

Only a matching Electron bundle's activity is counted or printed.
"""
import argparse
from pathlib import Path
import platform
import subprocess
import sys

from AppKit import NSWorkspace, NSWorkspaceDidActivateApplicationNotification
from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop
from Quartz import (CGWindowListCopyWindowInfo, kCGNullWindowID,
                    kCGWindowListOptionOnScreenOnly, kCGWindowOwnerPID,
                    kCGWindowLayer)

APP = Path(__file__).resolve().parents[1] / "app"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packaged", action="store_true", help="Observe this checkout's built LedgerPDF.app")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command:
        parser.error("Supply the verification command.")
    arch = {"x86_64": "x64"}.get(platform.machine(), platform.machine())
    bundle = (APP / "release" / f"mac-{arch}" / "LedgerPDF.app" if args.packaged
              else APP / "node_modules/electron/dist/Electron.app").resolve()
    if not bundle.is_dir():
        parser.error(f"Build the app first. Missing {bundle}")

    def is_test_app(application):
        return bool(application and application.bundleURL()
                    and Path(application.bundleURL().path()).resolve() == bundle)

    workspace = NSWorkspace.sharedWorkspace()
    signals = {"activations": 0, "visible_window": False}
    seen = set()

    def activated(note):
        if is_test_app(note.userInfo().get("NSWorkspaceApplicationKey")):
            signals["activations"] += 1

    center = workspace.notificationCenter()
    observer = center.addObserverForName_object_queue_usingBlock_(
        NSWorkspaceDidActivateApplicationNotification, None, None, activated)
    try:
        command = subprocess.Popen(args.command, cwd=APP)
        while command.poll() is None:
            if is_test_app(workspace.frontmostApplication()):
                signals["activations"] += 1
            running = {item.processIdentifier() for item in workspace.runningApplications() if is_test_app(item)}
            seen.update(running)
            if running:
                windows = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID) or []
                if any(w.get(kCGWindowOwnerPID) in running and w.get(kCGWindowLayer) == 0 for w in windows):
                    signals["visible_window"] = True
            NSRunLoop.currentRunLoop().runMode_beforeDate_(
                NSDefaultRunLoopMode, NSDate.dateWithTimeIntervalSinceNow_(0.05))
    finally:
        center.removeObserver_(observer)
    print(f"macOS observed {len(seen)} test app process(es), {signals['activations']} foreground "
          f"activation(s), visible test window: {signals['visible_window']}", flush=True)
    return command.returncode or int(not seen or bool(signals["activations"]) or signals["visible_window"])


if __name__ == "__main__":
    sys.exit(main())
