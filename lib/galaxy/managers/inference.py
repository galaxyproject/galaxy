"""Per-user governance of the inference Galaxy provides to browser plugins and AI agents."""

import logging
import math
import time
from datetime import (
    date,
    timedelta,
)
from functools import partial
from typing import Any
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
        return str(self._backend_config(service, "source") or self._server(service))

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

    def _server(self, service: str) -> str:
        provider = str(self.service_config(service, "model", self.config.ai_model) or "").split(":", 1)[0]
        if provider in ("anthropic", "google"):
            return provider
        base_url = self.service_config(service, "api_base_url", self.config.ai_api_base_url)
        return urlparse(base_url or "https://api.openai.com/v1").hostname or ""

    async def admit(self, user: User, kind: str, service: str) -> None:
        """Runs ``check`` off the event loop."""
        await anyio.to_thread.run_sync(partial(self.check, user, kind, service))

    def check(self, user: User, kind: str, service: str) -> None:
        """Raises a 403 or 429 when the user may not send an inference request to the service now."""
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
        self.check_budget(user.id, service)

    async def admit_model_call(self, user_id: int, service: str) -> None:
        """Runs ``check_budget`` off the event loop."""
        await anyio.to_thread.run_sync(partial(self.check_budget, user_id, service))

    def check_budget(self, user_id: int, service: str) -> None:
        """Raises a 429 when the user's tokens today reach their own budget or the budget of the service's source.

        A source's budget is the lowest ``daily_token_budget`` any service sending to it sets, so it caps them all.
        """
        budget = self._user_budget(user_id)
        if budget and self._tokens_today(user_id) >= budget:
            raise self._budget_exhausted("Daily inference token budget exhausted.")
        source = self.source(service)
        source_budget = self._source_budgets().get(source)
        if source_budget:
            if self._tokens_today(user_id, source) >= source_budget:
                raise self._budget_exhausted(f"Daily inference token budget for {source} exhausted.")

    def _user_budget(self, user_id: int) -> int:
        """The user's daily budget across all sources: the highest of their listed groups, else the global one.

        0 means no limit and beats any other group value, as an unlimited storage quota does.
        """
        group_budgets = getattr(self.config, "ai_group_daily_token_budgets", None)
        if group_budgets:
            with self.model.new_session() as session:
                matches = [
                    group_budgets[name] for _, name in get_user_groups(session, user_id) if name in group_budgets
                ]
            if matches:
                return 0 if 0 in matches else max(matches)
        return int(self.config.ai_user_daily_token_budget or 0)

    @staticmethod
    def _budget_exhausted(message: str) -> TooManyRequestsException:
        timestamp = now()
        midnight = (timestamp + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        error = TooManyRequestsException(message)
        error.retry_after = max(1, math.ceil((midnight - timestamp).total_seconds()))
        return error

    def _tokens_today(self, user_id: int, source: str | None = None) -> int:
        query = select(func.coalesce(func.sum(InferenceUsage.input_tokens + InferenceUsage.output_tokens), 0)).where(
            InferenceUsage.user_id == user_id, InferenceUsage.day == now().date()
        )
        if source is not None:
            query = query.where(InferenceUsage.source == source)
        with self.model.new_session() as session:
            total = session.scalar(query)
        return int(total or 0)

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
        """Returns the user's usage today on all sources together, then per source, with the budgets."""
        with self.model.new_session() as session:
            rows = session.execute(
                select(
                    InferenceUsage.source,
                    func.sum(InferenceUsage.requests),
                    func.sum(InferenceUsage.input_tokens),
                    func.sum(InferenceUsage.output_tokens),
                    func.sum(InferenceUsage.estimated),
                )
                .where(InferenceUsage.user_id == user_id, InferenceUsage.day == now().date())
                .group_by(InferenceUsage.source)
            ).all()
        used = {row[0]: tuple(int(value or 0) for value in row[1:]) for row in rows}
        budgets = self._source_budgets()
        everything = tuple(sum(values) for values in zip((0, 0, 0, 0), *used.values()))
        result = [self._source_usage(None, everything, self._user_budget(user_id) or None)]
        for source in sorted(set(used) | set(budgets)):
            result.append(self._source_usage(source, used.get(source, (0, 0, 0, 0)), budgets.get(source)))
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

    @staticmethod
    def _source_usage(source: str | None, used: tuple[int, ...], budget: int | None) -> InferenceSourceUsage:
        requests, input_tokens, output_tokens, estimated = used
        total = input_tokens + output_tokens
        return InferenceSourceUsage(
            source=source,
            requests=requests,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated=estimated,
            total_tokens=total,
            daily_token_budget=budget,
            remaining_tokens=max(0, budget - total) if budget else None,
            budget_percent=round(100 * total / budget, 1) if budget else None,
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
                if not _is_budget(budget):
                    raise ConfigurationError(
                        f"Invalid value for ai_group_daily_token_budgets.{group} ({budget!r}): "
                        "expected a non-negative integer"
                    )


def _is_budget(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
