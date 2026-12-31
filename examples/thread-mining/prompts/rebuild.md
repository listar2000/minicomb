`thread.md` has a question about a server, and its answers. Rebuild the problem on a new machine, so that others can practise on it. The machine has Ubuntu 24.04, root, and the internet, and is as empty as the one that you work on.

Write three bash scripts:

- `break.sh` makes a machine that has the problem, for the same reason as in the thread. Install what it needs, and make up a small, believable setting: a service, a job, some data. What goes wrong has to go wrong for real. Never print a message that only looks like the error. Leave no comment, name or file on the machine that gives the cause away.
- `check.sh` ends with 0 if the machine works as its owner wants, with 1 if it saw that it does not, and with any other number if it could not find out. It uses the system as the owner would, and looks at what comes out, not at how it was repaired. So it passes after every right repair. It fails after one that only helps until the next time, such as starting a service again by hand: if something went wrong at a start or in a job, the check starts it or runs the job again, in the same circumstances. It says on standard output what it saw.
- `repair.sh` puts the cause right, as the answers in the thread say.

They run as root on a new machine, in the order `break.sh`, `check.sh`, `check.sh`, `repair.sh`, `check.sh`. Both checks before the repair have to end with 1, so a check must not repair anything, and everything else with 0. Each script has ten minutes, gets no input, and none may rely on what another one leaves in the environment.

There is no systemd on the machine, so start a service with its own command. Something that depends on a day or an hour has to work on every day: set the date that the program sees, for example with `faketime`, or call the job yourself.

Try all of it before you finish. You can clean up on your machine and begin again, but only the three scripts are kept.

You need the network of your own machine to go on working. So if a script changes how names are resolved, routes or a firewall, don't run it there. Try its other parts, and finish. It is then run on a new machine, and you hear what went wrong.
