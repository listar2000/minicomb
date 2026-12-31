#!/usr/bin/env bash
# Run tests in a container that is thrown away: scripts/test.sh tests/core/test_loops.py
#
# A test with a `world` makes a machine of the computer that it runs on. As root, it mounts file systems and changes the
# network, so it gets a container for that, with all rights. The container needs Docker with Linux 6.8 or newer, and the
# first run downloads what it is made of. Your files are read-only in it. What follows the command goes to pytest.
set -euo pipefail
cd "$(dirname "$0")/.."

# The image has Python without its compiled files, so each start of it would take 0.3 seconds instead of 0.1.
docker build --quiet --tag tests-of-minicomb - > /dev/null << 'END'
FROM ghcr.io/astral-sh/uv:0.13.6-python3.12-trixie-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends curl e2fsprogs git iproute2 iptables procps
RUN python3 -m compileall -q -j 0 /usr/local/lib/python3.12
END

terminal=()
if [ -t 1 ]; then terminal=(--tty --interactive); fi
# A machine moves all processes of its container into a control group of their own. Pytest has a namespace of processes
# and cannot move those outside of it, so this does it first.
begin='cd /sys/fs/cgroup; if [ -e cgroup.type ]; then mkdir first; echo $$ > first/cgroup.procs; fi; cd - > /dev/null; exec "$@"'
# OverlayFS cannot work on the disk of a container, so the tests have a volume for their files. Without a limit of
# processes, systemd sets one, which can be too small for a view that may have 16,384 and the tests beside it.
exec docker run --rm --privileged --cgroupns private --pids-limit 65536 ${terminal[@]+"${terminal[@]}"} \
    --volume "$PWD:/minicomb:ro" --workdir /minicomb --volume /tmp --volume tests-of-minicomb:/root/.cache \
    --env UV_PROJECT_ENVIRONMENT=/root/.cache/venv \
    --env MINICOMB_THROWAWAY=1 --env MINICOMB_SECONDS --env MINICOMB_SEED --env MINICOMB_BREAKS \
    tests-of-minicomb bash -ec "$begin" bash uv run --locked --all-extras pytest -p no:cacheprovider "$@"
