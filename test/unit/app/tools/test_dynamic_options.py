import pytest

from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.tools.data import ToolDataTableManager
from galaxy.tools.parameters import dynamic_options
from galaxy.tools.parameters.dynamic_options import DynamicOptions
from galaxy.tools.parameters.options import ParameterOption
from galaxy.util import XML
from galaxy.util.bunch import Bunch
from galaxy.work.context import WorkRequestContext


def get_from_url_option():
    tool_param = Bunch(
        tool=Bunch(
            app=Bunch(),
        ),
    )

    return DynamicOptions(
        XML("""
<options from_url="https://usegalaxy.org/api/genomes/dm6" request_method="POST">
    <request_headers type="json">
        {"x-api-key": "${__user__.extra_preferences.resource_api_key if $__user__ else "anon"}"}
    </request_headers>
    <request_body type="json">
        {"some_key": "some_value"}
    </request_body>
    <postprocess_expression type="ecma5.1"><![CDATA[${
        if (inputs) {
            return Object.values(inputs.chrom_info).map((v) => [v.chrom, v.len])
        } else {
            return [["The fallback value", "default"]]
        }
    }]]></postprocess_expression>
</options>
"""),
        tool_param,
    )


def test_dynamic_option_parsing():
    from_url_option = get_from_url_option()
    assert from_url_option.from_url_options
    assert from_url_option.from_url_options.from_url == "https://usegalaxy.org/api/genomes/dm6"


def test_dynamic_option_cache():
    app = MockApp()
    trans = WorkRequestContext(app=app)
    from_url_option = get_from_url_option()
    options = from_url_option.from_url_options
    assert options
    args = (options.from_url, options.request_method, options.request_body, '{"x-api-key": "anon"}')
    trans.set_cache_value(
        args,
        {
            "id": "dm6",
            "reference": True,
            "chrom_info": [{"chrom": "chr2L", "len": 23513712}],
            "prev_chroms": False,
            "next_chroms": False,
            "start_index": 0,
        },
    )
    assert from_url_option.get_options(trans, {}) == [ParameterOption("chr2L", "23513712", False)]


def test_hda_to_table_entries_without_dbkey():
    """A data-manager bundle whose table has no dbkey column (e.g. motus,
    dada2_species) must still yield a table entry - keyed by its ``value``
    column - so it can be consumed by a downstream tool in a workflow (the
    data-manager bundle chain). Previously such entries were dropped, leaving
    the downstream select param with "no legal values defined".

    The motus DM records the entry as a bare dict (not a one-element list), so
    exercise that shape here - iterating it directly would yield column names."""
    hda = Bunch(
        extra_files_path="/bundle/extra",
        _metadata={
            "data_tables": {
                "motus_db_versioned": {
                    "value": "db_from_2026-04-27T094930Z",
                    "version": "3.1.0",
                    "name": "mOTUs DB version 3.1.0",
                    "path": "db_from_2026-04-27T094930Z",
                }
            }
        },
    )
    entries = DynamicOptions.hda_to_table_entries(hda, "motus_db_versioned")
    assert list(entries) == ["db_from_2026-04-27T094930Z"]
    entry = entries["db_from_2026-04-27T094930Z"]
    # the path column is relocated under the bundle's extra_files_path
    assert entry["path"] == "/bundle/extra/db_from_2026-04-27T094930Z"
    assert entry["__hda__"] is hda


def test_hda_to_table_entries_prefers_dbkey():
    """When the table has a dbkey column it is still used as the entry key."""
    hda = Bunch(
        extra_files_path="/bundle/extra",
        _metadata={
            "data_tables": {
                "metaphlan_database_versioned": [
                    {
                        "value": "mpa_vJan21_CHOCOPhlAnSGB_202103-04042023",
                        "name": "MetaPhlAn clade-specific marker genes",
                        "dbkey": "mpa_vJan21_CHOCOPhlAnSGB_202103",
                        "path": "mpa_vJan21_CHOCOPhlAnSGB_202103",
                        "db_version": "SGB",
                    }
                ]
            }
        },
    )
    entries = DynamicOptions.hda_to_table_entries(hda, "metaphlan_database_versioned")
    assert list(entries) == ["mpa_vJan21_CHOCOPhlAnSGB_202103"]


def test_get_options_handles_missing_name_column():
    """Must fall back to value column if display name is missing."""
    tool_param = Bunch(tool=Bunch(app=Bunch()))

    opts = DynamicOptions(XML("<options/>"), tool_param)
    opts.columns = {"value": 0}

    opts.file_fields = [["hg38"], ["mm10"]]

    trans = WorkRequestContext(app=MockApp())
    options = opts.get_options(trans, {})

    # No KeyError, and name falls back to value when no name column exists.
    assert options == [
        ParameterOption("hg38", "hg38", False),
        ParameterOption("mm10", "mm10", False),
    ]


def test_get_field_by_name_for_value_uses_first_entry_for_duplicate_values():
    """Duplicate values must not be joined into a comma separated path."""
    tool_param = Bunch(tool=Bunch(app=Bunch()))

    opts = DynamicOptions(XML("<options/>"), tool_param)
    opts.columns = {"value": 0, "name": 1, "path": 2}
    opts.largest_index = 2
    opts.file_fields = [
        ["hg38", "Human (hg38)", "/local/hg38.fa"],
        ["hg38", "Human (hg38)", "/idc/hg38.fa"],
        ["mm10", "Mouse (mm10)", "/local/mm10.fa"],
    ]

    trans = WorkRequestContext(app=MockApp())
    assert opts.get_field_by_name_for_value("path", "hg38", trans, {}) == ["/local/hg38.fa"]
    # multiple selected values still resolve to one entry each
    assert opts.get_field_by_name_for_value("path", ["hg38", "mm10"], trans, {}) == [
        "/local/hg38.fa",
        "/local/mm10.fa",
    ]
    assert opts.get_field_by_name_for_value("path", "unknown", trans, {}) == []


@pytest.mark.parametrize("version", ["4.3", "5.0", "5.1"])
def test_merged_data_table_filters_versions_before_resolving_value(tmp_path, version):
    configs = []
    for source, versions in (("local", ["4.3"]), ("repository", ["5.0", "5.1"])):
        loc = tmp_path / f"{source}.loc"
        loc.write_text("".join(f"hg38\tHuman (hg38)\t{v}\t/indexes/{v}/hg38\n" for v in versions))
        config = tmp_path / f"{source}.xml"
        config.write_text(f"""<tables>
  <table name="snpeff">
    <columns>value, name, version, path</columns>
    <file path="{loc}" />
  </table>
</tables>""")
        configs.append(str(config))
    app = MockApp()
    app.tool_data_tables = ToolDataTableManager(tmp_path, ",".join(configs))
    opts = DynamicOptions(
        XML(f"""<options from_data_table="snpeff">
  <filter type="static_value" column="version" value="{version}" />
</options>"""),
        Bunch(tool=Bunch(app=app)),
    )
    trans = WorkRequestContext(app=app)
    for reload in (False, True):
        if reload:
            app.tool_data_tables.reload_tables()
        assert opts.get_options(trans, {}) == [ParameterOption("Human (hg38)", "hg38", False)]
        assert opts.get_field_by_name_for_value("path", "hg38", trans, {}) == [f"/indexes/{version}/hg38"]


@pytest.mark.parametrize("response", [ValueError("Expecting value"), None])
def test_from_url_failed_request_without_postprocess_gives_no_options(monkeypatch, response):
    def request(**kwargs):
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(dynamic_options, "request", request)
    from_url_option = DynamicOptions(
        XML("""<options from_url="https://example.org/options.json"/>"""),
        Bunch(tool=Bunch(app=Bunch())),
    )
    trans = WorkRequestContext(app=MockApp())
    assert from_url_option.get_options(trans, {}) == []
