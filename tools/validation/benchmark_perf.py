"""Measure real native PDF editor latency and memory across 1, 10, 50, and 120-page documents."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import resource
import sys
import tempfile
import time
import tracemalloc

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from reportlab.pdfgen.canvas import Canvas  # noqa: E402

from workpaper_engine.native_editor.api import (  # noqa: E402
    native_edit_apply,
    native_edit_inspect,
    native_edit_preview,
)


def _make_doc(path: Path, pages: int) -> None:
    c = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for p in range(pages):
        c.setFont("Helvetica", 11)
        c.drawString(72, 730, f"Workpaper Section {p + 1} - General Ledger Review")
        for row in range(18):
            y = 700 - row * 22
            c.drawString(72, y, f"Account {p + 1:03d}-{row + 1:02d}: Balance verification item {row * 100 + 25}.00")
        c.showPage()
    c.save()


def main() -> int:
    results = []
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        for pages in (1, 10, 50, 120):
            pdf_p = td_p / f"bench_{pages}.pdf"
            _make_doc(pdf_p, pages)
            size_kb = round(pdf_p.stat().st_size / 1024.0, 1)

            tracemalloc.start()
            t0 = time.perf_counter()
            insp = native_edit_inspect({"path": str(pdf_p), "pageIndex": pages - 1, "includePageImage": False})
            t_inspect = round((time.perf_counter() - t0) * 1000.0, 2)

            target_para = insp["page"]["paragraphs"][0]
            ops = [{"kind": "replace_paragraph", "paragraphId": target_para["id"], "text": "Benchmark updated narrative paragraph.", "allowExpandIntoClearSpace": True}]

            t1 = time.perf_counter()
            prev = native_edit_preview({"path": str(pdf_p), "expectedSha256": insp["sha256"], "pageIndex": pages - 1, "operations": ops})
            t_preview = round((time.perf_counter() - t1) * 1000.0, 2)

            out_p = td_p / f"bench_{pages}_out.pdf"
            t2 = time.perf_counter()
            native_edit_apply({
                "path": str(pdf_p),
                "expectedSha256": insp["sha256"],
                "pageIndex": pages - 1,
                "operations": ops,
                "previewId": prev["previewId"],
                "output": str(out_p),
                "actor": "user",
            })
            t_apply = round((time.perf_counter() - t2) * 1000.0, 2)
            _cur, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            results.append({
                "pages": pages,
                "fileSizeKb": size_kb,
                "inspectMs": t_inspect,
                "previewMs": t_preview,
                "applyMs": t_apply,
                "tracedPeakMiB": round(peak / (1024.0 * 1024.0), 2),
                "maxRssMiB": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024.0 * 1024.0), 2),
            })

    rss_raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mib = round(rss_raw / (1024.0 * 1024.0) if sys.platform == "darwin" else rss_raw / 1024.0, 2)
    results_summary = {"benchmarks": results, "maxRssMiB": rss_mib}
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/ledgerpdf-gemini-native-editor-repairs-artifacts/results_v3/benchmarks_perf.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_suffix(".tmp")
    tmp_out.write_text(json.dumps(results_summary, indent=2), encoding="utf-8")
    tmp_out.replace(out_path)
    print(json.dumps(results_summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
