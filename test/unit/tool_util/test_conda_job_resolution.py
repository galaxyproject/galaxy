from unittest.mock import Mock

from galaxy.tool_util.deps import DependencyManager
from galaxy.tool_util.deps.requirements import (
    ToolRequirement,
    ToolRequirements,
)
from galaxy.tool_util.deps.resolvers import NullDependency
from galaxy.tool_util.deps.resolvers.conda import (
    CondaDependency,
    CondaDependencyResolver,
    MergedCondaDependency,
)


def test_multi_requirement_job_uses_only_a_merged_conda_environment(tmp_path):
    manager = DependencyManager(str(tmp_path), app_config={"dependency_resolvers": []})
    conda = Mock(spec=CondaDependencyResolver)
    manager.dependency_resolvers = [conda]
    reqs = [ToolRequirement(name=name, type="package") for name in ("alpha", "beta")]
    requirements = ToolRequirements(reqs)
    conda.resolve_all.return_value = []
    conda.resolve.side_effect = [Mock(spec=CondaDependency), NullDependency()]

    assert manager.requirements_to_dependencies(requirements, job_directory=str(tmp_path)) == {}
    conda.resolve.assert_not_called()

    merged = [Mock(spec=MergedCondaDependency), Mock(spec=MergedCondaDependency)]
    conda.resolve_all.return_value = merged

    assert manager.requirements_to_dependencies(requirements, job_directory=str(tmp_path)) == dict(zip(reqs, merged))
    conda.resolve.assert_not_called()


def test_single_requirement_job_keeps_individual_conda_resolution(tmp_path):
    manager = DependencyManager(str(tmp_path), app_config={"dependency_resolvers": []})
    conda = Mock(spec=CondaDependencyResolver)
    manager.dependency_resolvers = [conda]
    requirement = ToolRequirement(name="alpha", type="package")
    conda.resolve_all.return_value = []
    dependency = Mock(spec=CondaDependency)
    conda.resolve.return_value = dependency

    assert manager.requirements_to_dependencies(ToolRequirements([requirement]), job_directory=str(tmp_path)) == {
        requirement: dependency
    }


def test_multi_requirement_job_tries_the_next_resolver_after_conda_misses(tmp_path):
    manager = DependencyManager(str(tmp_path), app_config={"dependency_resolvers": []})
    conda = Mock(spec=CondaDependencyResolver)
    conda.resolve_all.return_value = []
    fallback = Mock(spec=CondaDependencyResolver)
    requirements = [ToolRequirement(name=name, type="package") for name in ("alpha", "beta")]
    merged = [Mock(spec=MergedCondaDependency), Mock(spec=MergedCondaDependency)]
    fallback.resolve_all.return_value = merged
    manager.dependency_resolvers = [conda, fallback]

    resolved = manager.requirements_to_dependencies(ToolRequirements(requirements), job_directory=str(tmp_path))

    assert resolved == dict(zip(requirements, merged))
    conda.resolve.assert_not_called()
    fallback.resolve.assert_not_called()


def test_resolution_without_job_directory_keeps_individual_conda_resolution(tmp_path):
    manager = DependencyManager(str(tmp_path), app_config={"dependency_resolvers": []})
    conda = Mock(spec=CondaDependencyResolver)
    conda.resolve_all.return_value = []
    requirements = [ToolRequirement(name=name, type="package") for name in ("alpha", "beta")]
    installed = Mock(spec=CondaDependency)
    conda.resolve.side_effect = [installed, NullDependency()]
    manager.dependency_resolvers = [conda]

    assert manager.requirements_to_dependencies(ToolRequirements(requirements)) == {requirements[0]: installed}
