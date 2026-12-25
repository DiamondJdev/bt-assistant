"""Which jobs in checks.yml a pull request needs. Reads changed paths on stdin.

Each pattern lists what a job can ignore, so a path nobody thought of runs everything.
"""

import re
import sys

DOCS = r"docs/|design/(?!mac-11/system/tokens\.css$)|deploy/|([^/]+/)?[^/]+\.md$|editors/vscode/README\.md$"
IGNORES = {
    # test_dev.py reads the app's entitlements.
    "server": rf"{DOCS}|design/|apple/(?!.*\.entitlements$)",
    # The Swift tests read the server's fixtures and the design tokens.
    "swift": rf"{DOCS}|editors/|server/(?!tests/fixtures/)",
    "companion": rf"{DOCS}|design/|apple/|editors/",
}


def jobs_for(paths):
    return {job for job, ignored in IGNORES.items() if any(not re.match(ignored, path) for path in paths)}


if __name__ == "__main__":
    needed = jobs_for(sys.stdin.read().splitlines())
    for job in IGNORES:
        print(f"{job}={str(job in needed).lower()}")
