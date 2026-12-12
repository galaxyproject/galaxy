import asyncio
from datetime import timedelta
from typing import (
    cast,
    TYPE_CHECKING,
)

import pytest
from sqlalchemy import select

from galaxy.exceptions import (
    ConfigurationError,
    InsufficientPermissionsException,
    RequestParameterInvalidException,
    TooManyRequestsException,
)
from galaxy.managers.inference import (
    AGENT,
    InferenceGovernance,
    PLUGIN,
    split_model_spec,
    UNLIMITED,
)
from galaxy.model import (
    Group,
    InferenceUsage,
    mapping,
    User,
    UserGroupAssociation,
)
from galaxy.schema.fields import Security
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.util import now
from galaxy.util.bunch import Bunch

if TYPE_CHECKING:
    from galaxy.config import GalaxyAppConfiguration


def _user(user_id=1):
    return Bunch(id=user_id)


def _governance(inference_services=None, model=None, budget=0, group_budgets=None):
    config = Bunch(
        inference_services=inference_services,
        ai_user_daily_token_budget=budget,
        ai_group_daily_token_budgets=group_budgets,
        ai_model="model",
        ai_api_base_url="https://llm.example.org/v1",
    )
    return InferenceGovernance(cast("GalaxyAppConfiguration", config), model)


def _model_with_users(tmp_path, count=1):
    model = mapping.init(str(tmp_path), f"sqlite:///{tmp_path}/galaxy.sqlite", create_tables=True)
    users = [User(email=f"user{i}@galaxy.test", password="password") for i in range(count)]
    model.session.add_all(users)
    model.session.commit()
    return model, users


def test_service_config_cascade():
    governance = _governance({"default": {"rate_limit": "5/minute", "x": 1}, "olit": {"rate_limit": "9/minute"}})
    assert governance.service_config("olit", "rate_limit") == "9/minute"
    assert governance.service_config("jupyterlite", "rate_limit") == "5/minute"
    assert governance.service_config("olit", "x") == 1
    assert governance.service_config("olit", "missing", "fallback") == "fallback"
    assert _governance(None).service_config("olit", "rate_limit", "fallback") == "fallback"


def test_rate_limit_counted_per_user_and_service():
    governance = _governance({"default": {"rate_limit": "1/minute"}})
    governance.check(_user(1), PLUGIN, "olit")
    governance.check(_user(2), PLUGIN, "olit")
    governance.check(_user(1), PLUGIN, "jupyterlite")
    governance.check(_user(1), AGENT, "olit")
    with pytest.raises(TooManyRequestsException) as exc_info:
        governance.check(_user(1), PLUGIN, "olit")
    assert 1 <= (exc_info.value.retry_after or 0) <= 60


def test_default_rate_limits():
    governance = _governance()
    for _ in range(30):
        governance.check(_user(), PLUGIN, "olit")
    with pytest.raises(TooManyRequestsException):
        governance.check(_user(), PLUGIN, "olit")
    for _ in range(40):
        governance.check(_user(), AGENT, "router")


def test_rate_limit_disabled():
    governance = _governance({"olit": {"rate_limit": None}})
    for _ in range(40):
        governance.check(_user(), PLUGIN, "olit")


def test_disabled_plugin():
    governance = _governance({"olit": {"enabled": False}})
    with pytest.raises(InsufficientPermissionsException):
        governance.check(_user(), PLUGIN, "olit")
    governance.check(_user(), PLUGIN, "jupyterlite")


def test_invalid_rate_limit():
    with pytest.raises(ConfigurationError, match="inference_services.olit.rate_limit"):
        _governance({"olit": {"rate_limit": "30/min"}})


def test_valid_configuration_with_other_keys():
    _governance({"static_responses": "static.yml", "default": {"rate_limit": "10/second;100/hour"}})


def test_source():
    governance = _governance(
        {
            "olit": {"source": "e-infra"},
            "jupyterlite": {"api_base_url": "http://127.0.0.1:4000/v1"},
            "custom_tool": {"model": "anthropic:claude"},
        }
    )
    assert governance.source("olit") == "e-infra"
    assert governance.source("jupyterlite") == "127.0.0.1"
    assert governance.source("custom_tool") == "anthropic"
    assert governance.source("router") == "llm.example.org"


def test_default_source_and_budget_only_for_the_default_server(tmp_path):
    model, users = _model_with_users(tmp_path)
    governance = _governance(
        {
            "default": {
                "source": "uni-freiburg",
                "api_base_url": "https://llmlb.example.org/v1",
                "daily_token_budget": 100,
            },
            "jupyterlite": {"api_base_url": "https://llm.e-infra.example.org/v1"},
            "custom_tool": {"model": "other-model"},
        },
        model=model,
    )
    assert governance.source("router") == "uni-freiburg"
    assert governance.source("custom_tool") == "uni-freiburg"
    assert governance.source("jupyterlite") == "llm.e-infra.example.org"

    async def run():
        await governance.record(users[0].id, PLUGIN, "session", "jupyterlite", "model", 500, 0)
        governance.check_budget(users[0].id, "router")
        governance.check_budget(users[0].id, "jupyterlite")
        await governance.record(users[0].id, AGENT, "session", "router", "model", 100, 0)
        with pytest.raises(TooManyRequestsException, match="uni-freiburg"):
            governance.check_budget(users[0].id, "custom_tool")

    asyncio.run(run())


def test_another_port_is_another_server():
    governance = _governance(
        {
            "default": {"api_base_url": "http://gpu1:8000/v1", "source": "vllm-a", "daily_token_budget": 100},
            "jupyterlite": {"api_base_url": "http://gpu1:8001/v1"},
        }
    )
    assert governance.source("router") == "vllm-a"
    assert governance.source("jupyterlite") == "gpu1"
    assert governance._source_budgets() == {"vllm-a": 100}


def test_record_adds_usage_per_user_day_scope_model_and_source(tmp_path):
    model, users = _model_with_users(tmp_path, 2)
    governance = _governance({"olit": {"source": "e-infra"}}, model=model)

    async def record():
        await governance.record(users[0].id, PLUGIN, "session", "olit", "big", 100, 10)
        await governance.record(users[0].id, PLUGIN, "api_key", "olit", "big", 50, 5, estimated=True)
        await governance.record(users[0].id, PLUGIN, "session", "olit", "small", 1, 1)
        await governance.record(users[0].id, AGENT, "session", "router", "big", 7, 3)
        await governance.record(users[1].id, PLUGIN, "session", "olit", None, 0, 0)

    asyncio.run(record())
    with model.new_session() as session:
        rows = session.scalars(
            select(InferenceUsage).order_by(InferenceUsage.user_id, InferenceUsage.scope, InferenceUsage.model)
        ).all()
        assert [
            (row.user_id, row.scope, row.model, row.source, row.requests, row.input_tokens, row.output_tokens)
            for row in rows
        ] == [
            (users[0].id, "agent:router", "big", "llm.example.org", 1, 7, 3),
            (users[0].id, "plugin:olit", "big", "e-infra", 2, 150, 15),
            (users[0].id, "plugin:olit", "small", "e-infra", 1, 1, 1),
            (users[1].id, "plugin:olit", "", "e-infra", 1, 0, 0),
        ]
        assert [row.estimated for row in rows] == [0, 1, 0, 0]


def test_prune_keeps_recent_days(tmp_path):
    model = mapping.init(str(tmp_path), f"sqlite:///{tmp_path}/galaxy.sqlite", create_tables=True)
    user = User(email="user@galaxy.test", password="password")
    model.session.add(user)
    model.session.commit()
    today = now().date()
    for days in (0, 3, 4):
        model.session.add(InferenceUsage(user_id=user.id, day=today - timedelta(days=days), scope="plugin:olit"))
    model.session.commit()
    InferenceUsage.prune(model.session, 3)
    assert sorted(row.day for row in model.session.scalars(select(InferenceUsage))) == [
        today - timedelta(days=3),
        today,
    ]


def test_daily_budget_across_services(tmp_path):
    model, users = _model_with_users(tmp_path, 2)
    governance = _governance(model=model, budget=100)

    async def run():
        await governance.record(users[0].id, PLUGIN, "session", "olit", "model", 60, 0)
        await governance.admit(users[0], AGENT, "router")
        await governance.record(users[0].id, AGENT, "session", "router", "model", 30, 10)
        with pytest.raises(TooManyRequestsException) as exc_info:
            await governance.admit(users[0], PLUGIN, "jupyterlite")
        assert 1 <= (exc_info.value.retry_after or 0) <= 24 * 60 * 60
        await governance.admit(users[1], PLUGIN, "jupyterlite")

    asyncio.run(run())


def test_daily_budget_per_source(tmp_path):
    model, users = _model_with_users(tmp_path)
    governance = _governance(
        {
            "olit": {"source": "e-infra", "daily_token_budget": 100},
            "jupyterlite": {"source": "e-infra"},
            "router": {"source": "freiburg", "daily_token_budget": 100},
        },
        model=model,
    )

    async def run():
        await governance.record(users[0].id, PLUGIN, "session", "jupyterlite", "model", 90, 10)
        await governance.record(users[0].id, AGENT, "session", "router", "model", 50, 0)
        with pytest.raises(TooManyRequestsException, match="e-infra"):
            governance.check_budget(users[0].id, "olit")
        governance.check_budget(users[0].id, "router")
        # olit's budget caps the whole e-infra source, so jupyterlite is refused too
        with pytest.raises(TooManyRequestsException, match="e-infra"):
            governance.check_budget(users[0].id, "jupyterlite")

    asyncio.run(run())


def test_job_checks_each_source_once(tmp_path):
    model, users = _model_with_users(tmp_path)
    governance = _governance(
        {
            "router": {"source": "freiburg", "daily_token_budget": 100},
            "error_analysis": {"source": "e-infra", "daily_token_budget": 100},
        },
        model=model,
    )

    async def run():
        job_check = governance.job_budget_check(users[0].id)
        await job_check("router", "model")
        await governance.record(users[0].id, AGENT, "session", "router", "model", 150, 0)
        # The started job goes on past freiburg's budget, a new one is refused.
        await job_check("router", "model")
        with pytest.raises(TooManyRequestsException, match="freiburg"):
            await governance.job_budget_check(users[0].id)("router", "model")
        # A handoff to a used up source is refused, also inside a started job.
        await governance.record(users[0].id, AGENT, "session", "error_analysis", "model", 100, 0)
        with pytest.raises(TooManyRequestsException, match="e-infra"):
            await job_check("error_analysis", "model")

    asyncio.run(run())


def test_model_budget(tmp_path):
    model, users = _model_with_users(tmp_path)
    governance = _governance(
        {
            "router": {"source": "freiburg", "model": "qwen", "model_daily_token_budget": 100},
            # The lowest budget on a model applies.
            "history_agent": {"source": "freiburg", "model": "qwen", "model_daily_token_budget": 200},
            "custom_tool": {"source": "freiburg", "model": "openai:big", "model_daily_token_budget": 50},
            "olit": {"source": "freiburg", "model": "free", "model_daily_token_budget": 0},
            "jupyterlite": {"source": "e-infra", "model": "qwen"},
        },
        model=model,
    )

    async def run():
        # The same model name on another source has its own count.
        await governance.record(users[0].id, PLUGIN, "session", "jupyterlite", "qwen", 500, 0)
        governance.check_budget(users[0].id, "router", "qwen")
        await governance.record(users[0].id, AGENT, "session", "router", "qwen", 90, 10)
        with pytest.raises(TooManyRequestsException, match="qwen on freiburg"):
            governance.check_budget(users[0].id, "router", "qwen")
        with pytest.raises(TooManyRequestsException, match="qwen on freiburg"):
            await governance.admit(_user(users[0].id), AGENT, "history_agent", "qwen")
        # Other models on the source, and 0, are not limited.
        governance.check_budget(users[0].id, "router", "mistral")
        governance.check_budget(users[0].id, "olit", "free")
        # Agents record a model without its provider prefix.
        await governance.record(users[0].id, AGENT, "session", "custom_tool", "big", 50, 0)
        with pytest.raises(TooManyRequestsException, match="big on freiburg"):
            governance.check_budget(users[0].id, "custom_tool", "big")
        usage = governance.usage_today(users[0].id)
        assert [(row.source, row.model, row.total_tokens, row.daily_token_budget) for row in usage] == [
            (None, None, 650, None),
            ("e-infra", None, 500, None),
            ("freiburg", None, 150, None),
            ("freiburg", "big", 50, 50),
            ("freiburg", "qwen", 100, 100),
        ]

    asyncio.run(run())


def test_split_model_spec():
    assert split_model_spec("anthropic:claude-x") == ("anthropic", "claude-x")
    assert split_model_spec("openai:gpt-4o") == ("openai", "gpt-4o")
    assert split_model_spec("mxbai-embed-large:latest") == (None, "mxbai-embed-large:latest")
    assert split_model_spec("mistral/large") == (None, "mistral/large")


def test_job_checks_each_source_and_model_once(tmp_path):
    model, users = _model_with_users(tmp_path)
    governance = _governance(
        {
            "router": {"source": "freiburg", "model": "small", "daily_token_budget": 5000},
            "history_agent": {"source": "freiburg", "model": "big", "model_daily_token_budget": 100},
        },
        model=model,
    )

    async def run():
        job_check = governance.job_budget_check(users[0].id)
        await job_check("router", "small")
        await governance.record(users[0].id, AGENT, "session", "router", "small", 6300, 0)
        # A handoff to another model on the same source is not refused by the job's own tokens.
        await job_check("history_agent", "medium")
        await job_check("history_agent", "big")
        await governance.record(users[0].id, AGENT, "session", "history_agent", "big", 100, 0)
        await job_check("history_agent", "big")
        # A new job is refused by the source budget.
        with pytest.raises(TooManyRequestsException, match="freiburg exhausted"):
            await governance.job_budget_check(users[0].id)("history_agent", "big")

    asyncio.run(run())


def test_invalid_daily_token_budget():
    for key in ("daily_token_budget", "model_daily_token_budget"):
        for budget in (-1, "1000", 1.5, True):
            with pytest.raises(ConfigurationError, match=f"olit.{key}"):
                _governance({"olit": {key: budget}})


def _join(model, user, name, deleted=False):
    group = model.session.scalars(select(Group).where(Group.name == name)).first() or Group(name=name)
    group.deleted = deleted
    model.session.add(UserGroupAssociation(user, group))
    model.session.commit()


def test_group_budget_replaces_the_global_one(tmp_path):
    model, users = _model_with_users(tmp_path, count=3)
    governance = _governance(
        model=model, budget=100, group_budgets={"students": 50, "trainers": 200, "staff": UNLIMITED}
    )
    student, trainer, other = users
    _join(model, student, "students")
    _join(model, trainer, "students")
    _join(model, trainer, "trainers")
    _join(model, other, "unlisted")

    async def run():
        for user, tokens in ((student, 75), (trainer, 150), (other, 150)):
            await governance.record(user.id, AGENT, "session", "router", "model", tokens, 0)
        # 75 is under the global 100 but over the students' 50
        with pytest.raises(TooManyRequestsException):
            governance.check_budget(student.id, "router")
        # the highest of the user's groups wins
        governance.check_budget(trainer.id, "router")
        await governance.record(trainer.id, AGENT, "session", "router", "model", 50, 0)
        with pytest.raises(TooManyRequestsException):
            governance.check_budget(trainer.id, "router")
        # users in no listed group keep the global budget
        with pytest.raises(TooManyRequestsException):
            governance.check_budget(other.id, "router")
        # unlimited beats any other group value
        _join(model, student, "staff")
        governance.check_budget(student.id, "router")

    asyncio.run(run())


def test_group_budget_zero_blocks_ai(tmp_path):
    model, users = _model_with_users(tmp_path, count=2)
    governance = _governance(model=model, budget=100, group_budgets={"guests": 0, "students": 50})
    guest, student = users
    _join(model, guest, "guests")
    _join(model, student, "guests")
    _join(model, student, "students")

    async def run():
        with pytest.raises(InsufficientPermissionsException, match="not available"):
            governance.check_budget(guest.id, "router")
        # a more generous group wins over the blocking one
        governance.check_budget(student.id, "router")

    asyncio.run(run())
    with pytest.raises(InsufficientPermissionsException):
        governance.check(_user(guest.id), PLUGIN, "jupyterlite")
    blocked = governance.usage_today(guest.id)[0]
    assert (blocked.daily_token_budget, blocked.remaining_tokens, blocked.budget_percent) == (0, 0, 100)


def test_group_budget_when_global_unlimited_and_deleted_groups(tmp_path):
    model, users = _model_with_users(tmp_path, count=2)
    governance = _governance(model=model, group_budgets={"students": 50, "old": 1000})
    _join(model, users[0], "students")
    _join(model, users[0], "old", deleted=True)

    async def run():
        for user in users:
            await governance.record(user.id, AGENT, "session", "router", "model", 50, 0)
        with pytest.raises(TooManyRequestsException):
            governance.check_budget(users[0].id, "router")
        governance.check_budget(users[1].id, "router")

    asyncio.run(run())


def test_unlimited_group_budget_keeps_source_budgets(tmp_path):
    model, users = _model_with_users(tmp_path)
    governance = _governance(
        {"olit": {"source": "e-infra", "daily_token_budget": 100}, "router": {"source": "freiburg"}},
        model=model,
        budget=100,
        group_budgets={"staff": UNLIMITED},
    )
    _join(model, users[0], "staff")

    async def run():
        await governance.record(users[0].id, AGENT, "session", "router", "model", 150, 0)
        governance.check_budget(users[0].id, "router")
        await governance.record(users[0].id, PLUGIN, "session", "olit", "model", 100, 0)
        with pytest.raises(TooManyRequestsException, match="e-infra"):
            governance.check_budget(users[0].id, "olit")

    asyncio.run(run())


def test_usage_today_shows_the_group_budget(tmp_path):
    model, users = _model_with_users(tmp_path)
    _join(model, users[0], "students")

    async def record():
        await governance.record(users[0].id, AGENT, "session", "router", "model", 100, 10)

    governance = _governance(model=model, budget=1000, group_budgets={"students": 200})
    asyncio.run(record())
    everything = governance.usage_today(users[0].id)[0]
    assert (everything.daily_token_budget, everything.remaining_tokens, everything.budget_percent) == (200, 90, 55)
    governance = _governance(model=model, budget=1000, group_budgets={"students": UNLIMITED})
    everything = governance.usage_today(users[0].id)[0]
    assert (everything.daily_token_budget, everything.remaining_tokens, everything.budget_percent) == (None, None, None)


def test_invalid_group_daily_token_budgets():
    _governance(group_budgets={"students": UNLIMITED, "guests": 0})
    for group_budgets in (
        {"students": -1},
        {"students": "1000"},
        {"students": "Unlimited"},
        {"students": None},
        {"students": 1.5},
        {"students": True},
        ["students"],
    ):
        with pytest.raises(ConfigurationError, match="ai_group_daily_token_budgets"):
            _governance(group_budgets=group_budgets)
    with pytest.raises(ConfigurationError, match="quote it"):
        _governance(group_budgets={2024: 10})


def test_usage_today_matches_the_budget_check(tmp_path):
    model, users = _model_with_users(tmp_path)
    governance = _governance(
        {
            "olit": {"source": "e-infra", "daily_token_budget": 100},
            "jupyterlite": {"source": "e-infra", "daily_token_budget": 300},
            "router": {"source": "freiburg"},
            "static_responses": "agents.yml",
        },
        model=model,
        budget=1000,
    )

    async def run():
        await governance.record(users[0].id, PLUGIN, "session", "jupyterlite", "big", 90, 10)
        await governance.record(users[0].id, AGENT, "session", "router", "big", 5, 5, estimated=True)
        with pytest.raises(TooManyRequestsException):
            governance.check_budget(users[0].id, "olit")

    asyncio.run(run())
    usage = {entry.source: entry for entry in governance.usage_today(users[0].id)}
    # sources with usage or a budget; the default server has neither
    assert list(usage) == [None, "e-infra", "freiburg"]
    assert (usage[None].total_tokens, usage[None].requests, usage[None].estimated) == (110, 2, 1)
    assert (usage[None].daily_token_budget, usage[None].remaining_tokens, usage[None].budget_percent) == (1000, 890, 11)
    e_infra = usage["e-infra"]
    assert (e_infra.total_tokens, e_infra.daily_token_budget, e_infra.remaining_tokens, e_infra.budget_percent) == (
        100,
        100,
        0,
        100,
    )
    assert usage["freiburg"].daily_token_budget is None and usage["freiburg"].remaining_tokens is None


def test_daily_usage_and_usage_by_user(tmp_path, monkeypatch):
    model, users = _model_with_users(tmp_path, 2)
    governance = _governance(model=model)
    today = now().date()
    with model.new_session() as session:
        session.add_all(
            [
                InferenceUsage(
                    user_id=users[0].id,
                    day=today - timedelta(days=days),
                    scope="plugin:olit",
                    model="big",
                    source="e-infra",
                    requests=1,
                    input_tokens=10 * (days + 1),
                    output_tokens=1,
                    estimated=0,
                )
                for days in (0, 1, 40)
            ]
            + [
                InferenceUsage(
                    user_id=users[1].id,
                    day=today,
                    scope="agent:router",
                    model="small",
                    source="freiburg",
                    requests=3,
                    input_tokens=500,
                    output_tokens=0,
                    estimated=1,
                )
            ]
        )
        session.commit()

    daily = governance.daily_usage(users[0].id, None, None)
    assert [(row.day, row.input_tokens) for row in daily] == [(today, 10), (today - timedelta(days=1), 20)]
    assert len(governance.daily_usage(users[0].id, today - timedelta(days=45), today)) == 3

    monkeypatch.setattr(Security, "security", IdEncodingHelper(id_secret="testing"), raising=False)
    overview = governance.usage_by_user(None, None)
    assert [(row.user_email, row.source, row.input_tokens, row.requests) for row in overview] == [
        ("user1@galaxy.test", "freiburg", 500, 3),
        ("user0@galaxy.test", "e-infra", 30, 2),
    ]
    assert overview[0].user_id == Security.security.encode_id(users[1].id)
    second_page = governance.usage_by_user(None, None, limit=1, offset=1)
    assert [row.user_email for row in second_page] == ["user0@galaxy.test"]

    with pytest.raises(RequestParameterInvalidException):
        governance.daily_usage(users[0].id, today, today - timedelta(days=1))
    with pytest.raises(RequestParameterInvalidException):
        governance.usage_by_user(today - timedelta(days=90), today)
