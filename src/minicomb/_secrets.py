"""Keys, and replacing them with `[secret]` in everything that the record keeps."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

_SECRET = "[secret]"
_SHORTEST = 8
"""A shorter key is a placeholder, such as the `none` that a local service wants. Replacing it would damage files."""


class Secrets:
    """The keys of a run."""

    def __init__(self, keys: Iterable[str]) -> None:
        # The longest first, in case one is the start of another.
        self._keys = sorted({key for key in keys if len(key) >= _SHORTEST}, key=len, reverse=True)

    def clean(self, value: Any) -> Any:
        """`value` with the keys in all its texts replaced. It is made of JSON values, tuples and mappings."""
        if isinstance(value, str):
            for key in self._keys:
                value = value.replace(key, _SECRET)
            return value
        if isinstance(value, Mapping):
            return {self.clean(name): self.clean(each) for name, each in value.items()}
        if isinstance(value, list | tuple):
            return [self.clean(each) for each in value]
        return value

    def clean_start(self, text: str) -> tuple[str, str]:
        """The part of `text` that can be written now, without keys, and the rest, which may be the start of a key."""
        text = self.clean(text)
        starts = (key[:length] for key in self._keys for length in range(1, len(key)))
        end = len(text) - max((len(start) for start in starts if text.endswith(start)), default=0)
        return text[:end], text[end:]

    def clean_files(self, folder: Path) -> None:
        """Replace the keys in the files below `folder`, and in their names. No link is followed."""
        if not self._keys:
            return
        for top, folders, files in os.walk(folder, topdown=False):
            for name in files:
                path = Path(top, name)
                if path.is_file() and not path.is_symlink() and self._is_in(path):
                    content = path.read_bytes()
                    for key in self._keys:
                        content = content.replace(key.encode(), _SECRET.encode())
                    path.write_bytes(content)
            for name in (*folders, *files):
                if name != self.clean(name):
                    Path(top, name).rename(Path(top, self.clean(name)))

    def _is_in(self, path: Path) -> bool:
        """Whether a file holds a key. It reads a part at a time, because a search stops all other threads."""
        keys = [key.encode() for key in self._keys]
        overlap = max(map(len, keys)) - 1
        part = b""
        with path.open("rb") as file:
            while more := file.read(1 << 20):
                part = part[-overlap:] + more
                if any(key in part for key in keys):
                    return True
        return False
