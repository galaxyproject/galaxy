import json

import h5py
import meteorjson
import numpy as np
from h5grove import encoders

from galaxy.datatypes.binary import H5


class FakeDataset:
    def __init__(self, file_name):
        self.file_name_ = file_name

    def get_file_name(self, sync_cache=True):
        return self.file_name_


def make_h5(path, builder):
    with h5py.File(path, "w", libver="latest") as f:
        builder(f)
    return FakeDataset(str(path))


def single_dataset_h5(path, data, name="big"):
    return make_h5(path, lambda f: f.create_dataset(name, data=data))


def structured_content(dataset, content_type, **kwargs):
    return H5().get_structured_content(dataset, content_type=content_type, **kwargs)


def test_over_limit_json_data_allowed_with_selection(tmp_path):
    data = np.arange(2_000_000, dtype=np.uint8) % 251
    dataset = single_dataset_h5(tmp_path / "big.h5", data)
    content, _ = structured_content(dataset, "data", path="/big", format="json", selection="0:100")
    assert json.loads(content) == data[0:100].tolist()


def test_null_dataspace_data_json(tmp_path):
    dataset = make_h5(tmp_path / "e.h5", lambda f: f.create_dataset("empty", dtype="f8"))
    content, _ = structured_content(dataset, "data", path="/empty", format="json")
    assert json.loads(content) is None


def test_h5grove_uses_meteorjson():
    # orjson has unpatched vulnerabilities, check that it's replaced by
    # meteorjson even if it's installed as a dependency of h5grove.
    assert encoders.orjson is meteorjson
