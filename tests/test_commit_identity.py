import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "check_commit_identity",
    Path(__file__).parents[1] / "scripts/check_commit_identity.py",
)
check_commit_identity = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = check_commit_identity
spec.loader.exec_module(check_commit_identity)


class AllowedNoreplyEmailTest(unittest.TestCase):
    def test_accepts_valid_github_noreply_formats(self):
        valid_emails = [
            "123456+octocat@users.noreply.github.com",
            "octocat@users.noreply.github.com",
            "a@users.noreply.github.com",
            "29139614+renovate[bot]@users.noreply.github.com",
            "41898282+github-actions[bot]@users.noreply.github.com",
            "Octo-Cat@Users.NoReply.GitHub.COM",
            "noreply@github.com",
            "NoReply@GitHub.com",
        ]
        for email in valid_emails:
            with self.subTest(email=email):
                self.assertTrue(check_commit_identity.is_allowed_noreply_email(email))

    def test_rejects_personal_corporate_hostname_and_spoofed_emails(self):
        invalid_emails = [
            "",
            "   ",
            "dev@example.com",
            "dev@gmail.com",
            "user@workstation.local",
            "user@MacBook-Pro.local",
            " 123456+octocat@users.noreply.github.com",
            "123456+octocat@users.noreply.github.com ",
            "abc+octocat@users.noreply.github.com",
            "123456+-leading@users.noreply.github.com",
            "123456+trailing-@users.noreply.github.com",
            "123456+double--dash@users.noreply.github.com",
            "123456+octocat@users.noreply.github.com.evil.example",
            "foo.noreply@github.com",
            "octocat@github.com",
        ]
        for email in invalid_emails:
            with self.subTest(email=email):
                self.assertFalse(check_commit_identity.is_allowed_noreply_email(email))


class CheckCommitIdentityRepoTest(unittest.TestCase):
    def _git(self, repo: Path, args: list[str], extra_env: dict[str, str] | None = None) -> str:
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()

    def _commit(
        self,
        repo: Path,
        filename: str,
        content: str,
        author_email: str,
        committer_email: str | None = None,
    ) -> str:
        (repo / filename).write_text(content, encoding="utf-8")
        self._git(repo, ["add", filename])
        self._git(
            repo,
            ["commit", "-m", f"Add {filename}"],
            extra_env={
                "GIT_AUTHOR_NAME": "Test Author",
                "GIT_AUTHOR_EMAIL": author_email,
                "GIT_COMMITTER_NAME": "Test Committer",
                "GIT_COMMITTER_EMAIL": committer_email or author_email,
            },
        )
        return self._git(repo, ["rev-parse", "HEAD"])

    def _run_main(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_commit_identity.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_passes_when_new_commits_use_noreply_even_if_base_is_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._git(repo, ["init"])
            base = self._commit(repo, "legacy.txt", "old", "legacy-dev@example.com")
            self._commit(
                repo,
                "pr1.txt",
                "one",
                "123456+octocat@users.noreply.github.com",
                "noreply@github.com",
            )
            head = self._commit(
                repo,
                "pr2.txt",
                "two",
                "29139614+renovate[bot]@users.noreply.github.com",
                "noreply@github.com",
            )
            code, out, err = self._run_main(["--repo", str(repo), "--base", base, "--head", head])
            self.assertEqual(code, 0, err)
            self.assertIn("verified 2 commit(s)", out)
            self.assertEqual(err, "")

    def test_fails_and_redacts_bad_author_email_in_middle_commit(self):
        leaked = "private-person@workstation.local"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._git(repo, ["init"])
            base = self._commit(repo, "base.txt", "base", "123456+octocat@users.noreply.github.com")
            bad = self._commit(repo, "bad.txt", "bad", leaked, "noreply@github.com")
            head = self._commit(repo, "good.txt", "good", "123456+octocat@users.noreply.github.com")
            code, out, err = self._run_main(["--repo", str(repo), "--base", base, "--head", head])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn(f"FAIL {bad} (author)", err)
            self.assertNotIn(leaked, out)
            self.assertNotIn(leaked, err)

    def test_fails_and_redacts_bad_committer_email(self):
        leaked = "local-user@laptop.local"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._git(repo, ["init"])
            base = self._commit(repo, "base.txt", "base", "123456+octocat@users.noreply.github.com")
            head = self._commit(
                repo,
                "bad-committer.txt",
                "x",
                "123456+octocat@users.noreply.github.com",
                leaked,
            )
            code, out, err = self._run_main(["--repo", str(repo), "--base", base, "--head", head])
            self.assertEqual(code, 1)
            self.assertIn(f"FAIL {head} (committer)", err)
            self.assertNotIn(leaked, out)
            self.assertNotIn(leaked, err)

    def test_zero_sha_base_checks_only_head_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._git(repo, ["init"])
            self._commit(repo, "legacy.txt", "old", "legacy@example.com")
            head = self._commit(repo, "new.txt", "new", "123456+octocat@users.noreply.github.com")
            code, out, err = self._run_main(
                ["--repo", str(repo), "--base", check_commit_identity.ZERO_SHA, "--head", head]
            )
            self.assertEqual(code, 0, err)
            self.assertIn("verified 1 commit(s)", out)

    def test_empty_range_still_validates_head_commit(self):
        leaked = "bad-head@example.com"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._git(repo, ["init"])
            head = self._commit(repo, "bad.txt", "bad", leaked)
            code, out, err = self._run_main(["--repo", str(repo), "--base", head, "--head", head])
            self.assertEqual(code, 1)
            self.assertIn(f"FAIL {head} (author)", err)
            self.assertIn(f"FAIL {head} (committer)", err)
            self.assertNotIn(leaked, err)

    def test_fails_closed_on_missing_or_option_like_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._git(repo, ["init"])
            head = self._commit(repo, "ok.txt", "ok", "123456+octocat@users.noreply.github.com")

            code_missing, _, err_missing = self._run_main(
                ["--repo", str(repo), "--base", "deadbeef" * 5, "--head", head]
            )
            self.assertEqual(code_missing, 2)
            self.assertIn("ERROR:", err_missing)

            code_opt, _, err_opt = self._run_main(
                ["--repo", str(repo), "--base=--all", "--head", head]
            )
            self.assertEqual(code_opt, 2)
            self.assertIn("Invalid base", err_opt)


if __name__ == "__main__":
    unittest.main()
