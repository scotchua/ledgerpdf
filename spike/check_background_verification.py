"""Run a LedgerPDF verification command and detect macOS foreground activation.

Usage from the repository root:
    engine/.venv/bin/python spike/check_background_verification.py npm run verify:inspectors

Only a matching Electron bundle's activity is counted or printed.
"""
from pathlib import Path
import subprocess
import sys

from AppKit import NSWorkspace, NSWorkspaceDidActivateApplicationNotification
from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop
from Quartz import (CGWindowListCopyWindowInfo, kCGNullWindowID,
                    kCGWindowListOptionOnScreenOnly, kCGWindowOwnerPID,
                    kCGWindowLayer)

APP = Path(__file__).resolve().parents[1] / "app"
BUNDLE = (APP / "node_modules/electron/dist/Electron.app").resolve()


def is_test_app(application):
    return bool(application and application.bundleURL()
                and Path(application.bundleURL().path()).resolve() == BUNDLE)


def main():
    if len(sys.argv) < 2:
        raise SystemExit("Supply the verification command.")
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
        command = subprocess.Popen(sys.argv[1:], cwd=APP)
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
