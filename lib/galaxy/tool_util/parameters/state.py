from abc import (
    ABC,
    abstractmethod,
)
from collections.abc import Callable
from functools import cache
from typing import (
    Any,
    Literal,
)

from pydantic import BaseModel

from galaxy.tool_util_models.parameters import (
    create_job_internal_model,
    create_job_runtime_model,
    create_landing_request_internal_model,
    create_landing_request_model,
    create_relaxed_request_model,
    create_request_internal_dereferenced_model,
    create_request_internal_model,
    create_request_model,
    create_test_case_json_model,
    create_test_case_model,
    create_workflow_step_linked_model,
    create_workflow_step_model,
    StateRepresentationT,
    ToolParameterBundle,
    ToolParameterBundleModel,
    ToolParameterT,
)
from .model_validation import (
    validate_against_model,
)

HasToolParameters = list[ToolParameterT] | ToolParameterBundle
ParameterModelFactory = Callable[[], type[BaseModel]]


class ToolState(ABC):
    input_state: dict[str, Any]

    def __init__(self, input_state: dict[str, Any]):
        self.input_state = input_state

    def _validate(self, pydantic_model: type[BaseModel]) -> None:
        validate_against_model(pydantic_model, self.input_state)

    def validate(self, parameters: HasToolParameters, name: str | None = None) -> None:
        base_model = self.parameter_model_for(parameters, name=name)
        if base_model is None:
            raise NotImplementedError(
                f"Validating tool state against state representation {self.state_representation} is not implemented."
            )
        self._validate(base_model)

    @property
    @abstractmethod
    def state_representation(self) -> StateRepresentationT:
        """Get state representation of the inputs."""

    @classmethod
    def parameter_model_for(cls, parameters: HasToolParameters, name: str | None = None) -> type[BaseModel]:
        bundle: ToolParameterBundle
        if isinstance(parameters, list):
            bundle = ToolParameterBundleModel(parameters=parameters)
        else:
            bundle = parameters
        return cls._parameter_model_for(bundle, name=name)

    @classmethod
    def lazy_parameter_model_for(cls, parameters: HasToolParameters, name: str | None = None) -> ParameterModelFactory:
        """Return a function that builds this state's model on first call and reuses it afterwards.

        Building the model is expensive and it only depends on the parameters and the name, so share one
        factory wherever many states of a tool are validated. A failed build is retried on the next call.
        """

        @cache
        def build() -> type[BaseModel]:
            return cls.parameter_model_for(parameters, name=name)

        return build

    @classmethod
    @abstractmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        """Return a model type for this tool state kind."""


class RelaxedRequestToolState(ToolState):
    state_representation: Literal["relaxed_request"] = "relaxed_request"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_relaxed_request_model(parameters, name)


class RequestToolState(ToolState):
    state_representation: Literal["request"] = "request"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_request_model(parameters, name)


class RequestInternalToolState(ToolState):
    state_representation: Literal["request_internal"] = "request_internal"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_request_internal_model(parameters, name)


class LandingRequestToolState(ToolState):
    state_representation: Literal["landing_request"] = "landing_request"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_landing_request_model(parameters, name)


class LandingRequestInternalToolState(ToolState):
    state_representation: Literal["landing_request_internal"] = "landing_request_internal"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_landing_request_internal_model(parameters, name)


class RequestInternalDereferencedToolState(ToolState):
    state_representation: Literal["request_internal_dereferenced"] = "request_internal_dereferenced"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_request_internal_dereferenced_model(parameters, name)


class JobInternalToolState(ToolState):
    state_representation: Literal["job_internal"] = "job_internal"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_job_internal_model(parameters, name)


class JobRuntimeToolState(ToolState):
    state_representation: Literal["job_runtime"] = "job_runtime"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_job_runtime_model(parameters, name)


class TestCaseToolState(ToolState):
    state_representation: Literal["test_case_xml"] = "test_case_xml"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_test_case_model(parameters, name)


class TestCaseJsonToolState(ToolState):
    state_representation: Literal["test_case_json"] = "test_case_json"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_test_case_json_model(parameters, name)


class WorkflowStepToolState(ToolState):
    state_representation: Literal["workflow_step"] = "workflow_step"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_workflow_step_model(parameters, name)


class WorkflowStepLinkedToolState(ToolState):
    state_representation: Literal["workflow_step_linked"] = "workflow_step_linked"

    @classmethod
    def _parameter_model_for(cls, parameters: ToolParameterBundle, name: str | None = None) -> type[BaseModel]:
        return create_workflow_step_linked_model(parameters, name)
