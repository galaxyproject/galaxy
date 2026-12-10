"""Utilities for building up Docker commands...

...using common defaults and configuration mechanisms.
"""

import os
import re
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import (
    Any,
    TYPE_CHECKING,
)

if TYPE_CHECKING:
    from .container_volumes import DockerVolume

from galaxy.exceptions import ConfigurationError
from galaxy.util import asbool
from galaxy.util.commands import argv_to_str

DEFAULT_DOCKER_COMMAND = "docker"
DEFAULT_SUDO = False
DEFAULT_SUDO_COMMAND = "sudo"
DEFAULT_HOST = None
DEFAULT_VOLUME_MOUNT_TYPE = "rw"
DEFAULT_WORKING_DIRECTORY = None
DEFAULT_NET = None
DEFAULT_MEMORY = None
DEFAULT_VOLUMES_FROM = None
DEFAULT_AUTO_REMOVE = True
DEFAULT_SET_USER = None if sys.platform == "darwin" else "$UID"
DEFAULT_RUN_EXTRA_ARGUMENTS = None

UID_VARIABLE = "GALAXY_DOCKER_UID"
GID_VARIABLE = "GALAXY_DOCKER_GID"
GROUPS_VARIABLE = "GALAXY_DOCKER_GROUPS"
GROUP_ARGUMENTS_VARIABLE = "GALAXY_DOCKER_GROUP_ARGS"
# ``--user`` value and extra arguments naming whatever ``build_docker_user_setup_command``
# resolved. Both layers that emit these must agree, so keep them here with the builder.
HOST_RESOLVED_USER = f'"${UID_VARIABLE}:${GID_VARIABLE}"'
HOST_RESOLVED_GROUP_ARGUMENTS = f"${GROUP_ARGUMENTS_VARIABLE}"

# Destination parameters (``docker_`` prefixed) shared by the job runner that resolves an
# identity from an OIDC token claim and the container class that consumes it.
USERNAME_FROM_TOKEN_PROP = "username_from_token"
USERNAME_FROM_OIDC_TOKEN_CLAIM_PROP = "username_from_oidc_token_claim"
USERNAME_FROM_OIDC_TOKEN_CLAIM_PARAM = f"docker_{USERNAME_FROM_OIDC_TOKEN_CLAIM_PROP}"

ENV_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class UsernameFromTokenOptions:
    """How an identity resolved from an OIDC token claim is applied to a container."""

    set_user: bool = False
    expose_as_env: str | None = None

    @property
    def enabled(self) -> bool:
        return self.set_user or bool(self.expose_as_env)


def parse_username_from_token_options(config: Any) -> UsernameFromTokenOptions:
    """Validate the part of ``docker_username_from_oidc_token_claim`` the container layer uses.

    Which providers and claims supply the identity is validated in ``galaxy.jobs.oidc_user``,
    which can reach Galaxy's auth machinery.
    """
    if not config:
        return UsernameFromTokenOptions()
    if not isinstance(config, Mapping):
        raise ConfigurationError(f"{USERNAME_FROM_OIDC_TOKEN_CLAIM_PARAM} must be a mapping")
    try:
        set_user = asbool(config.get("set_user", False))
    except ValueError as exc:
        raise ConfigurationError(f"{USERNAME_FROM_OIDC_TOKEN_CLAIM_PARAM} set_user must be a boolean") from exc
    expose_as_env = config.get("expose_as_env")
    if expose_as_env is not None and (
        not isinstance(expose_as_env, str) or not ENV_NAME_PATTERN.fullmatch(expose_as_env)
    ):
        raise ConfigurationError(
            f"{USERNAME_FROM_OIDC_TOKEN_CLAIM_PARAM} expose_as_env must be an environment variable name"
        )
    return UsernameFromTokenOptions(set_user=set_user, expose_as_env=expose_as_env or None)


def build_docker_user_setup_command(username: str, include_groups: bool = False) -> str:
    """Resolve a literal account on the execution host, aborting on invalid identity data."""
    quoted_username = shlex.quote(username)
    commands = []
    for variable, flag, label in (
        (UID_VARIABLE, "-u", "UID"),
        (GID_VARIABLE, "-g", "GID"),
    ):
        commands.append(f"""{variable}=$(id {flag} -- {quoted_username}) || {{
    echo "Failed to resolve Docker user {label} on the execution host" >&2
    exit 1
}}
case "${variable}" in
    ''|*[!0-9]*) echo "Invalid Docker user {label} on the execution host" >&2; exit 1;;
esac""")
    if include_groups:
        commands.append(f"""{GROUPS_VARIABLE}=$(id -G -- {quoted_username}) || {{
    echo "Failed to resolve Docker user groups on the execution host" >&2
    exit 1
}}
case "${GROUPS_VARIABLE}" in
    ''|*[!0-9\\ ]*) echo "Invalid Docker user groups on the execution host" >&2; exit 1;;
esac
{GROUP_ARGUMENTS_VARIABLE}=""
for galaxy_docker_group in ${GROUPS_VARIABLE}; do
    {GROUP_ARGUMENTS_VARIABLE}="${GROUP_ARGUMENTS_VARIABLE} --group-add $galaxy_docker_group"
done
[ -n "${GROUP_ARGUMENTS_VARIABLE}" ] || {{
    echo "Empty Docker user groups on the execution host" >&2
    exit 1
}}""")
    return "\n".join(commands)


def kill_command(container: str, signal: str | None = None, **kwds) -> list[str]:
    args = (["-s", signal] if signal else []) + [container]
    return command_list("kill", args, **kwds)


def logs_command(container: str, **kwds) -> list[str]:
    return command_list("logs", [container], **kwds)


def build_command(image: str, docker_build_path: str, **kwds) -> list[str]:
    if os.path.isfile(docker_build_path):
        docker_build_path = os.path.dirname(os.path.abspath(docker_build_path))
    return command_list("build", ["-t", image, docker_build_path], **kwds)


def build_save_image_command(image: str, destination: str, **kwds) -> list[str]:
    return command_list("save", ["-o", destination, image], **kwds)


def build_pull_command(tag: str, **kwds) -> list[str]:
    return command_list("pull", [tag], **kwds)


def build_docker_cache_command(image: str, **kwds) -> str:
    assert kwds.get("to_str", True)
    inspect_image_command = command_shell("inspect", [image], **kwds)
    pull_image_command = command_shell("pull", [image], **kwds)
    cache_command = f"{inspect_image_command} > /dev/null 2>&1\n[ $? -ne 0 ] && {pull_image_command} > /dev/null 2>&1\n"
    return cache_command


# A Go template understood by Docker, Podman (and other docker-compatible CLIs). Do not use the
# magic value "json" here: Docker emits one JSON object per line, while Podman emits a single
# JSON array whose objects use different keys (Names/RepoTags instead of Repository/Tag).
DOCKER_IMAGES_LIST_FORMAT = "{{.Repository}}:{{.Tag}}"


def build_docker_images_command(truncate=True, format: str | None = None, **kwds) -> str | list[str]:
    args = []
    if not truncate:
        args.append("--no-trunc")
    if format:
        args.extend(["--format", format])
    return command_shell("images", args, **kwds)


def parse_docker_images_output(output: str) -> list[str]:
    """Parse ``docker images`` output produced with ``DOCKER_IMAGES_LIST_FORMAT``.

    Every non-empty output line is one ``repository:tag`` identifier. Order is preserved and
    repeated identifiers (Podman lists an image once per name) are collapsed. Dangling images are
    reported as ``<none>:<none>`` and are dropped here.
    """
    identifiers = []
    for line in output.splitlines():
        line = line.strip()
        if line and not line.startswith("<none>"):
            identifiers.append(line)
    return list(dict.fromkeys(identifiers))


def build_docker_load_command(**kwds) -> str | list[str]:
    return command_shell("load", [])


def build_docker_simple_command(
    command: str,
    docker_cmd: str = DEFAULT_DOCKER_COMMAND,
    sudo: bool = DEFAULT_SUDO,
    sudo_cmd: str = DEFAULT_SUDO_COMMAND,
    container_name: str | None = None,
    **kwd,
) -> str:
    command_parts = _docker_prefix(
        docker_cmd=docker_cmd,
        sudo=sudo,
        sudo_cmd=sudo_cmd,
    )
    command_parts.append(command)
    command_parts.append(container_name or "{CONTAINER_NAME}")
    return " ".join(command_parts)


def build_docker_run_command(
    container_command: str,
    image: str,
    interactive: bool = False,
    terminal: bool = False,
    tag: str | None = None,
    volumes: list["DockerVolume"] | None = None,
    volumes_from: str | None = DEFAULT_VOLUMES_FROM,
    memory: str | None = DEFAULT_MEMORY,
    env_directives: list[str] | None = None,
    working_directory: str | None = DEFAULT_WORKING_DIRECTORY,
    name: str | None = None,
    net: str | None = DEFAULT_NET,
    run_extra_arguments: str | None = DEFAULT_RUN_EXTRA_ARGUMENTS,
    docker_cmd: str = DEFAULT_DOCKER_COMMAND,
    sudo: bool = DEFAULT_SUDO,
    sudo_cmd: str = DEFAULT_SUDO_COMMAND,
    auto_rm: bool = DEFAULT_AUTO_REMOVE,
    set_user: str | None = DEFAULT_SET_USER,
    host: str | None = DEFAULT_HOST,
    guest_ports: bool | str | list[str] = False,
    host_port_cmd: str | None = None,
    container_name: str | None = None,
) -> str:
    env_directives = env_directives or []
    volumes = volumes or []
    command_parts = _docker_prefix(docker_cmd=docker_cmd, sudo=sudo, sudo_cmd=sudo_cmd, host=host)
    command_parts.append("run")
    if interactive:
        command_parts.append("-i")
    if terminal:
        command_parts.append("-t")
    for env_directive in env_directives:
        # e.g. -e "GALAXY_SLOTS=$GALAXY_SLOTS"
        # These are environment variable expansions so we don't quote these.
        command_parts.extend(["-e", env_directive])
    if guest_ports is True:
        # When is True, expose all ports
        command_parts.append("-P")
    elif guest_ports:
        if host_port_cmd:
            host_port_cmd = f"$({host_port_cmd}):"
        else:
            host_port_cmd = ""
        if not isinstance(guest_ports, list):
            guest_ports = [guest_ports]
        for guest_port in guest_ports:
            command_parts.extend(["-p", f"{host_port_cmd}{guest_port}"])
    if container_name:
        command_parts.extend(["--name", container_name])
    for volume in volumes:
        command_parts.extend(["-v", str(volume)])
    if volumes_from:
        command_parts.extend(["--volumes-from", shlex.quote(str(volumes_from))])
    if memory:
        command_parts.extend(["-m", shlex.quote(memory)])
    command_parts.extend(["--cpus", "${GALAXY_SLOTS:-1}"])
    if name:
        command_parts.extend(["--name", shlex.quote(name)])
    if working_directory:
        command_parts.extend(["-w", shlex.quote(working_directory)])
    if net:
        command_parts.extend(["--net", shlex.quote(net)])
    if auto_rm:
        command_parts.append("--rm")
    if run_extra_arguments:
        command_parts.append(run_extra_arguments)
    if set_user:
        user = set_user
        if set_user == DEFAULT_SET_USER:
            # If future-us is ever in here and fixing this for docker-machine just
            # use cwltool.docker_id - it takes care of this default nicely.
            euid = os.geteuid()
            egid = os.getgid()

            user = f"{euid}:{egid}"
        command_parts.extend(["--user", user])
    full_image = image
    if tag:
        full_image = f"{full_image}:{tag}"
    command_parts.append(shlex.quote(full_image))
    command_parts.append(container_command)
    return " ".join(command_parts)


def command_list(command: str, command_args: list[str] | None = None, **kwds) -> list[str]:
    """Return Docker command as an argv list."""
    command_args = command_args or []
    command_parts = _docker_prefix(**kwds)
    command_parts.append(command)
    command_parts.extend(command_args)
    return command_parts


def command_shell(command: str, command_args: list[str] | None = None, **kwds) -> str | list[str]:
    """Return Docker command as a string for a shell or command-list."""
    command_args = command_args or []
    cmd = command_list(command, command_args, **kwds)
    to_str = kwds.get("to_str", True)
    if to_str:
        return argv_to_str(cmd)
    else:
        return cmd


def _docker_prefix(
    docker_cmd: str = DEFAULT_DOCKER_COMMAND,
    sudo: bool = DEFAULT_SUDO,
    sudo_cmd: str = DEFAULT_SUDO_COMMAND,
    host: str | None = DEFAULT_HOST,
    **kwds,
) -> list[str]:
    """Prefix to issue a docker command."""
    command_parts = []
    if sudo:
        command_parts.append(sudo_cmd)
    command_parts.append(docker_cmd)
    if host:
        command_parts.extend(["-H", host])
    return command_parts


def parse_port_text(port_text):
    """

    >>> slurm_ports = parse_port_text("8888/tcp -> 0.0.0.0:32769")
    >>> slurm_ports[8888]['host']
    '0.0.0.0'
    >>> ports = parse_port_text("5432/tcp -> :::5432")
    >>> len(ports)
    0
    >>> ports_new = parse_port_text("5432/tcp -> [::]:5432")
    >>> len(ports_new)
    0
    """
    ports = None
    if port_text is not None:
        ports = {}
        for line in port_text.strip().split("\n"):
            if " -> " not in line:
                raise Exception(f"Cannot parse host and port from line [{line}]")
            tool, host = line.split(" -> ", 1)
            hostname, port = host.rsplit(":", 1)
            if hostname in ["::", "[::]"]:
                # Skip unspecified IPv6 address, which is also specified as 0:0:0:0 in another line.
                # This is brittle of course, but so is parsing the container ports like this.
                continue
            port = int(port)
            tool_p, tool_prot = tool.split("/")
            tool_p = int(tool_p)
            ports[tool_p] = dict(tool_port=tool_p, host=hostname, port=port, protocol=tool_prot)
    return ports
