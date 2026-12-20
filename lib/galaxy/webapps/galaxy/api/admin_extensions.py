"""API for Admin panel extensions."""

from galaxy.managers.admin_extensions import AdminExtensionsManager
from galaxy.managers.admin_settings import AdminSettingsManager
from galaxy.schema.admin_extensions import (
    AdminExtension,
    AdminSettingsForm,
    AdminSettingsPayload,
)
from . import (
    depends,
    Router,
)

router = Router(tags=["admin_extensions"])


@router.get("/api/admin/extensions", require_admin=True, summary="List Admin panel extensions")
def index(manager: AdminExtensionsManager = depends(AdminExtensionsManager)) -> list[AdminExtension]:
    """Return every loaded Admin panel extension with its items."""
    return manager.extensions


@router.get(
    "/api/admin/extensions/{extension_id}/items/{item_id}/settings",
    require_admin=True,
    summary="Show the settings of an Admin panel settings item",
)
def show_settings(
    extension_id: str,
    item_id: str,
    manager: AdminSettingsManager = depends(AdminSettingsManager),
) -> AdminSettingsForm:
    """Return each setting with its configured values and the administrator's override, if any."""
    return manager.get_form(extension_id, item_id)


@router.put(
    "/api/admin/extensions/{extension_id}/items/{item_id}/settings",
    require_admin=True,
    summary="Override the settings of an Admin panel settings item",
)
def update_settings(
    extension_id: str,
    item_id: str,
    payload: AdminSettingsPayload,
    manager: AdminSettingsManager = depends(AdminSettingsManager),
) -> AdminSettingsForm:
    """Save overrides, or remove them with a null value, and return the new state."""
    return manager.update(extension_id, item_id, payload)
