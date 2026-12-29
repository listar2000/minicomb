"""The venue of a task: the program's container beside Floci, an AWS emulator, each a Compose service.

When the program uses an engine, such as Postgres, a third service is a private Docker daemon with the engines' images.
"""

from pathlib import Path

FLOCI = "floci/floci:2.2.0"
DAEMON = "docker:27.5.1-dind"
CRANE = (
    "https://github.com/google/go-containerregistry/releases/download/v0.20.2/go-containerregistry_Linux_x86_64.tar.gz"
)
ENGINES = {
    "postgres": ("FLOCI_SERVICES_RDS_DEFAULT_POSTGRES_IMAGE", "postgres:16.3-alpine"),
    "mysql": ("FLOCI_SERVICES_RDS_DEFAULT_MYSQL_IMAGE", "mysql:8.0.35"),
    "valkey": ("FLOCI_SERVICES_ELASTICACHE_DEFAULT_IMAGE", "valkey/valkey:7.2.5"),
    "kafka": ("FLOCI_SERVICES_MSK_DEFAULT_IMAGE", "redpandadata/redpanda:v24.2.18"),
    "opensearch": ("FLOCI_SERVICES_OPENSEARCH_DEFAULT_IMAGE", "opensearchproject/opensearch:2.11.1"),
}
"""For each engine, Floci's variable for its image, and the image."""

_HELPER = (Path(__file__).parent / "runtime/task/floci_venue.py").read_text()

_FLOCI_ENV = """\
      FLOCI_SERVICES_ECS_ENABLED: "false"
      FLOCI_SERVICES_EC2_ENABLED: "false"
      FLOCI_SERVICES_EKS_ENABLED: "false"
"""

_WITHOUT_ENGINES = f"""\
# The Floci venue: main is the program's container; Floci answers the AWS APIs at http://engines:4566.
services:
  main:
    cap_add: [NET_ADMIN]
    depends_on: [engines]
  engines:
    image: {FLOCI}
    environment:
{_FLOCI_ENV}"""

_WITH_ENGINES = f"""\
# The Floci venue with engines: main is the program's container; engines is a private Docker daemon on its own
# loopback, holding the engine images it loads at start; Floci runs in its network namespace and starts each engine there.
services:
  main:
    cap_add: [NET_ADMIN]
    depends_on: [floci]
  engines:
    build: ./engines
    privileged: true
  floci:
    image: {FLOCI}
    network_mode: "service:engines"
    environment:
      FLOCI_DOCKER_DOCKER_HOST: tcp://127.0.0.1:2375
%(pins)s{_FLOCI_ENV}    depends_on: [engines]
"""

_DAEMON = f"""\
# The engines' private Docker daemon, holding every engine image the task uses so trials need no registry.
FROM {DAEMON}
RUN wget -qO- {CRANE} | tar -xz -C /usr/local/bin crane && mkdir -p /engine-images \\
    && %(pulls)s \\
    && rm /usr/local/bin/crane
COPY start-engines.sh /usr/local/bin/start-engines.sh
RUN chmod 755 /usr/local/bin/start-engines.sh
ENTRYPOINT ["/usr/local/bin/start-engines.sh"]
"""

_START = """\
#!/bin/sh
# Load the engine images fetched at build time before Floci can reach the daemon, so it never tries to pull one.
sysctl -qw net.ipv4.ip_forward=1
flags="--tls=false --iptables=false --bip=10.89.0.1/24 --default-address-pool=base=10.89.0.0/16,size=24"
dockerd --host=unix:///var/run/docker.sock $flags &
until docker info >/dev/null 2>&1; do sleep 1; done
for image in /engine-images/*.tar; do docker load -i "$image" >/dev/null; done
kill "$!" && wait "$!"
exec dockerd --host=unix:///var/run/docker.sock --host=tcp://127.0.0.1:2375 $flags
"""


def engine_problem(declared: object) -> str | None:
    """What is wrong with `engines` in preparation.json, which an agent wrote."""
    if not declared or (isinstance(declared, list) and all(name in ENGINES for name in map(str, declared))):
        return None
    return f"preparation.json: `engines` has to be a list with names from {', '.join(ENGINES)}, not {declared}"


def files(engines: list[str]) -> dict[str, str]:
    """What the venue adds to a folder with a Dockerfile for `main`."""
    used = [name for name in ENGINES if name in engines]
    if not used:
        return {"docker-compose.yaml": _WITHOUT_ENGINES, "floci_venue.py": _HELPER}
    pins = "".join(f"      {variable}: {image}\n" for variable, image in map(ENGINES.__getitem__, used))
    pull = "crane pull --platform linux/amd64 {} /engine-images/{}.tar"
    pulls = " \\\n    && ".join(pull.format(ENGINES[name][1], name) for name in used)
    return {
        "docker-compose.yaml": _WITH_ENGINES % {"pins": pins},
        "floci_venue.py": _HELPER,
        "engines/Dockerfile": _DAEMON % {"pulls": pulls},
        "engines/start-engines.sh": _START,
    }


def machine(engines: list[str]) -> dict[str, int]:
    return {"cpus": 4, "memory_mb": 8192} if engines else {"cpus": 2, "memory_mb": 4096}
