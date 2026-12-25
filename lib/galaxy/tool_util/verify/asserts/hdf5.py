import io

try:
    import h5py
except ImportError:
    h5py = None

from ._types import (
    Annotated,
    AssertionParameter,
    OutputBytes,
)

IMPORT_MISSING_MESSAGE = "h5 assertion requires unavailable optional dependency h5py"

Key = Annotated[str, AssertionParameter("HDF5 attribute to check value of.")]
Value = Annotated[str, AssertionParameter("Expected value of HDF5 attribute to check.")]
Keys = Annotated[str, AssertionParameter("HDF5 attributes to check value of as a comma-separated string.")]


# AnnData >= 0.14 can store the members of a mapping or dataframe under positional keys
# and their actual names in a dataset next to them:
# (encoding-type, encoding-version) -> (prefix of the positional keys, dataset with the names)
ANNDATA_INDEXED_ENCODINGS = {
    ("dict", "0.2.0"): ("item", "keys"),
    ("dataframe", "0.3.0"): ("column", "columns"),
}


def _assert_h5py():
    if h5py is None:
        raise Exception(IMPORT_MISSING_MESSAGE)


def assert_has_h5_attribute(output_bytes: OutputBytes, key: Key, value: Value) -> None:
    """Asserts HDF5 output contains the specified ``value`` for an attribute (``key``), e.g.

    ```xml
    <has_h5_attribute key="nchroms" value="15" />
    ```
    """
    _assert_h5py()
    output_temp = io.BytesIO(output_bytes)
    with h5py.File(output_temp, "r", locking=False) as h5:
        local_attrs = h5.attrs
        assert (
            key in local_attrs and str(local_attrs[key]) == value
        ), f"Not a HDF5 file or H5 attributes do not match:\n\t{[(key, str(value)) for key, value in local_attrs.items()]}\n\n\t({key} : {value})"


# TODO the function actually queries groups. so the function and argument name are misleading
def assert_has_h5_keys(output_bytes: OutputBytes, keys: Keys) -> None:
    """Asserts the specified HDF5 output has the given keys.

    Columns and items of H5AD files that were written with the indexed layout of AnnData 0.14
    can be given by their name, e.g. ``obs/cell_type`` for ``obs/column_1``.
    """
    _assert_h5py()
    h5_keys = sorted([k.strip() for k in keys.strip().split(",")])
    output_temp = io.BytesIO(output_bytes)
    local_keys = []
    # HDF5 path -> path made of the actual names, for everything below an indexed AnnData group
    named_paths: dict[str, str] = {}

    def append_keys(key, obj):
        local_keys.append(key)
        parent, _, name = key.rpartition("/")
        if key not in named_paths and parent in named_paths:
            named_paths[key] = f"{named_paths[parent]}/{name}"
        named_path = named_paths.get(key, key)
        if named_path != key:
            local_keys.append(named_path)
        if not isinstance(obj, h5py.Group):
            return
        encoding = (obj.attrs.get("encoding-type"), obj.attrs.get("encoding-version"))
        # attributes of other HDF5 files can hold anything, e.g. unhashable arrays
        if all(isinstance(e, str) for e in encoding) and encoding in ANNDATA_INDEXED_ENCODINGS:
            prefix, names = ANNDATA_INDEXED_ENCODINGS[encoding]
            for i, member in enumerate(obj[names].asstr()[()]):
                named_paths[f"{key}/{prefix}_{i}"] = f"{named_path}/{member}"

    with h5py.File(output_temp, "r", locking=False) as f:
        f.visititems(append_keys)
        missing = 0
        for key in h5_keys:
            if key not in local_keys:
                missing += 1
        assert missing == 0, f"Not a HDF5 file or H5 keys missing:\n\t{local_keys}\n\t{h5_keys}"
