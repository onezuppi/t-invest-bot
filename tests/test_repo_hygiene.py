"""Repository hygiene tests: <=250 lines per Python file and no local paths/IPs."""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_LINES = 250
_SENSITIVE_RE = re.compile(r"[A-Za-z]:\\|/" + "home/|/" + r"Users/|\b\d{1,3}(?:\.\d{1,3}){3}\b")
_BINARY_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".gz", ".tar", ".zip", ".whl", ".pem", ".crt"}


class TestRepoHygiene(unittest.TestCase):
    def test_all_python_files_within_line_limit(self) -> None:
        violations: list[str] = []
        for folder in ("src", "tests"):
            for path in sorted((ROOT / folder).rglob("*.py")):
                if "__pycache__" in path.parts:
                    continue
                count = len(path.read_text(encoding="utf-8").splitlines())
                if count > MAX_LINES:
                    violations.append(f"{path.relative_to(ROOT)}: {count} lines")
        self.assertEqual(violations, [], f"Files exceeding {MAX_LINES} lines: {violations}")

    def test_repo_free_of_local_paths_and_ips(self) -> None:
        tracked = subprocess.check_output(["git", "-C", str(ROOT), "ls-files"], text=True).splitlines()
        targets = [ROOT / rel for rel in tracked if Path(rel).suffix.lower() not in _BINARY_EXTS]
        targets.extend(sorted((ROOT / "experiments").rglob("*")))
        targets.extend(sorted((ROOT / ".agents").rglob("*.md")))
        for path in targets:
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="strict")
                match = _SENSITIVE_RE.search(text)
                if match is not None:
                    self.fail(f"Sensitive pattern {match.group(0)!r} in {path.relative_to(ROOT)}")


if __name__ == "__main__":
    unittest.main()
