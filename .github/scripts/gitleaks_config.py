"""Print the Gitleaks config CI runs: the repository's .gitleaks.toml, plus a private denylist rule.

The denylist comes from the PII_DENYLIST secret, one literal string per line (names, hostnames or other
deployment-specific strings that must never be committed). Matching is case-insensitive. Without the
secret, for example on a pull request from a fork, only the repository rules run.
"""

import os
import re
import sys
from pathlib import Path

base = Path(__file__).resolve().parents[2] / ".gitleaks.toml"
terms = [line.strip() for line in os.environ.get("PII_DENYLIST", "").splitlines() if line.strip()]
out = [base.read_text(encoding="utf-8")]
if terms:
    pattern = "(?i)(?:" + "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True)) + ")"
    out.append(
        '[[rules]]\nid = "private-denylist"\ndescription = "A string on the private PII denylist"\n'
        f"regex = '''{pattern}'''\n"
    )
print("\n".join(out))
print(f"private denylist: {len(terms)} term(s)", file=sys.stderr)
