import json
from unittest import TestCase

import pytest

from galaxy.datatypes.text import (
    GeoJson,
    Ipynb,
)
from .util import (
    get_input_files,
    MockDataset,
)


class TestIpynbSniffer(TestCase):
    """Test the Jupyter notebook (Ipynb) datatype sniffer"""

    def setUp(self):
        self.ipynb_sniffer = Ipynb()

    def test_empty_metadata_bug_fix(self):
        """Test the specific bug fix: empty metadata dict should not cause rejection"""
        with get_input_files("1.ipynb") as input_files:
            notebook = input_files[0]
            assert self.ipynb_sniffer.sniff(notebook) is True  # type: ignore[attr-defined]


def _set_geojson_meta(tmp_path, content):
    path = tmp_path / "test.geojson"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(path))
    GeoJson().set_meta(dataset)  # type: ignore [arg-type]
    return dataset.metadata


@pytest.mark.parametrize(
    "content, geometry_types, property_names, property_types",
    [
        (
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
                        "properties": {"name": "a"},
                    },
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [0, 0]},
                        "properties": {"value": 1, "name": "b"},
                    },
                    {"type": "Feature", "geometry": None, "properties": None},
                ],
            },
            ["Point", "Polygon"],
            ["name", "value"],
            ["str", "int"],
        ),
        (
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
                "properties": {"id": 1},
            },
            ["LineString"],
            ["id"],
            ["int"],
        ),
        (
            {
                "properties": {"title": "x"},
                "geometry": {"type": "Polygon"},
                "features": [{"type": "Feature", "geometry": None, "properties": {"id": 1}}],
                "type": "FeatureCollection",
            },
            [],
            ["id"],
            ["int"],
        ),
        (
            {
                "type": "FeatureCollection",
                "features": [
                    {"type": "Feature", "geometry": None, "properties": {"site": {"name": "a", "depth": 3}, "id": 1}},
                    {"type": "Feature", "geometry": None, "properties": {"site": None, "id": 2}},
                ],
            },
            [],
            ["site", "id"],
            ["str", "int"],
        ),
        (
            {"features": [{"type": "Feature", "geometry": {"type": "Point"}, "properties": {"id": 1}}]},
            [],
            [],
            [],
        ),
        (
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [0, 0]},
                "properties": {"id": 1},
                "features": [{"type": "Feature", "geometry": {"type": "Polygon"}, "properties": {"name": "b"}}],
            },
            ["Point"],
            ["id"],
            ["int"],
        ),
        ({"type": "Feature", "geometry": None, "properties": "Point"}, [], [], []),
        ({"type": "Feature", "geometry": {"type": {"name": "a"}}, "properties": None}, [], [], []),
        ({"type": "Point", "coordinates": [0, 0]}, ["Point"], [], []),
        (
            {"type": "GeometryCollection", "geometries": [{"type": "Point", "coordinates": [0, 0]}]},
            ["GeometryCollection"],
            [],
            [],
        ),
    ],
)
def test_geojson_set_meta(tmp_path, content, geometry_types, property_names, property_types):
    metadata = _set_geojson_meta(tmp_path, content)
    assert metadata.geometry_types == geometry_types
    assert metadata.property_names == property_names
    assert metadata.property_types == property_types


@pytest.mark.parametrize(
    "values, property_type",
    [
        ([1, 2.5], "float"),
        ([[1], 2.5], "str"),
        ([[1], [2, 3]], "list"),
        (["a", None, "b"], "str"),
        ([1, "a"], "str"),
        ([1, ""], "str"),
        ([1.5, "NA"], "str"),
        ([1, None], "int"),
        ([None, None], "str"),
        ([True], "bool"),
        ([True, False], "bool"),
        ([True, None], "bool"),
        ([True, 1], "str"),
        ([False, 1.5], "str"),
        ([True, "yes"], "str"),
        ([True, [1]], "str"),
    ],
)
def test_geojson_set_meta_property_types(tmp_path, values, property_type):
    features = [{"type": "Feature", "geometry": None, "properties": {"field": value}} for value in values]
    metadata = _set_geojson_meta(tmp_path, {"type": "FeatureCollection", "features": features})
    assert metadata.property_types == [property_type]


def test_geojson_set_meta_property_names_with_dots(tmp_path):
    properties = {"a.b": 1.5, "a": {"b": "nested", "c": 1}, "c": "text"}
    metadata = _set_geojson_meta(tmp_path, {"type": "Feature", "geometry": None, "properties": properties})
    assert metadata.property_names == ["a.b", "a", "c"]
    assert metadata.property_types == ["float", "str", "str"]


def test_geojson_set_meta_invalid_json(tmp_path):
    metadata = _set_geojson_meta(tmp_path, '{"type": "Feature", "geometry": {"type": "Point"')
    assert not hasattr(metadata, "geometry_types")
    assert not hasattr(metadata, "property_names")
    assert not hasattr(metadata, "property_types")
