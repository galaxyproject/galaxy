import errno
import os
import subprocess
import sys
import tempfile
import time
import tracemalloc
from enum import StrEnum
from io import (
    BytesIO,
    StringIO,
)
from pathlib import Path

import pytest

from galaxy import util
from galaxy.util.json import safe_loads

REPO_ROOT = Path(__file__).resolve().parents[3]

SECTION_XML = """<?xml version="1.0" ?>
<section id="fasta_fastq_manipulation" name="Fasta Fastq Manipulation" version="">
    <tool file="toolshed.g2.bx.psu.edu/repos/peterjc/seq_filter_by_id/fb1313d79396/seq_filter_by_id/tools/seq_filter_by_id/seq_filter_by_id.xml" guid="toolshed.g2.bx.psu.edu/repos/peterjc/seq_filter_by_id/seq_filter_by_id/0.2.5">
        <tool_shed>
            toolshed.g2.bx.psu.edu
        </tool_shed>
    </tool>
</section>
"""


def test_strip_control_characters():
    s = "\x00bla"
    assert util.strip_control_characters(s) == "bla"


def test_stream_to_path(tmp_path):
    destination = tmp_path / "streamed"

    assert util.stream_to_path(BytesIO(b"streamed content"), destination) == destination
    assert destination.read_bytes() == b"streamed content"


def test_stream_to_open_named_file_compatibility(tmp_path):
    destination = tmp_path / "streamed"
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT)

    assert util.stream_to_open_named_file(BytesIO(b"streamed content"), fd, destination) == destination
    assert destination.read_bytes() == b"streamed content"
    with pytest.raises(OSError):
        os.fstat(fd)


def test_filesystem_safe_string():
    assert util.filesystem_safe_string(".sample/data") == "sample_data"
    assert util.filesystem_safe_string("café") == "café"
    assert util.filesystem_safe_string("...") == ""
    assert util.filesystem_safe_string("...", fallback="_") == "_"
    assert util.filesystem_safe_string("a" * 256).endswith("..")
    assert len(util.filesystem_safe_string("a" * 256)) == 255


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        ("Plain HDA", "Plain_HDA"),
        ("../etc/passwd", "_etc_passwd"),
        ("..\\etc\\passwd", "_etc_passwd"),
        (".", "_"),
        ("..", "_"),
        ("...", "_"),
        ("---", "_"),
        (".-.", "_"),
        ("-.hidden", "hidden"),
        (".-hidden", "hidden"),
        ("café", "caf_"),
        ("NUL", "_NUL"),
        ("CON.txt", "_CON.txt"),
        ("name.", "name"),
        ("x\x00y", "xy"),
        ("x\ny", "x_y"),
    ],
)
def test_safe_filename_component(identifier, expected):
    assert util.safe_filename_component(identifier) == expected
    assert util.safe_filename_component(identifier) == expected


def test_safe_filename_component_is_bounded_but_not_unique():
    assert util.safe_filename_component("a/b") == util.safe_filename_component("a:b") == "a_b"
    safe_identifier = util.safe_filename_component("a" * 255, max_len=20)
    assert safe_identifier == f"{'a' * 18}__"
    assert len(safe_identifier) == 20


def test_parse_xml_string():
    section = util.parse_xml_string(SECTION_XML)
    _verify_section(section)


def test_parse_xml_file():
    with tempfile.NamedTemporaryFile(mode="w") as tmp:
        tmp.write(SECTION_XML)
        tmp.flush()
        section = util.parse_xml(tmp.name).getroot()
    _verify_section(section)


def _verify_section(section):
    tool = next(iter(section))
    assert sorted(tool.items()) == [
        (
            "file",
            "toolshed.g2.bx.psu.edu/repos/peterjc/seq_filter_by_id/fb1313d79396/seq_filter_by_id/tools/seq_filter_by_id/seq_filter_by_id.xml",
        ),
        ("guid", "toolshed.g2.bx.psu.edu/repos/peterjc/seq_filter_by_id/seq_filter_by_id/0.2.5"),
    ]
    assert next(iter(tool)).text == "toolshed.g2.bx.psu.edu"


def test_xml_to_string():
    section = util.parse_xml_string(SECTION_XML)
    s = util.xml_to_string(section)
    assert len(s.split("\n")) == 1


def test_xml_to_string_pretty():
    section = util.parse_xml_string(SECTION_XML)
    s = util.xml_to_string(section, pretty=True)
    PRETTY = """<?xml version="1.0" ?>
<section id="fasta_fastq_manipulation" name="Fasta Fastq Manipulation" version="">
    <tool file="toolshed.g2.bx.psu.edu/repos/peterjc/seq_filter_by_id/fb1313d79396/seq_filter_by_id/tools/seq_filter_by_id/seq_filter_by_id.xml" guid="toolshed.g2.bx.psu.edu/repos/peterjc/seq_filter_by_id/seq_filter_by_id/0.2.5">
        <tool_shed>toolshed.g2.bx.psu.edu</tool_shed>
    </tool>
</section>"""
    assert s == PRETTY


def test_parse_xml_enoent():
    with tempfile.NamedTemporaryFile() as temp:
        path = temp.name
    with pytest.raises(IOError) as excinfo:
        util.parse_xml(path)
    assert excinfo.value.errno == errno.ENOENT


def test_clean_multiline_string():
    x = util.clean_multiline_string("""
        a
        b
        c
""")
    assert x == "a\nb\nc\n"


def test_iter_start_of_lines():
    assert list(util.iter_start_of_line(StringIO("\n1\n\n12\n123\n1234\n"), 1)) == ["\n", "1", "\n", "1", "1", "1"]


def test_safe_loads():
    d: dict[str, str] = {}
    rval = safe_loads(d)
    assert rval == d
    assert rval is not d
    rval["foo"] = "bar"
    assert "foo" not in d
    s = '{"foo": "bar"}'
    assert safe_loads(s) == {"foo": "bar"}


def test_in_packages(monkeypatch):
    util_path = Path(util.__file__).parent
    assert util.in_packages() == (not str(util_path).endswith("lib/galaxy/util"))


def test_galaxy_directory(monkeypatch):
    galaxy_dir = util.galaxy_directory()
    assert os.path.isabs(galaxy_dir)
    assert os.path.isfile(os.path.join(galaxy_dir, "run.sh"))


def _fake_checkout(tmp_path: Path, source_marker: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "run.sh").touch()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "common_startup.sh").touch()
    marker = tmp_path / source_marker
    marker.parent.mkdir(parents=True)
    marker.touch()
    return tmp_path


@pytest.mark.parametrize("source_marker", ["lib/galaxy", "packages/util/pyproject.toml"])
def test_is_galaxy_root_accepts_old_and_new_source_layouts(tmp_path, source_marker):
    assert util.is_galaxy_root(_fake_checkout(tmp_path, source_marker))


def test_is_galaxy_root_rejects_unrelated_directory(tmp_path):
    assert not util.is_galaxy_root(tmp_path)


def test_galaxy_directory_from_package_source_outside_checkout(tmp_path):
    env = os.environ.copy()
    env.pop("GALAXY_INCLUDES_ROOT", None)
    env["PYTHONPATH"] = str(REPO_ROOT / "packages" / "util" / "src")
    result = subprocess.run(
        [sys.executable, "-c", "from galaxy.util import galaxy_directory; print(galaxy_directory())"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == str(REPO_ROOT)


def test_import_galaxy_util_does_not_resolve_checkout(tmp_path):
    env = os.environ.copy()
    env.pop("GALAXY_INCLUDES_ROOT", None)
    env["PYTHONPATH"] = str(REPO_ROOT / "lib")
    result = subprocess.run(
        [sys.executable, "-c", "import galaxy.util; print(galaxy.util._source_checkout.cache_info().currsize)"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "0"


def test_galaxy_directory_prefers_includes_root(monkeypatch, tmp_path):
    includes_root = _fake_checkout(tmp_path / "includes", "lib/galaxy")
    module_root = _fake_checkout(tmp_path / "module", "lib/galaxy")
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", str(includes_root))
    monkeypatch.setattr(util, "_source_checkout", lambda: module_root)
    monkeypatch.chdir(module_root)
    assert util.galaxy_directory() == str(includes_root)


def test_galaxy_directory_uses_module_checkout_before_cwd(monkeypatch, tmp_path):
    module_root = _fake_checkout(tmp_path / "module", "lib/galaxy")
    cwd_root = _fake_checkout(tmp_path / "cwd", "lib/galaxy")
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", None)
    monkeypatch.setattr(util, "_source_checkout", lambda: module_root)
    monkeypatch.chdir(cwd_root)
    assert util.galaxy_directory() == str(module_root)


def test_galaxy_directory_falls_back_to_cwd(monkeypatch, tmp_path):
    cwd_root = _fake_checkout(tmp_path / "cwd", "packages/util/pyproject.toml")
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", None)
    monkeypatch.setattr(util, "_source_checkout", lambda: None)
    monkeypatch.chdir(cwd_root)
    assert Path(util.galaxy_directory()).resolve() == cwd_root.resolve()


def test_galaxy_directory_raises_without_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", None)
    monkeypatch.setattr(util, "_source_checkout", lambda: None)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(util.GalaxyRootNotFound):
        util.galaxy_directory()


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation requires privileges")
def test_source_checkout_keeps_symlink_path(tmp_path, monkeypatch):
    checkout_link = tmp_path / "server"
    checkout_link.symlink_to(REPO_ROOT, target_is_directory=True)
    monkeypatch.setattr(util, "__file__", str(checkout_link / "lib" / "galaxy" / "util" / "__init__.py"))
    util._source_checkout.cache_clear()
    try:
        assert util._source_checkout() == checkout_link
    finally:
        util._source_checkout.cache_clear()


def test_galaxy_root_path_is_lazy(monkeypatch, tmp_path):
    root = _fake_checkout(tmp_path / "root", "lib/galaxy")
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", str(root))
    assert util.galaxy_root_path == root


def test_config_directories_from_setting_resolves_relative_paths_at_call_time(monkeypatch, tmp_path):
    root = _fake_checkout(tmp_path / "root", "lib/galaxy")
    plugins = root / "plugins"
    plugins.mkdir()
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", str(root))
    assert util.config_directories_from_setting("plugins") == [str(plugins)]


def test_config_directories_from_setting_uses_explicit_root_without_checkout(monkeypatch, tmp_path):
    root = tmp_path / "root"
    plugins = root / "plugins"
    plugins.mkdir(parents=True)
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", None)
    monkeypatch.setattr(util, "_source_checkout", lambda: None)
    monkeypatch.chdir(tmp_path)
    assert util.config_directories_from_setting("plugins", root) == [str(plugins)]


def test_config_directories_from_setting_absolute_path_needs_no_checkout(monkeypatch, tmp_path):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    monkeypatch.setattr(util, "GALAXY_INCLUDES_ROOT", None)
    monkeypatch.setattr(util, "_source_checkout", lambda: None)
    monkeypatch.chdir(tmp_path)
    assert util.config_directories_from_setting(str(plugins)) == [str(plugins)]


def test_listify() -> None:
    assert util.listify(None) == []
    assert util.listify(False) == []
    assert util.listify(True) == [True]
    assert util.listify("foo") == ["foo"]
    assert util.listify("foo, bar") == ["foo", " bar"]
    assert util.listify("foo, bar", do_strip=True) == ["foo", "bar"]
    list_ = [1, 2, 3]
    assert util.listify(list_) is list_
    assert util.listify((1, 2, 3)) == [1, 2, 3]
    s = {1, 2, 3}
    assert util.listify(s) == [s]
    d = {"a": 1, "b": 2, "c": 3}
    assert util.listify(d) == [d]
    o = object()
    assert util.listify(o) == [o]


def test_enum_values():
    class Stuff(StrEnum):
        A = "a"
        C = "c"
        B = "b"

    assert util.enum_values(Stuff) == ["a", "c", "b"]


DOI_VALID_VALUES = [
    "https://doi.org/10.1234/42",
    "doi.org/10.1234/42",
    "doi:10.1234/42",
    "doi:10.1234567890/42",  # longer prefix
    "doi:10.1234/42ab:%&*$//crazy-suffix/%/&/",
    "doi:10.1234/aa",
    "http://doi.org/10.1234/42",
    "stillvalid:10.1234/42",
    "dx.doi.org:10.1234/42",
    "https://dx.doi.org:10.1234/42",
    "httpss://dx.doi.org:10.1234/42",
]


@pytest.mark.parametrize("input", DOI_VALID_VALUES)
def test_validate_doi_pass(input):
    assert util.validate_doi(input)


DOI_INVALID_VALUES = [
    "doi:11.1234/42",
    "doi:101234/42",
    "doi:10. 1234/42",
    "doi:10.abc/42",
    "10.1234 /42/a b",
    "doi:10.1234/ 42",
    "doi:10.1234/42/a b",
]


@pytest.mark.parametrize("input", DOI_INVALID_VALUES)
def test_validate_doi_fail(input):
    assert not util.validate_doi(input)


def test_validate_doi_fail_too_long():
    long_suffix = "a" * (util.DOI_MAX_LENGTH - 12)
    doi = f"doi:10.1000/{long_suffix}"
    assert util.validate_doi(doi)
    assert not util.validate_doi(doi + "a")  # Increase length by 1 past max limit


@pytest.mark.parametrize(
    "input_name,expected_output",
    [
        # Existing documented behavior
        ("My Cool Object", "My-Cool-Object"),
        ("!My Cool Object!", "My-Cool-Object"),
        ("Hello\u20a9\u25ce\u0491\u029f\u217e", "Hello"),
        # Additional edge cases
        ("simple", "simple"),
        ("UPPERCASE", "UPPERCASE"),  # Note: lowercase applied separately
        ("with-dash", "with-dash"),
        ("with spaces", "with-spaces"),
        ("  multiple   spaces  ", "-multiple-spaces"),
        ("trailing!", "trailing"),
        ("!leading", "leading"),
        ("special@#$chars", "specialchars"),
        ("parentheses(test)", "parenthesestest"),
        ("Rincewind (Ankh-Morpork)", "Rincewind-Ankh-Morpork"),
    ],
)
def test_ready_name_for_url(input_name, expected_output):
    """Test that ready_name_for_url correctly sanitizes names for URL use."""
    assert util.ready_name_for_url(input_name) == expected_output


@pytest.mark.parametrize(
    "target,expected_substring",
    [
        ("normal.txt", 'filename="normal.txt"'),
        ("file.gz ", 'filename="file.gz"'),
        (" file.gz", 'filename="file.gz"'),
        (" file.gz ", 'filename="file.gz"'),
        ("Galaxy102-[name].fastqsanger.gz ", 'filename="Galaxy102-[name].fastqsanger.gz"'),
    ],
)
@pytest.mark.parametrize("disposition", ["attachment", "inline"])
def test_to_content_disposition(target, expected_substring, disposition):
    result = util.to_content_disposition(target, disposition=disposition)
    assert result.startswith(f"{disposition}; ")
    assert expected_substring in result
    # Ensure no trailing whitespace in the header value
    assert result == result.strip()


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://user:secret@example.org/a.bed", "https://example.org/a.bed"),
        ("https://user:secret@example.org", "https://example.org"),
        ("ftp://token@example.org:2121/a.bed", "ftp://example.org:2121/a.bed"),
        ("https://user:sec@ret@example.org/a.bed", "https://example.org/a.bed"),
        ("https://user:sec ret@example.org/a.bed?x=1#y", "https://example.org/a.bed?x=1#y"),
        ("drs://user:secret@drs.example.org/object", "drs://drs.example.org/object"),
        ("https://example.org/a.bed", "https://example.org/a.bed"),
        ("https://example.org/a@b.bed", "https://example.org/a@b.bed"),
        ("https://example.org?mail=a@b.org", "https://example.org?mail=a@b.org"),
        ("not a url", "not a url"),
    ],
)
def test_url_without_userinfo(url, expected):
    assert util.url_without_userinfo(url) == expected


@pytest.mark.parametrize(
    "text,url,expected",
    [
        ("port: 'secret@example.org'", "https://user:secret@example.org/a", "port: '***@example.org'"),
        ("port: 'ret@example.org'", "https://user:sec:ret@example.org/a", "port: '***@example.org'"),
        ("port: 'sec ret@example.org'", "https://user:sec%20ret@example.org/a", "port: '***@example.org'"),
        ("port: 'sec/ret@example.org'", "https://user:sec%2Fret@example.org/a", "port: '***@example.org'"),
        ("port: 'sec@ret@example.org'", "https://user:sec%40ret@example.org/a", "port: '***@example.org'"),
        ("port: 'sec'(,ret@example.org'", "https://user:sec'(,ret@example.org/a", "port: '***@example.org'"),
        ("for url: https://user:secret@example.org/a", "https://example.org/a", "for url: https://***@example.org/a"),
        ("HTTP Error 404: Not Found", "https://user:secret@example.org/a", "HTTP Error 404: Not Found"),
        ("https://example.org/a", "https://example.org/a", "https://example.org/a"),
        ("port: 'b c@example.org'", "https://user:a:b%20c@example.org/a", "port: '***@example.org'"),
        # Any text up to an "@" counts as userinfo, so an e-mail address in the reason is masked too.
        ("no mail for a@b.org", "https://example.org/a", "no mail for ***@b.org"),
    ],
)
def test_mask_userinfo_fragments(text, url, expected):
    assert util.mask_userinfo_fragments(text, url) == expected


def _best_cpu_seconds(func, args, number):
    best = float("inf")
    for _ in range(3):
        start = time.process_time()
        for _ in range(number):
            func(*args)
        best = min(best, time.process_time() - start)
    return best


@pytest.mark.parametrize(
    "build,size",
    [
        (lambda n: ("x" * n, "https://user:secret@example.org/a"), 100_000),
        (lambda n: ("a@b " * (n // 4), "https://user:secret@example.org/a"), 100_000),
        (lambda n: ("a/" * (n // 2), "https://user:secret@example.org/a"), 100_000),
        (lambda n: ("a" * n, f"https://user:{'a' * (n // 2)}b@example.org/a"), 100_000),
        (lambda n: (f"port: '{':' * n}@example.org'", f"https://{':' * n}@example.org/a"), 40_000),
    ],
    ids=["long-token", "many-at-tokens", "many-slashes", "long-userinfo", "many-colons"],
)
def test_mask_userinfo_fragments_is_linear(build, size):
    # Compare CPU times rather than check an absolute one, which a loaded CI runner can exceed. Four times the
    # input takes about four times as long if the masking is linear and sixteen times as long if it is quadratic.
    small, large = build(size // 4), build(size)
    number = 1
    while (small_seconds := _best_cpu_seconds(util.mask_userinfo_fragments, small, number)) < 0.01:
        number *= 2
    assert _best_cpu_seconds(util.mask_userinfo_fragments, large, number) < 8 * small_seconds


def test_mask_userinfo_fragments_memory_is_bounded():
    url = f"https://user{':x' * 4000}@example.org/a"
    tracemalloc.start()
    try:
        util.mask_userinfo_fragments(f"port: 'x@example.org' {'y' * 10_000}", url)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000


def test_mask_userinfo_fragments_masks_before_truncating():
    max_length = util.MASKED_TEXT_MAX_LENGTH
    # The secret starts just before the cut, so truncating first would leave part of it unmasked.
    text = f"{'p' * (max_length - 4)} secret@example.org"
    masked = util.mask_userinfo_fragments(text, "https://example.org/a")
    assert "sec" not in masked
    assert masked.endswith(" [truncated]")
    assert len(masked) == max_length + len(" [truncated]")
