# -*- coding: utf-8 -*-
"""Zapis pliku odporny na przerwanie: przerwany zapis nigdy nie zostawia połowy pliku."""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

_REPLACE_ATTEMPTS = 10


def write_atomic(path, text: str) -> None:
    """Zapisz tekst UTF-8 do pliku tymczasowego obok i podmień nim plik docelowy."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp tworzy plik dostępny tylko dla właściciela (0600 na POSIX), w tym samym systemie plików.
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _replace(source, target) -> None:
    """os.replace z ponowieniem: na Windows podmiana zawodzi, gdy ktoś w tej chwili czyta plik docelowy."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.05)
