#!/usr/bin/env python3
"""Verify that commits in a git revision range use GitHub noreply emails.

Prevents leaking personal email addresses or local machine hostnames into
public SDK repository history. Never prints rejected email addresses to stdout
or stderr so CI logs on public repositories cannot amplify leaked metadata.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass

ZERO_SHA = "0" * 40

# Allowed GitHub noreply formats:
# - <numeric-id>+<login>@users.noreply.github.com (including [bot] accounts)
# - <login>@users.noreply.github.com (legacy GitHub noreply)
# - noreply@github.com (GitHub web UI committer / merge / squash commits)
_USERS_NOREPLY_RE = re.compile(
    r"^(?:[0-9]+\+)?(?!.*--)[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?(?:\[bot\])?@users\.noreply\.github\.com$"
)
_GITHUB_WEB_NOREPLY = "noreply@github.com"


@dataclass(frozen=True)
class CommitIdentity:
    sha: str
    author_email: str
    committer_email: str


@dataclass(frozen=True)
class IdentityViolation:
    sha: str
    role: str  # "author" or "committer"


def is_allowed_noreply_email(email: str) -> bool:
    """Return True iff email is an allowed GitHub noreply address."""
    if not email or email != email.strip():
        return False
    normalized = email.lower()
    if normalized == _GITHUB_WEB_NOREPLY:
        return True
    return _USERS_NOREPLY_RE.fullmatch(normalized) is not None


def _validate_rev_arg(value: str, name: str) -> str:
    if not value or value.startswith("-") or any(ch.isspace() for ch in value):
        raise ValueError(f"Invalid {name} revision argument")
    return value


def _run_git(repo: str, args: list[str]) -> str:
    result = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed (exit {result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


def _resolve_commit(repo: str, rev: str) -> str:
    return _run_git(repo, ["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"]).strip()


def load_commits(repo: str, base: str | None, head: str) -> list[CommitIdentity]:
    """Load commit identities in base..head (or tip commit when base is zero/omitted)."""
    head_arg = _validate_rev_arg(head, "head")
    head_oid = _resolve_commit(repo, head_arg)

    if base is None or base == ZERO_SHA:
        log_args = ["log", "-n", "1", "--format=%H%x1f%ae%x1f%ce%x1e", head_oid, "--"]
    else:
        base_arg = _validate_rev_arg(base, "base")
        base_oid = _resolve_commit(repo, base_arg)
        log_args = ["log", "--format=%H%x1f%ae%x1f%ce%x1e", f"{base_oid}..{head_oid}", "--"]

    raw = _run_git(repo, log_args)
    commits = _parse_git_log(raw)

    # Never silently pass with 0 commits checked (e.g. empty/ancestor range);
    # fall back to verifying the resolved head commit itself.
    if not commits:
        raw_head = _run_git(
            repo, ["log", "-n", "1", "--format=%H%x1f%ae%x1f%ce%x1e", head_oid, "--"]
        )
        commits = _parse_git_log(raw_head)

    return commits


def _parse_git_log(raw: str) -> list[CommitIdentity]:
    commits: list[CommitIdentity] = []
    for record in raw.split("\x1e"):
        record = record.lstrip("\r\n")
        if not record:
            continue
        parts = record.split("\x1f")
        if len(parts) != 3:
            raise RuntimeError("Unexpected git log output format")
        commits.append(
            CommitIdentity(
                sha=parts[0].strip(),
                author_email=parts[1],
                committer_email=parts[2],
            )
        )
    return commits


def find_violations(commits: list[CommitIdentity]) -> list[IdentityViolation]:
    """Return violations for any commit with non-noreply author or committer email."""
    violations: list[IdentityViolation] = []
    for commit in commits:
        if not is_allowed_noreply_email(commit.author_email):
            violations.append(IdentityViolation(sha=commit.sha, role="author"))
        if not is_allowed_noreply_email(commit.committer_email):
            violations.append(IdentityViolation(sha=commit.sha, role="committer"))
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify commit author and committer emails use GitHub noreply addresses."
    )
    parser.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    parser.add_argument(
        "--base",
        default=None,
        help="Base commit/ref (exclusive). Zero SHA checks only --head.",
    )
    parser.add_argument("--head", default="HEAD", help="Head commit/ref (inclusive, default: HEAD)")
    args = parser.parse_args(argv)

    try:
        commits = load_commits(args.repo, args.base, args.head)
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    violations = find_violations(commits)
    if violations:
        print(
            "Commit identity check failed: all commits in this public repository must use "
            "a GitHub noreply email (<id>+<username>@users.noreply.github.com).",
            file=sys.stderr,
        )
        for v in violations:
            # Intentionally omit the offending email value to avoid leaking it in public CI logs.
            print(
                f"  FAIL {v.sha} ({v.role}): email is not an allowed GitHub noreply address",
                file=sys.stderr,
            )
        print(
            "Remediation: configure `git config user.email \"<id>+<username>@users.noreply.github.com\"`, "
            "enable 'Keep my email addresses private' in GitHub settings, and amend/rebase the branch.",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK: verified {len(commits)} commit(s) use allowed GitHub noreply author and committer emails."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
