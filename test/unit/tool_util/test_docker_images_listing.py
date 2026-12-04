import subprocess

import pytest

from galaxy.tool_util.deps.container_resolvers import (
    mulled,
    ResolutionCache,
)
from galaxy.tool_util.deps.docker_util import parse_docker_images_output

DOCKER_IMAGES_OUTPUT = """<none>:<none>
localhost/probe-img:latest
quay.io/biocontainers/samtools:1.21--h50ea8bc_0
quay.io/biocontainers/samtools:1.21--h50ea8bc_0
quay.io/biocontainers/mulled-v2-abc123:1.2.3--pyhdfd78af_0
"""


@pytest.mark.parametrize(
    "output, expected",
    [
        ("", []),
        ("\n\n", []),
        ("  \n\t\n", []),
        ("<none>:<none>\n", []),
        (
            DOCKER_IMAGES_OUTPUT,
            [
                "localhost/probe-img:latest",
                "quay.io/biocontainers/samtools:1.21--h50ea8bc_0",
                "quay.io/biocontainers/mulled-v2-abc123:1.2.3--pyhdfd78af_0",
            ],
        ),
    ],
)
def test_parse_docker_images_output(output, expected):
    assert parse_docker_images_output(output) == expected


def test_list_docker_cached_mulled_images_uses_template_format(monkeypatch):
    seen_commands = []

    def check_output(command):
        seen_commands.append(command)
        return DOCKER_IMAGES_OUTPUT

    monkeypatch.setattr(subprocess, "check_output", check_output)

    images = mulled.list_docker_cached_mulled_images(namespace="biocontainers")

    [command] = seen_commands
    assert command[:2] == ["docker", "images"]
    assert command[command.index("--format") + 1] == "{{.Repository}}:{{.Tag}}"
    assert [i.image_identifier for i in images] == [
        "quay.io/biocontainers/samtools:1.21--h50ea8bc_0",
        "quay.io/biocontainers/mulled-v2-abc123:1.2.3--pyhdfd78af_0",
    ]


def test_list_docker_cached_mulled_images_returns_empty_when_command_fails(monkeypatch):
    def check_output(command):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "check_output", check_output)

    assert mulled.list_docker_cached_mulled_images(namespace="biocontainers") == []


def test_list_docker_cached_mulled_images_uses_resolution_cache(monkeypatch):
    calls = []

    def check_output(command):
        calls.append(command)
        return DOCKER_IMAGES_OUTPUT

    monkeypatch.setattr(subprocess, "check_output", check_output)
    cache = ResolutionCache()
    cache["galaxy.tool_util.deps.container_resolvers.mulled:cached_images"] = [
        "quay.io/biocontainers/samtools:1.21--h50ea8bc_0"
    ]

    images = mulled.list_docker_cached_mulled_images(namespace="biocontainers", resolution_cache=cache)

    assert calls == []
    assert [i.image_identifier for i in images] == ["quay.io/biocontainers/samtools:1.21--h50ea8bc_0"]
