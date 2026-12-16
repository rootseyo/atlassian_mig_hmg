"""Test environment: python -m unittest discover -s tests -p test_verify_create_screen_report.py"""
from pathlib import Path
import tempfile
import unittest

from verify_create_screen_assignment import cell_html, split_sql, verification_queries


class VerificationReportTests(unittest.TestCase):
    def test_sql_comments_and_quoted_semicolons_do_not_split_queries(self):
        statements = split_sql("-- note;\nSELECT 'a;b', 'it''s'; /* ; */ SELECT `x;y`; # comment;\n")
        self.assertEqual(statements, ["SELECT 'a;b', 'it''s'", 'SELECT `x;y`'])

    def test_actual_sql_contains_six_steps_and_no_example_set_is_executed(self):
        path = Path(__file__).resolve().parents[1] / 'jeditor_verify_create_screen_assignment.sql'
        queries = verification_queries(path)
        self.assertEqual(len(queries), 6)
        for index, query in enumerate(queries):
            self.assertTrue(query.startswith(f"SELECT '[{index}] "))

    def test_unexpected_mutation_statement_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bad.sql'
            path.write_text("SELECT '[0] INPUT'; DELETE FROM project;", encoding='utf-8')
            with self.assertRaises(ValueError):
                verification_queries(path)

    def test_null_is_visible_and_data_is_escaped(self):
        self.assertIn('NULL', cell_html(None))
        self.assertIn('빈 문자열', cell_html(''))
        self.assertEqual(cell_html(0), '0')
        self.assertEqual(cell_html('<script>'), '&lt;script&gt;')
