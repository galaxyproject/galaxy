"""Per-user governance of the inference Galaxy provides to browser plugins and AI agents."""

import logging
import math
import time
from collections.abc import (
    Awaitable,
    Callable,
    Iterable,
)
from datetime import (
    date,
    timedelta,
)
from functools import partial
from typing import (
    Any,
    NamedTuple,
)
from urllib.parse import urlparse

import anyio
from limits import parse_many
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter
from sqlalchemy import (
    func,
    select,
)
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import (
    ConfigurationError,
    InsufficientPermissionsException,
    RequestParameterInvalidException,
    TooManyRequestsException,
)
from galaxy.model import (
    InferenceUsage,
    User,
)
from galaxy.model.base import SharedModelMapping
from galaxy.model.db.user import get_user_groups
from galaxy.schema.inference import (
    InferenceSourceUsage,
    InferenceUsageRecord,
    InferenceUserUsage,
)
from galaxy.util import now

log = logging.getLogger(__name__)

PLUGIN = "plugin"
AGENT = "agent"
DEFAULT_RATE_LIMITS = {PLUGIN: "30/minute"}
RETENTION_DAYS = 90
UNLIMITED = "unlimited"
# Agents record a model without these prefixes, so a budget for a prefixed name would never match.
MODEL_PREFIXES = ("openai:", "anthropic:", "google:")
_Key = tuple[str, str]


class _Usage(NamedTuple):
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class InferenceGovernance:
    """Admits inference requests per user according to the ``inference_services`` configuration.

    Rate limits are counted in the memory of each web worker process; usage and the daily token
    budget are kept in the database.
    """

    def __init__(self, config: GalaxyAppConfiguration, model: SharedModelMapping):
        self.config = config
        self.model = model
        self.rate_limiter = FixedWindowRateLimiter(MemoryStorage())
        self._validate()

    def service_config(self, service: str, key: str, default: Any = None) -> Any:
        """Returns a service's setting from its own block, else the default block, else ``default``."""
        inference_services = getattr(self.config, "inference_services", None)
        if isinstance(inference_services, dict):
            for name in (service, "default"):
                block = inference_services.get(name)
                if isinstance(block, dict) and key in block:
                    return block[key]
        return default

    def source(self, service: str) -> str:
        """Names the backend a service sends to: its ``source`` setting, else the host of its server."""
        return str(self._backend_config(service, "source") or self._server(service)[0])

    def _backend_config(self, service: str, key: str) -> Any:
        """Returns a setting that describes a server, such as ``source`` or ``daily_token_budget``.

        A service inherits it from the default block only when it sends to the default block's server.
        """
        inference_services = getattr(self.config, "inference_services", None)
        if not isinstance(inference_services, dict):
            return None
        block = inference_services.get(service)
        if isinstance(block, dict) and key in block:
            return block[key]
        default = inference_services.get("default")
        if isinstance(default, dict) and self._server(service) == self._server("default"):
            return default.get(key)
        return None

    def _server(self, service: str) -> tuple[str, int | None]:
        """The provider of ``anthropic:`` and ``google:`` models, else the host and port of the service's server."""
        provider = str(self.service_config(service, "model", self.config.ai_model) or "").split(":", 1)[0]
        if provider in ("anthropic", "google"):
            return provider, None
        url = urlparse(
            self.service_config(service, "api_base_url", self.config.ai_api_base_url) or "https://api.openai.com/v1"
        )
        return url.hostname or "", url.port

    async def admit(self, user: User, kind: str, service: str, model: str | None = None) -> None:
        """Runs ``check`` off the event loop."""
        await anyio.to_thread.run_sync(partial(self.check, user, kind, service, model))

    def check(self, user: User, kind: str, service: str, model: str | None = None) -> None:
        """Raises a 403 or 429 when the user may not send an inference request to the service (and model) now."""
        if kind == PLUGIN and not self.service_config(service, "enabled", True):
            raise InsufficientPermissionsException(f"Inference is disabled for {service}.")
        rate_limit = self.service_config(service, "rate_limit", DEFAULT_RATE_LIMITS.get(kind))
        if rate_limit:
            identifiers = (kind, service, str(user.id))
            for item in parse_many(rate_limit):
                if not self.rate_limiter.hit(item, *identifiers):
                    reset_time, _remaining = self.rate_limiter.get_window_stats(item, *identifiers)
                    error = TooManyRequestsException(f"Rate limit exceeded for {service}: {rate_limit}")
                    error.retry_after = max(1, math.ceil(reset_time - time.time()))
                    raise error
        self.check_budget(user.id, service, model)

    def job_budget_check(self, user_id: int) -> Callable[[str, str], Awaitable[None]]:
        """Returns the check to run before each model call of one job, given the service and model.

        It checks a source's budget once per source, and a model's budget once per model. ``check`` tests the
        user's own budget when the job starts. A started job is not cut off by its own tokens, so it can end past
        a budget, and the next job is refused. A handoff to another source or model is still checked.
        """
        sources: set[str] = set()
        models: set[tuple[str, str]] = set()

        async def check(service: str, model: str) -> None:
            source = self.source(service)
            if source not in sources:
                await anyio.to_thread.run_sync(partial(self.check_source_budget, user_id, source))
                sources.add(source)
            if (source, model) not in models:
                await anyio.to_thread.run_sync(partial(self.check_model_budget, user_id, source, model))
                models.add((source, model))

        return check

    def check_budget(self, user_id: int, service: str, model: str | None = None) -> None:
        """Raises a 403 when the user's groups block AI, and a 429 when the user's tokens today reach their own
        budget, the budget of the service's source, or the budget of the model on that source.
        """
        budget = self._user_budget(user_id)
        if budget == 0:
            raise InsufficientPermissionsException("AI is not available for your account.")
        used = None
        if budget is not None:
            used = self._usage_today(user_id)
            if sum(usage.total_tokens for usage in used.values()) >= budget:
                raise self._budget_exhausted("Daily inference token budget exhausted.")
        source = self.source(service)
        self.check_source_budget(user_id, source, used)
        if model is not None:
            self.check_model_budget(user_id, source, model, used)

    def check_source_budget(self, user_id: int, source: str, used: dict[_Key, _Usage] | None = None) -> None:
        """Raises a 429 when the user's tokens today on the source reach its budget.

        A source's budget is the lowest ``daily_token_budget`` any service sending to it sets, so it caps them all.
        """
        source_budget = self._source_budgets().get(source)
        if not source_budget:
            return
        if used is None:
            used = self._usage_today(user_id)
        if sum(usage.total_tokens for key, usage in used.items() if key[0] == source) >= source_budget:
            raise self._budget_exhausted(f"Daily inference token budget for {source} exhausted.")

    def check_model_budget(self, user_id: int, source: str, model: str, used: dict[_Key, _Usage] | None = None) -> None:
        """Raises a 429 when the user's tokens today on the model on the source reach its budget."""
        model_budget = self._model_budgets().get((source, model))
        if not model_budget:
            return
        if used is None:
            used = self._usage_today(user_id)
        if used.get((source, model), _Usage()).total_tokens >= model_budget:
            raise self._budget_exhausted(f"Daily inference token budget for {model} on {source} exhausted.")

    def _user_budget(self, user_id: int) -> int | None:
        """The user's daily budget across all sources, None for no limit.

        The highest budget among the user's groups in ``ai_group_daily_token_budgets`` replaces the global one;
        there ``unlimited`` beats any number, and 0 means no AI.
        """
        group_budgets = getattr(self.config, "ai_group_daily_token_budgets", None)
        if group_budgets:
            with self.model.new_session() as session:
                matches = [
                    group_budgets[name] for _, name in get_user_groups(session, user_id) if name in group_budgets
                ]
            if matches:
                return None if UNLIMITED in matches else max(matches)
        return int(self.config.ai_user_daily_token_budget or 0) or None

    @staticmethod
    def _budget_exhausted(message: str) -> TooManyRequestsException:
        timestamp = now()
        midnight = (timestamp + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        error = TooManyRequestsException(message)
        error.retry_after = max(1, math.ceil((midnight - timestamp).total_seconds()))
        return error

    def _usage_today(self, user_id: int) -> dict[_Key, _Usage]:
        """The user's usage today per source and model."""
        with self.model.new_session() as session:
            rows = session.execute(
                select(
                    InferenceUsage.source,
                    InferenceUsage.model,
                    func.sum(InferenceUsage.requests),
                    func.sum(InferenceUsage.input_tokens),
                    func.sum(InferenceUsage.output_tokens),
                    func.sum(InferenceUsage.estimated),
                )
                .where(InferenceUsage.user_id == user_id, InferenceUsage.day == now().date())
                .group_by(InferenceUsage.source, InferenceUsage.model)
            ).all()
        return {(source, model): _Usage(*(int(value or 0) for value in values)) for source, model, *values in rows}

    async def record(
        self,
        user_id: int,
        kind: str,
        via: str,
        service: str,
        model: str | None,
        input_tokens: int,
        output_tokens: int,
        estimated: bool = False,
    ) -> None:
        """Adds a model call to the user's usage of the day and logs it."""
        source = self.source(service)
        log.info(
            "Inference usage: user=%s scope=%s:%s model=%s source=%s via=%s input_tokens=%s output_tokens=%s estimated=%s",
            user_id,
            kind,
            service,
            model,
            source,
            via,
            input_tokens,
            output_tokens,
            estimated,
        )
        try:
            await anyio.to_thread.run_sync(
                partial(
                    self._add_usage,
                    user_id,
                    f"{kind}:{service}",
                    model or "",
                    source,
                    input_tokens,
                    output_tokens,
                    estimated,
                )
            )
        except Exception:
            log.exception("Failed to record inference usage.")

    def _add_usage(
        self,
        user_id: int,
        scope: str,
        model: str,
        source: str,
        input_tokens: int,
        output_tokens: int,
        estimated: bool,
    ) -> None:
        with self.model.new_session() as session:
            insert = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
            timestamp = now()
            statement = insert(InferenceUsage).values(
                user_id=user_id,
                day=timestamp.date(),
                scope=scope,
                model=model,
                source=source,
                requests=1,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                estimated=int(estimated),
                update_time=timestamp,
            )
            session.execute(
                statement.on_conflict_do_update(
                    index_elements=["user_id", "day", "scope", "model", "source"],
                    set_={
                        "requests": InferenceUsage.requests + statement.excluded.requests,
                        "input_tokens": InferenceUsage.input_tokens + statement.excluded.input_tokens,
                        "output_tokens": InferenceUsage.output_tokens + statement.excluded.output_tokens,
                        "estimated": InferenceUsage.estimated + statement.excluded.estimated,
                        "update_time": statement.excluded.update_time,
                    },
                )
            )
            session.commit()

    def usage_today(self, user_id: int) -> list[InferenceSourceUsage]:
        """Returns the user's usage today on all sources together, then per source, each followed by its models
        that have a budget.
        """
        used = self._usage_today(user_id)
        budgets = self._source_budgets()
        model_budgets = self._model_budgets()
        result = [self._source_usage(None, _sum(used.values()), self._user_budget(user_id))]
        sources = {source for source, _ in used} | set(budgets) | {source for source, _ in model_budgets}
        for source in sorted(sources):
            source_used = _sum(usage for key, usage in used.items() if key[0] == source)
            result.append(self._source_usage(source, source_used, budgets.get(source)))
            for model in sorted(model for budget_source, model in model_budgets if budget_source == source):
                result.append(
                    self._source_usage(
                        source, used.get((source, model), _Usage()), model_budgets[(source, model)], model
                    )
                )
        return result

    def daily_usage(self, user_id: int, start: date | None, end: date | None) -> list[InferenceUsageRecord]:
        """Returns the user's usage per UTC day, plugin or agent, model and source, newest day first."""
        start, end = self._date_range(start, end)
        with self.model.new_session() as session:
            rows = session.scalars(
                select(InferenceUsage)
                .where(InferenceUsage.user_id == user_id, InferenceUsage.day.between(start, end))
                .order_by(InferenceUsage.day.desc(), InferenceUsage.scope, InferenceUsage.model)
            ).all()
            return [
                InferenceUsageRecord(
                    day=row.day,
                    scope=row.scope,
                    model=row.model,
                    source=row.source,
                    requests=row.requests,
                    input_tokens=row.input_tokens,
                    output_tokens=row.output_tokens,
                    estimated=row.estimated,
                )
                for row in rows
            ]

    def usage_by_user(
        self, start: date | None, end: date | None, limit: int = 100, offset: int = 0
    ) -> list[InferenceUserUsage]:
        """Returns each user's usage per model and source over the days, the most tokens first."""
        start, end = self._date_range(start, end)
        tokens = func.sum(InferenceUsage.input_tokens + InferenceUsage.output_tokens)
        with self.model.new_session() as session:
            rows = session.execute(
                select(
                    InferenceUsage.user_id,
                    User.email,
                    InferenceUsage.model,
                    InferenceUsage.source,
                    func.sum(InferenceUsage.requests),
                    func.sum(InferenceUsage.input_tokens),
                    func.sum(InferenceUsage.output_tokens),
                    func.sum(InferenceUsage.estimated),
                )
                .join(User, User.id == InferenceUsage.user_id)
                .where(InferenceUsage.day.between(start, end))
                .group_by(InferenceUsage.user_id, User.email, InferenceUsage.model, InferenceUsage.source)
                .order_by(tokens.desc(), InferenceUsage.user_id, InferenceUsage.model, InferenceUsage.source)
                .limit(limit)
                .offset(offset)
            ).all()
        return [
            InferenceUserUsage(
                user_id=user_id,
                user_email=email,
                model=model,
                source=source,
                requests=int(requests or 0),
                input_tokens=int(input_tokens or 0),
                output_tokens=int(output_tokens or 0),
                estimated=int(estimated or 0),
            )
            for user_id, email, model, source, requests, input_tokens, output_tokens, estimated in rows
        ]

    def _source_budgets(self) -> dict[str, int]:
        """The lowest daily_token_budget a configured service sets on each source."""
        inference_services = getattr(self.config, "inference_services", None)
        services = {"default"}
        if isinstance(inference_services, dict):
            services.update(name for name, block in inference_services.items() if isinstance(block, dict))
        budgets: dict[str, int] = {}
        for service in services:
            if budget := self._backend_config(service, "daily_token_budget"):
                source = self.source(service)
                budgets[source] = min(budget, budgets.get(source, budget))
        return budgets

    def _model_budgets(self) -> dict[_Key, int]:
        """The budgets of ``ai_model_daily_token_budgets``, per source and model; 0 means none."""
        budgets = getattr(self.config, "ai_model_daily_token_budgets", None) or {}
        return {
            (source, model): budget for source, models in budgets.items() for model, budget in models.items() if budget
        }

    @staticmethod
    def _source_usage(
        source: str | None, used: _Usage, budget: int | None, model: str | None = None
    ) -> InferenceSourceUsage:
        total = used.total_tokens
        return InferenceSourceUsage(
            source=source,
            model=model,
            requests=used.requests,
            input_tokens=used.input_tokens,
            output_tokens=used.output_tokens,
            estimated=used.estimated,
            total_tokens=total,
            daily_token_budget=budget,
            remaining_tokens=None if budget is None else max(0, budget - total),
            budget_percent=None if budget is None else round(100 * total / budget, 1) if budget else 100.0,
        )

    @staticmethod
    def _date_range(start: date | None, end: date | None) -> tuple[date, date]:
        end = end or now().date()
        start = start or end - timedelta(days=29)
        if start > end:
            raise RequestParameterInvalidException("start_date must not be after end_date.")
        if (end - start).days >= RETENTION_DAYS:
            raise RequestParameterInvalidException(f"Usage is kept for {RETENTION_DAYS} days; ask for fewer days.")
        return start, end

    def _validate(self) -> None:
        inference_services = getattr(self.config, "inference_services", None)
        if isinstance(inference_services, dict):
            for name, block in inference_services.items():
                if isinstance(block, dict):
                    if rate_limit := block.get("rate_limit"):
                        try:
                            parse_many(rate_limit)
                        except ValueError as e:
                            raise ConfigurationError(
                                f"Invalid value for inference_services.{name}.rate_limit ({rate_limit!r}): {e}"
                            ) from e
                    budget = block.get("daily_token_budget")
                    if budget is not None and not _is_budget(budget):
                        raise ConfigurationError(
                            f"Invalid value for inference_services.{name}.daily_token_budget ({budget!r}): "
                            "expected a non-negative integer"
                        )
        group_budgets = getattr(self.config, "ai_group_daily_token_budgets", None)
        if group_budgets is not None:
            if not isinstance(group_budgets, dict):
                raise ConfigurationError(
                    f"Invalid value for ai_group_daily_token_budgets ({group_budgets!r}): expected group names and budgets"
                )
            for group, budget in group_budgets.items():
                if not isinstance(group, str):
                    raise ConfigurationError(
                        f"Invalid group name in ai_group_daily_token_budgets ({group!r}): quote it so it is read as text"
                    )
                if budget != UNLIMITED and not _is_budget(budget):
                    raise ConfigurationError(
                        f"Invalid value for ai_group_daily_token_budgets.{group} ({budget!r}): "
                        f"expected a non-negative integer or {UNLIMITED}"
                    )
        model_budgets = getattr(self.config, "ai_model_daily_token_budgets", None)
        if model_budgets is not None:
            if not isinstance(model_budgets, dict) or not all(
                isinstance(models, dict) for models in model_budgets.values()
            ):
                raise ConfigurationError(
                    f"Invalid value for ai_model_daily_token_budgets ({model_budgets!r}): "
                    "expected source names, each with model names and budgets"
                )
            for source, models in model_budgets.items():
                for model, budget in models.items():
                    name = f"ai_model_daily_token_budgets.{source}.{model}"
                    if not isinstance(source, str) or not isinstance(model, str):
                        raise ConfigurationError(f"Invalid name in {name}: quote it so it is read as text")
                    if model.startswith(MODEL_PREFIXES):
                        raise ConfigurationError(
                            f"Invalid model name in {name}: usage is recorded without the provider prefix"
                        )
                    if not _is_budget(budget):
                        raise ConfigurationError(
                            f"Invalid value for {name} ({budget!r}): expected a non-negative integer"
                        )


def _sum(usages: Iterable[_Usage]) -> _Usage:
    return _Usage(*(sum(column) for column in zip(_Usage(), *usages)))


def _is_budget(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
