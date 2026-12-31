# The history of an item

How the files of an item work underneath: what a commit is, what a call sees, and what is kept of what it writes. Read it before you touch `workspace.py`, `engine/line.py`, `engine/home.py` or one of the two kinds of views.

An item is one folder with a history. Every call works in a private view of that folder, and what it did becomes a commit. Nothing that failed ever reaches the folder, so nothing has to be cleaned up.

A commit is a small table: which files differ from the commit before it, with their sizes, hashes and times. The tables are always on this computer, so whatever only concerns names, such as landing, happens here. A content is where it was made, and travels only when somebody needs it elsewhere.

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
- **P2.** A pattern with `*` covers the files and links whose whole name it matches. `*` stays within one part of the path, and `**` crosses parts, or none: `**/a.md` covers `a.md` too. With `/` at its end, it covers a file or link only if it matches a folder that this is in: `*/` covers `a/b.md`, and not a loose `a.md`.
- **P3.** `!` before a pattern leaves out what it covers, wherever it stands in the list. If all patterns begin with `!`, everything else is covered.
- **P4.** None covers everything, and an empty list nothing.
- **P5.** A pattern is relative to the workspace that it is given to, also to one that `at` made, and never leads out of it.
- **P6.** Two calls overlap if there could be a file that both cover. When in doubt, they overlap.

## What a view shows

- **S1.** A view shows the files of its commit that `sees` or `writes` covers, each judged by itself, so a `!` in one takes nothing from the other. Nothing else is there, neither its content nor its name. The folders on the way to what is shown are there too.
- **S2.** An agent's call that says what it `sees` has to say what it `writes`, because what it may write it also sees. For a check, a judge and `ws.run`, saying nothing means that they write nothing (A5).
- **S3.** An agent in a loop is also shown what the loop's own checks may write, so that it finds their evidence. The `writes` of each check is judged by itself, as in S1.
- **S4.** Two views never see each other's changes, processes, ports, temporary files or variables. They meet only in commits. Where views share a machine, it belongs to one item, so a box refuses only the calls to Linux by which two views could meet: the keys of root (`keyctl`, `add_key`, `request_key`), the log of the kernel (`syslog`), and sockets of the family `AF_VSOCK`. Programs of 32 bits can still make such a socket with `socketcall`, which cannot be refused for one family alone.
- **S5.** Everything outside `/workspace` is the view's own too, and stays until the view is closed: what a command installs in `/usr`, writes to `/tmp` or keeps in `/memory`.
- **S6.** Folders passed as `reading` are at `/reading/<name>`. What a view changes there reaches nobody.
- **S7.** All commands of one reply see each other's processes and ports, and a second command can stop the first.
- **S8.** With a workspace that `at` made, `/workspace` is that folder, and nothing around it is there.
- **S9.** A link is shown if a pattern covers it, also when what it leads to is not shown.
- **S10.** Once the machine is ready, nothing on it changes that a view can see, except through the view itself.

## What becomes of a reply

When a reply ends, `View.commit` ends the box in which it ran (W10), and sorts what changed.

- **W1.** What `writes` covers is in the commit as the reply left it: changed, added, or gone. Only what is in a folder whose path has more than about 3,700 bytes is left out, and `left_out` names the folder.
- **W2.** A file outside `writes` that was changed or removed is put back, and `put_back` names it. One that ends as it began, with the same content and mode, is not named.
- **W3.** A file outside `writes` that is new stays in this view for its next replies. It never gets into a commit, and after each reply `left_out` names all that is there. New means that the view did not show it. If the commit has a hidden file of that name, nothing tells the agent, and the hidden file stays as it is.
- **W4.** If a file that `writes` covers and one that it does not cover cannot both be there, because one is where the other needs a folder, the one outside `writes` stays as the commit has it. The other is not in the commit, and `left_out` names it.
- **W5.** Links are kept as links, wherever they lead. Pipes, sockets and devices never get into a commit, and `left_out` names them.
- **W6.** Of a file's mode, only whether its owner can execute it is kept, and not who the owner is. The time of its last change is kept too, for programs like `make`, but a file that differs only in that has not changed. Two names of one file (hard links) become two files, so in a new view no change of one name changes another. An empty folder may come and go, so nothing may depend on one.
- **W7.** A reply that changed nothing, or in which no command ran, makes no new commit.
- **W8.** The next reply finds the commit that the view moved to, what W3 left there, and its own system as it left it. If both have a file that the view shows, or if one has a file where the other needs a folder, the commit's counts. A file that the view then shows otherwise than the reply left it, also one that was put back or written again as it was, has the time of the move there, as after a checkout with Git, so that a build in the view notices it.
- **W9.** A key that minicomb knows never gets into a commit, on no way. In a content, and in what a link leads to, it is replaced, as it is in the record, and the next reply finds the replaced text. No file gets another name. So one whose name holds a key, or the name of a folder on the way to it, stays in the view as in W3, and `left_out` names it without the key. If the pipeline's own code gives a file or the folder of a view such a name, or brings a file with one, that raises `FileProblem`.
- **W10.** The commands of a reply run in one box. `commit` and `close` end it with every process in it, however that was started, and touch nothing outside it. A command that takes too long or is cancelled ends the box too, so everything else of that reply ends with it, and no other command of the reply that was still running counts as a success. The files stay, and the next command starts a new box.

## Who may write what

- **A1.** An agent, a command and a step may write what their `writes` covers. None means everything in the workspace that they were given.
- **A2.** From a step, only what its `writes` covers lands. The rest is its scratch: calls inside the step may use it, and it ends with the step. If a file of the outer line was changed or removed that way, the run says so.
- **A3.** When the pipeline's own code changes or removes a file that was there when its step began, and that the step does not write, that is a mistake in the pipeline, and it raises at once.
- **A4.** A check may change whatever it likes in its private copy. Only what its `writes` covers is kept. If it says what it `sees`, it starts from a commit that holds only that and what it may write, so whatever it runs or asks sees no more. To ask, by a name, a pattern or a folder, only for files that are there and that it does not say it sees or writes is a mistake in the pipeline, and it raises. If no such file is there, it finds nothing, as anywhere else. A check inside another sees no more than that one.
- **A5.** Without `writes`, an agent and a step may write everything, and a check, a judge and `ws.run` nothing.
- **A6.** When a step ends or an agent's reply ends, each plain name in its `writes` has to exist: a file, or a folder with at least one file. For an agent, a missing one is a problem that it is told. A link counts if what it leads to is still there after landing. A pattern with `*` may match nothing. For a command and a check, nothing has to exist, and neither in a session, because only the pipeline knows when that is finished.
- **A7.** Each plain name in the `sees` of an agent has to exist when the call starts, and each folder of its `reading` has to hold at least one file. In a rubric, a pattern that covers nothing is a problem, and the judge is not asked.

## Commits, lines and landing

- **C1.** A commit never changes, whatever a view does with its files, or anybody with the files on this computer that it came from or was fetched to. Any commit of an item can be opened again while the item runs, also those of calls that were rejected.
- **C2.** An ID is random, and the program chooses it before the commit is made. Only that of a folder to read is made from how the folder looks, so that a run takes it in once. The same ID never means two things, also not after a machine was lost.
- **C3.** Two commits with the same names, contents, links and executable files have the same digest, however they came about.
- **C4.** Landing puts exactly the files that differ between the base of a line and its end, and that may land (A2), on top of the outer line. All other files stay as others left them, also those in the same folder.
- **C5.** If one of these files is different in the outer line than in both the base and the end, or if it would be where another one needs a folder, landing raises and changes nothing.
- **C6.** Reading where a line stands, changing or landing on it, and moving its end are one operation. On one line, these happen one after the other.
- **C7.** A call starts from where the line stands when it begins to run. So calls started in one `gather` or `TaskGroup` start from the same commit.
- **C8.** Calls that run at the same time on one line may not overlap in what they write, and for a loop this includes what its checks write. The second one raises `WorkspaceBusy` before it does anything. A call that writes nothing never disturbs another. The checks of one group may overlap, and then C5 decides.
- **C9.** What a loop's checks wrote lands with the loop.
- **C10.** What the pipeline's own code writes may be collected, and becomes a commit before anybody else could notice that it is not one yet.
- **C11.** On one machine, neither a commit nor a view copies a file that did not change, so a large folder or a long history does not make them slow.

## Saved calls

- **R1.** The key of a saved call is its name, its arguments, the folder that `at` gave, and the names and contents of the files that it can see. For a loop, this includes what its checks and rubrics see, and for `verify` it is that alone. A check that does not say what it `sees` sees everything. Each list of patterns has a digest of its own (S1). A version among the arguments counts by its content.
- **R2.** Reusing a call lands what it changed, as when it ended.
- **R3.** A saved call counts only if the commits that it needs are in the history: its end, if it changed something, and every version in its value or its `Reject`.
- **R4.** A loop keeps the commit of each of its replies. If it was cut off, or if its end is not in the history, it goes on from the newest one that is.
- **R5.** `ws.run` is saved if it ended with exit code 0. Otherwise it runs again with its step, like the pipeline's own code. A step in which nothing but such commands ran is still saved as one call.
- **R6.** Which step a call is in belongs to its key: the name, the folder and the arguments of each step around it, but neither their source nor the files that they see. So an edit of a step keeps what is saved in it, and with other arguments it is made again. A step that is saved whole, but has saved commands in it, is reused only by the step with the same number. Equal calls in one step, and equal steps, are numbered in the order in which they start, and the number belongs to the key too. So no two calls of an item have the same key, whatever is saved of them.

## Sessions with agents

The view of an agent has a name, and a memo: the replies of its session, each with its number, a hash of what it answers, the commits where it began and ended, and its text. Both are in the view, so a save has the files, the session and the replies of one moment. There is one way for all agents, and no code knows whether a loop, a step, a rubric or a check opened the session.

- **V1.** The name is made from the key of the nearest saved call around the session (R6), the agent's harness, model, options and sandbox, the first message, whether it is a loop or an open session, and all that decides what its view shows: the files that the agent could see then, and the patterns, also those of the evidence. The agent's variables and all keys of the run belong to it too, because only the keys of now are replaced in what comes from a view, and an agent can know any of them. In a check, how many replies the loop had by then belongs to it too. Equal ones in one call are numbered in the order in which their first messages were sent, also when the earlier ones are over. The name depends on neither the ID of the item nor its folder.
- **V2.** A machine made from a save keeps the views that have a memo and whose commits the save has. A view that is opened with the name of one of them is that one.
- **V3.** A reply from the memo counts if the same one begins again: with the same number, answering the same, and with the same files. What the checks wrote may differ. What a reply of a loop answers is the whole report of the checks. If it was finished, its change lands again. If not, its change so far is put on the files as they are now, with the new evidence, and the agent goes on, in a loop also when the checks say something else now. Any other reply begins with the files as they are now, in the same session, and everything in the memo from that number on is dropped.
- **V4.** A loop goes on after its last reply in the record (R4). So it begins with the next number, also if the save has not seen that reply.
- **V5.** A session that a stop or a passing error ends is left as it is, for a later start. What counts is the error that ended its `async with`, its loop or its step, and not one that the pipeline caught before. After its end, `close`, a `Reject` or a lasting error, its view is closed, so nobody goes on in a session that is over or will never work. Both ask for a save. So does each reply, also one that changed no file.
- **V6.** `--redo` gives all sessions of an item new names, and so does `--rejected` if the item was rejected.

## When something breaks

- **F1.** After a crash, a kill or a lost machine, every commit is either there as a whole or not there. A save holds every commit that the machine had finished and this computer knew when it began, each with those that it came from, and no other. With `volume`, Docker's save is the disk of the machine itself, as it was at the last moment. So a view with a name notes a reply only after the commits that the reply needs are safe on that disk, and the next start takes them from there if this computer has not heard of them.
- **F2.** After a commit, a save starts in the background as soon as the machine is quiet for two seconds, but not before nine times as long as the last save took, so that saves take at most a tenth of the time. After two minutes it starts in any case. While a command runs in the view of an agent, a save is also asked for when that last happened five minutes ago. There is one at a time, and another follows if one was asked for since it began, also when it failed. One that fails is told, and so is it when the last one of an item takes longer than two minutes, unless the one before has all that was asked for. After a loss, no save begins. An older save is deleted only after the ID of the newer one is in the record, and so are contents on this computer that the newer one has.
- **F3.** A machine that is lost is not repaired. The item starts again from the top on a new machine, made from the last save, and reuses the saved calls and the open sessions (V2), as when a run is resumed. One that ends before it is ready is only replaced by another one. A machine whose disk is full counts as lost, and the event and the error say so, with the size of the disk and the largest file or folder on it.
- **F4.** From the moment when a machine is lost, nothing on it gives a result or an error that the pipeline could catch. The item starts nothing new, trials and other work that is not on the machine may finish and are saved, and then the item's task is cancelled and its history closed, without waiting in between, because a call that is carried to its end ignores the first. Until then, a call on the machine waits. After the loss, nothing counts as the item's result.
- **F5.** After a lost machine, an item fails instead of starting again if its last three starts in this run found no more finished calls and replies to reuse, one after the other. The replies that a session was found with count too.
- **F6.** Asking for an operation again with the same ID gives the same answer and does it once.
- **F7.** Contents that were made on this computer stay in the record at least until a save holds them.
- **F8.** When the output and the record of an item are here, it is done, whatever becomes of its last save.
- **F9.** If the settings of the machine changed since the save, the history moves to a machine with the new ones. The record names every machine that is not yet stopped, so that none is forgotten. Who only reads a save, as `minicomb fetch` does, changes nothing in it, because with `volume` the machine that made it may still work there.

## What the interface never assumes

These keep other places for views possible. Only two are built: one machine for an item, and a sandbox for each view.

- **N1.** Two views may be on different machines.
- **N2.** A file is never close by: every call on the workspace is awaited, and nobody gets a path on a machine.
- **N3.** How a commit is stored is known only to the implementation.
- **N4.** A commit can come from somewhere else, with its ID, and land in the same way.

## Before you change the store

These hold for `store.py`, `home.py`, `line.py`, `copies.py`, `layers.py` and `on_machine.py`. A mistake in one of them costs or mixes files, and random tests seldom find it, so read your change once for each.

- **Nothing that can still be written shares its file with a kept content.** That includes a loop device in a privileged view, a file that somebody gave to `copy`, and on a Mac another name for the same file.
- **A content is found by its hash alone.** So two contents that a view shows differently need different hashes, like a link and a file with the same text.
- **Whatever names something comes after it.** A commit is written after its contents, a save names it only if its parent is there too, and nothing is deleted before the record names what replaces it.
- **Anything can be cut off after any line, and is then asked for again.** So a question to the machine writes down what it is going to do before it does it, and its answer is kept.
- **A reply is compared with what its view showed it**, which is not always the commit that the view has moved to.
- **What is not certain counts as the worse case.** A machine whose settings nobody knows is replaced, and a file that may be new to a build has a new time.

Then let the [live test](testing.md#live-tests) `test_history.py` do random work on real machines, on several and for ten minutes each, while helpers and machines are killed. `MINICOMB_SEED` gives it other work each time.
