"""Refresh config/disposable_email_domains.txt from the upstream disposable-email-domains list.

Usage (from apps/server):
    python scripts/refresh_disposable_email_domains.py [--ref main]

The ref is resolved to a commit SHA, which is written into the file header so every copy in Git
names its exact source. Review the diff (removals especially) before committing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

REPO = "disposable-email-domains/disposable-email-domains"
TARGET = Path(__file__).resolve().parents[1] / "config" / "disposable_email_domains.txt"
DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
MIN_EXPECTED = 1000


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "zenstory-blocklist-refresh"})
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https host
        return response.read()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ref", default="main", help="upstream branch, tag or commit (default: main)")
    args = parser.parse_args()

    sha = json.loads(_get(f"https://api.github.com/repos/{REPO}/commits/{args.ref}"))["sha"]
    raw = _get(f"https://raw.githubusercontent.com/{REPO}/{sha}/disposable_email_blocklist.conf").decode("utf-8")
    domains = sorted({line.strip().lower() for line in raw.splitlines() if line.strip()})
    invalid = [domain for domain in domains if not DOMAIN.match(domain)]
    if invalid:
        print(f"refusing: {len(invalid)} malformed entries, e.g. {invalid[:3]}", file=sys.stderr)
        return 1
    if len(domains) < MIN_EXPECTED:
        print(f"refusing: only {len(domains)} domains, expected at least {MIN_EXPECTED}", file=sys.stderr)
        return 1

    header = [
        f"# Source: https://github.com/{REPO} disposable_email_blocklist.conf",
        f"# Commit: {sha}",
        "# License: CC0 1.0 Universal (public domain dedication)",
        "# Regenerate with: python scripts/refresh_disposable_email_domains.py; do not edit by hand.",
    ]
    TARGET.write_text("\n".join(header + domains) + "\n", encoding="utf-8")
    print(f"wrote {len(domains)} domains from {sha} to {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
