"""The leak guard, run against a throwaway repo with fake values only."""
import os
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
GUARD = ROOT / "script" / "leak_guard.py"
FAKE_MODEL = "fake-secret-model-9000"
FAKE_DOCS = "https://docs.example.invalid/fake-private-page"
BANNED = "sarvam-" "preview"  # split so this file does not trip the guard

# Inside a git hook, GIT_DIR and GIT_INDEX_FILE would point these commands at the real repo.
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, env=CLEAN_ENV, check=True, capture_output=True)


def guard(repo):
    result = subprocess.run(
        [sys.executable, str(GUARD), str(repo)],
        env=CLEAN_ENV, capture_output=True, text=True, encoding="utf-8",
    )
    return result.returncode, result.stdout + result.stderr


def plant(repo, name, text, stage=True):
    (repo / name).write_text(text, encoding="utf-8")
    if stage:
        git(repo, "add", name)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    env = f'SARVAM_EXPRESSIVE_TTS_MODEL="{FAKE_MODEL}"\r\nSARVAM_EXPRESSIVE_TTS_DOCS={FAKE_DOCS}\r\n'
    (tmp_path / ".env").write_bytes(b"\xef\xbb\xbf" + env.encode("utf-8"))
    plant(tmp_path, "clean.py", "model = 'bulbul:v4-flash'\n")
    return tmp_path


def test_clean_repo_passes(repo):
    code, out = guard(repo)
    assert code == 0, out


@pytest.mark.parametrize(
    "needle", [FAKE_MODEL, FAKE_DOCS, BANNED, FAKE_MODEL.upper()], ids=["model", "docs", "literal", "any-case"]
)
def test_planted_value_fails_naming_the_file_and_not_the_value(repo, needle):
    plant(repo, "planted.md", f"intro\nuse {needle} here\n")

    code, out = guard(repo)

    assert code == 1
    assert "planted.md" in out
    assert needle.lower() not in out.lower()
    assert "clean.py" not in out


def test_value_only_in_the_index_fails(repo):
    plant(repo, "staged.txt", FAKE_MODEL)
    plant(repo, "staged.txt", "scrubbed on disk only\n", stage=False)

    code, out = guard(repo)

    assert code == 1
    assert "staged.txt" in out


def test_value_added_to_a_tracked_file_but_not_staged_fails(repo):
    plant(repo, "clean.py", f"model = '{FAKE_MODEL}'\n", stage=False)

    code, out = guard(repo)

    assert code == 1
    assert "clean.py" in out


def test_value_in_a_file_name_fails_without_printing_it(repo):
    plant(repo, f"report-{FAKE_MODEL}.md", "nothing inside\n")

    code, out = guard(repo)

    assert code == 1
    assert FAKE_MODEL not in out


def test_untracked_files_are_ignored(repo):
    plant(repo, "notes.txt", FAKE_MODEL, stage=False)

    code, out = guard(repo)

    assert code == 0, out


def test_skips_without_env_file(repo):
    plant(repo, "planted.md", FAKE_MODEL)
    (repo / ".env").unlink()

    code, out = guard(repo)

    assert code == 0, out
    assert "skip" in out.lower()


def test_empty_and_public_values_are_not_searched_for(repo):
    (repo / ".env").write_text(
        "SARVAM_EXPRESSIVE_TTS_MODEL=bulbul:v4-flash\nSARVAM_EXPRESSIVE_TTS_DOCS=\n", encoding="utf-8"
    )

    code, out = guard(repo)

    assert code == 0, out


def test_fast_suite_runs_the_guard():
    assert "script/leak_guard.py" in (ROOT / "script" / "test_fast").read_text(encoding="utf-8")
