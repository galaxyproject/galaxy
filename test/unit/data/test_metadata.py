import pytest

import galaxy.datatypes.registry as registry
import galaxy.model
import galaxy.model.mapping as mapping
from galaxy.datatypes.binary import (
    Bam,
    BamNative,
)
from galaxy.datatypes.tabular import (
    CSV,
    Sam,
)
from galaxy.datatypes.text import GeoJson
from galaxy.model import (
    custom_types,
    HistoryDatasetAssociation,
    LibraryDatasetDatasetAssociation,
    set_datatypes_registry,
)
from galaxy.model.custom_types import oversized_metadata

METADATA_LIMIT = 500


@pytest.fixture(scope="module")
def datatypes_registry():
    r = registry.Registry()
    r.load_datatypes()
    set_datatypes_registry(r)


@pytest.fixture
def sa_session(datatypes_registry):
    custom_types.MAX_METADATA_VALUE_SIZE = METADATA_LIMIT
    return mapping.init("/tmp", "sqlite:///:memory:", create_tables=True).session


def create_bed_data(sa_session, string_size):
    hda = HistoryDatasetAssociation(extension="bed")
    big_string = "0" * string_size
    sa_session.add(hda)
    hda.metadata.column_names = [big_string]
    assert hda.metadata.column_names
    sa_session.commit()
    return hda


def test_hda_below_limit(sa_session):
    hda = create_bed_data(sa_session=sa_session, string_size=1)
    assert len(hda.metadata.column_names[0]) == 1


def test_hda_above_limit(sa_session):
    hda = create_bed_data(sa_session=sa_session, string_size=1000)
    assert not hda.metadata.column_names


def test_get_if_set_returns_value_when_set(sa_session):
    hda = create_bed_data(sa_session=sa_session, string_size=1)
    assert hda.metadata.get_if_set("column_names") == ["0"]


def test_get_if_set_returns_default_when_unset(sa_session):
    hda = HistoryDatasetAssociation(extension="bed")
    sa_session.add(hda)
    sa_session.commit()
    assert hda.metadata.get_if_set("column_names") is None
    assert hda.metadata.get_if_set("column_names", []) == []


def test_get_if_set_returns_default_for_nonexistent_key(sa_session):
    hda = HistoryDatasetAssociation(extension="bed")
    sa_session.add(hda)
    sa_session.commit()
    assert hda.metadata.get_if_set("nonexistent_key") is None
    assert hda.metadata.get_if_set("nonexistent_key", "fallback") == "fallback"


COLUMNS = ("column_names", "column_types")
REFERENCES = ("reference_names", "reference_lengths")


def test_oversized_metadata_includes_the_rest_of_its_group():
    metadata = {"column_names": ["0" * 1000], "column_types": ["str"], "columns": 1}
    assert list(custom_types.oversized_metadata(metadata, METADATA_LIMIT)) == ["column_names"]
    assert list(custom_types.oversized_metadata(metadata, METADATA_LIMIT, (COLUMNS,))) == list(COLUMNS)
    assert custom_types.oversized_metadata({"column_types": ["str"]}, METADATA_LIMIT, (COLUMNS,)) == {}


def test_metadata_groups_are_declared_on_the_datatypes_that_store_them():
    assert CSV.metadata_groups == (COLUMNS,)
    assert BamNative.metadata_groups == Bam.metadata_groups == (REFERENCES,)
    assert Sam.metadata_groups == (COLUMNS, REFERENCES)
    assert GeoJson.metadata_groups == (("property_names", "property_types"),)


def test_hda_above_limit_drops_related_metadata(sa_session):
    hda = HistoryDatasetAssociation(extension="bed")
    sa_session.add(hda)
    hda.metadata.column_names = ["0" * 1000]
    hda.metadata.column_types = ["str"]
    hda.metadata.columns = 1
    sa_session.commit()
    assert hda._metadata is not None
    assert "column_names" not in hda._metadata and "column_types" not in hda._metadata
    assert hda.metadata.columns == 1


def test_ldda_above_limit_drops_related_metadata(sa_session):
    ldda = LibraryDatasetDatasetAssociation(extension="bam")
    sa_session.add(ldda)
    ldda.metadata.reference_names = ["0" * 1000]
    ldda.metadata.reference_lengths = [1]
    sa_session.commit()
    assert "reference_names" not in ldda._metadata and "reference_lengths" not in ldda._metadata


def test_datatype_without_groups_drops_only_the_oversized_key(sa_session):
    hda = HistoryDatasetAssociation(extension="txt")
    sa_session.add(hda)
    hda._metadata = {"column_names": ["0" * 1000], "column_types": ["str"]}
    sa_session.commit()
    assert list(hda._metadata) == ["column_types"]


def test_metadata_is_only_checked_when_it_changes(sa_session, monkeypatch):
    checked = []

    def counted(*args):
        checked.append(args)
        return oversized_metadata(*args)

    monkeypatch.setattr("galaxy.model.oversized_metadata", counted)
    hda = create_bed_data(sa_session=sa_session, string_size=1)
    checked.clear()
    hda.name = "renamed"
    sa_session.commit()
    assert checked == []
    hda.metadata.columns = 2
    sa_session.commit()
    assert len(checked) == 1


def test_metadata_groups_of_a_datatype_do_not_overlap(datatypes_registry):
    for datatype in galaxy.model._get_datatypes_registry().datatypes_by_extension.values():
        keys = [key for group in datatype.metadata_groups for key in group]
        assert len(keys) == len(set(keys)), type(datatype).__name__


def test_grouped_metadata_is_stored_together_after_an_in_place_change(sa_session):
    hda = create_bed_data(sa_session=sa_session, string_size=1)
    hda.metadata.column_types = ["str"]
    sa_session.commit()
    hda.metadata.column_names = ["1"]
    sa_session.commit()
    sa_session.expire_all()
    stored = sa_session.get(HistoryDatasetAssociation, hda.id)
    assert stored.metadata.column_names == ["1"] and stored.metadata.column_types == ["str"]
    stored.metadata.column_names = ["0" * 1000]
    sa_session.commit()
    sa_session.expire_all()
    reloaded = sa_session.get(HistoryDatasetAssociation, hda.id)
    assert "column_names" not in reloaded._metadata and "column_types" not in reloaded._metadata


def test_an_unset_size_limit_stores_grouped_metadata_whatever_its_size(sa_session, monkeypatch):
    monkeypatch.setattr(custom_types, "MAX_METADATA_VALUE_SIZE", None)
    hda = HistoryDatasetAssociation(extension="bed")
    sa_session.add(hda)
    hda.metadata.column_names = ["0" * 1000]
    hda.metadata.column_types = ["str"]
    sa_session.commit()
    sa_session.expire_all()
    stored = sa_session.get(HistoryDatasetAssociation, hda.id)
    assert stored.metadata.column_names == ["0" * 1000] and stored.metadata.column_types == ["str"]


def test_grouped_dropping_sizes_nothing_for_a_datatype_without_groups(sa_session, monkeypatch):
    sized = []

    def recorded(*args):
        sized.append(args[0])
        return oversized_metadata(*args)

    monkeypatch.setattr("galaxy.model.oversized_metadata", recorded)
    hda = HistoryDatasetAssociation(extension="txt")
    sa_session.add(hda)
    hda._metadata = {"column_names": ["0" * 1000], "data_lines": 1}
    sa_session.commit()
    assert sized == [{}]
