# The history of an item

How the files of an item work underneath: what a commit is, what a call sees, and what is kept of what it writes. Read it before you touch `workspace.py`, `engine/line.py`, `engine/history.py` or one of its implementations.

An item is one folder with a history. Every call works in a private view of that folder, and what it did becomes a commit. Nothing that failed ever reaches the folder, so nothing has to be cleaned up.

Each rule has a number. The tests name the rules that they hold, so if you change a rule, search for its number.

## Words

- **Commit**: the files of an item at one moment, under an ID. It never changes.
- **Line**: where one call works: commits one after the other, from a base. An item has a main line, and each step, loop and check has one of its own. Its end is where it stands now.
- **Land**: put what a line changed on top of the line around it.
- **View**: a commit as one agent or command finds it, at `/workspace`, where it can change everything.
- **Evidence**: what a check writes for the agent to read.
- **Machine**: the sandbox that holds an item's history and all its views, if the sandbox provider can do that.
- **Save**: a copy of the history that the sandbox provider keeps, from which a new machine can start.

A pipeline's author meets only the workspace, `sees`, `writes`, and versions. The other words are for us.

## Patterns

`sees` and `writes` are patterns, one or several. `patterns.py` is the one place that knows what they mean.

- **P1.** A name, with or without `/` at its end, covers what has that name and, if that is a folder, everything in it.
- **P2.** A pattern with `*` covers the files and links whose whole name it matches. `*` stays within one part of the path, and `**` crosses parts. With `/` at its end, it covers what it matches and everything in it.
- **P3.** `!` before a pattern leaves out what it covers, wherever it stands in the list. If all patterns begin with `!`, everything else is covered.
- **P4.** None covers everything, and an empty list nothing.
- **P5.** A pattern is relative to the workspace that it is given to, also to one that `at` made, and never leads out of it.
- **P6.** Two calls overlap if there could be a file that both cover. When in doubt, they overlap.

## What a view shows

- **S1.** A view shows the files of its commit that `sees` or `writes` covers. Nothing else is there, neither its content nor its name. The folders on the way to what is shown are there too.
- **S2.** A call that says what it `sees` has to say what it `writes`, because what it may write it also sees.
- **S3.** An agent in a loop is also shown what the loop's own checks may write, so that it finds their evidence.
- **S4.** Two views never see each other's changes, processes, ports, temporary files or variables. They meet only in commits.
- **S5.** Everything outside `/workspace` is the view's own too, and stays until the view is closed: what a command installs in `/usr`, writes to `/tmp` or keeps in `/memory`.
- **S6.** Folders passed as `reading` are at `/reading/<name>`. What a view changes there reaches nobody.
- **S7.** All commands in one view see each other's processes and ports, and a second command can stop the first.
- **S8.** With a workspace that `at` made, `/workspace` is that folder, and nothing around it is there.
- **S9.** A link is shown if a pattern covers it, also when what it leads to is not shown.

## What becomes of a turn

When a turn ends, `View.commit` ends every process that it started, and sorts what changed.

- **W1.** What `writes` covers is in the commit as the turn left it: changed, added, or gone.
- **W2.** A file outside `writes` that was changed or removed is put back, and `put_back` names it. One that ends as it began, with the same content and mode, is not named.
- **W3.** A file outside `writes` that is new stays in this view for its next turns. It never gets into a commit, and `left_out` names it.
- **W4.** If something outside `writes` took the place of a folder on the way to a file that `writes` covers, it is put back, and the file counts as gone.
- **W5.** Links are kept as links, wherever they lead. Pipes, sockets and devices are left out.
- **W6.** Of a file's mode, only whether it can be executed is kept. Its times are not kept. An empty folder may come and go, so nothing may depend on one.
- **W7.** A turn that changed nothing makes no new commit.
- **W8.** The next turn finds the commit that the view moved to, what W3 left there, and its own system as it left it. If both have a file, the commit's counts.
- **W9.** A key that minicomb knows never gets into a commit. It is replaced there, as it is in the record.

## Who may write what

- **A1.** An agent, a command and a step may write what their `writes` covers. None means everything in the workspace that they were given.
- **A2.** From a step, only what its `writes` covers lands. The rest is its scratch: calls inside the step may use it, and it ends with the step. If a file of the outer line was changed or removed that way, the run says so.
- **A3.** When the pipeline's own code changes or removes a file that was there when its step began, and that the step does not write, that is a mistake in the pipeline, and it raises at once.
- **A4.** A check may change whatever it likes in its private copy. Only what its `writes` covers is kept.
- **A5.** Without `writes`, an agent and a step may write everything, and a check, a judge and `ws.run` nothing.
- **A6.** When a step ends or an agent has taken its turn, each plain name in its `writes` has to exist: a file, or a folder with at least one file. For an agent, a missing one is a problem that it is told. A pattern with `*` may match nothing. For a command and a check, nothing has to exist.
- **A7.** Each plain name in the `sees` of an agent has to exist when the call starts. In a rubric, a pattern that covers nothing is a problem, and the judge is not asked.

## Commits, lines and landing

- **C1.** A commit never changes, and any commit of an item can be opened again while the item runs, also those of calls that were rejected.
- **C2.** An ID is random, and the program chooses it before the commit is made. The same ID never means two things, also not after a machine was lost.
- **C3.** Two commits with the same names, contents, links and executable files have the same digest, however they came about.
- **C4.** Landing puts exactly the files that differ between the base of a line and its end, and that may land (A2), on top of the outer line. All other files stay as others left them, also those in the same folder.
- **C5.** If one of these files is different in the outer line than in both the base and the end, landing raises and changes nothing.
- **C6.** Reading where a line stands, changing or landing on it, and moving its end are one operation. On one line, these happen one after the other.
- **C7.** A call starts from where the line stands when it begins to run. So calls started in one `gather` or `TaskGroup` start from the same commit.
- **C8.** Calls that run at the same time on one line may not overlap in what they write, and for a loop this includes what its checks write. The second one raises `WorkspaceBusy` before it does anything. A call that writes nothing never disturbs another.
- **C9.** What a loop's checks wrote lands with the loop.
- **C10.** What the pipeline's own code writes may be collected, and becomes a commit before anybody else could notice that it is not one yet.

## Saved calls

- **R1.** The key of a saved call is its name, its arguments, the folder that `at` gave, and the names and contents of the files that it can see. For a loop with checks and for `verify`, these are all files of the workspace that it was given, because a check may read any of them.
- **R2.** Reusing a call lands what it changed, as when it ended.
- **R3.** A saved call that changed something counts only if its commits are in the history. One that changed nothing always counts.
- **R4.** A loop that was cut off keeps the commit of each of its turns, and goes on from the newest one that is in the history.
- **R5.** `ws.run` is not saved. Like the pipeline's own code, it runs again with its step.

## When something breaks

- **F1.** After a crash, a kill or a lost machine, every commit is either there as a whole or not there. A save holds every commit that was complete when it began, and no other.
- **F2.** After each commit, a save starts in the background. There is one at a time. An older save is deleted only after the ID of the newer one is in the record.
- **F3.** A machine that is lost is not repaired. The item starts again from the top on a new machine, made from the last save, and reuses the saved calls, as when a run is resumed.
- **F4.** From the moment when a machine is lost, nothing on it gives a result or an error that the pipeline could catch. The call waits, and then the item's task is cancelled. Trials and other work that is not on the machine may finish first, and is saved. After the loss, nothing else is saved or counts as the item's result.
- **F5.** An item that was started three times without one more finished call or turn fails.
- **F6.** Asking for an operation again with the same ID gives the same answer and does it once.
- **F7.** Until a save holds them, commits that were made on this computer stay in the record.
- **F8.** When the output and the record of an item are here, it is done, whatever becomes of its last save.
- **F9.** If the settings of the machine changed since the save, the history moves to a machine with the new ones.

## What the interface never assumes

These keep other places for views possible. Only two are built: one machine for an item, and a sandbox for each view.

- **N1.** Two views may be on different machines.
- **N2.** A file is never close by: every call on the workspace is awaited, and nobody gets a path on a machine.
- **N3.** How a commit is stored is known only to the implementation.
- **N4.** A commit can come from somewhere else, with its ID, and land in the same way.
