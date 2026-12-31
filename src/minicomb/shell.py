"""A sandbox on a platform that can only run a script in `bash`, such as Sail or Modal."""

from __future__ import annotations

import codecs
import io
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import BinaryIO

from minicomb.archive import pack, unpack
from minicomb.errors import FileProblem, MinicombError
from minicomb.protocols import ExecResult
from minicomb.waiting import in_thread

COMMAND = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input. Linux does not take a command of
more than 128 KiB as an argument, and Modal none of more than 64 KiB."""

UNPACK = 'set -e; mkdir -p "$1"; cd "$1"; find . -mindepth 1 -delete; tar -xpf -'
NO_FOLDER = 3
PACK = f'cd "$1" || exit {NO_FOLDER}; tar -cf - .'


class ShellSandbox(ABC):
    """`exec`, `upload` and `download` of a `Sandbox`, for a class that has `run`."""

    @abstractmethod
    async def run(
        self,
        script: str,
        given: BinaryIO,
        receive: Callable[[bytes], object],
        *,
        argument: str = "",
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> tuple[int, bytes]:
        """Run `script` in bash with this argument, and with all of the file `given` as its input. Pass on its output,
        and return its exit code and standard error.

        `Sandbox.exec` says what holds for a time limit, a cancellation and processes in the background.
        If the sandbox has ended, raise `SandboxEnded`, also if the platform reports it as an exit of the script.
        """

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        """As `Sandbox.exec`, with `run`."""
        if "\0" in command:
            raise ValueError("A command cannot contain a NUL character.")
        pieces: list[str] = []
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        def receive(piece: bytes, final: bool = False) -> None:
            if text := decoder.decode(piece, final):
                pieces.append(text)
                if on_output:
                    on_output(text)

        given = io.BytesIO(f"{command}\0{stdin or ''}".encode())
        exit_code, stderr = await self.run(COMMAND, given, receive, cwd=cwd, env=env, timeout_s=timeout_s)
        receive(b"", final=True)
        return ExecResult(exit_code, "".join(pieces), stderr.decode(errors="replace"))

    async def upload(self, source: Path, target: str) -> None:
        """As `Sandbox.upload`, with `run` and `tar`."""
        with tempfile.TemporaryFile() as archive:
            await in_thread(pack, source, archive)
            exit_code, stderr = await self.run(UNPACK, archive, lambda _: None, argument=target)
        if exit_code:
            raise MinicombError(f"Could not upload to {target}: {stderr.decode(errors='replace')}")

    async def download(self, source: str, target: Path) -> None:
        """As `Sandbox.download`, with `run` and `tar`."""
        with tempfile.TemporaryFile() as archive:
            exit_code, stderr = await self.run(PACK, io.BytesIO(), archive.write, argument=source)
            if exit_code == NO_FOLDER:
                raise FileProblem(f"The sandbox has no folder {source}.")
            # GNU tar exits with 1 when a file changed while it was read, such as the log of a server.
            if exit_code > 1:
                raise MinicombError(f"Could not download {source}: {stderr.decode(errors='replace')}")
            await in_thread(unpack, archive, target)
