"""Lifecycle of the story written for one run of a test or script."""

import datetime
import logging
import os
import tempfile
import traceback

from galaxy.util.markdown import literal_via_fence
from .story import (
    NoopStory,
    Story,
    StoryBase,
)

log = logging.getLogger(__name__)


def run_directory(base_directory: str, name_prefix: str) -> str:
    """Create a directory for one run's artifacts, named for what ran and when."""
    os.makedirs(base_directory, exist_ok=True)
    prefix = name_prefix + datetime.datetime.now().strftime("%Y%m%d%H%M%S") + "_"
    return tempfile.mkdtemp(prefix=prefix, dir=base_directory)


def link_latest(directory: str) -> None:
    """Point a ``latest`` symlink beside ``directory`` at it, ignoring failures."""
    link = os.path.join(os.path.dirname(directory), "latest")
    try:
        if os.path.lexists(link):
            os.remove(link)
        # Relative, so the link still works when the parent directory is moved or
        # was itself given as a relative path.
        os.symlink(os.path.basename(directory), link)
    except OSError:
        log.warning("Failed to link %s to %s", link, directory, exc_info=True)


def story_for_run(base_directory: str | None, name_prefix: str, title: str, description: str) -> StoryBase:
    """Start a story in a fresh run directory, or a no-op story when stories are disabled.

    Never raises - an unusable directory disables the story instead of failing the test.
    """
    if not base_directory:
        return NoopStory()
    try:
        directory = run_directory(os.path.abspath(base_directory), name_prefix)
    except Exception:
        log.exception("Failed to create story directory under %s, disabling the story", base_directory)
        return NoopStory()
    return Story(title, description, directory)


def failure_documentation(heading: str, exception: BaseException) -> str:
    """Markdown to close a failed run's story with, quoting ``exception`` verbatim."""
    error = "".join(traceback.format_exception_only(exception)).strip()
    return f"## {heading}\n{literal_via_fence(error)}"


def write_story(story: StoryBase, closing_documentation: str | None = None) -> None:
    """Finalize ``story`` and link it as ``latest``; never raises so artifacts can't mask the run's result.

    ``closing_documentation`` is markdown to end the document with, such as why the run failed.
    """
    if not story.enabled:
        return
    try:
        if closing_documentation:
            story.add_documentation(closing_documentation)
        story.finalize()
    except Exception:
        log.exception("Failed to write story to %s", story.output_directory)
        return
    link_latest(story.output_directory)
