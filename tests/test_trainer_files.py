# -*- coding: utf-8 -*-
"""Zapis atomowy: chwilowa blokada pliku na Windows nie gubi zapisu."""
import os

from trainer import files


def test_write_atomic_retries_while_the_target_is_briefly_locked(tmp_path, monkeypatch):
    real_replace, calls = os.replace, []

    def flaky(source, target):
        calls.append(target)
        if len(calls) < 3:
            raise PermissionError("plik czytany przez stronę")
        real_replace(source, target)

    monkeypatch.setattr(files.os, "replace", flaky)
    monkeypatch.setattr(files.time, "sleep", lambda seconds: None)
    files.write_atomic(tmp_path / "job.json", "{}")
    assert (tmp_path / "job.json").read_text(encoding="utf-8") == "{}" and len(calls) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["job.json"]
