"""The command line. See docs/cli.md."""

from __future__ import annotations

import asyncio
import functools
import os
import signal
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path
from typing import Any

import click
from rich.text import Text

from minicomb.cli.data import attempt_data, history_data, run_data
from minicomb.cli.display import display
from minicomb.cli.doubts import doubts, doubts_about_models, doubts_about_saves
from minicomb.cli.output import (
    Phase,
    asked_for,
    describe_item,
    describe_part,
    describe_plan,
    describe_resumed,
    describe_run,
    last_command,
    numbered,
    print_all,
    print_bug,
    print_error,
    print_json,
    print_note,
    to_resume,
    width_here,
)
from minicomb.cli.providers import add_provider, describe_providers, load_keys
from minicomb.cli.text import as_argument, path_here, typed
from minicomb.engine.events import Event, RunState, fold
from minicomb.engine.fetch import fetch
from minicomb.engine.parts import Parts
from minicomb.engine.record import Command, Record, is_record, open_record
from minicomb.engine.runner import check_run, items_to_run, load_pipeline, run_pipeline
from minicomb.engine.stages import Stages
from minicomb.errors import MinicombError, SettingsError, told_by
from minicomb.settings import SOURCE, load_settings

_RECORD = click.argument("record", type=Path)
_ITEM = click.argument("item", required=False)
_GRAPH = click.option(
    "--graph", is_flag=True, help="Draw the stages of the pipeline, how its items stand in each and how they moved."
)
_DOCS = f"https://github.com/listar2000/minicomb/blob/{SOURCE}/docs"
_MORE = f"More: {_DOCS}/cli.md"


class _InOrder(click.Group):
    def list_commands(self, ctx: click.Context) -> list[str]:
        """The commands as they stand here. Click would sort them by name."""
        return [*self.commands]


@click.group(cls=_InOrder, epilog=f"To write a pipeline, begin with {_DOCS}/pipelines.md")
@click.version_option(version("minicomb"), message="minicomb %(version)s")
def _cli() -> None:
    """Minicomb runs pipelines in which AI agents do the work and your checks decide what is good enough."""


def main(arguments: Sequence[str]) -> int:
    """Run a command and return its exit code, which docs/cli.md explains."""
    try:
        # Not `_cli.main`, which has its own ways with Ctrl-C and with a pipe that nobody reads.
        with _cli.make_context("minicomb", [*arguments] or ["--help"]) as context:
            return _cli.invoke(context)
    except click.exceptions.Exit as ended:  # As after `--help`.
        return ended.exit_code
    except click.UsageError as error:
        print_error(f"{error.format_message()}\n\n  {error.ctx.command_path if error.ctx else 'minicomb'} --help")
        return 2
    except MinicombError as error:
        print_error(told_by(error))
        return 2
    except BrokenPipeError:  # As of `| head`. Python would fail when it writes the rest at the end.
        nowhere = os.open(os.devnull, os.O_WRONLY)
        for stream in (sys.stdout, sys.stderr):  # With `2>&1`, both go to the same pipe.
            os.dup2(nowhere, stream.fileno())
        return 1
    except OSError as error:
        print_error(f"{error.filename}: {error.strerror}" if error.filename else told_by(error))
        return 2
    except KeyboardInterrupt:
        return 1


# The commands


@_cli.command("run", options_metavar="--out RECORD [OPTIONS]", epilog=_MORE)
@click.argument("name", metavar="PIPELINE")
@click.argument("folder", metavar="[ITEMS]", required=False)
@click.option("--out", metavar="RECORD", type=Path, help="The folder that keeps everything the run does.")
@click.option("--settings", "file", metavar="FILE", help="Read these settings instead of minicomb.toml.")
@click.option("--set", "changes", metavar="KEY=VALUE", multiple=True, help="Override a setting: run.attempts=5. *")
@click.option("--at-once", metavar="N", type=click.IntRange(1), help="Run this many items at the same time.")
@click.option("--only", metavar="ID", multiple=True, help="Run only this item. *")
@click.option("--again", metavar="rejected", help="Also run rejected items. Failed ones always run again.")
@click.option("--redo", metavar="STEP", multiple=True, help="Make this step again, in every item that called it. *")
@click.option("--dry", is_flag=True, help="Check and print the settings and items, start nothing.")
def _run(
    name: str,
    folder: str | None,
    out: Path | None,
    file: str | None,
    changes: Sequence[str],
    at_once: int | None,
    only: Sequence[str],
    again: str | None,
    redo: Sequence[str],
    dry: bool,
) -> int:
    """Run a pipeline, or resume a run.

    PIPELINE is a step, as file.py:name or package.module:name. ITEMS is a folder with a folder for each item. Without
    it, the pipeline runs once, on an empty workspace. Running the same command again resumes the run.

    \b
    For example:
      minicomb run trips.py:day_plan items/ --dry
      minicomb run trips.py:day_plan items/ --out runs/june

    The exit code is 0 if every item is done, 1 if one is not or you stop the run, and 2 for a mistake in the command
    or the settings. With --only, just the items it names count. An option with a * can be repeated.
    """
    if again not in (None, "rejected"):
        raise SettingsError(f"--again {again}: it takes only `rejected`. For items that are done, use --redo STEP.")
    if not out and not dry:
        raise SettingsError("--out RECORD is missing. It names the folder that keeps the run, such as --out runs/june.")
    beside = Path(file or "minicomb.toml")
    overrides = dict(map(_override, changes)) | ({"run.at_once": str(at_once)} if at_once else {})
    settings = load_settings(beside if file or beside.exists() else None, overrides)
    load_keys(beside.parent)
    items = Path(folder) if folder else None
    only = [*map(_id, only)]
    try:
        pipeline = load_pipeline(name)
    except SettingsError:
        raise
    except Exception as error:
        print_bug(error)
        return 2
    doubtful = doubts(pipeline, settings, beside, overrides)

    chosen = {"only": only, "again": ("failed", "rejected") if again else ("failed",), "redo": redo}
    # What someone would type to go on with this run, without the record and without what holds for this run only.
    repeated = ["run", name, *([folder] if folder else []), *(["--settings", file] if file else [])]
    repeated += ["--at-once", str(at_once)] if at_once else []
    repeated += [part for change in changes for part in ("--set", change)]
    command = Command(os.getcwd(), tuple(repeated))
    events = Record(out).events() if out else []
    if out and not items:
        before = fold(events)
        if before.pipeline == pipeline.name and before.items.keys() - {"item"}:  # A run without ITEMS has only that.
            begun = last_command(Record(out), before)
            with_items = begun is not None and not [*begun.arguments, "--"][2].startswith("--")
            go_on = f" To go on with that run:\n\n  {to_resume(Record(out), before)}" if with_items else ""
            raise SettingsError(f"ITEMS is missing, and {out} has the items of a folder.{go_on}")
    if dry:
        plan = _until_stopped(check_run(pipeline, items, settings, out, **chosen))
        if plan.items:
            doubtful += asyncio.run(doubts_about_models(settings)) + doubts_about_saves(settings, out, plan.items)
        print_all(*describe_plan(pipeline.name, plan.items, settings))
        if out and events:
            queued = {"by": "", "pipeline": pipeline.name, **chosen}
            planned = [Event("item_queued", time.time(), id, data=queued) for id in plan.items]
            state = fold([*events, *planned, Event("items_chosen", time.time(), data=vars(plan))])
            print_all(Text(), *describe_resumed(Record(out), state, command))
        if doubtful or plan.items:
            print_all(Text())
        for doubt in doubtful:
            print_note(doubt)
        if plan.items:
            print_all("Nothing was started." if doubtful else "Ready to run. Nothing was started.")
            print_all(typed(f"To start it, {'leave out --dry' if out else 'put --out RECORD in place of --dry'}."))
        return 0
    assert out
    if to_run := items_to_run(pipeline, items, out, **chosen):
        doubtful += asyncio.run(doubts_about_models(settings)) + doubts_about_saves(settings, out, to_run)
    for doubt in doubtful:
        print_note(doubt)
    record = Record(out.absolute())  # A step may change the current folder.
    run = functools.partial(run_pipeline, pipeline, items, out, settings, command=command, **chosen)
    stopping = threading.Event()

    def note() -> str:
        if stopping.is_set():
            return "The run is stopping its sandboxes. The record keeps what is finished."
        return "Ctrl-C stops the run. The record keeps what is finished."

    told: list[Event] = []  # What this command alone knows, and the record does not.

    with suppress(_Stopped), display(events, note=note, watch=_watching(record)) as show:

        def tell(event: Event) -> None:
            told.extend([] if event.item else [event])
            show(event)

        _follow(run, tell, stopping)
    return _finish(record, told=told)


def _id(typed: str) -> str:
    """The item that was meant, also when the shell completed the name of its folder."""
    path = Path(typed)
    return path.name if path.name and (len(path.parts) == 1 or path.is_dir()) else typed


def _override(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not key or not equals:
        raise SettingsError(f"--set {text}: write it as KEY=VALUE, such as --set run.attempts=5")
    return key, value


class _Stopped(Exception):
    """A run was stopped before its end, and its record is closed."""


def _follow(run: Callable[..., Awaitable[RunState]], show: Callable[[Event], None], stopping: threading.Event) -> None:
    """Call `run` and give its events to `show`, and set `stopping` once it is told to stop. Raise `_Stopped` when it
    was stopped before its end. If it had not started, that is `KeyboardInterrupt`, and if nobody reads the output any
    more, `BrokenPipeError`.

    Ctrl-C, `kill`, a closed terminal, and a closed pipe such as `| head` stop it. It is cancelled only once, however
    many signals come, because a second time would cut short the stopping of its sandboxes. Only when a pipeline blocks
    the event loop for a second does the next signal interrupt it where it is.
    """
    task: asyncio.Task[None] | None = None
    started = ended = False
    asked_at: float | None = None
    unread = False
    still_busy = threading.Timer(2, _say, ["The run has ended, but code in a thread is still running. Ctrl-C ends it."])
    still_busy.daemon = True

    async def wait() -> None:
        nonlocal task, ended
        task = asyncio.current_task()
        try:
            await run(on_event=on_event)
            ended = True
        finally:
            still_busy.start()  # `asyncio.run` waits for every thread, and nothing can stop one.

    def on_event(event: Event) -> None:
        nonlocal started, unread
        started = True
        try:
            if not unread:
                show(event)
        except OSError:  # It must not reach the pipeline, which would fail with it.
            unread = True
            stop()

    def stop() -> None:
        assert task
        if task.cancelling():
            _say("Still stopping. A sandbox that is left behind costs money.")
        else:
            task.cancel()
            stopping.set()
            _say("Stopping the sandboxes. The record is kept.")

    def on_signal(*_: object) -> None:
        nonlocal asked_at
        if task is None or task.done():
            raise KeyboardInterrupt  # There is nothing to stop.
        now = time.monotonic()
        if asked_at is None or task.cancelling():
            asked_at = now
            task.get_loop().call_soon_threadsafe(stop)
        elif now - asked_at >= 1:  # The pipeline's own code blocks the event loop, so `stop` has not run.
            asked_at = now
            raise KeyboardInterrupt

    signals = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]
    # `nohup` makes Python ignore one of them, and then it stays so.
    before = {number: signal.getsignal(number) for number in signals if signal.getsignal(number) != signal.SIG_IGN}
    try:
        for number in before:
            signal.signal(number, on_signal)
        asyncio.run(wait())
    except (asyncio.CancelledError, KeyboardInterrupt):
        if unread:
            raise BrokenPipeError from None
        if not ended:
            raise (_Stopped if started else KeyboardInterrupt) from None
    finally:
        still_busy.cancel()
        for number, handler in before.items():
            signal.signal(number, handler)


def _until_stopped[T](work: Coroutine[Any, Any, T]) -> T:
    """As `asyncio.run`, but `kill` and a closed terminal cancel `work` as Ctrl-C does, so that it stops what it
    started. However many signals come, it is not interrupted in that."""

    async def wait() -> T:
        task = asyncio.current_task()
        assert task
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            asyncio.get_running_loop().add_signal_handler(number, task.cancel)
        return await work

    try:
        return asyncio.run(wait())
    except asyncio.CancelledError:
        raise KeyboardInterrupt from None


def _say(text: str) -> None:
    with suppress(OSError):  # There may be nobody left to tell.
        print(text, file=sys.stderr)


def _open(command: str, named: Path, *of_it: str | None, graph: bool = False) -> Record:
    """The record that was named, and perhaps an item and an attempt of it. For an item in the record's place, raise an
    error with the command that was probably meant."""
    given = [each for each in of_it if each]
    if graph and given:
        raise SettingsError("--graph draws a whole run, so it takes no item")
    path = Path(os.path.abspath(named))  # Without `..`, because a folder around it may be a record.
    if is_record(path):
        return Record(named)
    if given and is_record(Path(given[0])):
        record, rest = Path(given[0]), [path.name, *given[1:]]
    elif around := next((folder for folder in path.parents if is_record(folder)), None):
        record, rest = around, [*path.relative_to(around).parts[1:2], *given]  # items/heron
    else:
        return open_record(named)  # It says what there is.
    if command == "watch":
        rest = rest[:1]  # It has no attempts.
    meant = " ".join(["minicomb", command, path_here(record), *map(as_argument, rest)])
    raise SettingsError(f"{named} is not a record. Did you mean this?\n\n  {meant}")


@_cli.command("watch", epilog=_MORE)
@_RECORD
@_ITEM
@_GRAPH
def _watch(record: Path, item: str | None, graph: bool) -> int:
    """Follow a run or an item as it goes.

    It works from another terminal, until the run ends. With an ITEM, you see what its agents do. Ctrl-C stops the
    watching, not the run.

    \b
    For example:
      minicomb watch runs/june
      minicomb watch runs/june --graph
      minicomb watch runs/june heron

    The exit code is that of the run. With an ITEM, it is 0 if that is done and 1 if not.
    """
    opened, item = _open("watch", record, item, graph=graph), item and _id(item)
    reader = opened.follow(item)
    events = reader.look()
    state = fold(events)
    if item:
        opened.item(item, state)  # Raises an error for an unknown one.

    def goes_on() -> bool:
        return bool(reader.live) and not (item and state.items[item].ended_at)

    if goes_on():
        note = "Ctrl-C stops only the watching. The run goes on."
        try:
            with display(events[:-1], item=item, graph=graph, note=lambda: note, watch=_watching(opened)) as show:
                new = events[-1:]  # It makes it draw what there is.
                while True:
                    started = time.monotonic()
                    for event in new:
                        show(event)
                        state.apply(event)
                    if not goes_on():
                        break
                    # Looking at many items takes a while, so rest longer after that.
                    time.sleep(max(0.2, 4 * (time.monotonic() - started)))
                    new = reader.look()
        except KeyboardInterrupt:
            again = _watching(opened, item) + (" --graph" if graph else "")
            _say(f"The run goes on. To follow it again: {again}")
            raise
    return _finish(opened, item, graph=graph)


def _watching(record: Record, item: str | None = None) -> str:
    """The command that follows a run or an item."""
    return f"minicomb watch {path_here(record.path)}" + (f" {as_argument(item)}" if item else "")


@_cli.command("show", epilog=_MORE)
@_RECORD
@_ITEM
@click.argument("attempt", required=False)
@_GRAPH
@click.option("--json", "as_json", is_flag=True, help="Print all of it as JSON, for a program.")
def _show(record: Path, item: str | None, attempt: str | None, graph: bool, as_json: bool) -> int:
    """See how a run, an item or an attempt went.

    With an ITEM, you see each of its attempts, what stopped it, what it returned and where its files are. With an
    ATTEMPT, which is a number on the page of the item, you see what the agent did and what the checks found, or how the
    trials of a solver ended and where their files are.

    \b
    For example:
      minicomb show runs/june
      minicomb show runs/june --graph
      minicomb show runs/june heron
      minicomb show runs/june heron 2
      minicomb show runs/june --json

    The exit code is 0, or 2 if there is no such record, item or attempt.
    """
    opened, item = _open("show", record, item, attempt, graph=graph), item and _id(item)
    phase, events, state = _read(opened, item)
    if item:
        opened.item(item, state)  # Raises an error for an unknown one.
    history = Parts(item, events) if item else None
    if as_json:
        now = time.time()
        if history and attempt:
            data = attempt_data(opened, history, numbered(history, attempt))
        elif history:
            data = history_data(opened, state.items[history.id], history, now)
        else:
            data = run_data(opened, phase, state, Stages(events), now)
        print_json(data)
    elif history and attempt:
        print_all(*describe_part(opened, state, history, attempt))
    elif history:
        print_all(*describe_item(opened, phase, state, history))
    else:
        print_all(*describe_run(opened, phase, state, Stages(events) if graph else None))
    return 0


@_cli.command("fetch", options_metavar="--to FOLDER", epilog=_MORE)
@_RECORD
@click.argument("item")
@click.argument("version")
@click.option("--to", metavar="FOLDER", type=Path, required=True, help="A new folder, or an empty one.")
def _fetch(record: Path, item: str, version: str, to: Path) -> int:
    """Bring back the files of an item as they were.

    VERSION is an ID on the page of the ITEM, or the beginning of it. If the sandbox provider keeps the files, a sandbox
    starts for this and is stopped afterwards.

    \b
    For example:
      minicomb fetch runs/june heron 3f2a91c --to heron-before

    The exit code is 0, or 2 if there is no such version or its files are gone.
    """
    opened, id = _open("fetch", record, item), _id(item)
    if begun := opened.command(id):  # The key of the sandbox provider is where the run found it.
        load_keys((Path(begun.folder) / _settings_file(begun)).parent)
    load_keys(Path())

    left = _until_stopped(fetch(opened, id, version, to))
    print_all(f"The files of {id} are in {path_here(to)}/")
    for sandbox in left:
        print_note(f"the sandbox {sandbox} could not be stopped; it stops by itself within an hour")
    return 0


def _settings_file(command: Command) -> str:
    """The settings of a run, as its command names them."""
    named = [*command.arguments]
    return named[named.index("--settings") + 1] if "--settings" in named else "minicomb.toml"


@_cli.group("providers", invoke_without_command=True, epilog=_MORE)
@click.pass_context
def _providers(context: click.Context) -> int:
    """See or add the services that have the models.

    Without a command, it shows the providers that every run on this machine can use, and whether their keys are there.

    \b
    For example:
      minicomb providers
      minicomb providers add vercel
      minicomb providers add proxy --url https://plans.example.com/v1
    """
    if not context.invoked_subcommand:
        print_all(*describe_providers(width_here()))
    return 0


@_providers.command("add", epilog=_MORE)
@click.argument("name")
@click.option("--url", metavar="URL", help="The address of an API like OpenAI's, such as https://plans.example.com/v1.")
@click.option("--region", metavar="REGION", help="The AWS region, for bedrock.")
@click.option("--use", metavar="KIND", help="vercel, bedrock or proxy, if the name does not say it.")
def _add_provider(name: str, **given: str | None) -> int:
    """Register a provider, or give it another key.

    NAME is what you will write in front of its models, such as proxy. For vercel and bedrock, a key is enough. You are
    asked for it, and it is not shown. A program can write it to the standard input.
    """
    print_all(*add_provider(name, {name: value for name, value in given.items() if value}))
    return 0


def _read(record: Record, item: str | None = None, told: Sequence[Event] = ()) -> tuple[Phase, list[Event], RunState]:
    """How a run or an item stands, its events, and the state after them and what a command `told` beside them."""
    reader = record.follow(item)
    events = [*reader.look(), *told]
    state = fold(events)
    if reader.live & state.items.keys():
        return "live", events, state
    return "died" if any(each.died for each in state.items.values()) else "ended", events, state


def _finish(record: Record, item: str | None = None, *, graph: bool = False, told: Sequence[Event] = ()) -> int:
    """Show how a run or an item went, and return its exit code."""
    phase, events, state = _read(record, item, told)
    if item:
        print_all(*describe_item(record, phase, state, Parts(item, events)))
    else:
        print_all(*describe_run(record, phase, state, Stages(events) if graph else None))
    ids = [item] if item else asked_for(state)
    return 0 if ids and all(state.items[id].status == "done" for id in ids) else 1


def entry() -> None:
    code = main(sys.argv[1:])
    if any(thread.name.startswith("asyncio_") for thread in threading.enumerate()):
        sys.stdout.flush()
        os._exit(code)  # Code hangs in a thread. Python cannot stop it, and would wait for it for ever.
    sys.exit(code)
