"""Configuration for History Janitor, read from the nested ``janitor`` option.

Galaxy's config loader applies defaults to top-level options only, so a partial
``janitor:`` block would get no defaults for the keys it leaves out. This model
holds the defaults and the validation rules; all janitor code reads the parsed
``config.janitor_config`` and never the raw dictionary.
"""

import logging
from enum import StrEnum
from typing import (
    Any,
    TYPE_CHECKING,
)

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    ValidationError,
)

if TYPE_CHECKING:
    from celery.schedules import crontab as Crontab

log = logging.getLogger(__name__)

DEFAULT_SCHEDULE = "0 2 * * 1"
REQUIRED_SETTINGS = ("enable_celery_tasks", "enable_notification_system", "smtp_server")


class JanitorMode(StrEnum):
    dry_run = "dry_run"
    warn_only = "warn_only"
    enforce = "enforce"


# Order of strength: a manual run may use the configured mode or a weaker one.
MODE_STRENGTH = {
    JanitorMode.dry_run: 0,
    JanitorMode.warn_only: 1,
    JanitorMode.enforce: 2,
}


class JanitorConfig(BaseModel):
    """Effective History Janitor settings. Keep the defaults in step with ``config_schema.yml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enable: bool = False
    mode: JanitorMode = JanitorMode.dry_run
    schedule: str = DEFAULT_SCHEDULE
    stale_days: int = Field(365, ge=1)
    grace_days: int = Field(14, ge=1)
    reminder_days: int = Field(7, ge=0)
    purge_days: int = Field(7, ge=0)
    exempt_group: str | None = None
    exempt_published: bool = True
    exempt_shared: bool = True
    exempt_admins: bool = False
    min_size: int = Field(0, ge=0)
    max_warnings_per_run: int = Field(0, ge=0)
    max_deletions_per_day: int = Field(0, ge=0)
    skip_on_bounced_email: bool = False
    bounced_email_retries: int = Field(3, ge=1)
    closed_records_keep_days: int | None = Field(365, ge=1)
    notice_message: str | None = None
    send_reports: bool = True
    report_emails: list[str] = Field(default_factory=list)
    help_url: str | None = None

    @field_validator("notice_message", "help_url", "exempt_group")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        # YAML block scalars (notice_message: |) end with a newline; blank means unset.
        if value is None:
            return None
        return value.strip() or None

    @field_validator("schedule")
    @classmethod
    def _schedule_is_cron(cls, value: str) -> str:
        # Imported here so the galaxy-config package does not depend on Celery.
        from celery.schedules import crontab

        try:
            crontab.from_string(value)
        except Exception as e:
            raise ValueError(f"must be a 5-field cron expression ({e})") from e
        return value

    @model_validator(mode="after")
    def _reminder_before_deletion(self) -> "JanitorConfig":
        if self.reminder_days >= self.grace_days:
            raise ValueError(
                f"reminder_days ({self.reminder_days}) must be less than grace_days ({self.grace_days}), "
                "otherwise the reminder would be due before the warning is sent"
            )
        return self

    def crontab(self) -> "Crontab":
        from celery.schedules import crontab

        return crontab.from_string(self.schedule)


class LoadedJanitorConfig(BaseModel):
    """The parsed config and, when the janitor was switched off at startup, the reason."""

    config: JanitorConfig
    disabled_reason: str | None = None

    @property
    def enabled(self) -> bool:
        return self.config.enable and self.disabled_reason is None


def _format_validation_error(error: ValidationError, raw: dict[str, Any]) -> str:
    messages = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"])
        if location:
            value = raw.get(str(item["loc"][0]), "<missing>")
            messages.append(f"janitor.{location} = {value!r}: {item['msg']}")
        else:
            messages.append(f"janitor: {item['msg']}")
    return "; ".join(messages)


def load_janitor_config(raw: Any, settings: Any) -> LoadedJanitorConfig:
    """Parse the raw ``janitor`` option. Never raises.

    ``settings`` is the Galaxy config object, read for the prerequisites. If the
    janitor is enabled but a prerequisite or a value is wrong, log an error and
    return a config with the janitor switched off, so Galaxy starts normally.
    """
    if isinstance(raw, str):
        # GALAXY_CONFIG_OVERRIDE_JANITOR supplies the whole map as a YAML or JSON string.
        try:
            raw = yaml.safe_load(raw)
        except yaml.YAMLError as e:
            reason = f"janitor could not be parsed as YAML or JSON: {e}"
            log.error("History Janitor disabled: %s", reason)
            return LoadedJanitorConfig(config=JanitorConfig(), disabled_reason=reason)
    raw = raw or {}
    if not isinstance(raw, dict):
        reason = f"janitor must be a map of settings, got {type(raw).__name__}"
        log.error("History Janitor disabled: %s", reason)
        return LoadedJanitorConfig(config=JanitorConfig(), disabled_reason=reason)
    try:
        config = JanitorConfig.model_validate(raw)
    except ValidationError as e:
        reason = _format_validation_error(e, raw)
        if raw.get("enable"):
            log.error("History Janitor disabled because of invalid settings: %s", reason)
        return LoadedJanitorConfig(config=JanitorConfig(), disabled_reason=reason)
    if not config.enable:
        return LoadedJanitorConfig(config=config)
    missing = [name for name in REQUIRED_SETTINGS if not getattr(settings, name, None)]
    if missing:
        reason = f"History Janitor requires {', '.join(missing)} to be set"
        log.error("History Janitor disabled: %s", reason)
        return LoadedJanitorConfig(config=config, disabled_reason=reason)
    if config.send_reports and not (config.report_emails or getattr(settings, "error_email_to", None)):
        log.warning(
            "History Janitor reports are enabled but neither janitor.report_emails nor error_email_to is set; "
            "reports will not be emailed. Set janitor.send_reports: false to silence this warning."
        )
    log.info("History Janitor enabled in %s mode, sweeping on '%s' (UTC)", config.mode, config.schedule)
    return LoadedJanitorConfig(config=config)
