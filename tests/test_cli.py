import contextlib
import io
import unittest

from mealie_insta_parser.cli import _options, build_parser
from mealie_insta_parser.pipeline import ProcessOptions


class TestOptions(unittest.TestCase):
    def options(self, *flags):
        return _options(build_parser().parse_args(["run", *flags]))

    def test_no_flags_give_the_defaults(self):
        self.assertEqual(self.options(), ProcessOptions())

    def test_each_flag_maps_to_its_field(self):
        cases = {
            "--dry-run": {"dry_run": True},
            "--verbose": {"verbose": True},
            "--keep-name": {"keep_name": True},
            "--no-caption-note": {"caption_note": False},
            "--no-create": {"create": False},
            "--no-translate": {"translate": False},
            "--no-structure": {"structure": False},
        }
        for flag, changed in cases.items():
            with self.subTest(flag=flag):
                self.assertEqual(self.options(flag), ProcessOptions(**changed))


class TestForceFlag(unittest.TestCase):
    def test_run_and_watch_accept_force(self):
        for cmd in ("run", "watch"):
            with self.subTest(cmd=cmd):
                self.assertTrue(build_parser().parse_args([cmd, "--force"]).force)

    def test_serve_accepts_force_for_old_setups_but_hides_it(self):
        self.assertTrue(build_parser().parse_args(["serve", "--force"]).force)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            build_parser().parse_args(["serve", "--help"])
        self.assertNotIn("--force", out.getvalue())
        self.assertIn("--dry-run", out.getvalue())


if __name__ == "__main__":
    unittest.main()
