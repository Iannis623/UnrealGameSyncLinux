from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest

from unrealgamesynclinux.core import Profile, changes_command, load_profiles, parse_changes, save_profiles, tokens, ugs_command


class CoreTests(unittest.TestCase):
    def test_profile_round_trip_and_unchanged_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config" / "profiles.json"
            profile = Profile(name="日本語 game", directory=directory)
            save_profiles(path, [profile], profile.id)
            profiles, active = load_profiles(path)
            self.assertEqual(asdict(profile), asdict(profiles[0]))
            self.assertEqual(active, profile.id)
            self.assertEqual(list(path.parent.glob(".profiles-*")), [])

    def test_malformed_profiles_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            for content in ('{bad', '{"version":99}', '{"version":1,"profiles":[{"name":4}]}'):
                path.write_text(content)
                with self.assertRaises((ValueError, KeyError)):
                    load_profiles(path)
                self.assertEqual(path.read_text(), content)

    def test_exact_argv_preserves_spaces_and_shell_text(self):
        profile = Profile(ugs='dotnet "/path with space/ugs.dll"')
        self.assertEqual(ugs_command(profile, 'sync {change} "one argument"', "123"), ["dotnet", "/path with space/ugs.dll", "sync", "123", "one argument"])
        self.assertEqual(tokens('status "$(touch /tmp/never)"'), ["status", "$(touch /tmp/never)"])

    def test_reject_invalid_interpolation(self):
        for number in ("", "0", "-1", "12; touch x", "12 13", "12\n13"):
            with self.subTest(number=number), self.assertRaises(ValueError):
                ugs_command(Profile(), "sync {change}", number)
        with self.assertRaises(ValueError):
            ugs_command(Profile(), "sync {unknown}")

    def test_changes_are_scoped_and_not_filtered_by_submitting_client(self):
        profile = Profile(scope="//my-client/...")
        command = changes_command(profile)
        self.assertEqual(command[-1], "//my-client/...")
        self.assertNotIn("-c", command)
        self.assertEqual(command[:4], ["p4", "-z", "tag", "-Mj"])
        for scope in ("", "//...", "//Main/...@123", "-e", "//Main/...\n"):
            if scope.endswith("\n"):
                continue  # Leading/trailing whitespace is deliberately normalized.
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                changes_command(Profile(scope=scope))

    def test_parse_realistic_perforce_records_and_errors(self):
        records = [
            {"change": "123", "time": "1710000000", "user": "alice", "desc": "Fix\nMore"},
            {"change": "125", "time": "1710001000", "user": "bob", "desc": "New"},
        ]
        parsed = parse_changes("\n".join(json.dumps(record) for record in records))
        self.assertEqual([c.number for c in parsed], [125, 123])
        self.assertEqual(parsed[1].description, "Fix\nMore")
        for output in ('{"severity":3,"data":"login expired"}', "not json", "[]", '{"change":"abc"}'):
            with self.subTest(output=output), self.assertRaises(ValueError):
                parse_changes(output)

    def test_environment_and_directory(self):
        profile = Profile(port="ssl:example:1666", user="artist", client="linux-work")
        self.assertEqual(profile.environment()["P4CLIENT"], "linux-work")
        with self.assertRaises(ValueError):
            profile.cwd()


if __name__ == "__main__":
    unittest.main()
