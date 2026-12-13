"""next-batch.md 追加 B の2：使ってはいけない言葉が、どの文面にもないこと。
あわせて「あなたの状況」で、公表額の合計のすぐ下に注意書きが必ず出ること（LIFF の画面）。"""
import re
import unittest
from pathlib import Path

from pipeline import templates

ROOT = Path(__file__).resolve().parent.parent
# 利用者が目にする文面の出どころ：Worker の返事・配信、公開ページ・LIFF、配信文のひな形、法務文書の文案、設定
SOURCES = [*ROOT.glob("worker/src/*.js"), *ROOT.glob("docs/**/*.html"), ROOT / "pipeline" / "templates.py",
           *ROOT.glob("tools/legal/*.md"), ROOT / "config" / "public.json", ROOT / "config" / "plans.json"]


class BannedWordsTest(unittest.TestCase):
    def test_no_banned_words_in_any_source(self):
        found = {}
        for p in SOURCES:
            text = p.read_text(encoding="utf-8")
            if p.name == "templates.py":                                  # 禁止語の一覧そのものは除く
                a, z = text.index("# next-batch.md 追加 B の2"), text.index("def message_banned")
                text = text[:a] + text[z:]
            if p.stem == "affiliate" and p.suffix in (".md", ".html") and "legal" in p.parts:
                # 紹介プログラム規約 第5条2号は、紹介者に「使ってはいけない言葉」を示す条文（渡された文案のまま）。その1文だけ除く
                clause = "「もらえる」「稼げる」「必ず」「得する」など、見舞金や補償を確実に受け取れるかのような表現"
                self.assertEqual(text.count(clause), 1, p)
                text = text.replace(clause, "")
            hits = templates.message_banned(text)
            if hits:
                found[str(p.relative_to(ROOT))] = hits
        self.assertEqual(found, {})

    def test_lint_blocks_each_banned_word(self):
        for w in ["もらえる", "もらえます", "稼げる", "得する", "3,000円ゲット", "あなたは対象", "見舞金が出るかも", "出る可能性",
                  "損をします", "今すぐ", "急いで", "見逃すと損"]:
            self.assertTrue(templates.lint(f"お知らせ：{w}"), w)
        self.assertEqual(templates.lint("個人情報を取得する場合があります"), [])          # 「取得する」は禁止語ではない
        self.assertEqual(templates.lint("補償はあとから発表されることがあります"), [])   # 一般的な事実はよい

    def test_liff_status_card_puts_the_note_right_under_the_total(self):
        page = (ROOT / "docs" / "liff" / "index.html").read_text(encoding="utf-8")
        block = page[page.index("function renderStatus"):]
        total = block.index('el("div", "st-total")')
        note = block.index('box.append(el("p", "st-note", s.note))')
        self.assertLess(total, note)
        between = block[total:note]
        self.assertNotIn("st-small", between)                                         # 間にほかの行を挟まない
        css = re.search(r"\.st-note\{font-size:(\d+)px", page).group(1)
        body = re.search(r"\.status\{[^}]*font-size:(\d+)px", page).group(1)
        self.assertGreaterEqual(int(css), int(body))                                  # 本文と同じ大きさ以上


if __name__ == "__main__":
    unittest.main()
