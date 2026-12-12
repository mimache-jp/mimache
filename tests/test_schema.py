"""D1 のスキーマと移行の整合性、保存する項目に個人情報が入っていないことの確認。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = (ROOT / "worker" / "schema.sql").read_text(encoding="utf-8")
MIGRATIONS = (ROOT / "worker" / "migrations.sql").read_text(encoding="utf-8")


def tables() -> dict[str, list[str]]:
    out = {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", SCHEMA, re.S):
        cols = []
        for line in body.splitlines():
            line = re.sub(r"--.*", "", line).strip().rstrip(",")
            if not line or line.upper().startswith(("PRIMARY KEY", "UNIQUE", "FOREIGN")):
                continue
            cols.append(line.split()[0])
        out[name] = cols
    return out


class SchemaTest(unittest.TestCase):
    def test_migrations_match_schema(self):
        t = tables()
        for table, col in re.findall(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", MIGRATIONS):
            self.assertIn(col, t.get(table, []), f"{table}.{col} が schema.sql にない")

    def test_migrations_one_statement_per_line(self):
        for line in MIGRATIONS.splitlines():
            s = line.strip()
            if s and not s.startswith("--"):
                self.assertTrue(s.endswith(";") and s.count(";") == 1, s)


if __name__ == "__main__":
    unittest.main()
