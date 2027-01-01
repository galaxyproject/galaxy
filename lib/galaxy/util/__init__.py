"""
Utility functions used systemwide.

"""

import binascii
import codecs
import collections
import errno
import importlib
import ipaddress
import itertools
import json
import os
import random
import re
import shutil
import smtplib
import ssl
import stat
import string
import sys
import tempfile
import textwrap
import threading
import time
import unicodedata
import uuid
import xml.dom.minidom
from collections.abc import (
    Iterable,
    Iterator,
    Mapping,
)
from datetime import (
    datetime,
    UTC,
)
from decimal import Decimal
from email.message import EmailMessage
from hashlib import md5
from os.path import relpath
from pathlib import Path
from shutil import which as which  # noqa: F401  # re-exported for galaxy-util users
from typing import (
    Any,
    cast,
    Literal,
    overload,
    Self,
    TYPE_CHECKING,
    TypeVar,
    Union,
)
from urllib.parse import (
    quote,
    SplitResult,
    unquote,
    urlencode,
    urlparse,
    urlsplit,
    urlunsplit,
)

from boltons.iterutils import (
    default_enter,
    remap,
)


def now() -> datetime:
    """
    Return the current time in UTC without any timezone information.
    """
    return datetime.now(UTC).replace(tzinfo=None)


try:
    import grp
except ImportError:
    # For Pulsar on Windows (which does not use the function that uses grp)
    grp = None  # type: ignore[assignment]
LXML_AVAILABLE = True
try:
    from lxml import etree
    from lxml.etree import DocumentInvalid

    # lxml.etree.Element is a function that returns a new instance of the
    # lxml.etree._Element class. This class doesn't have a proper __init__()
    # method, so we can add a __new__() constructor that mimicks the
    # xml.etree.ElementTree.Element initialization.
    class Element(etree._Element):
        def __new__(cls, tag, attrib={}, **extra) -> Self:  # noqa: B006
            return cast(Self, etree.Element(tag, attrib, **extra))

        def __iter__(self) -> Iterator[Self]:  # type: ignore[override]
            return cast(Iterator[Self], super().__iter__())

        def find(self, path: str, namespaces: Mapping[str, str] | None = None) -> Self | None:
            if (ret := super().find(path, namespaces)) is not None:
                return cast(Self, ret)
            else:
                return None

        def findall(self, path: str, namespaces: Mapping[str, str] | None = None) -> list[Self]:  # type: ignore[override]
            return cast(list[Self], super().findall(path, namespaces))

        def iterfind(self, path: str, namespaces: Mapping[str, str] | None = None) -> Iterator[Self]:
            return cast(Iterator[Self], super().iterfind(path, namespaces))

    def SubElement(parent: Element, tag: str, attrib: dict[str, str] | None = None, **extra) -> Element:
        return cast(Element, etree.SubElement(parent, tag, attrib, **extra))

    # lxml.etree.ElementTree is a function that returns a new instance of the
    # lxml.etree._ElementTree class. This class doesn't have a proper __init__()
    # method, so we can add a __new__() constructor that mimicks the
    # xml.etree.ElementTree.ElementTree initialization.
    class ElementTree(etree._ElementTree):
        def __new__(cls, element=None, file=None) -> Self:
            return cast(Self, etree.ElementTree(element, file=file))

        def getroot(self) -> Element:
            return cast(Element, super().getroot())

    def XML(text: str | bytes) -> Element:
        return cast(Element, etree.XML(text))

    class LocalOnlyResolver(etree.Resolver):
        def __init__(self, base_dir: Path):
            super().__init__()
            self.base_dir = base_dir.resolve()

        def resolve(self, system_url, public_id, context):
            requested_path = Path(system_url).resolve()

            try:
                requested_path.relative_to(self.base_dir)
            except ValueError:
                raise OSError(f"Blocked external entity: {requested_path} is outside {self.base_dir}")

            return self.resolve_filename(str(requested_path), context)

except ImportError:
    LXML_AVAILABLE = False
    import xml.etree.ElementTree as etree  # type: ignore[no-redef]
    from xml.etree.ElementTree import (  # type: ignore[assignment]  # noqa: F401
        Element,
        ElementTree,
        XML,
    )

    class DocumentInvalid(Exception):  # type: ignore[no-redef]
        pass


from . import requests
from .custom_logging import get_logger
from .inflection import Inflector
from .path import (  # noqa: F401
    safe_contains,
    safe_makedirs,
    safe_relpath,
    StrPath,
)
from .renamed_temporary_file import RenamedTemporaryFile
from .rst_to_html import rst_to_html  # noqa: F401

if TYPE_CHECKING:
    from galaxy.util.resources import Traversable

inflector = Inflector()

log = get_logger(__name__)
_lock = threading.RLock()

namedtuple = collections.namedtuple

CHUNK_SIZE = 65536  # 64k

DATABASE_MAX_STRING_SIZE = 32768
DATABASE_MAX_STRING_SIZE_PRETTY = "32K"

DEFAULT_SOCKET_TIMEOUT = 600

gzip_magic = b"\x1f\x8b"
bz2_magic = b"BZh"
xz_magic = b"\xfd7zXZ\x00"
DEFAULT_ENCODING = os.environ.get("GALAXY_DEFAULT_ENCODING", "utf-8")
NULL_CHAR = b"\x00"
BINARY_CHARS = [NULL_CHAR]
FILENAME_VALID_CHARS = ".,^_-()[]0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

RW_R__R__ = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH
RWXR_XR_X = stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
RWXRWXRWX = stat.S_IRWXU | stat.S_IRWXG | stat.S_IRWXO

defaultdict = collections.defaultdict

UNKNOWN = "unknown"

DOI_MAX_LENGTH = 200  # This is a reasonable limit. The DOI spec does not set a limit.


@overload
def remove_protocol_from_url(url: None) -> None: ...


@overload
def remove_protocol_from_url(url: str) -> str: ...


def remove_protocol_from_url(url):
    """Supplied URL may be null, if not ensure http:// or https://
    etc... is stripped off.
    """
    if url is None:
        return url

    # We have a URL
    if url.find("://") > 0:
        new_url = url.split("://")[1]
    else:
        new_url = url
    return new_url.rstrip("/")


def is_binary(value):
    """
    File is binary if it contains a null-byte by default (e.g. behavior of grep, etc.).
    This may fail for utf-16 files, but so would ASCII encoding.
    >>> is_binary( string.printable )
    False
    >>> is_binary( b'\\xce\\x94' )
    False
    >>> is_binary( b'\\x00' )
    True
    """
    value = smart_str(value)
    for binary_char in BINARY_CHARS:
        if binary_char in value:
            return True
    return False


def is_uuid(value):
    """
    This method returns True if value is a UUID, otherwise False.
    >>> is_uuid( "123e4567-e89b-12d3-a456-426655440000" )
    True
    >>> is_uuid( "0x3242340298902834" )
    False
    """
    uuid_re = re.compile("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    if re.match(uuid_re, str(value)):
        return True
    else:
        return False


def is_valid_uuid_v4(uuid_str: str) -> bool:
    """Check if a string is a valid UUID v4."""
    try:
        u = uuid.UUID(uuid_str)
        return u.version == 4
    except ValueError:
        return False


def directory_hash_id(id):
    """

    >>> directory_hash_id( 100 )
    ['000']
    >>> directory_hash_id( "90000" )
    ['090']
    >>> directory_hash_id("777777777")
    ['000', '777', '777']
    >>> directory_hash_id("135ee48a-4f51-470c-ae2f-ce8bd78799e6")
    ['1', '3', '5']
    """
    s = str(id)
    len_s = len(s)
    # Shortcut -- ids 0-999 go under ../000/
    if len_s < 4:
        return ["000"]
    if not is_uuid(s):
        # Pad with zeros until a multiple of three
        padded = ((3 - len_s % 3) * "0") + s
        # Drop the last three digits -- 1000 files per directory
        padded = padded[:-3]
        # Break into chunks of three
        return [padded[i * 3 : (i + 1) * 3] for i in range(len(padded) // 3)]
    else:
        # assume it is a UUID
        return list(iter(s[0:3]))


def get_charset_from_http_headers(headers, default=None):
    rval = headers.get("content-type", None)
    if rval and "charset=" in rval:
        rval = rval.split("charset=")[-1].split(";")[0].strip()
        if rval:
            return rval
    return default


def synchronized(func):
    """This wrapper will serialize access to 'func' to a single thread. Use it as a decorator."""

    def caller(*params, **kparams):
        _lock.acquire(True)  # Wait
        try:
            return func(*params, **kparams)
        finally:
            _lock.release()

    return caller


def iter_start_of_line(fh, chunk_size=None):
    """Iterate over fh and call readline(chunk_size)."""
    while True:
        data = fh.readline(chunk_size)
        if not data:
            break
        if not data.endswith("\n"):
            # Discard the rest of the line without reading it all into memory
            while True:
                line_rest = fh.readline(CHUNK_SIZE)
                if not line_rest or line_rest.endswith("\n"):
                    break
        yield data


def file_reader(fp, chunk_size=CHUNK_SIZE):
    """This generator yields the open file object in chunks (default 64k)."""
    while True:
        data = fp.read(chunk_size)
        if not data:
            break
        yield data


ItemType = TypeVar("ItemType")


def chunk_iterable(it: Iterable[ItemType], size: int = 1000) -> Iterator[tuple[ItemType, ...]]:
    """
    Break an iterable into chunks of ``size`` elements.

    >>> list(chunk_iterable([1, 2, 3, 4, 5, 6, 7], 3))
    [(1, 2, 3), (4, 5, 6), (7,)]
    """
    it = iter(it)
    while True:
        p = tuple(itertools.islice(it, size))
        if not p:
            break
        yield p


def unique_id(KEY_SIZE=128):
    """
    Generates an unique id

    >>> ids = [ unique_id() for i in range(1000) ]
    >>> len(set(ids))
    1000
    """
    random_bits = str(random.getrandbits(KEY_SIZE)).encode("UTF-8")
    return md5(random_bits).hexdigest()


def parse_xml(
    fname: Union[StrPath, "Traversable"],
    strip_whitespace: bool = True,
    remove_comments: bool = True,
    schemafname: StrPath | None = None,
) -> ElementTree:
    """Returns a parsed xml tree"""
    parser = None
    schema = None
    if LXML_AVAILABLE:
        parser = etree.XMLParser(resolve_entities=True, remove_comments=remove_comments)
        base_dir = Path(str(fname)).resolve().parent
        parser.resolvers.add(LocalOnlyResolver(base_dir))
        if schemafname:
            with open(str(schemafname), "rb") as schema_file:
                schema_root = etree.XML(schema_file.read())
                schema = etree.XMLSchema(schema_root)

    source = Path(fname) if isinstance(fname, (str, os.PathLike)) else fname
    try:
        with source.open("rb") as f:
            tree = cast(ElementTree, etree.parse(f, parser=parser))
        root = tree.getroot()
        if strip_whitespace:
            for elem in root.iter("*"):
                if elem.text is not None:
                    elem.text = elem.text.strip()
                if elem.tail is not None:
                    elem.tail = elem.tail.strip()
        if schema:
            schema.assertValid(tree)
    except etree.ParseError:
        log.exception("Error parsing file %s", fname)
        raise
    except DocumentInvalid:
        log.exception("Validation of file %s failed", fname)
        raise
    return tree


def parse_xml_string(xml_string: str, strip_whitespace: bool = True) -> Element:
    try:
        elem = XML(xml_string)
    except ValueError as e:
        if "strings with encoding declaration are not supported" in unicodify(e):
            # This happens with lxml for a string that starts with e.g. `<?xml version="1.0" encoding="UTF-8"?>`
            elem = XML(xml_string.encode("utf-8"))
        else:
            raise e
    if strip_whitespace:
        for sub_elem in elem.iter("*"):
            if sub_elem.text is not None:
                sub_elem.text = sub_elem.text.strip()
            if sub_elem.tail is not None:
                sub_elem.tail = sub_elem.tail.strip()
    return elem


def parse_xml_string_to_etree(xml_string: str, strip_whitespace: bool = True) -> ElementTree:
    return ElementTree(parse_xml_string(xml_string=xml_string, strip_whitespace=strip_whitespace))


def xml_to_string(elem: Element | None, pretty: bool = False) -> str:
    """
    Returns a string from an xml tree.
    """
    if elem is None:
        return ""
    try:
        xml_str = etree.tostring(elem, encoding="unicode")
    except TypeError as e:
        # we assume this is a comment
        if hasattr(elem, "text"):
            return f"<!-- {elem.text} -->\n"
        else:
            raise e
    if xml_str and pretty:
        pretty_string = xml.dom.minidom.parseString(xml_str).toprettyxml(indent="    ")
        return "\n".join(line for line in pretty_string.split("\n") if not re.match(r"^[\s\\nb\']*$", line))
    return xml_str


def xml_element_compare(elem1, elem2):
    if not isinstance(elem1, dict):
        elem1 = xml_element_to_dict(elem1)
    if not isinstance(elem2, dict):
        elem2 = xml_element_to_dict(elem2)
    return elem1 == elem2


def xml_element_list_compare(elem_list1, elem_list2):
    return [xml_element_to_dict(elem) for elem in elem_list1] == [xml_element_to_dict(elem) for elem in elem_list2]


def xml_element_to_dict(elem):
    rval = {}
    if elem.attrib:
        rval[elem.tag] = {}
    else:
        rval[elem.tag] = None

    sub_elems = list(elem)
    if sub_elems:
        sub_elem_dict = {}
        for sub_sub_elem_dict in map(xml_element_to_dict, sub_elems):
            for key, value in sub_sub_elem_dict.items():
                if key not in sub_elem_dict:
                    sub_elem_dict[key] = []
                sub_elem_dict[key].append(value)
        for key, value in sub_elem_dict.items():
            if len(value) == 1:
                rval[elem.tag][key] = value[0]
            else:
                rval[elem.tag][key] = value
    if elem.attrib:
        for key, value in elem.attrib.items():
            rval[elem.tag][f"@{key}"] = value

    if elem.text:
        text = elem.text.strip()
        if text and sub_elems or elem.attrib:
            rval[elem.tag]["#text"] = text
        else:
            rval[elem.tag] = text

    return rval


def pretty_print_xml(elem, level=0):
    pad = "    "
    i = "\n" + level * pad
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = i + pad + pad
        if not elem.tail or not elem.tail.strip():
            elem.tail = i
        for e in elem:
            pretty_print_xml(e, level + 1)
        if not elem.tail or not elem.tail.strip():
            elem.tail = i
    else:
        if level and (not elem.tail or not elem.tail.strip()):
            elem.tail = i + pad
    return elem


def get_file_size(value, default=None):
    try:
        # try built-in
        return os.path.getsize(value)
    except Exception:
        try:
            # try built-in one name attribute
            return os.path.getsize(value.name)
        except Exception:
            try:
                # try tell() of end of object
                offset = value.tell()
                value.seek(0, 2)
                rval = value.tell()
                value.seek(offset)
                return rval
            except Exception:
                # return default value
                return default


def shrink_stream_by_size(
    value, size, join_by=b"..", left_larger=True, beginning_on_size_error=False, end_on_size_error=False
):
    """
    Shrinks bytes read from `value` to `size`.

    `value` needs to implement tell/seek, so files need to be opened in binary mode.
    Returns unicode text with invalid characters replaced.
    """
    rval = b""
    join_by = smart_str(join_by)
    if get_file_size(value) > size:
        start = value.tell()
        len_join_by = len(join_by)
        min_size = len_join_by + 2
        if size < min_size:
            if beginning_on_size_error:
                rval = value.read(size)
                value.seek(start)
                return rval
            elif end_on_size_error:
                value.seek(-size, 2)
                rval = value.read(size)
                value.seek(start)
                return rval
            raise ValueError(f"With the provided join_by value ({join_by}), the minimum size value is {min_size}.")
        left_index = right_index = int((size - len_join_by) / 2)
        if left_index + right_index + len_join_by < size:
            if left_larger:
                left_index += 1
            else:
                right_index += 1
        rval = value.read(left_index) + join_by
        value.seek(-right_index, 2)
        rval += value.read(right_index)
    else:
        while True:
            data = value.read(CHUNK_SIZE)
            if not data:
                break
            rval += data
    return unicodify(rval)


def shrink_and_unicodify(stream):
    stream = unicodify(stream, strip_null=True) or ""
    if len(stream) > DATABASE_MAX_STRING_SIZE:
        stream = shrink_string_by_size(
            stream, DATABASE_MAX_STRING_SIZE, join_by="\n..\n", left_larger=True, beginning_on_size_error=True
        )
    return stream


def shrink_string_by_size(
    value, size, join_by="..", left_larger=True, beginning_on_size_error=False, end_on_size_error=False
):
    if len(value) > size:
        len_join_by = len(join_by)
        min_size = len_join_by + 2
        if size < min_size:
            if beginning_on_size_error:
                return value[:size]
            elif end_on_size_error:
                return value[-size:]
            raise ValueError(f"With the provided join_by value ({join_by}), the minimum size value is {min_size}.")
        left_index = right_index = int((size - len_join_by) / 2)
        if left_index + right_index + len_join_by < size:
            if left_larger:
                left_index += 1
            else:
                right_index += 1
        value = f"{value[:left_index]}{join_by}{value[-right_index:]}"
    return value


def pretty_print_time_interval(time=False, precise=False, utc=False):
    """
    Get a datetime object or a int() Epoch timestamp and return a
    pretty string like 'an hour ago', 'Yesterday', '3 months ago',
    'just now', etc
    credit: http://stackoverflow.com/questions/1551382/user-friendly-time-format-in-python
    """
    if utc:
        current_time = now()
    else:
        current_time = datetime.now()
    if isinstance(time, (int, float)):
        diff = current_time - datetime.fromtimestamp(time)
    elif isinstance(time, datetime):
        diff = current_time - time
    elif isinstance(time, str):
        try:
            time = datetime.strptime(time, "%Y-%m-%dT%H:%M:%S.%f")
        except ValueError:
            # MySQL may not support microseconds precision
            time = datetime.strptime(time, "%Y-%m-%dT%H:%M:%S")
        diff = current_time - time
    else:
        diff = current_time - current_time
    second_diff = diff.seconds
    day_diff = diff.days

    if day_diff < 0:
        return ""

    if precise:
        if day_diff == 0:
            if second_diff < 10:
                return "just now"
            if second_diff < 60:
                return str(second_diff) + " seconds ago"
            if second_diff < 120:
                return "a minute ago"
            if second_diff < 3600:
                return str(second_diff / 60) + " minutes ago"
            if second_diff < 7200:
                return "an hour ago"
            if second_diff < 86400:
                return str(second_diff / 3600) + " hours ago"
        if day_diff == 1:
            return "yesterday"
        if day_diff < 7:
            return str(day_diff) + " days ago"
        if day_diff < 31:
            return str(day_diff / 7) + " weeks ago"
        if day_diff < 365:
            return str(day_diff / 30) + " months ago"
        return str(day_diff / 365) + " years ago"
    else:
        if day_diff == 0:
            return "today"
        if day_diff == 1:
            return "yesterday"
        if day_diff < 7:
            return "less than a week"
        if day_diff < 31:
            return "less than a month"
        if day_diff < 365:
            return "less than a year"
        return "a few years ago"


# characters that are valid
valid_chars = set(string.ascii_letters + string.digits + " -=_.()/+*^,:?!")

# characters that are allowed but need to be escaped
mapped_chars = {
    ">": "__gt__",
    "<": "__lt__",
    "'": "__sq__",
    '"': "__dq__",
    "[": "__ob__",
    "]": "__cb__",
    "{": "__oc__",
    "}": "__cc__",
    "@": "__at__",
    "\n": "__cn__",
    "\r": "__cr__",
    "\t": "__tc__",
    "#": "__pd__",
}


def restore_text(text, character_map=mapped_chars):
    """Restores sanitized text"""
    if not text:
        return text
    for key, value in character_map.items():
        text = text.replace(value, key)
    return text


def sanitize_text(text, valid_characters=valid_chars, character_map=mapped_chars, invalid_character="X"):
    """
    Restricts the characters that are allowed in text; accepts both strings
    and lists of strings; non-string entities will be cast to strings.
    """
    if isinstance(text, list):
        return [
            sanitize_text(
                x, valid_characters=valid_characters, character_map=character_map, invalid_character=invalid_character
            )
            for x in text
        ]
    if not isinstance(text, str):
        text = smart_str(text)
    return _sanitize_text_helper(text, valid_characters=valid_characters, character_map=character_map)


def _sanitize_text_helper(text, valid_characters=valid_chars, character_map=mapped_chars, invalid_character="X"):
    """Restricts the characters that are allowed in a string"""

    out = []
    for c in text:
        if c in valid_characters:
            out.append(c)
        elif c in character_map:
            out.append(character_map[c])
        else:
            out.append(invalid_character)  # makes debugging easier
    return "".join(out)


def sanitize_lists_to_string(values, valid_characters=valid_chars, character_map=mapped_chars, invalid_character="X"):
    if isinstance(values, list):
        rval = []
        for value in values:
            rval.append(
                sanitize_lists_to_string(
                    value,
                    valid_characters=valid_characters,
                    character_map=character_map,
                    invalid_character=invalid_character,
                )
            )
        values = ",".join(rval)
    else:
        values = sanitize_text(
            values, valid_characters=valid_characters, character_map=character_map, invalid_character=invalid_character
        )
    return values


def sanitize_param(value, valid_characters=valid_chars, character_map=mapped_chars, invalid_character="X"):
    """Clean incoming parameters (strings or lists)"""
    if isinstance(value, str):
        return sanitize_text(
            value, valid_characters=valid_characters, character_map=character_map, invalid_character=invalid_character
        )
    elif isinstance(value, list):
        return [
            sanitize_text(
                x, valid_characters=valid_characters, character_map=character_map, invalid_character=invalid_character
            )
            for x in value
        ]
    else:
        raise Exception(f"Unknown parameter type ({type(value)})")


valid_filename_chars = set(string.ascii_letters + string.digits + "_.")
invalid_filenames = ["", ".", ".."]


def sanitize_for_filename(text, default=None):
    """
    Restricts the characters that are allowed in a filename portion; Returns default value or a unique id string if result is not a valid name.
    Method is overly aggressive to minimize possible complications, but a maximum length is not considered.
    """
    out = []
    for c in text:
        if c in valid_filename_chars:
            out.append(c)
        else:
            out.append("_")
    out = "".join(out)
    if out in invalid_filenames:
        if default is None:
            return sanitize_for_filename(str(unique_id()))
        return default
    return out


def find_instance_nested(item, instances):
    """
    Recursively find instances from lists, dicts, tuples.

    `instances` should be a tuple of valid instances.
    Returns a dictionary, where keys are the deepest key at which an instance has been found,
    and the value is the matched instance.
    """

    matches = {}

    def visit(path, key, value):
        if isinstance(value, instances):
            if key not in matches:
                matches[key] = value
        return key, value

    def enter(path, key, value):
        if isinstance(value, instances):
            return None, False
        return default_enter(path, key, value)

    remap(item, visit, reraise_visit=False, enter=enter)

    return matches


def mask_password_from_url(url):
    """
    Masks out passwords from connection urls like the database connection in galaxy.ini

    >>> mask_password_from_url( 'postgresql+psycopg://user:password@localhost/' )
    'postgresql+psycopg://user:********@localhost/'
    >>> mask_password_from_url( 'amqp://user:amqp@localhost' )
    'amqp://user:********@localhost'
    >>> mask_password_from_url( 'amqp://localhost')
    'amqp://localhost'
    """
    split = urlsplit(url)
    if split.password:
        if url.count(split.password) == 1:
            url = url.replace(split.password, "********")
        else:
            # This can manipulate the input other than just masking password,
            # so the previous string replace method is preferred when the
            # password doesn't appear twice in the url
            split = split._replace(
                netloc=split.netloc.replace(f"{split.username}:{split.password}", f"{split.username}:********")
            )
            url = urlunsplit(split)
    return url


# The authority ends at the first "/", "?" or "#"; its userinfo runs up to the last "@" in it.
URL_USERINFO_RE = re.compile(r"^([^:/?#]*://)[^/?#]*@")


def url_without_userinfo(url: str) -> str:
    """
    Remove the userinfo (``user:password@``) from the authority of ``url``, for messages that show the URL.

    >>> url_without_userinfo('https://user:secret@example.org/a.bed')
    'https://example.org/a.bed'
    >>> url_without_userinfo('https://example.org/a.bed?mail=a@b.org')
    'https://example.org/a.bed?mail=a@b.org'
    """
    return URL_USERINFO_RE.sub(r"\1", url, count=1)


# Userinfo may hold quotes, brackets, "," and ";", so only whitespace and "/" end a fragment.
USERINFO_FRAGMENT_BOUNDARY_RE = re.compile(r"([\s/]+)")
MASKED_TEXT_MAX_LENGTH = 4096


def mask_userinfo_fragments(text: str, url: str) -> str:
    """
    Mask what can be userinfo in ``text`` (anything up to an ``@``), for error messages that may quote part of ``url``.

    The userinfo of ``url`` is masked first: whole, from after its first ``:`` and from after its last ``:``, each
    also percent-decoded, as errors can quote it so. Then, in each fragment ended by whitespace or ``/``, the text
    before the last ``@`` is masked, so an e-mail address is masked too. Text longer than
    ``MASKED_TEXT_MAX_LENGTH`` is cut after masking.

    >>> mask_userinfo_fragments("nonnumeric port: 'sec ret@example.org'", 'https://user:sec%20ret@example.org/a')
    "nonnumeric port: '***@example.org'"
    >>> mask_userinfo_fragments('HTTP Error 404: Not Found', 'https://user:secret@example.org/a')
    'HTTP Error 404: Not Found'
    >>> mask_userinfo_fragments('no mail for a@b.org', 'https://example.org/a')
    'no mail for ***@b.org'
    """
    match = URL_USERINFO_RE.match(url)
    if match:
        userinfo = match.group(0)[len(match.group(1)) : -1]
        fragments: set[str] = set()
        for form in (userinfo, unquote(userinfo)):
            fragments.update((form, form.partition(":")[2], form.rpartition(":")[2]))
        for fragment in sorted(fragments, key=len, reverse=True):
            if fragment:
                text = text.replace(f"{fragment}@", "***@")
    # Even items are fragments, odd items the whitespace and "/" between them.
    parts = USERINFO_FRAGMENT_BOUNDARY_RE.split(text)
    for i in range(0, len(parts), 2):
        head, at, tail = parts[i].rpartition("@")
        quote = head[:1] if head[:1] in ("'", '"') else ""
        if at and len(head) > len(quote):
            parts[i] = f"{quote}***@{tail}"
    text = "".join(parts)
    if len(text) > MASKED_TEXT_MAX_LENGTH:
        text = f"{text[:MASKED_TEXT_MAX_LENGTH]} [truncated]"
    return text


def ready_name_for_url(raw_name: str) -> str:
    """General method to convert a string (i.e. object name) to a URL-ready
    slug.

    >>> ready_name_for_url( "My Cool Object" )
    'My-Cool-Object'
    >>> ready_name_for_url( "!My Cool Object!" )
    'My-Cool-Object'
    >>> ready_name_for_url( "Hello₩◎ґʟⅾ" )
    'Hello'
    """

    # Replace whitespace with '-'
    slug_base = re.sub(r"\s+", "-", raw_name)
    # Remove all non-alphanumeric characters.
    slug_base = re.sub(r"[^a-zA-Z0-9\-]", "", slug_base)
    # Remove trailing '-'.
    if slug_base.endswith("-"):
        slug_base = slug_base[:-1]
    return slug_base


def in_directory(file, directory, local_path_module=os.path):
    """
    Return true, if the common prefix of both is equal to directory
    e.g. /a/b/c/d.rst and directory is /a/b, the common prefix is /a/b.
    This function isn't used exclusively for security checks, but if it is
    used for such checks it is assumed that ``directory`` is a "trusted" path -
    supplied by Galaxy or by the admin and ``file`` is something generated by
    a tool, configuration, external web server, or user supplied input.

    local_path_module is used by Pulsar to check Windows paths while running on
    a POSIX-like system.
    """
    if local_path_module != os.path:
        _safe_contains = importlib.import_module(f"galaxy.util.path.{local_path_module.__name__}").safe_contains
    else:
        directory = os.path.realpath(directory)
        _safe_contains = safe_contains
    return _safe_contains(directory, file)


def merge_sorted_iterables(operator, *iterables):
    """

    >>> operator = lambda x: x
    >>> list( merge_sorted_iterables( operator, [1,2,3], [4,5] ) )
    [1, 2, 3, 4, 5]
    >>> list( merge_sorted_iterables( operator, [4, 5], [1,2,3] ) )
    [1, 2, 3, 4, 5]
    >>> list( merge_sorted_iterables( operator, [1, 4, 5], [2], [3] ) )
    [1, 2, 3, 4, 5]
    """
    first_iterable = iterables[0]
    if len(iterables) == 1:
        yield from first_iterable
    else:
        yield from __merge_two_sorted_iterables(
            operator, iter(first_iterable), merge_sorted_iterables(operator, *iterables[1:])
        )


def __merge_two_sorted_iterables(operator, iterable1, iterable2):
    unset = object()
    continue_merge = True
    next_1 = unset
    next_2 = unset
    while continue_merge:
        try:
            if next_1 is unset:
                next_1 = next(iterable1)
            if next_2 is unset:
                next_2 = next(iterable2)
            if operator(next_2) < operator(next_1):
                yield next_2
                next_2 = unset
            else:
                yield next_1
                next_1 = unset
        except StopIteration:
            continue_merge = False
    if next_1 is not unset:
        yield next_1
    if next_2 is not unset:
        yield next_2
    yield from iterable1
    yield from iterable2


class Params:
    """
    Stores and 'sanitizes' parameters. Alphanumeric characters and the
    non-alphanumeric ones that are deemed safe are let to pass through (see L{valid_chars}).
    Some non-safe characters are escaped to safe forms for example C{>} becomes C{__lt__}
    (see L{mapped_chars}). All other characters are replaced with C{X}.

    Operates on string or list values only (HTTP parameters).

    >>> values = { 'status':'on', 'symbols':[  'alpha', '<>', '$rm&#!' ]  }
    >>> par = Params(values)
    >>> par.status
    'on'
    >>> par.value == None      # missing attributes return None
    True
    >>> par.get('price', 0)
    0
    >>> par.symbols            # replaces unknown symbols with X
    ['alpha', '__lt____gt__', 'XrmX__pd__!']
    >>> sorted(par.flatten())  # flattening to a list
    [('status', 'on'), ('symbols', 'XrmX__pd__!'), ('symbols', '__lt____gt__'), ('symbols', 'alpha')]
    """

    # is NEVER_SANITIZE required now that sanitizing for tool parameters can be controlled on a per parameter basis and occurs via InputValueWrappers?
    NEVER_SANITIZE = ["file_data", "url_paste", "URL", "filesystem_paths"]

    def __init__(self, params, sanitize=True):
        if sanitize:
            for key, value in params.items():
                # sanitize check both ungrouped and grouped parameters by
                # name. Anything relying on NEVER_SANITIZE should be
                # changed to not require this and NEVER_SANITIZE should be
                # removed.
                if (
                    value is not None
                    and key not in self.NEVER_SANITIZE
                    and True
                    not in [key.endswith(f"|{nonsanitize_parameter}") for nonsanitize_parameter in self.NEVER_SANITIZE]
                ):
                    self.__dict__[key] = sanitize_param(value)
                else:
                    self.__dict__[key] = value
        else:
            self.__dict__.update(params)

    def flatten(self):
        """
        Creates a tuple list from a dict with a tuple/value pair for every value that is a list
        """
        flat = []
        for key, value in self.__dict__.items():
            if isinstance(value, list):
                for v in value:
                    flat.append((key, v))
            else:
                flat.append((key, value))
        return flat

    def __getattr__(self, name):
        """This is here to ensure that we get None for non existing parameters"""
        return None

    def get(self, key, default):
        return self.__dict__.get(key, default)

    def __str__(self):
        return f"{self.__dict__}"

    def __len__(self):
        return len(self.__dict__)

    def __iter__(self):
        return iter(self.__dict__)

    def update(self, values):
        self.__dict__.update(values)


def xml_text(root, name=None, default=""):
    """Returns the text inside an element"""
    if name is not None:
        # Try attribute first
        val = root.get(name)
        if val:
            return val
        # Then try as element
        elem = root.find(name)
    else:
        elem = root
    if elem is not None and elem.text:
        text = "".join(elem.text.splitlines())
        return text.strip()
    # No luck, return empty string
    return default


def parse_resource_parameters(resource_param_file):
    """Code shared between jobs and workflows for reading resource parameter configuration files.

    TODO: Allow YAML in addition to XML.
    """
    resource_parameters = {}
    if os.path.exists(resource_param_file):
        resource_definitions = parse_xml(resource_param_file)
        resource_definitions_root = resource_definitions.getroot()
        for parameter_elem in resource_definitions_root.findall("param"):
            name = parameter_elem.get("name")
            resource_parameters[name] = etree.tostring(parameter_elem, encoding="unicode")

    return resource_parameters


# asbool implementation pulled from PasteDeploy
truthy = frozenset({"true", "yes", "on", "y", "t", "1"})
falsy = frozenset({"false", "no", "off", "n", "f", "0"})


def asbool(obj: Any) -> bool:
    if isinstance(obj, str):
        obj = obj.strip().lower()
        if obj in truthy:
            return True
        elif obj in falsy:
            return False
        else:
            raise ValueError(f"String is not true/false: {obj!r}")
    return bool(obj)


def string_as_bool(string: Any) -> bool:
    if str(string).lower() in ("true", "yes", "on", "1"):
        return True
    else:
        return False


def string_as_bool_or_none(string):
    """
    Returns True, None or False based on the argument:
        True if passed True, 'True', 'Yes', or 'On'
        None if passed None or 'None'
        False otherwise

    Note: string comparison is case-insensitive so lowecase versions of those
    function equivalently.
    """
    string = str(string).lower()
    if string in ("true", "yes", "on"):
        return True
    elif string in ["none", "null"]:
        return None
    else:
        return False


@overload
def listify(item: None | Literal[False], do_strip: bool = False) -> list: ...


@overload
def listify(item: str, do_strip: bool = False) -> list[str]: ...


@overload
def listify(item: list[ItemType] | tuple[ItemType, ...], do_strip: bool = False) -> list[ItemType]: ...


# Unfortunately we cannot use ItemType .. -> List[ItemType] in the next overload
# because then that would also match Union types.
@overload
def listify(item: Any, do_strip: bool = False) -> list: ...


def listify(item: Any, do_strip: bool = False) -> list:
    """
    Make a single item a single item list.

    If *item* is a string, it is split on comma (``,``) characters to produce the list. Optionally, if *do_strip* is
    true, any extra whitespace around the split items is stripped.

    If *item* is a list it is returned unchanged. If *item* is a tuple, it is converted to a list and returned. If
    *item* evaluates to False, an empty list is returned.

    :type  item:        object
    :param item:        object to make a list from
    :type  do_strip:    bool
    :param do_strip:    strip whitespaces from around split items, if set to ``True``
    :rtype:             list
    :returns:           The input as a list
    """
    if not item:
        return []
    elif isinstance(item, list):
        return item
    elif isinstance(item, tuple):
        return list(item)
    elif isinstance(item, str) and item.count(","):
        if do_strip:
            return [token.strip() for token in item.split(",")]
        else:
            return item.split(",")
    else:
        return [item]


def commaify(amount):
    orig = amount
    new = re.sub(r"^(-?\d+)(\d{3})", r"\g<1>,\g<2>", amount)
    if orig == new:
        return new
    else:
        return commaify(new)


@overload
def unicodify(
    value: Literal[None],
    encoding: str = DEFAULT_ENCODING,
    error: str = "replace",
    strip_null: bool = False,
    log_exception: bool = True,
) -> None: ...


@overload
def unicodify(
    value: Any,
    encoding: str = DEFAULT_ENCODING,
    error: str = "replace",
    strip_null: bool = False,
    log_exception: bool = True,
) -> str: ...


def unicodify(
    value: Any,
    encoding: str = DEFAULT_ENCODING,
    error: str = "replace",
    strip_null: bool = False,
    log_exception: bool = True,
) -> str | None:
    """
    Returns a Unicode string or None.

    >>> assert unicodify(None) is None
    >>> assert unicodify('simple string') == 'simple string'
    >>> assert unicodify(3) == '3'
    >>> assert unicodify(bytearray([115, 116, 114, 196, 169, 195, 177, 103])) == 'strĩñg'
    >>> assert unicodify(Exception('strĩñg')) == 'strĩñg'
    >>> assert unicodify('cómplǐcḁtëd strĩñg') == 'cómplǐcḁtëd strĩñg'
    >>> s = 'cómplǐcḁtëd strĩñg'; assert unicodify(s) == s
    >>> s = 'lâtín strìñg'; assert unicodify(s.encode('latin-1'), 'latin-1') == s
    >>> s = 'lâtín strìñg'; assert unicodify(s.encode('latin-1')) == 'l\ufffdt\ufffdn str\ufffd\ufffdg'
    >>> s = 'lâtín strìñg'; assert unicodify(s.encode('latin-1'), error='ignore') == 'ltn strg'
    """
    if value is None:
        return value
    try:
        if isinstance(value, bytearray):
            value = bytes(value)
        elif not isinstance(value, (str, bytes)):
            value = str(value)
        # Now value is an instance of bytes or str
        if not isinstance(value, str):
            value = str(value, encoding, error)
    except Exception as e:
        if log_exception:
            msg = f"Value '{repr(value)}' could not be coerced to Unicode: {type(e).__name__}('{e}')"
            log.exception(msg)
        raise
    if strip_null:
        return value.replace("\0", "")
    return value


def filesystem_safe_string(
    s,
    max_len=255,
    truncation_chars="..",
    strip_leading_dot=True,
    invalid_chars=("/",),
    replacement_char="_",
    valid_chars=None,
    portable=False,
    strip_leading_hyphen=False,
    fallback="",
):
    """
    Strip unicode null chars, truncate at 255 characters.
    Optionally replace additional ``invalid_chars`` with `replacement_char`.

    If ``valid_chars`` is supplied, replace every character outside that
    collection. ``portable`` additionally excludes Windows path separators,
    reserved device names, control characters, and trailing dots or spaces.
    An empty result is replaced with ``fallback``. The result is no longer
    than ``max_len``.

    Defaults are probably only safe on linux / osx.
    Needs further escaping if used in shell commands
    """
    sanitized_string = unicodify(s, strip_null=True)
    for invalid_char in invalid_chars:
        sanitized_string = sanitized_string.replace(invalid_char, replacement_char)
    if portable:
        for invalid_char in '/\\<>:"|?*':
            sanitized_string = sanitized_string.replace(invalid_char, replacement_char)
        sanitized_string = "".join(replacement_char if ord(char) < 32 else char for char in sanitized_string)
    if valid_chars is not None:
        sanitized_string = "".join(char if char in valid_chars else replacement_char for char in sanitized_string)
    if strip_leading_dot or strip_leading_hyphen:
        leading_chars = ("." if strip_leading_dot else "") + ("-" if strip_leading_hyphen else "")
        sanitized_string = sanitized_string.lstrip(leading_chars)
    if portable:
        sanitized_string = sanitized_string.rstrip(". ")
        basename = sanitized_string.partition(".")[0].upper()
        if basename in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?:COM|LPT)[1-9]", basename):
            sanitized_string = f"{replacement_char}{sanitized_string}"
    if not sanitized_string:
        sanitized_string = fallback
    if len(sanitized_string) > max_len:
        truncation_chars = truncation_chars[:max_len]
        sanitized_string = f"{sanitized_string[: max_len - len(truncation_chars)]}{truncation_chars}"
    return sanitized_string


def safe_filename_component(s: str, max_len: int = 255) -> str:
    """Return a deterministic portable path component.

    The result is non-empty and bounded, but is not guaranteed to be unique.
    It must still be quoted when interpolated into a shell command.
    """
    valid_chars = frozenset(string.ascii_letters + string.digits + "-_.")
    return filesystem_safe_string(
        s,
        max_len=max_len,
        truncation_chars="__",
        invalid_chars=(),
        valid_chars=valid_chars,
        portable=True,
        strip_leading_hyphen=True,
        fallback="_",
    )


@overload
def smart_str(
    s: bytearray, encoding: str = DEFAULT_ENCODING, strings_only: bool = False, errors: str = "strict"
) -> bytes | bytearray: ...


@overload
def smart_str(
    s: Any, encoding: str = DEFAULT_ENCODING, strings_only: Literal[False] = False, errors: str = "strict"
) -> bytes: ...


@overload
def smart_str(
    s: Any, encoding: str = DEFAULT_ENCODING, strings_only: bool = False, errors: str = "strict"
) -> bytes | bytearray | int | None: ...


def smart_str(
    s: Any, encoding: str = DEFAULT_ENCODING, strings_only: bool = False, errors: str = "strict"
) -> bytes | bytearray | int | None:
    """
    Returns a bytestring version of 's', encoded as specified in 'encoding'.

    If strings_only is True, don't convert (some) non-string-like objects.

    Adapted from an older, simpler version of django.utils.encoding.smart_str.

    >>> assert smart_str(None) == b'None'
    >>> assert smart_str(None, strings_only=True) is None
    >>> assert smart_str(3) == b'3'
    >>> assert smart_str(3, strings_only=True) == 3
    >>> s = b'a bytes string'; assert smart_str(s) == s
    >>> s = bytearray(b'a bytes string'); assert smart_str(s) == s
    >>> assert smart_str('a simple unicode string') == b'a simple unicode string'
    >>> assert smart_str('à strange ünicode ڃtring') == b'\\xc3\\xa0 strange \\xc3\\xbcnicode \\xda\\x83tring'
    >>> assert smart_str(b'\\xc3\\xa0n \\xc3\\xabncoded utf-8 string', encoding='latin-1') == b'\\xe0n \\xebncoded utf-8 string'
    >>> assert smart_str(bytearray(b'\\xc3\\xa0n \\xc3\\xabncoded utf-8 string'), encoding='latin-1') == b'\\xe0n \\xebncoded utf-8 string'
    """
    if strings_only and isinstance(s, (type(None), int)):
        return s
    if not isinstance(s, (str, bytes, bytearray)):
        s = str(s)
    # Now s is an instance of str, bytes or bytearray
    if not isinstance(s, (bytes, bytearray)):
        return s.encode(encoding, errors)
    elif s and encoding != DEFAULT_ENCODING:
        return s.decode(DEFAULT_ENCODING, errors).encode(encoding, errors)
    else:
        return s


def strip_control_characters(s):
    """Strip unicode control characters from a string."""
    return "".join(c for c in unicodify(s) if unicodedata.category(c) != "Cc")


def object_to_string(obj):
    return binascii.hexlify(obj)


def string_to_object(s):
    return binascii.unhexlify(s)


def clean_multiline_string(multiline_string, sep="\n"):
    """
    Dedent, split, remove first and last empty lines, rejoin.
    """
    multiline_string = textwrap.dedent(multiline_string)
    string_list = multiline_string.split(sep)
    if not string_list[0]:
        string_list = string_list[1:]
    if not string_list[-1]:
        string_list = string_list[:-1]
    return "\n".join(string_list) + "\n"


class ParamsWithSpecs(collections.defaultdict):
    """ """

    def __init__(self, specs=None, params=None):
        self.specs = specs or {}
        self.params = params or {}
        for name, value in self.params.items():
            if name not in self.specs:
                self._param_unknown_error(name)
            if "map" in self.specs[name]:
                try:
                    self.params[name] = self.specs[name]["map"](value)
                except Exception:
                    self._param_map_error(name, value)
            if "valid" in self.specs[name]:
                if not self.specs[name]["valid"](value):
                    self._param_vaildation_error(name, value)

        self.update(self.params)

    def __missing__(self, name):
        return self.specs[name]["default"]

    def __getattr__(self, name):
        return self[name]

    def _param_unknown_error(self, name):
        raise NotImplementedError()

    def _param_map_error(self, name, value):
        raise NotImplementedError()

    def _param_vaildation_error(self, name, value):
        raise NotImplementedError()


def compare_urls(url1, url2, compare_scheme=True, compare_hostname=True, compare_path=True):
    url1 = urlparse(url1)
    url2 = urlparse(url2)
    if compare_scheme and url1.scheme and url2.scheme and url1.scheme != url2.scheme:
        return False
    if compare_hostname and url1.hostname and url2.hostname and url1.hostname != url2.hostname:
        return False
    if compare_path and url1.path and url2.path and url1.path != url2.path:
        return False
    return True


def instance_url_for(instance_access_url: str | None, path: str, **params) -> str | None:
    """Return an absolute URL for ``path`` under ``instance_access_url``, or None if it is unset."""
    if not instance_access_url:
        return None
    url = f"{instance_access_url.rstrip('/')}/{path.lstrip('/')}"
    if params:
        url = f"{url}?{urlencode(params)}"
    return url


CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
# RFC 3986 reserved characters plus "%" and "~", the safe set requests.utils.requote_uri uses.
# Keeping "%" leaves existing escapes, valid or not, exactly as given.
URL_SAFE_CHARACTERS = "!#$%&'()*+,/:;=?@[]~"


def is_safe_local_redirect(path: Any) -> bool:
    """Is ``path`` a relative URL that cannot leave this server?

    Post-login redirect targets arrive from the query string, so they are attacker
    supplied. Anything a browser could resolve to a different origin -- an absolute
    URL, a protocol-relative ``//host``, or the backslash spelling browsers normalize
    to it -- has to be refused.
    """
    if not isinstance(path, str) or not path:
        return False
    # A browser drops tabs and newlines before resolving a URL, so "/<TAB>/host" would
    # reach the network as the protocol-relative "//host". Refuse control characters
    # outright rather than accepting a value whose meaning changes later; surrounding
    # whitespace gets trimmed the same way.
    if path != path.strip() or CONTROL_CHARACTERS.search(path):
        return False
    if not path.startswith("/"):
        return False
    return path[1:2] not in ("/", "\\")


def normalize_https_authority(authority: str) -> str:
    """Lower-case an ``https`` URL authority and drop the default port 443."""
    authority = authority.lower()
    if authority.endswith(":443"):
        authority = authority[: -len(":443")]
    return authority


DEFAULT_PORTS = {"http": 80, "https": 443}


def _split_unambiguous_url(url: Any) -> SplitResult | None:
    """Split an absolute URL whose authority browsers and Python read alike, else ``None``."""
    if not isinstance(url, str) or not url:
        return None
    # Browsers read a backslash as a slash in an https URL and Python does not, so the
    # two disagree on where the host ends. Refuse instead of picking a side.
    if url != url.strip() or CONTROL_CHARACTERS.search(url) or "\\" in url:
        return None
    try:
        split = urlsplit(url)
        split.port  # noqa: B018 - raises ValueError for a port that is not a number
    except ValueError:
        return None
    # Credentials in the authority ("https://allowed@evil") are refused for the same reason.
    if "@" in split.netloc or not split.hostname:
        return None
    return split


def _origin(url: SplitResult) -> tuple[str, str | None, int | None]:
    return url.scheme, url.hostname, url.port or DEFAULT_PORTS.get(url.scheme)


def is_safe_login_redirect(target: Any, allowed_hosts: Iterable[str] = (), base_url: str | None = None) -> bool:
    """May Galaxy send a browser to ``target`` after login?

    Relative URLs that stay on this server are always accepted (see
    :func:`is_safe_local_redirect`), and so are absolute URLs with the scheme, host and
    port of ``base_url``. An absolute ``https`` URL is accepted when its host -- with
    the port, if it is not 443 -- is one of ``allowed_hosts``, the admin-configured
    ``allowed_login_redirect_hosts``. Hosts match exactly and case-insensitively, and an
    ``allowed_hosts`` entry may name port 443.
    """
    if is_safe_local_redirect(target):
        return True
    if not allowed_hosts and not base_url:
        return False
    url = _split_unambiguous_url(target)
    if url is None:
        return False
    if base_url:
        try:
            if _origin(url) == _origin(urlsplit(base_url)):
                return True
        except ValueError:
            return False
    if url.scheme != "https":
        return False
    # Compare the authority as written, so IPv6 entries keep their brackets.
    host = normalize_https_authority(url.netloc) if url.port == 443 else url.netloc.lower()
    return host in {normalize_https_authority(allowed) for allowed in allowed_hosts}


def read_build_sites(filename, check_builds=True):
    """read db names to ucsc mappings from file, this file should probably be merged with the one above"""
    build_sites = []
    try:
        for line in open(filename):
            try:
                if line[0:1] == "#":
                    continue
                fields = line.replace("\r", "").replace("\n", "").split("\t")
                site_name = fields[0]
                site = fields[1]
                if check_builds:
                    site_builds = fields[2].split(",")
                    site_dict = {"name": site_name, "url": site, "builds": site_builds}
                else:
                    site_dict = {"name": site_name, "url": site}
                build_sites.append(site_dict)
            except Exception:
                continue
    except Exception:
        log.error("ERROR: Unable to read builds for site file %s", filename)
    return build_sites


def relativize_symlinks(path, start=None, followlinks=False):
    for root, _, files in os.walk(path, followlinks=followlinks):
        rel_start = None
        for file_name in files:
            symlink_file_name = os.path.join(root, file_name)
            if os.path.islink(symlink_file_name):
                symlink_target = os.readlink(symlink_file_name)
                if rel_start is None:
                    if start is None:
                        rel_start = root
                    else:
                        rel_start = start
                rel_path = relpath(symlink_target, rel_start)
                os.remove(symlink_file_name)
                os.symlink(rel_path, symlink_file_name)


def stringify_dictionary_keys(in_dict):
    # returns a new dictionary
    # changes unicode keys into strings, only works on top level (does not recurse)
    # unicode keys are not valid for expansion into keyword arguments on method calls
    out_dict = {}
    for key, value in in_dict.items():
        out_dict[str(key)] = value
    return out_dict


def mkstemp_ln(src, prefix="mkstemp_ln_"):
    """
    From tempfile._mkstemp_inner, generate a hard link in the same dir with a
    random name.  Created so we can persist the underlying file of a
    NamedTemporaryFile upon its closure.
    """
    dir = os.path.dirname(src)
    names = tempfile._get_candidate_names()
    for _ in range(tempfile.TMP_MAX):
        name = next(names)
        file = os.path.join(dir, prefix + name)
        try:
            os.link(src, file)
            return os.path.abspath(file)
        except OSError as e:
            if e.errno == errno.EEXIST:
                continue  # try again
            raise
    raise OSError(errno.EEXIST, "No usable temporary file name found")


def umask_fix_perms(path, umask, unmasked_perms, gid=None):
    """
    umask-friendly permissions fixing
    """
    perms = unmasked_perms & ~umask
    try:
        st = os.stat(path)
    except OSError:
        log.exception("Unable to set permissions or group on %s", path)
        return
    # fix modes
    if stat.S_IMODE(st.st_mode) != perms:
        try:
            os.chmod(path, perms)
        except Exception as e:
            log.warning(
                "Unable to honor umask (%s) for %s, tried to set: %s but mode remains %s, error was: %s",
                oct(umask),
                path,
                oct(perms),
                oct(stat.S_IMODE(st.st_mode)),
                e,
            )
    # fix group
    if gid is not None and st.st_gid != gid:
        try:
            os.chown(path, -1, gid)
        except Exception as e:
            try:
                desired_group = grp.getgrgid(gid)
                current_group = grp.getgrgid(st.st_gid)
            except Exception:
                desired_group = gid
                current_group = st.st_gid
            log.warning(
                "Unable to honor primary group (%s) for %s, group remains %s, error was: %s",
                desired_group,
                path,
                current_group,
                e,
            )


def docstring_trim(docstring):
    """Trimming python doc strings. Taken from: http://www.python.org/dev/peps/pep-0257/"""
    if not docstring:
        return ""
    # Convert tabs to spaces (following the normal Python rules)
    # and split into a list of lines:
    lines = docstring.expandtabs().splitlines()
    # Determine minimum indentation (first line doesn't count):
    indent = sys.maxsize
    for line in lines[1:]:
        stripped = line.lstrip()
        if stripped:
            indent = min(indent, len(line) - len(stripped))
    # Remove indentation (first line is special):
    trimmed = [lines[0].strip()]
    if indent < sys.maxsize:
        for line in lines[1:]:
            trimmed.append(line[indent:].rstrip())
    # Strip off trailing and leading blank lines:
    while trimmed and not trimmed[-1]:
        trimmed.pop()
    while trimmed and not trimmed[0]:
        trimmed.pop(0)
    # Return a single string:
    return "\n".join(trimmed)


def metric_prefix(number: int | float, base: int) -> tuple[float, str]:
    """
    >>> metric_prefix(100, 1000)
    (100.0, '')
    >>> metric_prefix(999, 1000)
    (999.0, '')
    >>> metric_prefix(1000, 1000)
    (1.0, 'K')
    >>> metric_prefix(1001, 1000)
    (1.001, 'K')
    >>> metric_prefix(1000000, 1000)
    (1.0, 'M')
    >>> metric_prefix(10**26, 1000)
    (100.0, 'Y')
    >>> metric_prefix(1000**10, 1000)
    (1.0, 'Q')
    >>> metric_prefix(1000**11, 1000)
    (1000.0, 'Q')
    """
    prefixes = ["", "K", "M", "G", "T", "P", "E", "Z", "Y", "R", "Q"]
    if number < 0:
        number = abs(number)
        sign = -1
    else:
        sign = 1

    for i, prefix in enumerate(prefixes):
        if number < base ** (i + 1):
            return sign * number / (base**i), prefix
    else:
        return sign * number / (base**i), prefix


def shorten_with_metric_prefix(amount: int) -> str:
    """
    >>> shorten_with_metric_prefix(23000)
    '23K'
    >>> shorten_with_metric_prefix(2300000)
    '2.3M'
    >>> shorten_with_metric_prefix(23000000)
    '23M'
    >>> shorten_with_metric_prefix(1)
    '1'
    >>> shorten_with_metric_prefix(0)
    '0'
    >>> shorten_with_metric_prefix(100)
    '100'
    >>> shorten_with_metric_prefix(-100)
    '-100'
    """
    m, prefix = metric_prefix(amount, 1000)
    m_str = str(int(m)) if m.is_integer() else f"{m:.1f}"
    exp = f"{m_str}{prefix}"
    if len(exp) <= len(str(amount)):
        return exp
    else:
        return str(amount)


def nice_size(size: float | int | str | Decimal, binary: bool = False) -> str:
    """
    Returns a readably formatted string with the size

    >>> nice_size(100)
    '100 bytes'
    >>> nice_size(10000)
    '10.0 KB'
    >>> nice_size(1000000)
    '1.0 MB'
    >>> nice_size(100000000)
    '100.0 MB'
    >>> nice_size(1024, binary=True)
    '1.0 KiB'
    >>> nice_size(1048576, binary=True)
    '1.0 MiB'
    """
    try:
        size = float(size)
    except ValueError:
        return "??? bytes"
    if binary:
        size, prefix = metric_prefix(size, 1024)
        if prefix == "":
            return f"{int(size)} bytes"
        else:
            return f"{size:.1f} {prefix}iB"
    else:
        size, prefix = metric_prefix(size, 1000)
        if prefix == "":
            return f"{int(size)} bytes"
        else:
            return f"{size:.1f} {prefix}B"


def size_to_bytes(size, binary: bool = False):
    """
    Returns a number of bytes (as integer) if given a reasonably formatted string with the size

    >>> size_to_bytes('1024')
    1024
    >>> size_to_bytes('1.0')
    1
    >>> size_to_bytes('10 bytes')
    10
    >>> size_to_bytes('4k')
    4000
    >>> size_to_bytes('2.2 TB')
    2200000000000
    >>> size_to_bytes('.01 TB')
    10000000000
    >>> size_to_bytes('1.b')
    1
    >>> size_to_bytes('1.2E2k')
    120000
    >>> size_to_bytes('4k', binary=True)
    4096
    >>> size_to_bytes('1 MB', binary=True)
    1048576
    >>> size_to_bytes('4 KiB')
    4096
    >>> size_to_bytes('1 MiB')
    1048576
    >>> size_to_bytes('1 kibibytes')
    1024
    """
    base = 1024 if binary else 1000
    # The following number regexp is based on https://stackoverflow.com/questions/385558/extract-float-double-value/385597#385597
    # The multiple group matches SI units (B, kB, MB, GB, TB, PB, EB and long forms kilobytes etc.)
    # and IEC units (KiB, MiB, GiB, TiB, PiB, EiB and long forms kibibytes etc.).
    size_re = re.compile(
        r"(?P<number>(\d+(\.\d*)?|\.\d+)(e[+-]?\d+)?)\s*"
        r"(?P<multiple>"
        r"k(?:ibibytes?|ilobytes?|ib|b)?"
        r"|m(?:ebibytes?|egabytes?|ib|b)?"
        r"|g(?:ibibytes?|igabytes?|ib|b)?"
        r"|t(?:ebibytes?|erabytes?|ib|b)?"
        r"|p(?:ebibytes?|etabytes?|ib|b)?"
        r"|e(?:xbibytes?|xabytes?|ib|b)?"
        r"|bytes?"
        r"|b"
        r")?$"
    )
    size_match = size_re.match(size.lower())
    if size_match is None:
        raise ValueError(f"Could not parse string '{size}'")
    number = float(size_match.group("number"))
    multiple = size_match.group("multiple")
    # IEC units (e.g. KiB, MiB, kibibytes) always use base 1024
    if multiple and "ib" in multiple:
        base = 1024
    if not multiple or multiple.startswith("b"):
        return int(number)
    elif multiple.startswith("k"):
        return int(number * base)
    elif multiple.startswith("m"):
        return int(number * base**2)
    elif multiple.startswith("g"):
        return int(number * base**3)
    elif multiple.startswith("t"):
        return int(number * base**4)
    elif multiple.startswith("p"):
        return int(number * base**5)
    elif multiple.startswith("e"):
        return int(number * base**6)
    else:
        raise ValueError(f"Unknown multiplier '{multiple}' in '{size}'")


def _is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def send_mail(frm, to, subject, body, config, html=None, reply_to=None, timeout=None):
    """
    Sends an email.

    :type  frm: str
    :param frm: from address

    :type  to: str
    :param to: to address

    :type  subject: str
    :param subject: Subject line

    :type  body: str
    :param body: Body text (should be plain text)

    :type  config: object
    :param config: Galaxy configuration object

    :type  html: str
    :param html: Alternative HTML representation of the body content. If
                 provided will convert the message to a MIMEMultipart. (Default None)

    :type  reply_to: str
    :param reply_to: Reply-to address (Default None)

    :param timeout: SMTP socket timeout in seconds, or None to use the socket default.
    """
    smtp_server = config.smtp_server
    if smtp_server and isinstance(smtp_server, str) and smtp_server.startswith("mock_emails_to_path://"):
        path = config.smtp_server[len("mock_emails_to_path://") :]
        email_dict = {
            "from": frm,
            "to": to,
            "subject": subject,
            "body": body,
            "html": html,
            "reply_to": reply_to,
        }
        email_json = json.to_json_string(email_dict)
        if os.path.isdir(path):
            # One file per email, named in sending order, so tests can tell how many were sent.
            path = os.path.join(path, f"{time.time_ns()}-{uuid.uuid4().hex}.json")
        # Move the email into place once written, so tests polling for it never read a partial one.
        with RenamedTemporaryFile(path, mode="w") as f:
            f.write(email_json)
        return

    to = listify(to)
    msg = EmailMessage()
    msg.set_content(body)

    msg["To"] = ", ".join(to)
    msg["From"] = frm
    msg["Subject"] = subject

    if reply_to:
        msg["Reply-To"] = reply_to

    if config.smtp_server is None:
        log.error("Mail is not configured for this Galaxy instance.")
        log.info(msg)
        return

    if html:
        msg.add_alternative(html, subtype="html")

    smtp_ssl = asbool(getattr(config, "smtp_ssl", False))
    smtp_host, smtp_port = config.smtp_server, 0
    if smtp_host.count(":") == 1:
        # smtplib would split off the port as well, but then check the certificate against "host:port".
        smtp_host, port = smtp_host.split(":")
        smtp_port = int(port or 0)
    has_credentials = bool(config.smtp_username and config.smtp_password)
    # Nothing can get in between Galaxy and a mail server on this machine, which usually has a self-signed certificate.
    is_loopback = _is_loopback_host(smtp_host)
    # STARTTLS without credentials is opportunistic: a server that doesn't offer it gets the mail unencrypted,
    # so its certificate is only verified when the connection carries credentials or smtp_ssl requires TLS.
    verify_certificate = (
        asbool(getattr(config, "smtp_verify_certificate", True)) and not is_loopback and (smtp_ssl or has_credentials)
    )
    ssl_context = ssl.create_default_context()
    if not verify_certificate:
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
    safe_for_credentials = smtp_ssl or is_loopback
    if smtp_ssl:
        s = smtplib.SMTP_SSL(
            smtp_host, smtp_port, context=ssl_context, **({"timeout": timeout} if timeout is not None else {})
        )
    else:
        s = smtplib.SMTP(smtp_host, smtp_port, **({"timeout": timeout} if timeout is not None else {}))
    try:
        if not smtp_ssl:
            try:
                s.starttls(context=ssl_context)
                safe_for_credentials = True
                log.debug("Initiated SSL/TLS connection to SMTP server: %s", config.smtp_server)
            except RuntimeError as e:
                log.warning("SSL/TLS support is not available to your Python interpreter: %s", e)
            except smtplib.SMTPHeloError as e:
                log.error("The server didn't reply properly to the HELO greeting: %s", e)
                raise
            except smtplib.SMTPException as e:
                log.warning("The server does not support the STARTTLS extension: %s", e)
        if has_credentials:
            if not safe_for_credentials:
                log.error(
                    "Not sending the SMTP username and password to %s over an unencrypted connection",
                    config.smtp_server,
                )
                raise smtplib.SMTPException(
                    "Not sending the SMTP username and password over an unencrypted connection: "
                    "the mail server does not offer STARTTLS."
                )
            try:
                s.login(config.smtp_username, config.smtp_password)
            except smtplib.SMTPHeloError as e:
                log.error("The server didn't reply properly to the HELO greeting: %s", e)
                raise
            except smtplib.SMTPAuthenticationError as e:
                log.error("The server didn't accept the username/password combination: %s", e)
                raise
            except smtplib.SMTPException as e:
                log.error("No suitable authentication method was found: %s", e)
                raise
        s.send_message(msg)
    finally:
        try:
            s.quit()
        except smtplib.SMTPServerDisconnected:
            # Nothing to quit, e.g. after a failed TLS handshake. Don't replace that error.
            pass


def force_symlink(source, link_name):
    try:
        os.symlink(source, link_name)
    except OSError as e:
        if e.errno == errno.EEXIST:
            os.remove(link_name)
            os.symlink(source, link_name)
        else:
            raise e


def unlink(path_or_fd, ignore_errors=False):
    """Calls os.unlink on `path_or_fd`, and ignore FileNoteFoundError if ignore_errors is True."""
    try:
        os.unlink(path_or_fd)
    except FileNotFoundError:
        if ignore_errors:
            pass
        else:
            raise


def move_merge(source, target):
    # when using shutil and moving a directory, if the target exists,
    # then the directory is placed inside of it
    # if the target doesn't exist, then the target is made into the directory
    # this makes it so that the target is always the target, and if it exists,
    # the source contents are moved into the target
    if os.path.isdir(source) and os.path.exists(target) and os.path.isdir(target):
        for name in os.listdir(source):
            move_merge(os.path.join(source, name), os.path.join(target, name))
    else:
        return shutil.move(source, target)


def safe_str_cmp(a, b):
    """safely compare two strings in a timing-attack-resistant manner"""
    if len(a) != len(b):
        return False
    rv = 0
    for x, y in zip(a, b):
        rv |= ord(x) ^ ord(y)
    return rv == 0


# never load packages this way (won't work for installed packages),
# but while we're working on packaging everything this can be a way to point
# an installed Galaxy at a Galaxy root for things like tools. Ultimately
# this all needs to be packaged, but we have some very old PRs working on this
# that are pretty tricky and shouldn't slow current development.
GALAXY_INCLUDES_ROOT = os.environ.get("GALAXY_INCLUDES_ROOT")


GALAXY_ROOT_MARKERS = ("run.sh", "scripts/common_startup.sh")
# The source tree has lived under ``lib/`` and now moves into the owning
# workspace packages. Accept either marker so checkout discovery is independent
# of the source layout.
GALAXY_SOURCE_MARKERS = ("lib/galaxy", "packages/util/pyproject.toml")


class GalaxyRootNotFound(Exception):
    """Galaxy source paths were asked for by an install that has no checkout to resolve them against."""


def is_galaxy_root(path: StrPath) -> bool:
    path = os.fspath(path)
    return all(os.path.exists(os.path.join(path, marker)) for marker in GALAXY_ROOT_MARKERS) and any(
        os.path.exists(os.path.join(path, marker)) for marker in GALAXY_SOURCE_MARKERS
    )


# Editable installs resolve to the owning package's source tree. Locate the
# checkout by its markers rather than assuming a fixed source directory depth.
_source_checkout = next((parent for parent in Path(__file__).resolve().parents if is_galaxy_root(parent)), None)

#  Don't use this directly, prefer method version that "works" with packaged Galaxy.
galaxy_root_path = (
    Path(GALAXY_INCLUDES_ROOT)
    if GALAXY_INCLUDES_ROOT
    else (_source_checkout or Path(__file__).parent.parent.parent.parent)
)


def galaxy_directory() -> str:
    """Root of the Galaxy checkout backing this install, if there is one."""
    if GALAXY_INCLUDES_ROOT:
        return os.path.abspath(GALAXY_INCLUDES_ROOT)
    if _source_checkout is not None:
        return str(_source_checkout)
    cwd = Path.cwd()
    for candidate in (cwd, *cwd.parents):
        if is_galaxy_root(candidate):
            return str(candidate)
    raise GalaxyRootNotFound(
        f"No Galaxy checkout backing this install or containing {cwd}. "
        "Set GALAXY_INCLUDES_ROOT to a Galaxy source directory if this code path needs one."
    )


def in_packages() -> bool:
    galaxy_lib_path = Path(__file__).parent.parent.parent
    return galaxy_lib_path.name != "lib"


def config_directories_from_setting(directories_setting, galaxy_root=galaxy_root_path):
    """
    Parse the ``directories_setting`` into a list of relative or absolute
    filesystem paths that will be searched to discover plugins.

    :type   galaxy_root:    string
    :param  galaxy_root:    the root path of this galaxy installation
    :type   directories_setting: string (default: None)
    :param  directories_setting: the filesystem path (or paths)
        to search for plugins. Can be CSV string of paths. Will be treated as
        absolute if a path starts with '/', relative otherwise.
    :rtype:                 list of strings
    :returns:               list of filesystem paths
    """
    directories = []
    if not directories_setting:
        return directories

    for directory in listify(directories_setting):
        directory = directory.strip()
        if not directory.startswith("/"):
            directory = os.path.join(galaxy_root, directory)
        if not os.path.exists(directory):
            log.warning("directory not found: %s", directory)
            continue
        directories.append(directory)
    return directories


def parse_int(value, min_val=None, max_val=None, default=None, allow_none=False):
    try:
        value = int(value)
        if min_val is not None and value < min_val:
            return min_val
        if max_val is not None and value > max_val:
            return max_val
        return value
    except ValueError:
        if allow_none:
            if default is None or value == "None":
                return None
        if default:
            return default
        else:
            raise


def parse_non_hex_float(s):
    r"""
    Parse string `s` into a float but throw a `ValueError` if the string is in
    the otherwise acceptable format `\d+e\d+` (e.g. 40000000000000e5.)

    This can be passed into `json.loads` to prevent a hex string in the above
    format from being incorrectly parsed as a float in scientific notation.

    >>> parse_non_hex_float( '123.4' )
    123.4
    >>> parse_non_hex_float( '2.45e+3' )
    2450.0
    >>> parse_non_hex_float( '2.45e-3' )
    0.00245
    >>> parse_non_hex_float( '40000000000000e5' )
    Traceback (most recent call last):
        ...
    ValueError: could not convert string to float: 40000000000000e5
    """
    f = float(s)
    # successfully parsed as float if here - check for format in original string
    if "e" in s and not ("+" in s or "-" in s):
        raise ValueError("could not convert string to float: " + s)
    return f


def build_url(base_url, port=80, scheme="http", pathspec=None, params=None, doseq=False):
    if params is None:
        params = {}
    if pathspec is None:
        pathspec = []
    parsed_url = urlparse(base_url)
    if scheme != "http":
        parsed_url.scheme = scheme
    assert parsed_url.scheme in ("http", "https", "ftp"), f"Invalid URL scheme: {parsed_url.scheme}"
    if port != 80:
        url = "{}://{}:{}/{}".format(parsed_url.scheme, parsed_url.netloc.rstrip("/"), int(port), parsed_url.path)
    else:
        url = f"{parsed_url.scheme}://{parsed_url.netloc.rstrip('/')}/{parsed_url.path.lstrip('/')}"
    if len(pathspec) > 0:
        url = f"{url.rstrip('/')}/{'/'.join(pathspec)}"
    if parsed_url.query:
        for query_parameter in parsed_url.query.split("&"):
            key, value = query_parameter.split("=")
            params[key] = value
    if params:
        url += f"?{urlencode(params, doseq=doseq)}"
    return url


def url_get(base_url, auth=None, pathspec=None, params=None, max_retries=5, backoff_factor=1):
    """Make contact with the uri provided and return any contents."""
    full_url = build_url(base_url, pathspec=pathspec, params=params)
    with requests.RetrySession(total=max_retries, backoff_factor=backoff_factor, status_forcelist=[429]) as s:
        response = s.get(full_url, auth=auth)
    response.raise_for_status()
    return response.text


def is_url(uri, allow_list=None):
    """
    Check if uri is (most likely) an URL, more precisely the function checks
    if uri starts with a scheme from the allow list (defaults to "http://",
    "https://", "ftp://")
    >>> is_url('https://zenodo.org/record/4104428/files/UCSC-hg38-chr22-Coding-Exons.bed')
    True
    >>> is_url('file:///some/path')
    False
    >>> is_url('/some/path')
    False
    """
    if allow_list is None:
        allow_list = ("http://", "https://", "ftp://")
    return any(uri.startswith(scheme) for scheme in allow_list)


def check_github_api_response_rate_limit(response):
    if response.status_code == 403 and "API rate limit exceeded" in response.json()["message"]:
        # It can take tens of minutes before the rate limit window resets
        message = "GitHub API rate limit exceeded."
        rate_limit_reset_UTC_timestamp = response.headers.get("X-RateLimit-Reset")
        if rate_limit_reset_UTC_timestamp:
            rate_limit_reset_datetime = datetime.fromtimestamp(int(rate_limit_reset_UTC_timestamp), tz=UTC)
            message += f" The rate limit window will reset at {rate_limit_reset_datetime.isoformat()}."
        raise Exception(message)


def download_to_file(url, dest_file_path, timeout=30, chunk_size=2**20):
    """Download a URL to a file in chunks."""
    with requests.get(url, timeout=timeout, stream=True) as r, open(dest_file_path, "wb") as f:
        for chunk in r.iter_content(chunk_size):
            if chunk:
                f.write(chunk)


def _stream_to_writer(
    stream, write, source_encoding=None, source_error="strict", target_encoding=None, target_error="strict"
):
    CHUNK_SIZE = 1048576
    try:
        codecs.lookup(target_encoding)
    except Exception:
        target_encoding = DEFAULT_ENCODING  # utf-8
    use_source_encoding = source_encoding is not None
    while True:
        chunk = stream.read(CHUNK_SIZE)
        if not chunk:
            break
        if use_source_encoding:
            # If a source encoding is given we use it to convert to the target encoding
            try:
                if not isinstance(chunk, str):
                    chunk = chunk.decode(source_encoding, source_error)
                write(chunk.encode(target_encoding, target_error))
            except UnicodeDecodeError:
                use_source_encoding = False
                write(chunk)
        else:
            # Compressed files must be encoded after they are uncompressed in the upload utility,
            # while binary files should not be encoded at all.
            if isinstance(chunk, str):
                chunk = chunk.encode(target_encoding, target_error)
            write(chunk)


def stream_to_path(
    stream, filename, source_encoding=None, source_error="strict", target_encoding=None, target_error="strict"
):
    """Write a stream to ``filename`` and return the filename."""
    with open(filename, "wb") as output:
        _stream_to_writer(stream, output.write, source_encoding, source_error, target_encoding, target_error)
    return filename


def stream_to_open_named_file(
    stream, fd, filename, source_encoding=None, source_error="strict", target_encoding=None, target_error="strict"
):
    """Deprecated: use :func:`stream_to_path` instead.

    Write a stream to an open file descriptor, close it, and return the filename.
    """
    # Known external callers retained for compatibility:
    # - bgruening/galaxytools: tools/mave_tools/mavedb/data_source.py
    # - galaxyecology/tools-ecology: tools/aquainfra_importer/data_source.py
    # - galaxyecology/tools-ecology: tools/nfdi4earth_os4a_importer/data_source.py
    try:
        _stream_to_writer(
            stream,
            lambda chunk: os.write(fd, chunk),
            source_encoding,
            source_error,
            target_encoding,
            target_error,
        )
    finally:
        os.close(fd)
    return filename


class classproperty:
    def __init__(self, f):
        self.f = f

    def __get__(self, obj, owner):
        return self.f(owner)


class ExecutionTimer:
    def __init__(self) -> None:
        self.begin = time.time()

    def __str__(self) -> str:
        return f"({self.elapsed * 1000:0.3f} ms)"

    @property
    def elapsed(self) -> float:
        return time.time() - self.begin


class StructuredExecutionTimer:
    def __init__(self, timer_id, template, **tags):
        self.begin = time.time()
        self.timer_id = timer_id
        self.template = template
        self.tags = tags

    def __str__(self):
        return self.to_str()

    def to_str(self, **kwd):
        if kwd:
            message = string.Template(self.template).safe_substitute(kwd)
        else:
            message = self.template
        log_message = message + f" ({self.elapsed * 1000:0.3f} ms)"
        return log_message

    @property
    def elapsed(self):
        return time.time() - self.begin


def enum_values(enum_class):
    """
    Return a list of member values of enumeration enum_class.
    Values are in member definition order.
    """
    return [value.value for value in enum_class.__members__.values()]


def hex_to_lowercase_alphanum(hex_string: str) -> str:
    """
    Convert a hexadecimal string encoding into a lowercase 36-base alphanumeric string using the
    characters a-z and 0-9
    """
    import numpy as np

    return np.base_repr(int(hex_string, 16), 36).lower()


def lowercase_alphanum_to_hex(lowercase_alphanum: str) -> str:
    """
    Convert a lowercase 36-base alphanumeric string encoding using the characters a-z and 0-9 to a
    hexadecimal string
    """
    import numpy as np

    return np.base_repr(int(lowercase_alphanum, 36), 16).lower()


def to_content_disposition(target: str, disposition: Literal["attachment", "inline"] = "attachment") -> str:
    """Build a Content-Disposition header value for the filename ``target``.

    The extension is kept whole when the name is truncated. It is sanitized like
    the rest of the name: it can be a dataset's extension or a request parameter,
    and a header value that is not latin-1 cannot be sent.
    """
    target = target.strip()
    filename, ext = os.path.splitext(target)
    character_limit = 255 - len(ext)

    def sanitize(value: str) -> str:
        return "".join(c if c in FILENAME_VALID_CHARS else "_" for c in value)

    def utf8_encode(value: str) -> str:
        return quote(re.sub(r'[\/\\\?%*:|"<>]', "_", value), safe="")

    sanitized_filename = sanitize(filename)[0:character_limit] + sanitize(ext)
    utf8_encoded_filename = utf8_encode(filename)[0:character_limit] + utf8_encode(ext)
    return f"{disposition}; filename=\"{sanitized_filename}\"; filename*=UTF-8''{utf8_encoded_filename}"


def validate_doi(doi: str) -> bool:
    if len(doi) > DOI_MAX_LENGTH:
        return False
    doi_re = re.compile(r"10\.\d+/\S+$")
    return bool(doi_re.search(doi))
