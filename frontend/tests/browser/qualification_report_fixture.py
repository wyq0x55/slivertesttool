"""Synthetic offline reports built by the same Jinja/SVG renderers as the ZIP."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from app.services.curve_snapshot import failure_svg
from app.services.qualification_report_renderer import render_reports
from app.services.qualification_report_service import parse_judge_rows
from test_task_curves import JDG, legacy_task


def main():
    # Put a second, passing observation in the failed step so both marker
    # shapes must survive high contrast and printing. All input is synthetic.
    ok = JDG[JDG.index("INFO:root:\u25cf"):JDG.index("INFO:root:Step.2 is passed")]
    judge = JDG.replace("INFO:root:\u25b2", ok + "INFO:root:\u25b2", 1)
    with TemporaryDirectory() as root:
        task, _ = legacy_task(Path(root), judge=judge)
        with patch("app.services.task_curves_service.cache_dir", return_value=Path(root) / "cache"):
            waveform = failure_svg(task)
        cases = [{"id": "TC-" + str(i), "name": "Procedure " + str(i),
                  "category": "Fixture", "purpose": "Synthetic objective", "status": status}
                 for i, status in enumerate(("Passed", "Failed", "T.B.D", "Untested"), 1)]
        cases[1].update(rows=parse_judge_rows(judge, task.test_id), waveform=waveform)
        suites = [{"name": "Mixed", "cases": cases}]
        suites += [{"name": "Outcome" + str(i), "cases": [case]} for i, case in enumerate(cases)]
        print(json.dumps(render_reports({"suites": suites}, "Report"), ensure_ascii=True))


if __name__ == "__main__":
    main()
