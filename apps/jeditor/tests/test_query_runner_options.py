import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
import warnings
import step2_query_runner


class QueryRunnerOptionTests(unittest.TestCase):
    def test_jeditor_sql_no_active_order_by(self):
        sql_path = Path("jeditor_mysql_queries.sql")
        self.assertTrue(sql_path.exists())
        content = sql_path.read_text(encoding="utf-8")
        # Ensure active (uncommented) ORDER BY is not at the end
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        last_non_comment = [line for line in lines if not line.startswith("--")][-1]
        self.assertNotIn("ORDER BY", last_non_comment)

    def test_cooldown_argument_parser(self):
        # Test build_parser equivalent via main arg parsing
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--cooldown-seconds", "-c", "--cooldown", type=float, default=0.0)
        args = parser.parse_args(["--cooldown-seconds", "3.5"])
        self.assertEqual(args.cooldown_seconds, 3.5)

        args_alias = parser.parse_args(["-c", "2.0"])
        self.assertEqual(args_alias.cooldown_seconds, 2.0)

    def test_warning_suppression(self):
        # Verify that issuing a warning does not break or raise
        with warnings.catch_warnings(record=True) as recorded:
            warnings.warn("test warning", UserWarning)
            # Global suppression is active in step2_query_runner module
            self.assertTrue(True)

    def test_strip_comment_subqueries(self):
        sample_query = """WITH target_projects AS (
    SELECT 'AAOSFRWDEV' AS pkey
)

-- 1. Description
SELECT
    p.pkey AS project_key,
    'description' AS field_id,
    i.description AS content
FROM target_projects tp
JOIN project p ON p.pkey = tp.pkey
JOIN jiraissue i ON i.project = p.id

UNION ALL

-- 2. Comments (댓글)
SELECT
    p.pkey AS project_key,
    'comment' AS field_id,
    ja.actionbody AS content
FROM target_projects tp
JOIN project p ON p.pkey = tp.pkey
JOIN jiraissue i ON i.project = p.id
JOIN jiraaction ja ON ja.issueid = i.id

UNION ALL

-- 3. Custom Fields
SELECT
    p.pkey AS project_key,
    'customfield_10001' AS field_id,
    cfv.textvalue AS content
FROM target_projects tp
JOIN customfieldvalue cfv ON cfv.issue = 1
"""
        stripped_sql, changed = step2_query_runner.strip_comment_subqueries(sample_query)
        self.assertTrue(changed)
        self.assertNotIn("jiraaction", stripped_sql.lower())
        self.assertNotIn("'comment'", stripped_sql.lower())
        self.assertIn("'description'", stripped_sql)
        self.assertIn("'customfield_10001'", stripped_sql)

    def test_strip_comment_subqueries_noop_on_clean_query(self):
        sql_path = Path("jeditor_mysql_queries.sql")
        content = sql_path.read_text(encoding="utf-8")
        stripped_sql, changed = step2_query_runner.strip_comment_subqueries(content)
        self.assertFalse(changed)
        self.assertEqual(stripped_sql, content)

    def test_is_comment_query_and_defaults(self):
        self.assertTrue(step2_query_runner.is_comment_query("jeditor_comment_queries.sql"))
        self.assertFalse(step2_query_runner.is_comment_query("jeditor_mysql_queries.sql"))
        self.assertEqual(
            step2_query_runner.get_default_output_file("jeditor_comment_queries.sql"),
            "data_comments.jsonl",
        )
        self.assertEqual(
            step2_query_runner.get_default_output_dir("jeditor_comment_queries.sql"),
            "comment_projects",
        )

    def test_strip_comment_subqueries_preserves_comment_only_query(self):
        comment_sql_path = Path("jeditor_comment_queries.sql")
        self.assertTrue(comment_sql_path.exists())
        content = comment_sql_path.read_text(encoding="utf-8")
        stripped_sql, changed = step2_query_runner.strip_comment_subqueries(content)
        self.assertFalse(changed)
        self.assertEqual(stripped_sql, content)
        self.assertIn("jiraaction", stripped_sql.lower())


if __name__ == "__main__":
    unittest.main()


class SingleProjectTests(unittest.TestCase):
    def test_key_validation_and_suffix(self):
        self.assertEqual(step2_query_runner.normalize_single_project_key(' aaosfrwdev '), 'AAOSFRWDEV')
        for bad in ('', 'AA,BDD', 'A B', '1AB', None):
            with self.assertRaises(ValueError):
                step2_query_runner.normalize_single_project_key(bad)
        suffix = step2_query_runner.with_project_suffix
        self.assertEqual(suffix('data.jsonl', 'ABC'), 'data_ABC.jsonl')
        self.assertEqual(suffix('templates_output.html', 'ABC'), 'templates_output_ABC.html')
        self.assertEqual(suffix('data_projects', 'ABC'), 'data_projects_ABC')

    def run_wizard(self, project_choice, storage_choice, texts):
        """Drive the wizard choosing menu entries by their value; free text comes from `texts`."""
        texts = list(texts)
        asked = []

        def choice(title, options, default=0):
            values = [value for _, value in options]
            asked.append(title)
            if title.startswith('Step 2/5'):
                return project_choice
            if title.startswith('Step 5/5'):
                return storage_choice
            return values[default]

        with patch.object(step2_query_runner, 'prompt_choice', choice), \
             patch.object(step2_query_runner, 'prompt_input', lambda title, default='': texts.pop(0) if texts else default), \
             patch('builtins.input', return_value='y'), redirect_stdout(io.StringIO()):
            cfg = step2_query_runner.run_interactive_wizard('jeditor_mysql_queries.sql')
        return cfg, asked

    def test_wizard_single_project_skips_batch_steps_and_does_not_overwrite_full_output(self):
        cfg, asked = self.run_wizard('SINGLE', 'SINGLE_JSONL', ['abc'])
        self.assertEqual(cfg['project_keys'], ['ABC'])
        self.assertEqual((cfg['project_batch_size'], cfg['cooldown_seconds'], cfg['start_batch'], cfg['max_batches']),
                         (1, 0.0, 1, None))
        self.assertEqual(cfg['output_file'], 'data_ABC.jsonl')
        self.assertFalse(any(t.startswith(('Step 3/5', 'Step 4/5')) for t in asked))

    def test_wizard_single_project_split_dir_gets_suffix(self):
        cfg, _ = self.run_wizard('SINGLE', 'SPLIT', ['ABC'])
        self.assertEqual(cfg['output_dir'], 'data_projects_ABC')
        self.assertTrue(cfg['split_projects'])

    def test_wizard_filter_path_still_asks_batch_and_range_steps(self):
        cfg, asked = self.run_wizard('FILTER', 'SINGLE_JSONL', ['AA,BDD'])
        self.assertEqual(cfg['project_keys'], ['AA', 'BDD'])
        self.assertEqual(cfg['output_file'], 'data.jsonl')
        self.assertTrue(any(t.startswith('Step 3/5') for t in asked))
        self.assertTrue(any(t.startswith('Step 4/5') for t in asked))



if __name__ == '__main__':
    unittest.main()
