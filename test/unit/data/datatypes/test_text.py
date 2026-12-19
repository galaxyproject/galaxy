import json
from unittest import TestCase

import pytest

from galaxy.datatypes.sniff import FilePrefix
from galaxy.datatypes.text import (
    GeoJson,
    Ipynb,
    Topas,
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


GEOJSON_FEATURES = [
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {"id": 1}},
    {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
        "properties": {"name": "a"},
    },
]


@pytest.mark.parametrize(
    "content",
    [
        '{"type": "Feature", "geometry": {"type": "Point"',
        '{"type": "Feature", "geometry": null, "properties": {"n": ' + "1" * 4301 + "}}",
        '{"type": "Feature", "geometry": null, "properties": {"n": '
        + "[" * GeoJson.MAX_NESTING_DEPTH
        + "]" * GeoJson.MAX_NESTING_DEPTH
        + "}}",
    ],
)
def test_geojson_set_meta_invalid_json(tmp_path, content):
    metadata = _set_geojson_meta(tmp_path, content)
    assert not hasattr(metadata, "geometry_types")
    assert not hasattr(metadata, "property_names")
    assert not hasattr(metadata, "property_types")


@pytest.mark.parametrize(
    "content, end, geometry_types, property_names, property_types",
    [
        ({"type": "FeatureCollection", "features": GEOJSON_FEATURES}, '"Polygon"', ["Point"], ["id"], ["int"]),
        (
            {"features": GEOJSON_FEATURES, "type": "FeatureCollection"},
            '"type": "FeatureCollection"',
            ["Point", "Polygon"],
            ["id", "name"],
            ["int", "str"],
        ),
        (
            {"type": "FeatureCollection", "features": GEOJSON_FEATURES},
            None,
            ["Point", "Polygon"],
            ["id", "name"],
            ["int", "str"],
        ),
    ],
)
def test_geojson_set_meta_byte_budget(
    tmp_path, monkeypatch, content, end, geometry_types, property_names, property_types
):
    text = json.dumps(content)
    monkeypatch.setattr(GeoJson, "MAX_METADATA_BYTES", text.index(end) if end else len(text))
    metadata = _set_geojson_meta(tmp_path, text)
    assert metadata.geometry_types == geometry_types
    assert metadata.property_names == property_names
    assert metadata.property_types == property_types


def test_geojson_set_meta_property_name_count_limit(tmp_path, monkeypatch):
    properties = [{"a": 1, "b": "x", "c": 2}, {"a": 1.5, "d": 4}]
    features = [{"type": "Feature", "geometry": None, "properties": value} for value in properties]
    monkeypatch.setattr(GeoJson, "MAX_PROPERTY_NAMES", 2)
    metadata = _set_geojson_meta(tmp_path, {"type": "FeatureCollection", "features": features})
    assert metadata.property_names == ["a", "b"]
    assert metadata.property_types == ["float", "str"]


def test_geojson_set_meta_property_name_length_limit(tmp_path):
    kept, skipped = "k" * GeoJson.MAX_PROPERTY_NAME_LEN, "s" * (GeoJson.MAX_PROPERTY_NAME_LEN + 1)
    metadata = _set_geojson_meta(tmp_path, {"type": "Feature", "geometry": None, "properties": {skipped: 1, kept: 2}})
    assert metadata.property_names == [kept]
    assert metadata.property_types == ["int"]


@pytest.mark.parametrize(
    "content, expected",
    [
        pytest.param('includeFile = base.txt\ns:Ge/Box/Material = "Air"\n', True, id="include"),
        pytest.param("Ge/Box/HLX = 3. m\n", True, id="untyped"),
        pytest.param("dc:Ge/Box/RotX = 0. deg\n", True, id="changeable"),
        pytest.param('INCLUDEFILE = base.txt\nS:ge/box/material = "Air"\nGE/Box/HLX = 3. m\n', True, id="mixed-case"),
        pytest.param("includeFile = base.txt\n", False, id="include-only"),
        pytest.param("s:foo = bar\ni:n = 1\n", False, id="no-slash-in-names"),
        pytest.param("v:Ge/Box/HLX = 3. m\n", False, id="unknown-type"),
        pytest.param("d:Ge/Box/HLX = 3. m\nfoo = bar\n", False, id="other-assignment"),
    ],
)
def test_topas_sniffer(tmp_path, content, expected):
    path = tmp_path / "input.txt"
    path.write_text(content)
    assert Topas().sniff_prefix(FilePrefix(str(path))) is expected
