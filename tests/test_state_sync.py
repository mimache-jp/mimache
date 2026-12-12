import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest import mock

from pipeline import state_sync
from pipeline.common import now

ROOT = Path(__file__).resolve().parent.parent


class StateSyncTest(unittest.TestCase):
    def test_trim_log_keeps_recent_lines(self):
        old = json.dumps({"at": (now() - timedelta(days=60)).isoformat(), "kind": "x"})
        new = json.dumps({"at": now().isoformat(), "kind": "y"})
        self.assertEqual(state_sync.trim_log(f"{old}\n{new}\nbroken\n"), new + "\n")
        self.assertEqual(state_sync.trim_log(old), "")

    def test_pull_and_push_roundtrip(self):
        store = {}

        def fake(method, path, data=None):
            name = path.rsplit("/", 1)[1]
            if method == "GET":
                return (200, store[name]) if name in store else (404, b"")
            store[name] = data
            return 200, b"{}"

        with tempfile.TemporaryDirectory() as d:
            state, docs = Path(d) / "state", Path(d) / "docs"
            (docs / "incidents").mkdir(parents=True)
            with mock.patch.object(state_sync, "STATE", state), mock.patch.object(state_sync, "DOCS", docs), \
                 mock.patch.object(state_sync, "_req", side_effect=fake), \
                 mock.patch.object(state_sync, "http_post_json") as post, redirect_stdout(io.StringIO()):
                state_sync.pull()                                    # 初回は何もない
                state.mkdir(exist_ok=True)
                (state / "incidents.json").write_text('{"a": 1}', encoding="utf-8")
                old_page = docs / "incidents" / "old.html"
                old_page.write_text("old", encoding="utf-8")
                os.utime(old_page, (time.time() - 3600, time.time() - 3600))
                since = time.time() - 60
                (docs / "incidents" / "index.html").write_text("index", encoding="utf-8")
                state_sync.push(since)
                self.assertEqual(store["incidents.json"], b'{"a": 1}')
                self.assertEqual([c.args[1]["path"] for c in post.call_args_list], ["index.html"])   # この回に書いたページだけ
                (state / "incidents.json").unlink()
                state_sync.pull()
                self.assertEqual((state / "incidents.json").read_text(encoding="utf-8"), '{"a": 1}')

    def test_workflows_and_config(self):
        wf = (ROOT / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch", wf)
        self.assertIn("always() && steps.pull.outcome == 'success'", wf)     # 途中で失敗しても送った記録を預ける
        self.assertIn("vars.DRY_RUN || '1'", wf)
        self.assertNotIn("git push", wf)                                     # 状態はコミットしない
        self.assertIn('"*/30 * * * *"', (ROOT / "worker" / "wrangler.toml").read_text(encoding="utf-8"))
        deploy = (ROOT / ".github" / "workflows" / "deploy-worker.yml").read_text(encoding="utf-8")
        self.assertIn("GH_DISPATCH_TOKEN", deploy)
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("state/", ignore)
        self.assertIn("docs/incidents/", ignore)
        self.assertIn("GH_DISPATCH_TOKEN", (ROOT / "scripts" / "secrets.ps1").read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
