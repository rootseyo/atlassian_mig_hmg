import argparse
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import cli_prompt


def parser():
    p = argparse.ArgumentParser(prog='tool.py')
    p.add_argument('issue', nargs='?')
    p.add_argument('--env', choices=('SANDBOX', 'OPS'), default='SANDBOX')
    p.add_argument('--workers', '--threads', type=int, default=4)
    p.add_argument('--field', action='append', dest='fields')
    p.add_argument('--real-run', action='store_true')
    p.add_argument('--insecure', action='store_true', default=True)
    p.add_argument('--no-insecure', dest='insecure', action='store_false')
    p.add_argument('--hidden', default='x', help=argparse.SUPPRESS)
    return p


class AskTests(unittest.TestCase):
    def test_reasks_invalid_then_returns_valid(self):
        with patch('builtins.input', side_effect=['bad', 'ABC-1']), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli_prompt.ask('? ', valid=lambda v: '-' in v, error='again'), 'ABC-1')
        self.assertIn('again', out.getvalue())

    def test_default_and_optional_empty(self):
        with patch('builtins.input', return_value=''):
            self.assertEqual(cli_prompt.ask('? ', 'dflt'), 'dflt')
            self.assertEqual(cli_prompt.ask('? ', optional=True), '')

    def test_eof_is_cancel_not_default(self):
        with patch('builtins.input', side_effect=EOFError), self.assertRaises(EOFError):
            cli_prompt.ask('? ', 'dflt')
        with patch('builtins.input', side_effect=EOFError), redirect_stdout(io.StringIO()), \
             self.assertRaises(EOFError):
            cli_prompt.menu('t', {'1': 'a', '2': 'b'})

    def test_menu_and_choose(self):
        with patch('builtins.input', side_effect=['9', '2']), redirect_stdout(io.StringIO()):
            self.assertEqual(cli_prompt.menu('t', {'1': 'a', '2': 'b'}), '2')
        with patch('builtins.input', return_value=''), redirect_stdout(io.StringIO()):
            self.assertEqual(cli_prompt.choose('t', [('a', 'A'), ('b', 'B')], default=1), 'B')

    def test_confirm_treats_cancel_as_no(self):
        with patch('builtins.input', side_effect=EOFError), redirect_stdout(io.StringIO()):
            self.assertFalse(cli_prompt.confirm('go?', default=True))
        with patch('builtins.input', return_value=''):
            self.assertTrue(cli_prompt.confirm('go?', default=True))
            self.assertFalse(cli_prompt.confirm('go?'))

    def test_is_interactive_requires_terminal_and_no_args(self):
        with patch('sys.argv', ['x.py']), patch('sys.stdin.isatty', return_value=False):
            self.assertFalse(cli_prompt.is_interactive())
        with patch('sys.argv', ['x.py']), patch('sys.stdin.isatty', return_value=True):
            self.assertTrue(cli_prompt.is_interactive())
            self.assertFalse(cli_prompt.is_interactive([]))
        with patch('sys.argv', ['x.py', '--env', 'OPS']), patch('sys.stdin.isatty', return_value=True):
            self.assertFalse(cli_prompt.is_interactive())


class RerunCommandTests(unittest.TestCase):
    def test_only_non_defaults_plus_always(self):
        p = parser()
        args = p.parse_args([])
        self.assertEqual(cli_prompt.rerun_command(p, args), 'python3 tool.py')
        self.assertEqual(cli_prompt.rerun_command(p, args, always=('env',)), 'python3 tool.py --env SANDBOX')

    def test_round_trip_reproduces_same_args(self):
        p = parser()
        args = p.parse_args(['ABC-1', '--env', 'OPS', '--threads', '8', '--field', 'description',
                             '--field', 'customfield_1', '--real-run', '--no-insecure'])
        command = cli_prompt.rerun_command(p, args, 'tool.py')
        self.assertEqual(command, 'python3 tool.py ABC-1 --env OPS --workers 8 --field description '
                                  '--field customfield_1 --real-run --no-insecure')
        self.assertEqual(p.parse_args(command.split()[2:]), args)

    def test_quotes_values_with_spaces(self):
        p = parser()
        args = p.parse_args(['--field', 'a b'])
        self.assertEqual(cli_prompt.rerun_command(p, args, 'tool.py'), "python3 tool.py --field 'a b'")


if __name__ == '__main__':
    unittest.main()
