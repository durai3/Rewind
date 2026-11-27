#!/usr/bin/env python3
"""Export the single-file executive HTML report (offline, print-to-PDF ready).

    python3 scripts/export_executive_report.py \\
        --db logs/demo_telemetry.db --figures reports/demo_analysis \\
        --out reports/executive_report.html

``--figures`` is a directory written by the analyzer (``fig1``–``fig4`` PNGs);
any figure that is missing is skipped. Open the result in a browser and use
Print -> Save as PDF for a PDF copy.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    from agent_bench.analytics.html_report import generate_executive_html_report
    from agent_bench.analytics.report import NoDataError
except ModuleNotFoundError:  # running from a checkout without `pip install -e .`
    sys.path.insert(0, str(ROOT / "src"))
    from agent_bench.analytics.html_report import generate_executive_html_report
    from agent_bench.analytics.report import NoDataError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a portable executive HTML report from benchmark telemetry."
    )
    parser.add_argument("--db", default="logs/demo_telemetry.db", help="telemetry SQLite path")
    parser.add_argument(
        "--figures", default="reports/demo_analysis", help="directory holding fig1–fig4 PNGs"
    )
    parser.add_argument(
        "--out", default="reports/executive_report.html", help="output HTML file"
    )
    parser.add_argument("--sweep-id", default=None, help="only include runs from this sweep")
    args = parser.parse_args(argv)

    if not Path(args.db).is_file():
        print(f"{args.db} does not exist.", file=sys.stderr)
        return 1
    if not Path(args.figures).is_dir():
        print(f"warning: {args.figures} is not a directory; report will have no figures.",
              file=sys.stderr)
    try:
        out = generate_executive_html_report(
            args.db, args.figures, args.out, sweep_id=args.sweep_id
        )
    except NoDataError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    size_kb = out.stat().st_size / 1024
    print(f"Wrote {out} ({size_kb:,.0f} KB, self-contained).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
