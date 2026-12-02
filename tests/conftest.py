import os

import pytest


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Keep tests away from a real .env and undo any DSB_* variables a test
    (or the setup endpoint it calls) sets."""
    saved = {k: v for k, v in os.environ.items() if k.startswith("DSB_")}
    monkeypatch.setenv("DSB_ENV_FILE", str(tmp_path / "no-such-dir" / ".env"))
    yield
    for k in [k for k in os.environ if k.startswith("DSB_")]:
        del os.environ[k]
    os.environ.update(saved)
