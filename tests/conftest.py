"""Shared fixture: the demo sample repo as a local bare 'Azure DevOps' origin; clone/sign-in stubbed. No Azure needed."""
import subprocess
from pathlib import Path

import pytest

from sp_to_mi import core
from sp_to_mi.demo import SAMPLE

GIT_ENV = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


@pytest.fixture
def tmp(tmp_path, monkeypatch):
    for k, v in GIT_ENV.items():
        monkeypatch.setenv(k, v)
    run = lambda *a, cwd=None: subprocess.run(a, cwd=cwd, check=True, capture_output=True)  # noqa: E731
    run("git", "init", "-q", "--bare", str(tmp_path / "origin.git"))
    seed = tmp_path / "seed"
    run("git", "init", "-q", "-b", "main", str(seed))
    for f, c in SAMPLE.items():
        Path(seed, f).parent.mkdir(parents=True, exist_ok=True); Path(seed, f).write_text(c)
    run("git", "add", ".", cwd=seed); run("git", "commit", "-qm", "init", cwd=seed)
    run("git", "push", "-q", str(tmp_path / "origin.git"), "main", cwd=seed)
    monkeypatch.setattr(core, "clone", lambda o, p, r, b, d: run("git", "clone", "-q", "--branch", b,
                                                                  str(tmp_path / "origin.git"), d))
    monkeypatch.setattr(core, "token", lambda r: "x")
    monkeypatch.setattr(core, "repo_mode", lambda: "git")
    monkeypatch.setattr(core, "default_dbx_host", lambda: None)
    monkeypatch.setattr(core, "ALLOWED", None)
    return tmp_path
