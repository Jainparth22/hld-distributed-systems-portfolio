"""Refresh the five folders from sibling clones of the individual repositories.

    python sync_projects.py          copy
    python sync_projects.py --check  exit 1 if a folder differs
"""
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECTS = {
    "01_url_shortener": "distributed-url-shortener",
    "02_rate_limiter": "distributed-rate-limiter",
    "03_chat_app": "scalable-realtime-chat",
    "04_news_feed": "scalable-newsfeed-system",
    "05_ticket_booking": "high-concurrency-ticket-booking",
}
ITEMS = ["app", "tests", "static", "bench", "main.py", "pytest.ini", "requirements.txt",
         "requirements-dev.txt", "Dockerfile", ".dockerignore", "docker-compose.yml",
         ".env.example", ".gitignore", "README.md", "CHANGELOG.md"]


def files(base: Path) -> dict:
    found = {}
    for item in ITEMS:
        path = base / item
        paths = path.rglob("*") if path.is_dir() else [path]
        for p in paths:
            if p.is_file() and "__pycache__" not in p.parts:
                found[p.relative_to(base).as_posix()] = p.read_bytes().replace(b"\r\n", b"\n")
    return found


def main() -> int:
    check, stale = "--check" in sys.argv, []
    for folder, repo in PROJECTS.items():
        source, target = HERE.parent / repo, HERE / folder
        if not source.is_dir():
            print(f"missing sibling clone: {source}")
            return 2
        if files(source) == files(target):
            continue
        stale.append(folder)
        if not check:
            for item in ITEMS:
                old, new = target / item, source / item
                if old.is_dir():
                    shutil.rmtree(old)
                elif old.exists():
                    old.unlink()
            for name, data in files(source).items():
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                (target / name).write_bytes(data)
    print(("out of date: " if check else "updated: ") + (", ".join(stale) or "none"))
    return 1 if check and stale else 0


if __name__ == "__main__":
    sys.exit(main())
