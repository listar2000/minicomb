"""The `docker` sandbox provider with `volume = true`, for `MINICOMB_LIVE_SANDBOX`."""

from minicomb.plugins.sandboxes.docker import DockerProvider


class Docker(DockerProvider):
    def __init__(self) -> None:
        super().__init__(volume=True)
