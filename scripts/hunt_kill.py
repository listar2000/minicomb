import ctypes, os, struct, signal, sys
libc = ctypes.CDLL(None, use_errno=True)
def into(path):
    fd = os.open(path, os.O_DIRECTORY)
    args = struct.pack("11Q", 0x200000000, 0, 0, 0, signal.SIGCHLD, 0, 0, 0, 0, 0, fd)
    pid = libc.syscall(435, args, len(args))
    if pid == 0:
        os._exit(7)
    if pid < 0: return "errno %d" % ctypes.get_errno()
    _, st = os.waitpid(pid, 0); os.close(fd)
    return "killed by %d" % os.WTERMSIG(st) if os.WIFSIGNALED(st) else "exit %d" % os.WEXITSTATUS(st)
g = "/sys/fs/cgroup/tryout"
os.makedirs(g, exist_ok=True)
print("new group:", into(g), into(g))
open(g + "/cgroup.kill", "w").write("1")
print("after cgroup.kill:", into(g), into(g), into(g))
os.rmdir(g); os.makedirs(g)
print("made again:", into(g)); os.rmdir(g)
