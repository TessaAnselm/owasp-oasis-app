"""Check PR #149's local upgrade from a tracked Preview schema with existing data."""

import os
from pathlib import Path
import sqlite3
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
BASE_REF = os.environ.get("OASIS_PREVIEW_REF", "origin/preview")
FEATURE_MIGRATIONS = (
    "verified_upstream_maintainers",
    "revision_bound_user_votes",
    "repository_stewardship",
    "repository_role_removal_history",
    "verified_maintainer_display_name",
    "maintainer_removal_attribution",
    "revision_specific_validator_votes",
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)


class PreviewUpgradeTest(unittest.TestCase):
    def test_upgrade_preserves_existing_rows(self):
        baseline_files = set(git("ls-tree", "--name-only", f"{BASE_REF}:migrations").splitlines())
        baseline_numbers = {name.split("_", 1)[0] for name in baseline_files}
        migrations = []
        for feature in FEATURE_MIGRATIONS:
            matches = list((ROOT / "migrations").glob(f"*_{feature}.sql"))
            self.assertEqual(len(matches), 1, feature)
            migrations.append(matches[0])
        self.assertEqual(migrations, sorted(migrations))

        with sqlite3.connect(":memory:") as db:
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript(git("show", f"{BASE_REF}:schema.sql"))
            # TA2: Seed legacy records before applying the feature migrations to the Preview schema.
            # This checks that existing decisions and submissions survive the upgrade and that older
            # votes keep their original data without being attributed to an unknown revision.
            db.executescript("""
                INSERT INTO repos (id, name, full_name) VALUES (1, 'fixture', 'owasp-oasis/fixture');
                INSERT INTO pull_requests (id, repo_id, repo_name, number, title, synced_at)
                VALUES (10, 1, 'fixture', 1, 'Candidate', CURRENT_TIMESTAMP);
                INSERT INTO registrations (email, ip_hash, created_at)
                VALUES ('fixture@example.test', 'synthetic', CURRENT_TIMESTAMP);
                INSERT INTO user_votes (github_login, pr_id, repo_name, pr_number, decision, voted_at)
                VALUES ('validator', 10, 'fixture', 1, 'accept', CURRENT_TIMESTAMP);
                INSERT INTO maintainer_decisions (id, pr_id, decision, reason, head_sha, github_login, created_at)
                VALUES ('decision', 10, 'accepted', 'Reviewed', 'fixture-sha', 'maintainer', CURRENT_TIMESTAMP);
                INSERT INTO upstream_submissions
                  (id, source_pr_id, upstream_full_name, upstream_default_branch, head_repo_full_name,
                   head_branch, validated_head_sha, base_branch, status, submitted_by_login, created_at, updated_at)
                VALUES ('submission', 10, 'fixture/upstream', 'main', 'owasp-oasis/fixture',
                        'candidate', 'fixture-sha', 'main', 'pending', 'maintainer', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);
            """)
            # Apply the feature's SQL exactly once, as a migration runner would.
            seen_numbers = set(baseline_numbers)
            for migration in migrations:
                number = migration.name.split("_", 1)[0]
                self.assertNotIn(number, seen_numbers, migration.name)
                seen_numbers.add(number)
                db.executescript(migration.read_text())

            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT email FROM registrations").fetchall(), [("fixture@example.test",)])
            self.assertEqual(db.execute("SELECT github_login, decision, github_user_id, head_sha FROM user_votes").fetchall(),
                             [("validator", "accept", None, None)])
            self.assertEqual(db.execute("SELECT head_sha FROM maintainer_decisions").fetchall(), [("fixture-sha",)])
            self.assertEqual(db.execute("SELECT status, validated_head_sha FROM upstream_submissions").fetchall(),
                             [("pending", "fixture-sha")])

            # Fresh installs and upgrades must expose the same columns to the feature.
            with sqlite3.connect(":memory:") as fresh:
                fresh.executescript((ROOT / "schema.sql").read_text())
                for table in ("user_votes", "verified_upstream_maintainers", "repository_stewards",
                              "repository_stewardship_requests", "repository_role_assignments"):
                    with self.subTest(table=table):
                        query = f"SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info('{table}') ORDER BY name"
                        upgraded = db.execute(query).fetchall()
                        self.assertTrue(upgraded)
                        self.assertEqual(upgraded, fresh.execute(query).fetchall())


if __name__ == "__main__":
    unittest.main()
