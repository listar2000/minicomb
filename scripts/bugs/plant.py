import sys
from pathlib import Path
file = Path("src/minicomb/engine/on_machine.py"); s = file.read_text()
def sub(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a); s = s.replace(a, b)
store = '            _store(f"{VIEWS}/{view}/view.json", now)  # Until here, a second try finds everything as it was.\n'
leave = '            _leave_only(f"{VIEWS}/{view}/workspace/up", now["beside"])  # Else a save would have the rest too.\n'
bug = sys.argv[1]
if bug == "commit": sub(store + leave, leave + store)
if bug == "network": sub("    _end_network(view)  # Of an `open_view` that was broken off.\n", "")
if bug == "shown": sub("    shutil.rmtree(shown, ignore_errors=True)  # Of a try that was cut off.\n", "")
if bug == "layout": sub('    _store(f"{path}/view.json", {**now, "shows": None})  # Until this has come to its end.\n', "")
if bug == "close": sub('            _end_network(view)\n            _discard(f"{VIEWS}/{view}")\n', '            _discard(f"{VIEWS}/{view}")\n            _end_network(view)\n')
if bug == "rename": sub('    os.rename(new, f"{VIEWS}/{view}")\n', '    shutil.copytree(new, f"{VIEWS}/{view}", symlinks=True, copy_function=shutil.move) if False else (os.mkdir(f"{VIEWS}/{view}"), [os.rename(f"{new}/{n}", f"{VIEWS}/{view}/{n}") for n in os.listdir(new)])\n')
if bug == "over": sub('        _run([*CRUN, "delete", "--force", view])\n        _store(f"{VIEWS}/{view}/view.json", {**now, "over": box})\n', '        _store(f"{VIEWS}/{view}/view.json", {**now, "over": box})\n        _run([*CRUN, "delete", "--force", view])\n')
if bug == "discard": sub('    path = f"{WORK}/{name}"\n    _discard(path)\n', '    path = f"{WORK}/{name}"\n')
if bug == "answers": sub('        if id not in now["answers"]:\n', '        if True:\n')
file.write_text(s)
