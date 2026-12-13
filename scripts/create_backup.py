"""Create and verify a source-only repository backup before each push."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import subprocess
import zipfile


ROOT = Path(__file__).resolve().parents[1]
BACKUP_DIR = ROOT / "BACKUP"
KEEP_LATEST = 10
EXCLUDED_NAMES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".storage",
    ".ssh",
}
SENSITIVE_NAMES = {
    ".netrc",
    "credentials.json",
    "token.json",
    "tokens.json",
    "secrets.yaml",
    "secrets.yml",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
}
EXCLUDED_SUFFIXES = (".pyc", ".tmp", ".pem", ".key", ".p12", ".pfx", ".ppk", ".ics")


def git(*args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return completed.stdout.strip()


def is_link(path: Path) -> bool:
    # ROOT is canonical. On Python 3.11, is_symlink() alone misses Windows junctions.
    return path.is_symlink() or path.resolve() != path


def excluded_name(name: str) -> bool:
    name = name.casefold()
    if name in EXCLUDED_NAMES or name.startswith(".env"):
        return True
    # Check each stem too, so private.key.backup and credentials.json.bak stay out.
    while name:
        if name in SENSITIVE_NAMES or name.endswith(EXCLUDED_SUFFIXES):
            return True
        name = name.rpartition(".")[0]
    return False


def source_files(directory: Path | None = None):
    for path in sorted((directory or ROOT).iterdir()):
        if path == BACKUP_DIR or excluded_name(path.name):
            continue
        # Skip links before descent, including aliases of excluded files inside ROOT.
        if is_link(path):
            continue
        if path.is_dir():
            yield from source_files(path)
        # A hard link can give an excluded or external file an innocuous name.
        elif path.is_file() and path.stat().st_nlink == 1:
            yield path, path.relative_to(ROOT)


def create_backup() -> Path:
    timestamp = datetime.now().astimezone()
    repository = ROOT.name
    branch = git("branch", "--show-current") or "detached"
    head = git("rev-parse", "HEAD")
    status = git("status", "--short") or "clean"
    # Microseconds avoid overwriting a valid backup when pushes happen in the
    # same second while retaining a human-readable local timestamp.
    stamp = timestamp.strftime("%Y%m%d_%H%M%S_%f")
    filename = f"{repository}_{stamp}_{head[:7]}.zip"
    if is_link(BACKUP_DIR):
        raise RuntimeError("Refusing to write or rotate backups through a linked BACKUP directory")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    destination = BACKUP_DIR / filename
    temporary = BACKUP_DIR / f".{filename}.tmp"
    manifest = "\n".join(
        [
            f"timestamp: {timestamp.isoformat()}",
            f"repository: {repository}",
            f"branch: {branch}",
            f"HEAD SHA: {head}",
            "git status:",
            status,
            "",
        ]
    )

    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, relative in source_files():
                archive.write(path, relative.as_posix())
            archive.writestr("BACKUP_MANIFEST.txt", manifest)
        with zipfile.ZipFile(temporary, "r") as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                raise RuntimeError(f"ZIP verification failed at {bad_member}")
            if "BACKUP_MANIFEST.txt" not in archive.namelist():
                raise RuntimeError("ZIP verification failed: manifest missing")
        temporary.replace(destination)
    finally:
        if temporary.exists():
            temporary.unlink()

    backups = sorted(
        BACKUP_DIR.glob(f"{repository}_*.zip"),
        key=lambda item: (item.stat().st_mtime_ns, item.name),
        reverse=True,
    )
    for old_backup in backups[KEEP_LATEST:]:
        old_backup.unlink()
    return destination


if __name__ == "__main__":
    backup = create_backup()
    print(f"Backup created and verified: {backup}")
    print(f"Retention: latest {KEEP_LATEST} backups")
