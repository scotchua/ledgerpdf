"""Frozen entry point for the desktop app's local PDF engine.

Keep this tiny. The real protocol remains ``workpaper_engine.cli`` so dev,
MCP, tests, and the packaged executable all exercise the same implementation.
"""

import sys

# A frozen watcher must start before the ordinary CLI imports native PDF
# parsers. The control FD and original process identity are verified there.
if len(sys.argv) == 5 and sys.argv[1] == "--watch-inspection-parent":
    from workpaper_engine.inspection_guard import watcher_main
    raise SystemExit(watcher_main())

from workpaper_engine.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
