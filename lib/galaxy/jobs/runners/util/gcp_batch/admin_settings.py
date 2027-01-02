"""The GCP Batch runner settings that administrators can override from the Admin panel."""

from galaxy.schema.admin_extensions import (
    AdminSettingDefinition,
    AdminSettingOption,
    AdminSettingsSchema,
)
from .helpers import (
    DEFAULT_GPU_TYPE,
    GPU_MACHINE_SHAPES,
)

GPU_TYPE_LABELS = {
    "t4": "NVIDIA T4 (N1 machines)",
    "l4": "NVIDIA L4 (G2 machines)",
    "a100": "NVIDIA A100 40 GB (A2 machines)",
}

ADMIN_SETTINGS = AdminSettingsSchema(
    id="gcp_batch",
    title="Google Cloud Batch",
    runner_module="galaxy.jobs.runners.gcp_batch",
    settings=[
        AdminSettingDefinition(
            key="gpu_type",
            label="GPU type",
            help=(
                "The type of GPU given to jobs that request one. It applies to jobs submitted from now on and "
                "replaces the gpu_type of the job configuration, including one set on a job destination. Each "
                "type has its own quota and is not offered in every region."
            ),
            options=[
                AdminSettingOption(value=gpu_type, label=GPU_TYPE_LABELS.get(gpu_type, gpu_type.upper()))
                for gpu_type in GPU_MACHINE_SHAPES
            ],
            default=DEFAULT_GPU_TYPE,
        ),
    ],
)
