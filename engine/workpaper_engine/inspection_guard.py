"""Stdlib-only process memory guards for read-only PDF inspection.

The macOS watcher starts through this module before the frozen sidecar imports
pikepdf, PDFium, or the ordinary command router.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import os
import selectors
import signal
import subprocess
import sys
import time

MAX_PEAK_RSS_BYTES = 768 * 1024 * 1024
MAC_SAMPLE_SECONDS = 0.05

class _RusageV4Prefix(ctypes.Structure):
    # The first fields of the public macOS SDK's struct rusage_info_v4.
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups",
            "pageins", "wired_size", "resident_size", "phys_footprint",
            "proc_start_abstime", "proc_exit_abstime",
        )
    ]


def _mac_footprint(pid: int) -> tuple[int, int] | None:
    """Physical footprint and process start identity, or None if PID exited."""
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    func = libproc.proc_pid_rusage
    func.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    func.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(512)  # Larger than rusage_info_v4.
    if func(pid, 4, buffer) != 0:  # RUSAGE_INFO_V4
        if ctypes.get_errno() == 3:  # ESRCH: the original parent exited.
            return None
        raise RuntimeError("The inspection memory monitor cannot measure its parent.")
    value = _RusageV4Prefix.from_buffer_copy(buffer)
    if not value.proc_start_abstime or not value.phys_footprint:
        raise RuntimeError("The inspection memory monitor received an invalid measurement.")
    return int(value.phys_footprint), int(value.proc_start_abstime)


def watch_inspection_parent(parent: int, start: int, control_fd: int,
                            cap_bytes: int = MAX_PEAK_RSS_BYTES) -> int:
    """Separate macOS watchdog process; called only by the CLI's private mode."""
    if (sys.platform != "darwin" or parent <= 1 or start <= 0 or control_fd < 3 or
            not 1 <= cap_bytes <= MAX_PEAK_RSS_BYTES or os.getppid() != parent):
        return 1
    try:
        initial = _mac_footprint(parent)
        if initial is None or initial[1] != start or os.getppid() != parent:
            return 1
        os.set_blocking(control_fd, False)
        # The parent waits for this handshake before opening either parser.
        os.write(1, b"READY\n")
        while os.getppid() == parent:
            try:
                control = os.read(control_fd, 1)
            except BlockingIOError:
                control = None
            if control == b"":
                return 0  # The parent finished and closed its private pipe.
            if control is not None:
                return 1
            current = _mac_footprint(parent)
            if current is None or current[1] != start:
                return 0  # PID exited or was reused: never signal a new task.
            if current[0] > cap_bytes and os.getppid() == parent:
                os.kill(parent, signal.SIGKILL)
                return 0
            time.sleep(MAC_SAMPLE_SECONDS)
    except (OSError, RuntimeError):
        # Without a fresh start-identity measurement, never signal a PID.
        # The parser checks the monitor's exit status before any successful
        # reply; its host also has a bounded wall-clock kill.
        return 1
    finally:
        try:
            os.close(control_fd)
        except OSError:
            pass
    return 0


def _attach_windows_job(kernel=None):
    """Install a process-memory hard limit in a nested Windows Job Object.

    Windows 8+ can nest jobs. A host that disallows nesting causes a clear
    refusal before native PDF parsing, rather than an unbounded inspection.
    No terminate-on-close flag is set: closing our handle after inspection
    cannot terminate the host or the process.
    """
    if kernel is None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class IOCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits), ("IoInfo", IOCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    if ctypes.sizeof(ExtendedLimits) != 144 or ExtendedLimits.ProcessMemoryLimit.offset != 112:
        raise ValueError("The PDF cannot be inspected without a memory limit.")
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    kernel.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                               ctypes.c_void_p, ctypes.c_uint32]
    kernel.SetInformationJobObject.restype = ctypes.c_int
    kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel.AssignProcessToJobObject.restype = ctypes.c_int
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int

    kernel.GetErrorMode.argtypes = []
    kernel.GetErrorMode.restype = ctypes.c_uint32
    kernel.SetErrorMode.argtypes = [ctypes.c_uint32]
    kernel.SetErrorMode.restype = ctypes.c_uint32
    # Suppress ordinary OS fault reporting. Host crash collectors and fast-fail
    # handling still require validation on a Windows deployment.
    kernel.SetErrorMode(kernel.GetErrorMode() | 0x0002)
    if not kernel.GetErrorMode() & 0x0002:
        raise ValueError("The PDF cannot be inspected without private crash handling.")
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ValueError("The PDF cannot be inspected without a memory limit.")
    try:
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        limits.ProcessMemoryLimit = MAX_PEAK_RSS_BYTES
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits),
                                              ctypes.sizeof(limits)):
            raise RuntimeError("job limit not installed")
        if not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
            raise RuntimeError("process not assigned to capped job")
    except (OSError, RuntimeError):
        kernel.CloseHandle(handle)
        raise ValueError("The PDF cannot be inspected without a memory limit.") from None
    return kernel, handle


@contextmanager
def _linux_inspection_limits():
    import resource
    libc = ctypes.CDLL(None, use_errno=True)
    # Linux may pipe core dumps to a collector even when RLIMIT_CORE is zero.
    # PR_SET_DUMPABLE disables kernel dump generation for the parser process.
    if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        raise ValueError("The PDF cannot be inspected without private crash handling.")
    core_limits = resource.getrlimit(resource.RLIMIT_CORE)
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    cap = min(2 * 1024 * 1024 * 1024, hard if hard >= 0 else 2 * 1024 * 1024 * 1024)
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, core_limits[1]))
        resource.setrlimit(resource.RLIMIT_AS, (min(soft, cap) if soft >= 0 else cap, hard))
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_AS, (soft, hard))
        # Freed parser memory can still contain PDF bytes. The one-shot worker
        # keeps dump suppression through JSON serialization and process exit.


@contextmanager
def _memory_guard():
    monitor = None
    control_writer = None
    windows_job = None
    if sys.platform == "darwin":
        parent = os.getpid()
        measured = _mac_footprint(parent)
        if parent <= 1 or measured is None:
            raise ValueError("The PDF cannot be inspected without its memory monitor.")
        start = measured[1]
        control_reader, control_writer = os.pipe()
        if getattr(sys, "frozen", False):
            args = [sys.executable, "--watch-inspection-parent", str(parent),
                    str(start), str(control_reader)]
        else:
            args = [sys.executable, "-m", "workpaper_engine.inspection_guard",
                    "--watch-inspection-parent", str(parent), str(start), str(control_reader)]
        try:
            monitor = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       close_fds=True, pass_fds=(control_reader,))
            os.close(control_reader)
            control_reader = -1
            with selectors.DefaultSelector() as selector:
                selector.register(monitor.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=2):
                    raise RuntimeError("monitor startup timed out")
                if monitor.stdout.readline(16) != b"READY\n" or monitor.poll() is not None:
                    raise RuntimeError("monitor startup failed")
        except (OSError, RuntimeError):
            if control_reader >= 0:
                os.close(control_reader)
            if control_writer is not None:
                os.close(control_writer)
                control_writer = None
            if monitor is not None:
                monitor.kill()
                monitor.wait(timeout=2)
            raise ValueError("The PDF cannot be inspected without its memory monitor.") from None
    elif sys.platform.startswith("linux"):
        with _linux_inspection_limits():
            yield
        return
    elif sys.platform == "win32":
        try:
            windows_job = _attach_windows_job()
        except (OSError, AttributeError):
            raise ValueError("The PDF cannot be inspected without a memory limit.") from None
    else:
        raise ValueError("The PDF cannot be inspected without a memory limit.")
    try:
        yield
        if monitor is not None and monitor.poll() is not None:
            raise ValueError("The PDF memory monitor stopped unexpectedly.")
    finally:
        if control_writer is not None:
            os.close(control_writer)
        if monitor is not None:
            try:
                monitor.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                monitor.terminate()
                try:
                    monitor.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    monitor.kill()
                    monitor.wait(timeout=1)
            if monitor.stdout is not None:
                monitor.stdout.close()
        if windows_job is not None:
            kernel, handle = windows_job
            kernel.CloseHandle(handle)


def _check_peak_memory() -> None:
    """Refuse further native work after a high resident peak, where measurable.

    This is defense in depth alongside the macOS sampled sibling monitor,
    Linux RLIMIT_AS, or Windows process-memory Job Object installed before
    native parsing. The macOS monitor can overshoot between 50 ms samples.
    """
    if sys.platform == "win32":
        return  # The Job Object is the Windows hard-bound mechanism.
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform.startswith("linux"):
        peak *= 1024  # Linux reports KiB; macOS reports bytes.
    if peak > MAX_PEAK_RSS_BYTES:
        raise ValueError("The PDF exceeds the inspection memory budget.")


def watcher_main() -> int:
    if len(sys.argv) != 5 or sys.argv[1] != "--watch-inspection-parent":
        return 1
    try:
        return watch_inspection_parent(int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]))
    except ValueError:
        return 1


if __name__ == "__main__":
    raise SystemExit(watcher_main())
