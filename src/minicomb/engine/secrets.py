"""Keys, and replacing them with `[secret]` in everything that the record keeps."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from minicomb.folders import pieces_of

SECRET = "[secret]"
"""What stands in the place of a key."""
_SHORTEST = 8
"""A shorter key is a placeholder, such as the `none` that a local service wants. Replacing it would damage files."""


def trace_of(keys: str) -> str:
    """What the record may hold of some keys, to compare them later. It has a random salt and a slow hash, so that
    trying out guesses is slow too."""
    salt = os.urandom(16)
    return f"{salt.hex()} {_slow_hash(keys, salt)}"


def is_trace_of(trace: str, keys: str) -> bool:
    try:
        salt, noted = trace.split()
        return noted.isascii() and hmac.compare_digest(noted, _slow_hash(keys, bytes.fromhex(salt)))
    except ValueError:
        return False


def _slow_hash(keys: str, salt: bytes) -> str:
    return hashlib.scrypt(keys.encode(), salt=salt, n=2**14, r=8, p=1).hex()


class Secrets:
    """The keys of a run."""

    def __init__(self, keys: Iterable[str]) -> None:
        forms = {key for key in keys if len(key) >= _SHORTEST}
        # In JSON, a key with a line break or a quote looks different, and different again in JSON that JSON holds,
        # such as a refused call that wanted to write a JSON file.
        for _ in range(2):
            forms |= {json.dumps(form, ensure_ascii=ascii)[1:-1] for form in forms for ascii in (True, False)}
        self.forms = sorted(forms, key=len, reverse=True)
        """What has to be replaced: the keys, also as they look in JSON. The longest first, in case one is the start of
        another."""

    def clean(self, value: Any) -> Any:
        """`value` with the keys in all its texts replaced. It is made of JSON values, tuples and mappings."""
        if isinstance(value, str):
            for key in self.forms:
                value = value.replace(key, SECRET)
            return value
        if isinstance(value, Mapping):
            return {self.clean(name): self.clean(each) for name, each in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean(each) for each in value]
        return value

    def clean_content(self, content: bytes) -> bytes:
        """The content of a file, with the keys in it replaced."""
        for key in self.forms:
            content = content.replace(key.encode(), SECRET.encode())
        return content

    def clean_start(self, text: str) -> tuple[str, str]:
        """The part of `text` that can be written now, without keys, and the rest, which may be the start of a key."""
        text = self.clean(text)
        starts = (key[:length] for key in self.forms for length in range(1, len(key)))
        end = len(text) - max((len(start) for start in starts if text.endswith(start)), default=0)
        return text[:end], text[end:]

    def clean_files(self, folder: Path) -> None:
        """Replace the keys in the files below `folder`, in all names there, and in where links lead. No link is
        followed. Raise `OSError` after the rest is done when one of them may not be read or changed."""
        if not self.forms:
            return
        refused: list[OSError] = []
        for top, folders, files in os.walk(folder, topdown=False, onerror=refused.append):
            for name in (*folders, *files):
                try:
                    self._clean_path(Path(top, name))
                except PermissionError as error:
                    refused.append(error)
        if refused:
            raise refused[0]

    def are_in_name(self, name: str) -> bool:
        return any(key in name for key in self.forms)

    def are_in(self, pieces: Iterable[bytes]) -> bool:
        """Whether a content holds a key. It takes a piece at a time, because a search stops all other threads, and
        all of them, unless it finds one."""
        keys = [key.encode() for key in self.forms]
        overlap = max(map(len, keys), default=1) - 1
        part = b""
        for piece in pieces:
            part = part[-overlap:] + piece if overlap else piece
            if any(key in part for key in keys):
                return True
        return False

    @classmethod
    def of(cls, forms: Sequence[str]) -> Secrets:
        """For the machine of an item, which is told the `forms` of others."""
        secrets = cls([])
        secrets.forms = [*forms]
        return secrets

    def _clean_path(self, path: Path) -> None:
        if path.is_symlink():
            target = os.readlink(path)
            if target != self.clean(target):
                path.unlink()
                path.symlink_to(self.clean(target))
        elif path.is_file() and self.are_in(pieces_of(path)):
            self._clean_file(path)
        if path.name != self.clean(path.name):
            path.rename(path.with_name(self.clean(path.name)))

    def _clean_file(self, path: Path) -> None:
        content, mode = self.clean_content(path.read_bytes()), path.stat().st_mode
        path.unlink()  # It may be read-only.
        path.write_bytes(content)
        path.chmod(stat.S_IMODE(mode))
