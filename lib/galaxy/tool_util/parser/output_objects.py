import abc
from collections.abc import Sequence
from typing import (
    Any,
    TYPE_CHECKING,
)

from typing_extensions import TypedDict

from galaxy.tool_util_models.tool_outputs import (
    ToolOutputBoolean as ToolOutputBooleanModel,
    ToolOutputCollection as ToolOutputCollectionModel,
    ToolOutputDataset as ToolOutputDataModel,
    ToolOutputFloat as ToolOutputFloatModel,
    ToolOutputInteger as ToolOutputIntegerModel,
    ToolOutputT as ToolOutputModel,
    ToolOutputText as ToolOutputTextModel,
)
from galaxy.util import Element
from galaxy.util.dictifiable import Dictifiable
from .output_actions import (
    ToolOutputActionApp,
    ToolOutputActionGroup,
)
from .output_collection_def import (
    dataset_collector_descriptions_from_output_dict,
    DatasetCollectionDescription,
)

if TYPE_CHECKING:
    from galaxy.tool_util.parser import ToolSource

if TYPE_CHECKING:
    from typing_extensions import TypeIs


class ChangeFormatModel(TypedDict):
    value: str | None
    format: str | None
    input: str | None
    input_dataset: str | None
    check_attribute: str | None


class ToolOutputBase(Dictifiable):
    name: str
    label: str | None
    hidden: bool
    precreate_directory: bool
    from_work_dir: str | None

    def __init__(
        self,
        name: str,
        output_type: str,
        label: str | None = None,
        filters: list[Element] | None = None,
        hidden: bool = False,
        from_expression: str | None = None,
    ) -> None:
        super().__init__()
        self.name = name
        self.output_type = output_type
        self.label = label
        self.filters = filters or []
        self.hidden = hidden
        self.collection = False
        self.from_expression = from_expression
        self.precreate_directory = False

    def to_dict(self, view="collection", value_mapper=None, app=None):
        return super().to_dict(view=view, value_mapper=value_mapper)

    @property
    def output_discover_patterns(self) -> list[str]:
        return []

    @property
    def filter_expressions(self) -> list[str]:
        return [(filter.text or "").strip() for filter in self.filters]

    @abc.abstractmethod
    def to_model(self) -> ToolOutputModel: ...


class ToolOutput(ToolOutputBase):
    """
    Represents an output datasets produced by a tool. For backward
    compatibility this behaves as if it were the tuple::

    (format, metadata_source, parent)
    """

    dict_collection_visible_keys = [
        "name",
        "format",
        "label",
        "hidden",
        "output_type",
        "format_source",
        "default_identifier_source",
        "metadata_source",
        "parent",
        "count",
        "from_work_dir",
    ]

    def __init__(
        self,
        name: str,
        format: str | None = None,
        format_source: str | None = None,
        metadata_source: str | None = None,
        parent: str | None = None,
        label: str | None = None,
        filters: list[Element] | None = None,
        actions: ToolOutputActionGroup | None = None,
        hidden: bool = False,
        implicit: bool = False,
        from_expression: str | None = None,
    ) -> None:
        super().__init__(
            name, output_type="data", label=label, filters=filters, hidden=hidden, from_expression=from_expression
        )
        self.format = format
        self.format_source = format_source
        self.metadata_source = metadata_source
        self.parent = parent
        self.actions = actions

        # Initialize default values
        self.change_format: list[ChangeFormatModel] = []
        self.implicit = implicit
        self.from_work_dir: str | None = None
        self.precreate_directory: bool = False
        self.dataset_collector_descriptions: list[DatasetCollectionDescription] = []
        self.default_identifier_source: str | None = None
        self.count: int | None = None

    # Tuple emulation

    def __len__(self) -> int:
        return 3

    def __getitem__(self, index):
        if index == 0:
            return self.format
        elif index == 1:
            return self.metadata_source
        elif index == 2:
            return self.parent
        else:
            raise IndexError(index)

    def __iter__(self):
        return iter((self.format, self.metadata_source, self.parent))

    def to_dict(self, view="collection", value_mapper=None, app=None):
        as_dict = super().to_dict(view=view, value_mapper=value_mapper, app=app)
        format = self.format
        if format and format != "input" and app:
            edam_format = app.datatypes_registry.edam_formats.get(self.format)
            as_dict["edam_format"] = edam_format
            edam_data = app.datatypes_registry.edam_data.get(self.format)
            as_dict["edam_data"] = edam_data
        if self.dataset_collector_descriptions:
            as_dict["discover_datasets"] = [d.to_dict() for d in self.dataset_collector_descriptions]
        else:
            as_dict["discover_datasets"] = []
        return as_dict

    def to_model(self) -> ToolOutputDataModel:
        return ToolOutputDataModel(
            type="data",
            name=self.name,
            label=self.label,
            hidden=self.hidden,
            filters=self.filter_expressions,
            format=self.format,
            format_source=self.format_source,
            metadata_source=self.metadata_source,
            discover_datasets=[d.to_model() for d in self.dataset_collector_descriptions],
            from_work_dir=self.from_work_dir,
            precreate_directory=self.precreate_directory,
        )

    @staticmethod
    def from_dict(name: str, output_dict: dict[str, Any], app: ToolOutputActionApp | None = None) -> "ToolOutput":
        output = ToolOutput(name)
        output.format = output_dict.get("format") or "data"
        output.change_format = []
        output.format_source = output_dict.get("format_source")
        output.default_identifier_source = output_dict.get("default_identifier_source")
        output.metadata_source = output_dict.get("metadata_source")
        output.parent = output_dict.get("parent")
        output.label = output_dict.get("label")
        output.count = output_dict.get("count", 1)
        output.filters = []
        output.from_work_dir = output_dict.get("from_work_dir")
        output.precreate_directory = output_dict.get("precreate_directory") or False
        output.hidden = output_dict.get("hidden") or False
        # TODO: implement tool output action group fixes
        if app is not None:
            output.actions = ToolOutputActionGroup(app, None)
        output.dataset_collector_descriptions = dataset_collector_descriptions_from_output_dict(output_dict)
        return output

    @property
    def output_discover_patterns(self) -> list[str]:
        return _merge_dataset_collector_descriptions_patterns(self.dataset_collector_descriptions)


class ToolExpressionOutput(ToolOutputBase):
    dict_collection_visible_keys = ("name", "format", "label", "hidden", "output_type")
    path: str | None

    def __init__(self, name, output_type, from_expression, label=None, filters=None, actions=None, hidden=False):
        super().__init__(name, output_type=output_type, label=label, filters=filters, hidden=hidden)
        self.from_expression = from_expression
        self.format = "expression.json"  # galaxy.datatypes.text.ExpressionJson.file_ext

        self.format_source = None
        self.metadata_source = None
        self.parent = None
        self.actions = actions

        # Initialize default values
        self.change_format = []
        self.implicit = False
        self.from_work_dir = None
        self.precreate_directory = False

        self.dataset_collector_descriptions = []

    def to_model(self) -> ToolOutputModel:
        model_class: (
            type[ToolOutputIntegerModel]
            | type[ToolOutputFloatModel]
            | type[ToolOutputBooleanModel]
            | type[ToolOutputTextModel]
        )
        model_type = self.output_type
        if self.output_type == "integer":
            model_class = ToolOutputIntegerModel
        elif self.output_type == "float":
            model_class = ToolOutputFloatModel
        elif self.output_type == "boolean":
            model_class = ToolOutputBooleanModel
        elif self.output_type == "text":
            model_class = ToolOutputTextModel
        assert model_class
        return model_class(
            type=model_type,
            name=self.name,
            label=self.label,
            hidden=self.hidden,
            filters=self.filter_expressions,
        )


class ToolOutputCollection(ToolOutputBase):
    """
    Represents a HistoryDatasetCollectionAssociation of output datasets produced
    by a tool.

    .. code-block::

        <outputs>
        <collection type="list" label="${tool.name} on ${on_string} fasta">
            <discover_datasets pattern="__name__" ext="fasta" visible="True" directory="outputFiles" />
        </collection>
        <collection type="paired" label="${tool.name} on ${on_string} paired reads">
            <data name="forward" format="fastqsanger" />
            <data name="reverse" format="fastqsanger"/>
        </collection>
        <outputs>
    """

    dict_collection_visible_keys = [
        "name",
        "format",
        "label",
        "hidden",
        "output_type",
        "default_format",
        "format_source",
        "metadata_source",
        "inherit_format",
        "inherit_metadata",
    ]

    def __init__(
        self,
        name: str,
        structure: "ToolOutputCollectionStructure",
        label: str | None = None,
        filters: list[Element] | None = None,
        hidden: bool = False,
        default_format: str = "data",
        default_format_source: str | None = None,
        default_metadata_source: str | None = None,
        inherit_format: bool = False,
        inherit_metadata: bool = False,
    ) -> None:
        super().__init__(name, output_type="collection", label=label, filters=filters, hidden=hidden)
        self.collection = True
        self.default_format = default_format
        self.structure = structure
        self.outputs: dict[str, ToolOutput] = {}

        self.inherit_format = inherit_format
        self.inherit_metadata = inherit_metadata

        self.metadata_source = default_metadata_source
        self.format_source = default_format_source
        self.change_format: list = []  # TODO: not implemented

    def known_outputs(self, inputs, type_registry):
        if self.dynamic_structure:
            return []

        # This line is probably not right - should verify structured_like
        # or have outputs and all outputs have name.
        if len(self.outputs) > 1:
            output_parts = [ToolOutputCollectionPart(self, k, v) for k, v in self.outputs.items()]
        else:
            collection_prototype = self.structure.collection_prototype(inputs, type_registry)

            def prototype_dataset_element_to_output(element, parent_ids=None):
                parent_ids = parent_ids or []
                name = element.element_identifier
                format = self.default_format
                if self.inherit_format:
                    format = element.dataset_instance.ext
                output = ToolOutput(
                    name,
                    format=format,
                    format_source=self.format_source,
                    metadata_source=self.metadata_source,
                    implicit=True,
                )
                if self.inherit_metadata:
                    output.metadata_source = element.dataset_instance
                return ToolOutputCollectionPart(
                    self,
                    element.element_identifier,
                    output,
                    parent_ids=parent_ids,
                )

            def prototype_collection_to_output(collection_prototype, parent_ids=None):
                parent_ids = parent_ids or []
                output_parts = []
                for element in collection_prototype.elements:
                    element_parts = []
                    if not element.is_collection:
                        element_parts.append(prototype_dataset_element_to_output(element, parent_ids))
                    else:
                        new_parent_ids = parent_ids[:] + [element.element_identifier]
                        element_parts.extend(prototype_collection_to_output(element.element_object, new_parent_ids))
                    output_parts.extend(element_parts)

                return output_parts

            output_parts = prototype_collection_to_output(collection_prototype)

        return output_parts

    @property
    def dynamic_structure(self) -> bool:
        return self.structure.dynamic

    @property
    def dataset_collector_descriptions(self):
        if not self.dynamic_structure:
            raise Exception("dataset_collector_descriptions called for output collection with static structure")
        return self.structure.dataset_collector_descriptions

    def to_dict(self, view="collection", value_mapper=None, app=None):
        as_dict = super().to_dict(view=view, value_mapper=value_mapper, app=app)
        as_dict["structure"] = self.structure.to_dict()
        return as_dict

    def to_model(self) -> ToolOutputCollectionModel:
        discover_datasets = []
        if self.structure.dataset_collector_descriptions:
            discover_datasets = [d.to_model() for d in self.structure.dataset_collector_descriptions]
        return ToolOutputCollectionModel(
            type="collection",
            name=self.name,
            label=self.label,
            hidden=self.hidden,
            filters=self.filter_expressions,
            format=self.default_format,
            format_source=self.format_source,
            metadata_source=self.metadata_source,
            collection_type=self.structure.collection_type,
            collection_type_source=self.structure.collection_type_source,
            collection_type_from_rules=self.structure.collection_type_from_rules,
            structured_like=self.structure.structured_like,
            discover_datasets=discover_datasets,
        )

    @staticmethod
    def from_dict(name: str, output_dict, app: ToolOutputActionApp | None = None) -> "ToolOutputCollection":
        structure = ToolOutputCollectionStructure.from_dict(output_dict["structure"])
        rval = ToolOutputCollection(
            name,
            structure=structure,
            label=output_dict.get("label", None),
            filters=[],
            hidden=output_dict.get("hidden", False),
            default_format=output_dict.get("default_format", "data"),
            default_format_source=output_dict.get("format_source", output_dict.get("default_format_source")),
            default_metadata_source=output_dict.get("metadata_source", output_dict.get("default_metadata_source")),
            inherit_format=output_dict.get("inherit_format", False),
            inherit_metadata=output_dict.get("inherit_metadata", False),
        )
        return rval

    @property
    def output_discover_patterns(self) -> list[str]:
        return self.structure.output_discover_patterns


def tool_output_is_collection(tool_output: ToolOutputBase) -> "TypeIs[ToolOutputCollection]":
    return tool_output.collection


def output_uses_tool_provided_metadata(output: ToolOutputBase) -> bool:
    """Whether an output explicitly opts in to reading galaxy.json."""
    if isinstance(output, ToolOutputCollection):
        if any(
            description.discover_via == "tool_provided_metadata"
            for description in output.structure.dataset_collector_descriptions or []
        ):
            return True
        return any(output_uses_tool_provided_metadata(child) for child in output.outputs.values())

    assert isinstance(output, (ToolOutput, ToolExpressionOutput))
    if output.format == "auto":
        return True
    return any(
        description.discover_via == "tool_provided_metadata" for description in output.dataset_collector_descriptions
    )


def tool_requests_provided_metadata(tool_source: "ToolSource", outputs: Sequence[ToolOutputBase]) -> bool:
    """Whether the tool or one of its outputs explicitly opts in to reading galaxy.json."""
    return tool_source.parse_provided_metadata_is_explicit() or any(
        output_uses_tool_provided_metadata(output) for output in outputs
    )


class ToolOutputCollectionStructure:
    collection_type: str | None
    collection_type_source: str | None
    collection_type_from_rules: str | None
    structured_like: str | None
    dataset_collector_descriptions: list[DatasetCollectionDescription] | None
    dynamic: bool

    def __init__(
        self,
        collection_type: str | None,
        collection_type_source: str | None = None,
        collection_type_from_rules: str | None = None,
        structured_like: str | None = None,
        dataset_collector_descriptions: list[DatasetCollectionDescription] | None = None,
        fields=None,
    ) -> None:
        self.collection_type = collection_type
        self.collection_type_source = collection_type_source
        self.collection_type_from_rules = collection_type_from_rules
        self.structured_like = structured_like
        self.dataset_collector_descriptions = dataset_collector_descriptions or []
        self.fields = fields
        if collection_type and collection_type_source:
            raise ValueError("Cannot set both type and type_source on collection output.")
        if (
            collection_type is None
            and structured_like is None
            and dataset_collector_descriptions is None
            and collection_type_source is None
            and collection_type_from_rules is None
        ):
            raise ValueError(
                "Output collection types must specify source of collection type information (e.g. structured_like or type_source)."
            )
        if dataset_collector_descriptions and (structured_like or collection_type_from_rules):
            raise ValueError(
                "Cannot specify dynamic structure (discover_datasets) and collection type attributes structured_like or collection_type_from_rules."
            )
        if collection_type == "record" and fields is None:
            raise ValueError("If record outputs are defined, fields must be defined as well.")
        if fields is not None and collection_type != "record":
            raise ValueError("If fields are specified for outputs, the collection type must be record.")
        self.dynamic = bool(dataset_collector_descriptions)

    def collection_prototype(self, inputs, type_registry):
        # either must have specified structured_like or something worse
        if self.structured_like:
            collection_prototype = inputs[self.structured_like].collection
        else:
            collection_type = self.collection_type
            assert collection_type
            collection_prototype = type_registry.prototype(collection_type, fields=self.fields)
            collection_prototype.collection_type = collection_type
        return collection_prototype

    def to_dict(self):
        discover_datasets: list[dict[str, Any]] = []
        if self.dataset_collector_descriptions:
            discover_datasets = [d.to_model().model_dump() for d in self.dataset_collector_descriptions]
        return {
            "collection_type": self.collection_type,
            "collection_type_source": self.collection_type_source,
            "collection_type_from_rules": self.collection_type_from_rules,
            "structured_like": self.structured_like,
            "discover_datasets": discover_datasets,
        }

    @staticmethod
    def from_dict(as_dict) -> "ToolOutputCollectionStructure":
        structure = ToolOutputCollectionStructure(
            collection_type=as_dict["collection_type"],
            collection_type_source=as_dict["collection_type_source"],
            collection_type_from_rules=as_dict["collection_type_from_rules"],
            structured_like=as_dict["structured_like"],
            dataset_collector_descriptions=dataset_collector_descriptions_from_output_dict(as_dict),
        )
        return structure

    @property
    def output_discover_patterns(self) -> list[str]:
        if not self.dataset_collector_descriptions:
            return []
        else:
            return _merge_dataset_collector_descriptions_patterns(self.dataset_collector_descriptions)


def _merge_dataset_collector_descriptions_patterns(
    dataset_collector_descriptions: list[DatasetCollectionDescription],
) -> list[str]:
    patterns = []
    for description in dataset_collector_descriptions:
        patterns.extend(description.discover_patterns)
    return patterns


class ToolOutputCollectionPart:
    def __init__(self, output_collection_def, element_identifier, output_def, parent_ids=None):
        parent_ids = parent_ids or []
        self.output_collection_def = output_collection_def
        self.element_identifier = element_identifier
        self.output_def = output_def
        self.parent_ids = parent_ids

    @property
    def effective_output_name(self):
        name = self.output_collection_def.name
        part_name = self.element_identifier
        effective_output_name = f"{name}|__part__|{part_name}"
        return effective_output_name

    @staticmethod
    def is_named_collection_part_name(name: str) -> bool:
        return "|__part__|" in name

    @staticmethod
    def split_output_name(name: str) -> list[str]:
        assert ToolOutputCollectionPart.is_named_collection_part_name(name)
        return name.split("|__part__|")


def from_tool_source(tool_source: "ToolSource") -> Sequence[ToolOutputModel]:
    tool_outputs, tool_output_collections = tool_source.parse_outputs(None)
    outputs = []
    for tool_output in tool_outputs.values():
        outputs.append(tool_output.to_model())
    # for tool_output_collection in tool_output_collections.values():
    #    outputs.append(tool_output_collection.to_model())
    return outputs
