"""Run a verification command while checking the app never takes macOS focus.

Dev checks use a private, ad-hoc-signed background-only Electron.app clone. The
original Electron distribution and packaged LedgerPDF.app are never modified.
"""

import argparse
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import stat
from tempfile import TemporaryDirectory
import time
import uuid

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
def private_background_electron(source=ORIGINAL, *, packaged=False):
    if not source.is_dir():
        raise RuntimeError(f"Missing test source bundle: {source}")
    if packaged:
        _run("/usr/bin/codesign", "--verify", "--deep", "--strict", str(source))
        description = _run("/usr/bin/codesign", "-dv", "--verbose=4", str(source)).stderr
        if "Signature=adhoc" not in description.splitlines() or "(adhoc)" not in description:
            raise RuntimeError("Guarded package tests require a local ad-hoc build without hardened runtime")
        baseline = package_manifest(source)
    with TemporaryDirectory(prefix="wpt-electron-background-", dir="/private/tmp") as scratch:
        root = Path(scratch)
        dist = root / "dist"
        dist.mkdir()
        clone = dist / source.name
        copied = False
        for command in (("/bin/cp", "-cR"), ("/bin/cp", "-R")):
            try:
                _run(*command, str(source), str(clone))
                copied = True
                break
            except subprocess.CalledProcessError:
                shutil.rmtree(clone, ignore_errors=True)
        if not copied:
            raise RuntimeError("Could not prepare a private Electron test runtime")
        info = clone / "Contents/Info.plist"
        with info.open("rb") as stream:
            settings = plistlib.load(stream)
        if packaged:
            if package_manifest(clone) != baseline:
                raise RuntimeError("The private copy differs from the built package")
            settings["CFBundleIdentifier"] += ".background-verification." + uuid.uuid4().hex
        settings["LSBackgroundOnly"] = True
        with info.open("wb") as stream:
            plistlib.dump(settings, stream)

        sign = ["/usr/bin/codesign", "--force", "--sign", "-"]
        if not packaged:
            sign.append("--deep")
        entitlements = _entitlements(source)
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
            if plistlib.load(stream) != settings:
                raise RuntimeError("Private bundle settings changed during signing")
        executable = (clone / "Contents/MacOS" / source.stem).resolve()
        if not executable.is_file() or executable == (source / "Contents/MacOS" / source.stem).resolve():
            raise RuntimeError("Private Electron executable was not isolated")
        if packaged:
            after_signing = package_manifest(clone)
            changed = {name for name in baseline.keys() | after_signing.keys()
                       if baseline.get(name) != after_signing.get(name)}
            if changed - {"Contents/Info.plist", "Contents/MacOS/LedgerPDF", "Contents/_CodeSignature/CodeResources"}:
                raise RuntimeError("Signing changed a packaged resource or nested executable")
            # The top-level Mach-O contains the outer signature. Compare the actual
            # unsigned programs using disposable regular copies, including all slices.
            for original, normalized in ((source / "Contents/MacOS/LedgerPDF", root / "built"),
                                         (executable, root / "private")):
                shutil.copy2(original, normalized)
                _run("/usr/bin/codesign", "--remove-signature", str(normalized))
            if (root / "built").read_bytes() != (root / "private").read_bytes():
                raise RuntimeError("Background test executable differs beyond its signature")
            print("Verified background copy of the local package, including all nested resources", flush=True)
            try:
                yield clone.resolve(), executable, os.environ.copy()
            finally:
                if package_manifest(source) != baseline or package_manifest(clone) != after_signing:
                    raise RuntimeError("Package contents changed during verification")
            return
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


def package_manifest(bundle):
    entries = {}
    for path in bundle.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            if not path.resolve(strict=True).is_relative_to(bundle):
                raise RuntimeError("Package contains an external symbolic link")
            value = os.readlink(path)
        elif stat.S_ISREG(mode):
            with path.open("rb") as stream:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1 << 20), b""):
                    digest.update(chunk)
            value = digest.hexdigest()
        elif stat.S_ISDIR(mode):
            value = None
        else:
            raise RuntimeError("Unsupported filesystem entry in package")
        entries[str(path.relative_to(bundle))] = (mode, value)
    return entries


def monitor(command, bundle, executable, env, original=None):
    workspace = NSWorkspace.sharedWorkspace()
    original_executable = (original / "Contents/MacOS" / original.stem).resolve() if original else None
    if original and any(_matches(item, original, original_executable)
                        for item in workspace.runningApplications()):
        raise RuntimeError("Original Electron is running; isolated check refused")
    signals = {"activations": 0, "visible_window": False, "unexpected_original": False}
    seen = set()
    start = time.monotonic()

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
    parser.add_argument("--packaged", action="store_true", help="Verify a local package through a private background-only copy")
    parser.add_argument("--prepare-only", action="store_true", help="Verify private runtime without launching")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.packaged and not args.command and not args.prepare_only:
        parser.error("Supply the verification command.")
    if args.packaged:
        if args.command and args.command not in (["npm", "run", "verify:package"], ["node", "scripts/verify-package.mjs"]):
            parser.error("Packaged mode runs the built-in verifier; omit the extra command")
        arch = {"x86_64": "x64"}.get(platform.machine(), platform.machine())
        bundle = (APP / "release" / f"mac-{arch}" / "LedgerPDF.app").resolve()
        if not bundle.is_dir():
            parser.error(f"Build the app first. Missing {bundle}")
        verifier = ["node", "scripts/verify-package.mjs"]
        with private_background_electron(bundle, packaged=True) as (clone, executable, env):
            subprocess.run([*verifier, "--inspect-only"], check=True, cwd=APP)
            if args.prepare_only:
                return 0
            return monitor([*verifier, "--background-copy", str(clone)], clone, executable, env, bundle)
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
