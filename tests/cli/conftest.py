"""A forgotten environment override must not let a command reach a real profile."""

import pytest


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("DUET_POINTER_FILE", str(tmp_path / "missing-pointer.json"))
