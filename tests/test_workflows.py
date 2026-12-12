import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class WorkflowTest(unittest.TestCase):
    """1行で書いた run: に「: 」があると YAML の読み違いでワークフローが動かなくなる（手動実行も出せなくなる）。"""

    def test_one_line_run_has_no_colon_space(self):
        for f in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                m = re.match(r"^\s*(?:-\s+)?run:\s+(?![|>])(.+)$", line)
                if m:
                    value = m.group(1)
                    if value.startswith(("'", '"')):
                        continue
                    self.assertNotIn(": ", value, f"{f.name}:{n} は run: | の形で書く")

    def test_manual_workflows_have_dispatch(self):
        for name in ("pipeline.yml", "import-incidents.yml"):
            self.assertIn("workflow_dispatch:", (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
