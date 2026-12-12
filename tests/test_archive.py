import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import archive

SERVICES = {"example": {"name": "サービスA", "category": "その他", "domains": ["example.co.jp"]}}


class ArchiveTest(unittest.TestCase):
    def test_index_goes_under_incidents_and_keeps_top_page(self):
        with tempfile.TemporaryDirectory() as d:
            docs = Path(d)
            (docs / "index.html").write_text("TOP", encoding="utf-8")
            inc = {"id": "example-1", "service_id": "example", "published": "2026-12-12", "status": "sent",
                   "record": {"official_url": "https://www.example.co.jp/news/1", "deadline": None}}
            with mock.patch.object(archive, "DOCS", docs):
                archive.write_incident(inc, "サービスA")
                archive.write_index({"example-1": inc}, SERVICES)
            self.assertEqual((docs / "index.html").read_text(encoding="utf-8"), "TOP")
            self.assertFalse((docs / "services.json").exists())
            index = (docs / "incidents" / "index.html").read_text(encoding="utf-8")
            self.assertIn("href='example-1.html'", index)
            self.assertTrue((docs / "incidents" / "example-1.html").exists())


class PublicFilesTest(unittest.TestCase):
    def test_docs_has_no_generated_services_json(self):
        # /services.json は Worker が data/services.json から出す（古い複製を置かない）
        self.assertFalse((Path(__file__).resolve().parent.parent / "docs" / "services.json").exists())


if __name__ == "__main__":
    unittest.main()
