"""Fail if a private value from .env shows up in git. Prints file paths, never values.

Usage: python script/leak_guard.py [repo_dir]
"""
import pathlib
import subprocess
import sys

SECRET_KEYS = ("SARVAM_EXPRESSIVE_TTS_MODEL", "SARVAM_EXPRESSIVE_TTS_DOCS")
# Public names: searching for them would fail on ordinary code.
PUBLIC_VALUES = {"bulbul:v4-flash", "bulbul:v3"}
# Never allowed in the repo. Split so this file does not match itself.
BANNED = "sarvam-" "preview"


def env_values(env_file: pathlib.Path) -> list[str]:
    values = []
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.strip().removeprefix("export ").partition("=")
        if name.strip() not in SECRET_KEYS:
            continue
        value = value.strip()
        if value[:1] in ("'", '"'):
            value = value[1:].partition(value[0])[0]
        else:
            value = value.partition(" #")[0].strip()
        if value and value.lower() not in PUBLIC_VALUES:
            values.append(value)
    return values


def git(repo: pathlib.Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True).stdout


def names(listing: bytes) -> list[str]:
    return [name.decode("utf-8", "surrogateescape") for name in listing.split(b"\0") if name]


def leaks(repo: pathlib.Path, needles: list[bytes]) -> list[str]:
    """Tracked paths whose name, working copy or staged copy contains a needle."""

    def dirty(data: bytes) -> bool:
        data = data.lower()
        return any(needle in data for needle in needles)

    found = set()
    for name in names(git(repo, "ls-files", "-z")):
        path = repo / name
        if dirty(name.encode("utf-8", "surrogateescape")) or (path.is_file() and dirty(path.read_bytes())):
            found.add(name)
    for name in names(git(repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=d")):
        if dirty(git(repo, "cat-file", "blob", f":{name}")):
            found.add(name)
    # A file name that is itself the leak must not be printed.
    return sorted(
        "(a file whose name contains a private value)" if dirty(n.encode("utf-8", "surrogateescape")) else n
        for n in found
    )


def main(repo: pathlib.Path) -> int:
    env_file = repo / ".env"
    if not env_file.exists():
        print("leak guard: skipped, no .env")
        return 0
    needles = [value.lower().encode("utf-8") for value in [*env_values(env_file), BANNED]]
    found = leaks(repo, needles)
    for name in found:
        print(f"FAIL: private value found in {name}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()))
