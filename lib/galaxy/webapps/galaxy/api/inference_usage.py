"""API operations on the inference usage Galaxy records per user."""

from datetime import date

from fastapi import Query

from galaxy.managers.context import ProvidesUserContext
from galaxy.managers.inference import InferenceGovernance
from galaxy.schema.inference import (
    InferenceSourceUsage,
    InferenceUsageRecord,
    InferenceUserUsage,
)
from galaxy.schema.schema import FlexibleUserIdType
from galaxy.webapps.galaxy.api import (
    depends,
    DependsOnTrans,
    Router,
)
from galaxy.webapps.galaxy.api.users import FlexibleUserIdPathParam
from galaxy.webapps.galaxy.services.users import UsersService

router = Router(tags=["inference usage"])

StartDateQueryParam: date | None = Query(None, description="First UTC day, default 29 days before end_date.")
EndDateQueryParam: date | None = Query(None, description="Last UTC day, default today.")


@router.cbv
class FastAPIInferenceUsage:
    inference_governance: InferenceGovernance = depends(InferenceGovernance)
    users_service: UsersService = depends(UsersService)

    @router.get(
        "/api/users/{user_id}/inference_usage",
        summary="Return the user's inference usage today, on all sources together and per source, with the budgets.",
        unstable=True,
    )
    def usage_today(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        user_id: FlexibleUserIdType = FlexibleUserIdPathParam,
    ) -> list[InferenceSourceUsage]:
        if user := self.users_service.get_user_full(trans, user_id, False):
            return self.inference_governance.usage_today(user.id)
        return []

    @router.get(
        "/api/users/{user_id}/inference_usage/daily",
        summary="Return the user's inference usage per day, plugin or agent, model and source.",
        unstable=True,
    )
    def daily_usage(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        user_id: FlexibleUserIdType = FlexibleUserIdPathParam,
        start_date: date | None = StartDateQueryParam,
        end_date: date | None = EndDateQueryParam,
    ) -> list[InferenceUsageRecord]:
        if user := self.users_service.get_user_full(trans, user_id, False):
            return self.inference_governance.daily_usage(user.id, start_date, end_date)
        return []

    @router.get(
        "/api/inference_usage",
        summary="Return each user's inference usage per model and source over a range of days, the most tokens first.",
        require_admin=True,
        unstable=True,
    )
    def usage_by_user(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        start_date: date | None = StartDateQueryParam,
        end_date: date | None = EndDateQueryParam,
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> list[InferenceUserUsage]:
        return self.inference_governance.usage_by_user(start_date, end_date, limit, offset)
