"""GCP Batch runner utilities and templates."""

from string import Template

from galaxy.util.resources import resource_string
from .helpers import (
    ATTACHED_GPU_ACCELERATORS,
    bundled_gpu_type,
    check_flex_start_duration,
    check_gpu_count,
    check_gpu_machine_type,
    compute_gpu_machine_type,
    compute_machine_type,
    convert_cpu_to_milli,
    convert_duration_to_seconds,
    convert_memory_to_mib,
    DEFAULT_CPU_MILLI,
    DEFAULT_CVMFS_DOCKER_VOLUME,
    DEFAULT_GPU_TYPE,
    DEFAULT_MAX_RUN_DURATION,
    DEFAULT_MEMORY_MIB,
    DEFAULT_NFS_MOUNT_PATH,
    DEFAULT_NFS_PATH,
    DEFAULT_PROVISIONING_MODEL,
    gpu_count_for_machine_type,
    parse_docker_volumes_param,
    parse_volume_spec,
    parse_volumes_param,
    resolve_gpu_count,
    resolve_gpu_type,
    resolve_max_run_duration,
    resolve_provisioning_model,
    sanitize_label_value,
)

CONTAINER_SCRIPT_TEMPLATE = Template(resource_string(__name__, "container_script.sh"))
DIRECT_SCRIPT_TEMPLATE = Template(resource_string(__name__, "direct_script.sh"))

__all__ = (
    "ATTACHED_GPU_ACCELERATORS",
    "CONTAINER_SCRIPT_TEMPLATE",
    "DEFAULT_CPU_MILLI",
    "DEFAULT_CVMFS_DOCKER_VOLUME",
    "DEFAULT_GPU_TYPE",
    "DEFAULT_MAX_RUN_DURATION",
    "DEFAULT_MEMORY_MIB",
    "DEFAULT_NFS_MOUNT_PATH",
    "DEFAULT_NFS_PATH",
    "DEFAULT_PROVISIONING_MODEL",
    "DIRECT_SCRIPT_TEMPLATE",
    "bundled_gpu_type",
    "check_flex_start_duration",
    "check_gpu_count",
    "check_gpu_machine_type",
    "compute_gpu_machine_type",
    "compute_machine_type",
    "convert_cpu_to_milli",
    "convert_memory_to_mib",
    "convert_duration_to_seconds",
    "gpu_count_for_machine_type",
    "parse_docker_volumes_param",
    "resolve_gpu_count",
    "resolve_gpu_type",
    "resolve_max_run_duration",
    "resolve_provisioning_model",
    "parse_volume_spec",
    "parse_volumes_param",
    "sanitize_label_value",
)
