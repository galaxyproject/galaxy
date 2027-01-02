import os
import subprocess
import sys

CHECK_NO_IMPORT_ON_FIRST_CALL = """
import sys
from galaxy.util.sanitize_html import sanitize_html
before = set(sys.modules)
sanitize_html("<b>bold</b><script>alert(1)</script>")
sanitize_html("<img src='data:image/png;base64,AAAA'>", allow_data_urls=True)
print(" ".join(sorted(set(sys.modules) - before)))
"""


def test_first_sanitize_html_call_imports_no_modules():
    # FastAPI validates SanitizedString request fields on the event loop, so the
    # first call must not import modules. Use a fresh interpreter, because other
    # tests may have called sanitize_html already.
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    result = subprocess.run(
        [sys.executable, "-c", CHECK_NO_IMPORT_ON_FIRST_CALL], env=env, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == ""
