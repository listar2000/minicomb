# API reference

<!-- scripts/api_pages.py makes this page from the docstrings in src/minicomb. Change them, not the page. -->

Every public call of minicomb, with what it takes, what it costs and when it raises an error. To learn how the calls work together, read [Pipelines](../write/pipelines.md). `minicomb api` shows the same in a terminal, and `minicomb api copy` shows one call.

## Writing a pipeline

| Name | What it is for |
| --- | --- |
| [`Workspace`](pipelines.md#class-workspace) | An item's folder. |
| [`ws.read(name)`](pipelines.md#wsread) | The file as UTF-8 text. |
| [`ws.read_bytes(name)`](pipelines.md#wsread_bytes) | The content of the file, which comes here as with `read`. |
| [`ws.json(name)`](pipelines.md#wsjson) | The file as JSON. |
| [`ws.write(name, content)`](pipelines.md#wswrite) | Write a file, making its folders. |
| [`ws.write_json(name, value)`](pipelines.md#wswrite_json) | Write a value as `json` reads it, with `write`. |
| [`ws.files(*patterns)`](pipelines.md#wsfiles) | The names of the files and links that any pattern covers, or of all, sorted. |
| [`ws.exists(pattern)`](pipelines.md#wsexists) | Whether there is any such file. |
| [`ws.hashes(*patterns)`](pipelines.md#wshashes) | The SHA-256 of each file `files` lists. |
| [`ws.copy(source, ...)`](pipelines.md#wscopy) | Make `to` equal a file or a folder. |
| [`ws.remove(pattern)`](pipelines.md#wsremove) | Remove the files that the pattern covers. |
| [`ws.run(command, ...)`](pipelines.md#wsrun) | Run `command` in bash, in a private copy of the folder as it is now, which is `/workspace`. |
| [`ws.fetch(*patterns)`](pipelines.md#wsfetch) | A folder on this computer with a copy of all files, or of those that any pattern covers, for Python that needs one. |
| [`ws.at(folder)`](pipelines.md#wsat) | The workspace that starts at `folder`, which need not be there yet. |
| [`ws.fork()`](pipelines.md#wsfork) | A workspace of its own that starts with the files as they are now. |
| [`ws.version`](pipelines.md#wsversion) | The workspace as it is now. |
| [`@step`](pipelines.md#step) | Turn an async function into a `Step`. |
| [`Agent(name)`](pipelines.md#class-agent) | A model that works in a sandbox. |
| [`agent.work(ws, prompt, ...)`](pipelines.md#agentwork) | Have the agent work on the files of `ws` until the checks pass. |
| [`agent.session(ws, ...)`](pipelines.md#agentsession) | Open a session. |
| [`LLM(name)`](pipelines.md#class-llm) | A model called without a sandbox. |
| [`llm.ask(message, ...)`](pipelines.md#llmask) | One message and its reply, as `session.say` gives it. |
| [`llm.session()`](pipelines.md#llmsession) | Open a session, in which the LLM remembers what was said. |
| [`Decider(name)`](pipelines.md#class-decider) | A decision model, which answers fixed questions about a text and writes nothing. |
| [`decider.ask(about, questions)`](pipelines.md#deciderask) | Ask all questions about a text, or about JSON, in one request. |
| [`@check`](pipelines.md#check) | Turn a function into a `Check`. |
| [`verify(ws, checks)`](pipelines.md#verify) | Run checks once, outside a loop, and report. |
| [`Rubric(judge, criteria, ...)`](pipelines.md#class-rubric) | Named criteria judged by an agent or an LLM. |
| [`rubric.sees`](pipelines.md#rubricsees) | The patterns for the only files that the judge gets. |
| [`rubric.at(folder)`](pipelines.md#rubricat) | The same rubric for a subfolder. |
| [`Answer`](pipelines.md#class-answer) | What a decider answers to one question. |
| [`answer.yes`](pipelines.md#answeryes) | For a `YesNo`: how likely a yes is, from 0 to 1. |
| [`answer.choice`](pipelines.md#answerchoice) | For a `Choice`: the name of the most likely option. |
| [`answer.score`](pipelines.md#answerscore) | For a `Score`: from 0 for the first level to 1 for the second, and so on. |
| [`Check`](pipelines.md#class-check) | A check made from a function by `check`. |
| [`check.at(folder)`](pipelines.md#checkat) | The same check for a subfolder, as in `until=[valid.at("task")]`. |
| [`check.bind(**arguments)`](pipelines.md#checkbind) | The same check with some of the function's keyword arguments set. |
| [`CheckResult(name, passed, ...)`](pipelines.md#class-checkresult) | What one check found. |
| [`Choice(question, options)`](pipelines.md#class-choice) | A question with a fixed set of answers, of which one is right. |
| [`FileProblem(reason, ...)`](pipelines.md#class-fileproblem) | A workspace file is missing or unreadable, a Dockerfile in it does not build, or a sandbox lacks a folder to download. |
| [`Job`](pipelines.md#class-job) | One call of a service, for the class that does the work. |
| [`job.model(agent)`](pipelines.md#jobmodel) | What an agent's table says, and the address and key of its model, for a program that runs the agent. |
| [`job.spent(*usages, ...)`](pipelines.md#jobspent) | Say what the service spent, such as `job.spent(Usage(cost_usd=0.02))`. |
| [`job.tell(line)`](pipelines.md#jobtell) | Show a line about how it goes, in place of the last one. |
| [`job.retrying(part)`](pipelines.md#jobretrying) | Repeat only this part after a `TransientError`, and not what was done and paid for before it. |
| [`json_matches(name, schema)`](pipelines.md#json_matches) | A check that a file is JSON that matches a JSON Schema, with one problem for each mismatch. |
| [`MinicombError(text)`](pipelines.md#class-minicomberror) | The base of every error minicomb raises. |
| [`open_sandbox(...)`](pipelines.md#open_sandbox) | Create a clean sandbox, without the item's files, and stop it at the end of the block, whatever happens in it. |
| [`Ran(exit_code, stdout, stderr, ...)`](pipelines.md#class-ran) | How a command of `Workspace.run` ended, and what became of the files. |
| [`Reject(reason, ...)`](pipelines.md#class-reject) | Give this item up: its content is not good enough. |
| [`Report`](pipelines.md#class-report) | The results of a list of checks, in order. |
| [`report.passed`](pipelines.md#reportpassed) | Whether every check ran and passed. |
| [`report.problems`](pipelines.md#reportproblems) | All problems that the checks found, in order. |
| [`report.as_json()`](pipelines.md#reportas_json) | The report as a JSON value: `passed`, and `results` with each check's fields. |
| [`report.require()`](pipelines.md#reportrequire) | Raise `Reject` with the problems unless the report passed. |
| [`Score(question, levels)`](pipelines.md#class-score) | A question about how much or how well, on a scale of your own. |
| [`Service`](pipelines.md#class-service) | Work that a pipeline has done outside its sandboxes, on a copy of some files. |
| [`Service.check()`](pipelines.md#servicecheck) | Raise `SettingsError` for `options` and `env` that cannot work. |
| [`Service.check_agent(agent, provider)`](pipelines.md#servicecheck_agent) | Raise `SettingsError` for an agent that this service cannot run. |
| [`Service.run(job, *args, **kwargs)`](pipelines.md#servicerun) | Do the work, with any arguments and any result that a saved call can have. |
| [`Session`](pipelines.md#class-session) | A session that you drive yourself. |
| [`session.say(message, ...)`](pipelines.md#sessionsay) | Send a message and return the reply's text. |
| [`session.close()`](pipelines.md#sessionclose) | End the session before its step does. |
| [`SettingsError(text)`](pipelines.md#class-settingserror) | The settings, the pipeline reference or the command line is wrong. |
| [`Step`](pipelines.md#class-step) | An async function over a workspace. |
| [`TransientError(text)`](pipelines.md#class-transienterror) | Something outside the pipeline failed and may work if tried again, such as an overloaded endpoint. |
| [`Version`](pipelines.md#class-version) | The files of a workspace at one moment, or a folder that a service made. |
| [`version.read(name)`](pipelines.md#versionread) | As `ws.read`. |
| [`version.read_bytes(name)`](pipelines.md#versionread_bytes) | As `ws.read_bytes`. |
| [`version.json(name)`](pipelines.md#versionjson) | As `ws.json`. |
| [`version.files(*patterns)`](pipelines.md#versionfiles) | As `ws.files`. |
| [`version.exists(pattern)`](pipelines.md#versionexists) | As `ws.exists`. |
| [`version.hashes(*patterns)`](pipelines.md#versionhashes) | As `ws.hashes`. |
| [`version.fetch(*patterns)`](pipelines.md#versionfetch) | As `ws.fetch`. |
| [`version.at(folder)`](pipelines.md#versionat) | This version, seen from a subfolder, as with `ws.at`. |
| [`version.fork()`](pipelines.md#versionfork) | A workspace that starts with these files. |
| [`Work`](pipelines.md#class-work) | How a loop ended when it passed. |
| [`WorkspaceBusy(text)`](pipelines.md#class-workspacebusy) | Two calls that run at the same time may change the same file, or did. |
| [`YesNo(question, ...)`](pipelines.md#class-yesno) | A question that is answered with yes or no, such as "Can a script solve it?". |

## Harbor tasks

| Name | What it is for |
| --- | --- |
| [`solve(files, solver, times=...)`](harbor.md#solve) | Have a solver try a Harbor task, and get its `Trials`. |
| [`noop_fails`](harbor.md#noop_fails) | A solution that does nothing earns less than the full reward, and the tests do grade it. |
| [`oracle_passes`](harbor.md#oracle_passes) | The task's own solution earns the full reward. |
| [`solution_fails(name, ...)`](harbor.md#solution_fails) | As `noop_fails`, for a wrong solution you wrote. |
| [`Trial`](harbor.md#class-trial) | One graded try at a Harbor task. |
| [`trial.valid`](harbor.md#trialvalid) | Whether it has a reward. |
| [`trial.passed`](harbor.md#trialpassed) | Whether it got the full reward, which is at least 1. |
| [`Trials`](harbor.md#class-trials) | A solver's trials at one task. |
| [`trials.valid`](harbor.md#trialsvalid) | How many trials have a reward. |
| [`trials.passes`](harbor.md#trialspasses) | How many trials got the full reward. |
| [`trials.pass_rate`](harbor.md#trialspass_rate) | The share of valid trials that passed. |
| [`valid`](harbor.md#valid) | The files of a task are there, no link leads out of it, and `task.toml` parses. |

## Components

| Name | What it is for |
| --- | --- |
| [`CAUSES`](components.md#causes) | What the default causes `work` and `task` mean in `explain_failures`. |
| [`explain_failures(ws, trials, judge, ...)`](components.md#explain_failures) | Ask `judge` to explain the failed trials from `solve`. |
| [`hard_but_fair(now)`](components.md#hard_but_fair) | Some valid trials passed and some failed. |
| [`harden(ws, solver, revise, ...)`](components.md#harden) | Try a task and revise it until `until(now)` holds. |
| [`name_task(ws, title, ...)`](components.md#name_task) | Return a folder name for the finished task in `task`. |
| [`pack(ws, template, task, ...)`](components.md#pack) | Replace `task` in the workspace with the folder `template` on this computer. |
| [`prompts(folder)`](components.md#prompts) | Return a prompt reader that a step can take as an argument. |
| [`proven(...)`](components.md#proven) | Return checks for the task in `task`. |
| [`QUESTION`](components.md#question) | What `explain_failures` asks if you give it no `question`. |
| [`Round`](components.md#class-round) | One round of `harden`, numbered from 1 to `of`. |
| [`round.is_last`](components.md#roundis_last) | Whether no other round follows, whatever `until` says. |
| [`what_was_wrong(now)`](components.md#what_was_wrong) | Tell the author what to repair, or how to change the difficulty if the task needs no repair. |

## Writing a plug-in

| Name | What it is for |
| --- | --- |
| [`Sandbox`](plugins.md#class-sandbox) | One running sandbox. |
| [`Sandbox.exec(command, ...)`](plugins.md#sandboxexec) | Run `command` in bash and wait for it. |
| [`Sandbox.upload(source, target)`](plugins.md#sandboxupload) | Make the sandbox folder `target` equal the local folder `source`, removing files `source` lacks. |
| [`Sandbox.download(source, target)`](plugins.md#sandboxdownload) | Make the local folder `target` equal the sandbox folder `source`. |
| [`Sandbox.save(folder, keep_s)`](plugins.md#sandboxsave) | Keep a copy of a folder at the provider for this long, and return what `SandboxSpec.saved` takes. |
| [`Sandbox.stop()`](plugins.md#sandboxstop) | Remove the sandbox. |
| [`SandboxProvider`](plugins.md#class-sandboxprovider) | A platform that creates sandboxes, such as Docker or Modal. |
| [`SandboxProvider.create(spec)`](plugins.md#sandboxprovidercreate) | Start a sandbox. |
| [`SandboxProvider.stop(id)`](plugins.md#sandboxproviderstop) | Remove the sandbox with this ID, which an earlier run may have left. |
| [`SandboxProvider.forget(saved)`](plugins.md#sandboxproviderforget) | Delete a save. |
| [`Completion(text, ...)`](plugins.md#class-completion) | What an endpoint answers. |
| [`CompletionRequest(model, messages, ...)`](plugins.md#class-completionrequest) | What an endpoint is asked: the messages of a session, of which the last one wants a reply. |
| [`cost_in(answer)`](plugins.md#cost_in) | What a service says that an answer of a model cost, or None. |
| [`DecisionEndpoint`](plugins.md#class-decisionendpoint) | A service with decision models. |
| [`DecisionEndpoint.decide(request)`](plugins.md#decisionendpointdecide) | Answer all questions of one request. |
| [`DecisionRequest(model, about, questions, ...)`](plugins.md#class-decisionrequest) | What an endpoint is asked for a decider. |
| [`Decisions(answers, ...)`](plugins.md#class-decisions) | What an endpoint answers for a decider. |
| [`Endpoint`](plugins.md#class-endpoint) | A service that answers completion requests, such as Vercel AI Gateway. |
| [`Endpoint.complete(request, ...)`](plugins.md#endpointcomplete) | Answer one request, passing text to `on_text` as it arrives. |
| [`ExecResult(exit_code, stdout, stderr)`](plugins.md#class-execresult) | How a command ended. |
| [`Harness`](plugins.md#class-harness) | A program that lets a model work inside a sandbox, such as Claude Code. |
| [`Harness.read(output)`](plugins.md#harnessread) | Turn what `run` prints into events, usually as an async generator. |
| [`MEMORY`](plugins.md#memory) | Where an agent's sandbox holds what the harness has to know in the next reply of the session. |
| [`Message(role, text)`](plugins.md#class-message) | One message of a session. |
| [`READING`](plugins.md#reading) | Where an agent's sandbox holds the folders passed as `reading`, one folder for each name. |
| [`ReplyEvent(kind, ...)`](plugins.md#class-replyevent) | What happened in an agent's reply. |
| [`SandboxEnded(text)`](plugins.md#class-sandboxended) | A sandbox has ended. |
| [`SandboxSpec(...)`](plugins.md#class-sandboxspec) | The sandbox to create. |
| [`SaveGone(text)`](plugins.md#class-savegone) | There is no such save of a sandbox any more. |
| [`ShellSandbox`](plugins.md#class-shellsandbox) | `exec`, `upload` and `download` of a `Sandbox`, for a class that has `run`. |
| [`ShellSandbox.run(script, given, receive, ...)`](plugins.md#shellsandboxrun) | Run `script` in bash with this argument, and with all of the file `given` as its input. |
| [`ShellSandbox.exec(command, ...)`](plugins.md#shellsandboxexec) | As `Sandbox.exec`, with `run`. |
| [`ShellSandbox.upload(source, target)`](plugins.md#shellsandboxupload) | As `Sandbox.upload`, with `run` and `tar`. |
| [`ShellSandbox.download(source, target)`](plugins.md#shellsandboxdownload) | As `Sandbox.download`, with `run` and `tar`. |
| [`Usage(...)`](plugins.md#class-usage) | What a reply, a completion or a trial spent. |
| [`WORKSPACE`](plugins.md#workspace) | Where an agent's sandbox holds the workspace. |
