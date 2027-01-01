"""The libmagic handle used to sniff datasets.

It lives in its own module so that importing :mod:`galaxy.datatypes.sniff` does
not load libmagic. With lazy imports (Python 3.15) the library is loaded when a
dataset is first sniffed, which the metadata process of most jobs never does.
"""

try:
    import pylibmagic  # noqa: F401  # isort:skip
except ImportError:
    # Not available in conda, but docker image contains libmagic
    pass
import magic  # isort:skip

# A libmagic cookie builds its description in a buffer it owns and returns a pointer
# to it, so it cannot be used from more than one thread at a time or the description
# comes back torn. Datasets are sniffed concurrently (celery runs a thread pool), so
# go through `magic.Magic`, which locks around every libmagic call.
MAGIC = magic.Magic(mime=True, mime_encoding=True)
