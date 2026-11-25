"""Run every project's test suite. Redis tests need TEST_REDIS_URL or a local Redis."""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
failed = []
for folder in sorted(p for p in HERE.glob("0[1-5]_*") if p.is_dir()):
    print(f"\n=== {folder.name}", flush=True)
    if subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs"], cwd=folder).returncode:
        failed.append(folder.name)
print("\nFAILED: " + ", ".join(failed) if failed else "\nAll suites passed (check for skips above).")
sys.exit(1 if failed else 0)
