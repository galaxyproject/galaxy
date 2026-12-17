"""Helper functions and constants for GCP Batch runner."""

import logging
import math
import re
from typing import (
    Any,
    NamedTuple,
    TypedDict,
)

from humanfriendly import parse_timespan

log = logging.getLogger(__name__)


class VolumeDict(TypedDict):
    server: str  # NFS server hostname/IP
    remote_path: str  # path on NFS server
    mount_path: str  # local mount path
    read_only: bool


# Default values for GCP Batch runner configuration
DEFAULT_NFS_MOUNT_PATH = "/mnt/nfs"
DEFAULT_NFS_PATH = "/"
DEFAULT_MEMORY_MIB = 2048
DEFAULT_CPU_MILLI = 1000

# Memory-unit conversion factors to MiB (1 MiB = 1024 * 1024 bytes). Decimal units
# (KB/MB/GB) scale by powers of 1000; binary units (KiB/GiB) by powers of 1024.
# Precomputed so the constant arithmetic isn't re-evaluated on every conversion.
BYTES_PER_MIB = 1024 * 1024
KIB_TO_MIB = 1 / 1024
GIB_TO_MIB = 1024
KB_TO_MIB = 1000 / BYTES_PER_MIB
MB_TO_MIB = 1000 * 1000 / BYTES_PER_MIB
GB_TO_MIB = 1000 * 1000 * 1000 / BYTES_PER_MIB
DEFAULT_CVMFS_DOCKER_VOLUME = (
    '-v "/cvmfs/data.galaxyproject.org:/cvmfs/data.galaxyproject.org:ro" '
    '-v "/cvmfs/cloud.galaxyproject.org:/cvmfs/cloud.galaxyproject.org:ro"'
)


def parse_volume_spec(volume_spec: str | None) -> VolumeDict | None:
    """
    Parse a volume specification string into a volume dictionary.

    Format: "server:/remote_path:/mount_path[:r]"

    Examples:
        "10.0.0.1:/galaxy:/mnt/nfs"
        "nfs-server:/exports/data:/data:r"

    Returns None if the specification is invalid.
    """
    if not volume_spec:
        return None

    # Split on colons, but we need to handle the structure carefully
    # Format: server:/remote_path:/mount_path[:r]
    parts = volume_spec.split(":")

    if len(parts) < 3:
        log.warning(
            "Invalid volume specification: %s (expected server:/remote_path:/mount_path[:r])",
            volume_spec,
        )
        return None

    server = parts[0].strip()
    remote_path = parts[1].strip()
    mount_path = parts[2].strip()
    read_only = len(parts) > 3 and parts[3].strip().lower() in ("ro", "r", "readonly")

    if not server or not remote_path or not mount_path:
        log.warning(
            "Invalid volume specification: %s (server, remote_path, and mount_path are required)",
            volume_spec,
        )
        return None

    return {
        "server": server,
        "remote_path": remote_path,
        "mount_path": mount_path,
        "read_only": read_only,
    }


def parse_volumes_param(volumes_param: str | None) -> list[VolumeDict]:
    """
    Parse the gcp_batch_volumes parameter (comma-separated volume specs).

    Example:
        "10.0.0.1:/galaxy:/mnt/nfs,cvmfs-proxy:/cvmfs:/cvmfs:ro"

    Returns a list of volume dictionaries.
    """
    if not volumes_param:
        return []

    volumes = []
    for spec in volumes_param.split(","):
        spec = spec.strip()
        if spec:
            vol = parse_volume_spec(spec)
            if vol:
                volumes.append(vol)
    return volumes


def parse_docker_volumes_param(docker_volumes_param: str | None) -> str:
    """
    Parse the docker_extra_volumes parameter for additional docker -v mounts.

    Example:
        "/cvmfs/data.galaxyproject.org:/cvmfs/data.galaxyproject.org:ro,/local/path:/container/path"

    Returns a string of docker -v arguments suitable for passing to docker run.
    """
    if not docker_volumes_param:
        return ""

    volume_args = []
    for spec in docker_volumes_param.split(","):
        spec = spec.strip()
        if spec:
            volume_args.append(f'-v "{spec}"')
    return " ".join(volume_args)


def convert_cpu_to_milli(cpu_str: str | int | float | None) -> int:
    """
    Convert CPU specification to milli-cores.
    Supports formats like: "1", "1.5", "500m", "0.5"
    """
    if not cpu_str:
        return DEFAULT_CPU_MILLI

    cpu_str = str(cpu_str).strip()

    # Handle milli-core format (e.g., "500m")
    if cpu_str.endswith("m"):
        try:
            return int(cpu_str[:-1])
        except ValueError:
            log.warning("Invalid CPU format: %s, using default", cpu_str)
            return DEFAULT_CPU_MILLI

    # Handle decimal format (e.g., "1.5", "0.5")
    try:
        cpu_float = float(cpu_str)
        return int(cpu_float * 1000)
    except ValueError:
        log.warning("Invalid CPU format: %s, using default", cpu_str)
        return DEFAULT_CPU_MILLI


def convert_memory_to_mib(memory_str: str | int | None) -> int:
    """
    Convert memory specification to MiB.
    Supports formats like: "1Gi", "512Mi", "1024M", "1G", "2048"
    """
    if not memory_str:
        return DEFAULT_MEMORY_MIB

    memory_str = str(memory_str).strip()

    # Handle plain numbers (assume MiB)
    if memory_str.isdigit():
        return int(memory_str)

    # Extract number and unit
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([A-Za-z]*)$", memory_str)
    if not match:
        log.warning("Invalid memory format: %s, using default", memory_str)
        return DEFAULT_MEMORY_MIB

    value = float(match.group(1))
    unit = match.group(2).lower()

    # Convert to MiB based on unit
    if unit in ["", "mib", "mi"]:
        return int(value)
    elif unit in ["gib", "gi"]:
        return int(value * GIB_TO_MIB)  # GiB to MiB
    elif unit in ["mb", "m"]:
        return int(value * MB_TO_MIB)  # MB to MiB (decimal to binary)
    elif unit in ["gb", "g"]:
        return int(value * GB_TO_MIB)  # GB to MiB (decimal to binary)
    elif unit in ["kib", "ki"]:
        return int(value * KIB_TO_MIB)  # KiB to MiB
    elif unit in ["kb", "k"]:
        return int(value * KB_TO_MIB)  # KB to MiB (decimal to binary)
    else:
        log.warning("Unknown memory unit: %s, treating as MiB", unit)
        return int(value)


DEFAULT_MAX_RUN_DURATION = "86400s"


def convert_duration_to_seconds(duration_str: str | int | float | None) -> str:
    """
    Convert a duration value to GCP Batch duration format (e.g., '3600s').

    Accepts:
        - Duration string with suffix: '3600s', '60m', '2h', '1d'
        - Human-friendly strings: '1.5 hours', '2 days'
        - Numeric string or number (treated as seconds): '3600', 3600

    Returns:
        Duration string in GCP Batch format (e.g., '3600s').
    """
    if not duration_str:
        return DEFAULT_MAX_RUN_DURATION
    try:
        return f"{int(parse_timespan(str(duration_str)))}s"
    except Exception:
        log.warning("Invalid duration format: %s, using default %s", duration_str, DEFAULT_MAX_RUN_DURATION)
        return DEFAULT_MAX_RUN_DURATION


def resolve_max_run_duration(
    destination_params: dict[str, Any], runner_params: dict[str, Any], resource_params: dict[str, Any]
) -> str:
    """
    Resolve the maximum run duration from multiple configuration sources.

    Resolution order (highest priority first):
        1. Galaxy job resource parameter 'walltime' (user selection in tool form)
        2. Destination param 'max_run_duration' (e.g., from TPV per-tool config)
        3. TPV-style 'walltime' in destination params
        4. Runner-level default from runner_params

    Args:
        destination_params: dict of job destination parameters
        runner_params: dict of runner-level parameters (fallback defaults)
        resource_params: dict of Galaxy job resource parameters (user selections)

    Returns:
        Duration string in GCP Batch format (e.g., '86400s')
    """
    if resource_params.get("walltime"):
        return convert_duration_to_seconds(resource_params["walltime"])

    if "max_run_duration" in destination_params:
        return convert_duration_to_seconds(destination_params["max_run_duration"])

    if "walltime" in destination_params:
        return convert_duration_to_seconds(destination_params["walltime"])

    return convert_duration_to_seconds(runner_params.get("max_run_duration", DEFAULT_MAX_RUN_DURATION))


def compute_machine_type(cpu_milli: int, memory_mib: int, machine_type_family: str = "n2") -> str:
    """
    Compute an appropriate GCP machine type based on resource requirements.

    Selects the appropriate machine type variant based on CPU-to-memory ratio:
    - highcpu: ~0.9 GB per vCPU (CPU-intensive workloads)
    - standard: 4 GB per vCPU (balanced workloads)
    - highmem: 8 GB per vCPU (memory-intensive workloads)

    Args:
        cpu_milli: CPU requirement in milli-cores (1000 = 1 vCPU)
        memory_mib: Memory requirement in MiB
        machine_type_family: Machine family prefix (default: n2)

    Returns:
        Machine type string (e.g., "n2-standard-8", "n2-highmem-16")
    """
    # Valid sizes for n2 machine types
    valid_sizes = [2, 4, 8, 16, 32, 48, 64, 80, 96, 128]

    # Memory per vCPU for each variant (in GB)
    variants = {
        "highcpu": 0.9,  # ~0.9 GB per vCPU
        "standard": 4.0,  # 4 GB per vCPU
        "highmem": 8.0,  # 8 GB per vCPU
    }

    # Calculate minimum vCPUs needed for CPU requirement
    cpu_vcpus = max(1, (cpu_milli + 999) // 1000)  # Round up, minimum 1

    # Convert memory to GB
    memory_gb = memory_mib / 1024.0

    # Calculate memory per vCPU ratio based on request
    if cpu_vcpus > 0:
        requested_mem_per_vcpu = memory_gb / cpu_vcpus
    else:
        requested_mem_per_vcpu = memory_gb

    # Select variant based on memory-per-vCPU ratio
    # Use highcpu if ratio <= 2 GB/vCPU
    # Use standard if ratio <= 6 GB/vCPU
    # Use highmem if ratio > 6 GB/vCPU
    if requested_mem_per_vcpu <= 2.0:
        variant = "highcpu"
        mem_per_vcpu = variants["highcpu"]
    elif requested_mem_per_vcpu <= 6.0:
        variant = "standard"
        mem_per_vcpu = variants["standard"]
    else:
        variant = "highmem"
        mem_per_vcpu = variants["highmem"]

    # Calculate minimum vCPUs needed for memory with selected variant
    memory_vcpus = max(1, int((memory_gb + mem_per_vcpu - 0.001) // mem_per_vcpu))

    # Take the larger of CPU and memory requirements
    min_vcpus = max(cpu_vcpus, memory_vcpus)

    # Find the smallest valid size that meets the requirement
    selected_size = None
    for size in valid_sizes:
        if size >= min_vcpus:
            selected_size = size
            break

    # If requirements exceed largest size, use the largest
    if selected_size is None:
        selected_size = valid_sizes[-1]
        log.warning(
            "Resource requirements (CPU: %d mCPU, Memory: %d MiB) exceed largest %s-%s size, using %s-%s-%d",
            cpu_milli,
            memory_mib,
            machine_type_family,
            variant,
            machine_type_family,
            variant,
            selected_size,
        )

    machine_type = f"{machine_type_family}-{variant}-{selected_size}"
    log.debug(
        "Computed machine type %s for resources: %d mCPU, %d MiB (%.1f GB/vCPU ratio)",
        machine_type,
        cpu_milli,
        memory_mib,
        requested_mem_per_vcpu,
    )
    return machine_type


class GpuMachineShape(NamedTuple):
    """A machine type together with the GPUs a VM of that type carries."""

    vcpus: int
    memory_mib: int
    gpu_count: int
    machine_type: str


def _n1_shapes(gpu_count: int, max_vcpus: int) -> list[GpuMachineShape]:
    """N1 machine types that ``gpu_count`` T4s can be attached to."""
    # N1 memory per vCPU is 3.75 GB (standard) and 6.5 GB (highmem). highcpu is left out:
    # under 1 GB per vCPU is too little host memory to be useful next to a GPU.
    return [
        GpuMachineShape(vcpus, vcpus * mib_per_vcpu, gpu_count, f"n1-{variant}-{vcpus}")
        for variant, mib_per_vcpu in (("standard", 3840), ("highmem", 6656))
        for vcpus in (2, 4, 8, 16, 32, 64, 96)
        if vcpus <= max_vcpus
    ]


DEFAULT_GPU_TYPE = "l4"

# The machine shapes offering each selectable GPU type. L4 and A100 GPUs are bundled with
# the G2 and A2 machine types, so the GPU count constrains the machine type. T4s are
# attached to N1 machines, where the GPU count limits the vCPUs (48 for 1 or 2, 96 for 4).
GPU_MACHINE_SHAPES: dict[str, list[GpuMachineShape]] = {
    "t4": [*_n1_shapes(1, 48), *_n1_shapes(2, 48), *_n1_shapes(4, 96)],
    "l4": [
        GpuMachineShape(4, 16 * 1024, 1, "g2-standard-4"),
        GpuMachineShape(8, 32 * 1024, 1, "g2-standard-8"),
        GpuMachineShape(12, 48 * 1024, 1, "g2-standard-12"),
        GpuMachineShape(16, 64 * 1024, 1, "g2-standard-16"),
        GpuMachineShape(32, 128 * 1024, 1, "g2-standard-32"),
        GpuMachineShape(24, 96 * 1024, 2, "g2-standard-24"),
        GpuMachineShape(48, 192 * 1024, 4, "g2-standard-48"),
        GpuMachineShape(96, 384 * 1024, 8, "g2-standard-96"),
    ],
    "a100": [
        GpuMachineShape(12, 85 * 1024, 1, "a2-highgpu-1g"),
        GpuMachineShape(24, 170 * 1024, 2, "a2-highgpu-2g"),
        GpuMachineShape(48, 340 * 1024, 4, "a2-highgpu-4g"),
        GpuMachineShape(96, 680 * 1024, 8, "a2-highgpu-8g"),
        GpuMachineShape(96, 1360 * 1024, 16, "a2-megagpu-16g"),
    ],
}

# GPU types that must be requested as an accelerator attached to the VM, and the
# Compute Engine name to request. The other types come with the machine type.
ATTACHED_GPU_ACCELERATORS = {"t4": "nvidia-tesla-t4"}

# Machine families that always carry GPUs, and the type they carry.
BUNDLED_GPU_FAMILIES = {"g2-": "l4", "a2-": "a100"}


def resolve_gpu_type(value: str | None) -> str:
    """
    Normalize a configured GPU type to one of the keys of ``GPU_MACHINE_SHAPES``.

    Args:
        value: the configured type in any case; ``None`` or blank selects the default

    Raises:
        ValueError: if ``value`` is not a supported GPU type.
    """
    gpu_type = str(value or "").strip().lower() or DEFAULT_GPU_TYPE
    if gpu_type not in GPU_MACHINE_SHAPES:
        raise ValueError(f"Invalid GPU type {value!r}: expected one of {', '.join(GPU_MACHINE_SHAPES)}.")
    return gpu_type


def bundled_gpu_type(machine_type: str | None) -> str | None:
    """Return the GPU type that comes with ``machine_type``, or None if it has no bundled GPUs."""
    for prefix, gpu_type in BUNDLED_GPU_FAMILIES.items():
        if machine_type and machine_type.startswith(prefix):
            return gpu_type
    return None


def check_gpu_count(gpu_type: str, gpu_count: int) -> None:
    """Raise ValueError if no machine offers ``gpu_count`` GPUs of ``gpu_type``."""
    supported = sorted({shape.gpu_count for shape in GPU_MACHINE_SHAPES[gpu_type]})
    if gpu_count not in supported:
        raise ValueError(
            f"{gpu_count} {gpu_type.upper()} GPU(s) is not supported; "
            f"available {gpu_type.upper()} GPU counts are {supported}."
        )


def resolve_gpu_count(value: str | int | float | None) -> int:
    """
    Normalize a requested GPU quantity to a whole number of physical GPUs.

    ``gpus`` is a TPV scheduling quantity, not a device count: it reaches the runner
    as a string through destination param interpolation, and real configurations use
    fractions (``gpus: 0.25``) to mean "a share of a GPU". GCP Batch can only attach
    whole devices, so any positive request rounds up to the next whole GPU.

    Args:
        value: the requested quantity (``None``, ``""``, a number, or a numeric string)

    Returns:
        The number of whole GPUs to attach (0 if nothing was requested)

    Raises:
        ValueError: if ``value`` is not numeric.
    """
    if value is None or value == "":
        return 0
    try:
        gpus = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid GPU request {value!r}: expected a number of GPUs (e.g. 1, 2, or 0.25).")
    if not math.isfinite(gpus):
        raise ValueError(f"Invalid GPU request {value!r}: expected a number of GPUs (e.g. 1, 2, or 0.25).")
    if gpus <= 0:
        return 0
    return math.ceil(gpus)


def gpu_count_for_machine_type(machine_type: str | None) -> int:
    """
    Return the number of GPUs bundled with a G2 or A2 machine type.

    These shapes carry their GPUs as part of the machine type rather than as a separate
    accelerator request, so a job placed on one has GPUs whether or not it asked for
    them. Returns 0 for any other machine type (or none). A G2 or A2 shape missing from
    ``GPU_MACHINE_SHAPES`` is assumed to carry at least one GPU, since they all do.
    """
    gpu_type = bundled_gpu_type(machine_type)
    if gpu_type is None:
        return 0
    for shape in GPU_MACHINE_SHAPES[gpu_type]:
        if shape.machine_type == machine_type:
            return shape.gpu_count
    return 1


def compute_gpu_machine_type(gpu_type: str, gpu_count: int, cpu_milli: int, memory_mib: int) -> GpuMachineShape:
    """
    Select the smallest machine shape providing the requested GPUs, vCPU and memory.

    The vCPU request is a preference: if it exceeds every shape carrying ``gpu_count``
    GPUs, a shape with fewer vCPUs than requested is returned, and the caller must lower
    the job's CPU allocation to match. The GPU count and memory are always satisfied.

    Args:
        gpu_type: One of the keys of ``GPU_MACHINE_SHAPES``
        gpu_count: Number of GPUs requested
        cpu_milli: CPU requirement in milli-cores (1000 = 1 vCPU)
        memory_mib: Memory requirement in MiB

    Raises:
        ValueError: if ``gpu_count`` is not offered for ``gpu_type``, or if the
            requested memory exceeds every shape carrying that GPU count.
    """
    check_gpu_count(gpu_type, gpu_count)
    candidates = sorted(shape for shape in GPU_MACHINE_SHAPES[gpu_type] if shape.gpu_count == gpu_count)
    vcpus = min(max(1, (cpu_milli + 999) // 1000), candidates[-1].vcpus)
    for shape in candidates:
        if shape.vcpus >= vcpus and shape.memory_mib >= memory_mib:
            return shape
    largest = candidates[-1]
    raise ValueError(
        f"No {gpu_type.upper()} GPU machine type with {gpu_count} GPU(s) satisfies the requested "
        f"{memory_mib} MiB of memory; the largest available is "
        f"{largest.machine_type} ({largest.vcpus} vCPU / {largest.memory_mib} MiB). "
        f"Reduce mem or request a different GPU count or type."
    )


def check_gpu_machine_type(gpu_type: str, machine_type: str, gpu_count: int, memory_mib: int) -> GpuMachineShape | None:
    """
    Check that an explicitly configured machine type can satisfy a GPU job.

    As in ``compute_gpu_machine_type``, the vCPU request is a preference that the caller
    must lower to what the returned shape offers.

    Returns:
        The shape of ``machine_type``, or None if it is not in ``GPU_MACHINE_SHAPES`` (a
        custom machine type, for example) and so cannot be checked.

    Raises:
        ValueError: if the machine type cannot have ``gpu_count`` GPUs or has less than
            ``memory_mib`` of memory.
    """
    shapes = [shape for shape in GPU_MACHINE_SHAPES[gpu_type] if shape.machine_type == machine_type]
    if not shapes:
        return None
    gpu_counts = [shape.gpu_count for shape in shapes]
    if gpu_type in ATTACHED_GPU_ACCELERATORS:
        shape = next((shape for shape in shapes if shape.gpu_count == gpu_count), None)
    else:
        # Bundled GPUs all come with the VM, so a job can ask for fewer than there are.
        shape = next((shape for shape in shapes if shape.gpu_count >= gpu_count), None)
    if shape is None:
        raise ValueError(
            f"Machine type {machine_type} cannot provide {gpu_count} {gpu_type.upper()} GPU(s); "
            f"available GPU counts are {gpu_counts}."
        )
    if memory_mib > shape.memory_mib:
        raise ValueError(
            f"Machine type {machine_type} has {shape.memory_mib} MiB of memory, less than the requested "
            f"{memory_mib} MiB. Reduce mem or use a larger machine type."
        )
    return shape


PROVISIONING_MODELS = ("standard", "spot", "flex_start")
DEFAULT_PROVISIONING_MODEL = "standard"

# Compute Engine deletes a flex-start VM after at most seven days.
FLEX_START_MAX_RUN_SECONDS = 7 * 24 * 60 * 60


def resolve_provisioning_model(value: str | None) -> str:
    """
    Normalize a configured provisioning model to one of ``PROVISIONING_MODELS``.

    Args:
        value: the configured model in any case, with ``-`` or ``_``; ``None`` or blank
            selects the default

    Raises:
        ValueError: if ``value`` is not a supported provisioning model.
    """
    model = str(value or "").strip().lower().replace("-", "_") or DEFAULT_PROVISIONING_MODEL
    if model not in PROVISIONING_MODELS:
        raise ValueError(f"Invalid provisioning model {value!r}: expected one of {', '.join(PROVISIONING_MODELS)}.")
    return model


def check_flex_start_duration(max_run_duration: str) -> None:
    """Raise ValueError if ``max_run_duration`` (e.g. ``86400s``) is longer than a flex-start VM can run."""
    if int(max_run_duration.rstrip("s")) > FLEX_START_MAX_RUN_SECONDS:
        raise ValueError(
            f"max_run_duration {max_run_duration} is too long for provisioning_model flex_start, "
            f"which allows at most {FLEX_START_MAX_RUN_SECONDS}s (7 days)."
        )


def sanitize_label_value(value: str | None, max_length: int = 63) -> str:
    """Sanitize a value to be used as a GCP label value."""
    if not value:
        return "unknown"

    # Convert to lowercase and replace invalid characters with dashes
    sanitized = "".join(c.lower() if c.isalnum() else "-" for c in str(value))

    # Remove consecutive dashes
    while "--" in sanitized:
        sanitized = sanitized.replace("--", "-")

    # Ensure it starts and ends with alphanumeric characters
    sanitized = sanitized.strip("-")
    if not sanitized:
        return "unknown"

    # Truncate if too long
    if len(sanitized) > max_length:
        sanitized = sanitized[:max_length].rstrip("-")

    # Ensure it's not empty after truncation
    return sanitized if sanitized else "unknown"
