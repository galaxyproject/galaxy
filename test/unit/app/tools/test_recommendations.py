import json

import h5py
import numpy as np
import pytest

from galaxy.tools.recommendations import ToolRecommendationModel
from galaxy.util import requests
from galaxy.util.unittest_utils import skip_if_site_down

MODEL_URL = "https://github.com/galaxyproject/galaxy-test-data/raw/master/tool_recommendation_model_v_0.2.hdf5"

# Logits of the output layer that TensorFlow 2.22.0 (Keras 3.16.0) computed for MODEL_URL, loading it
# the way Galaxy did before tool recommendations were computed with numpy: the highest, the closest
# to 0 and the lowest.
TENSORFLOW_LOGITS = {
    ("fastqc",): {
        "Add_a_column1": 27.693,
        "cutadapt": 27.374,
        "create_opson_pipeline_summary": 26.191,
        "ivar_variants": 13.681,
        "featurecounts": 15.102,
        "freebayes": 15.247,
        "QCCalculator": -183.881,
        "mothur_cluster_split": -176.481,
    },
    ("fastp", "hisat2", "featurecounts", "deseq2"): {
        "tp_cut_tool": 21.579,
        "mirViz": 21.47,
        "hgv_linkToGProfile": 20.276,
        "XY_Plot_1": 9.238,
        "table_compute": 11.382,
        "Cut1": 11.409,
        "pilon": -155.879,
        "augustus": -146.508,
    },
}


@skip_if_site_down(MODEL_URL)
def test_predictions_match_tensorflow(tmp_path):
    model_path = tmp_path / "tool_recommendation_model.hdf5"
    response = requests.get(MODEL_URL, timeout=60)
    response.raise_for_status()
    model_path.write_bytes(response.content)
    with h5py.File(model_path, "r", locking=False) as model_file:
        model = ToolRecommendationModel(model_file)
        reverse_dictionary = json.loads(model_file["reverse_dict"][()].decode("utf-8"))
    tool_indices = {name: int(index) for index, name in reverse_dictionary.items()}
    for tool_sequence, expected_logits in TENSORFLOW_LOGITS.items():
        sample = np.zeros(ToolRecommendationModel.max_seq_len)
        sample[: len(tool_sequence)] = [tool_indices[name] for name in tool_sequence]
        logits = model.logits(sample)
        assert logits.shape == (len(reverse_dictionary) + 1,)
        for tool, expected in expected_logits.items():
            assert logits[tool_indices[tool]] == pytest.approx(expected, abs=1e-2), tool
        with np.errstate(over="raise", invalid="raise"):
            scores = model.predict(sample)
        np.testing.assert_allclose(scores[logits > 10], 1, atol=1e-4)
        np.testing.assert_allclose(scores[logits < -10], 0, atol=1e-4)
