"""Generation of narrative documentation - screenshots interleaved with markdown."""

from .runs import (
    failure_documentation,
    link_latest,
    run_directory,
    story_for_run,
    write_story,
)
from .story import (
    NoopStory,
    Story,
    StoryBase,
)

__all__ = [
    "NoopStory",
    "Story",
    "StoryBase",
    "failure_documentation",
    "link_latest",
    "run_directory",
    "story_for_run",
    "write_story",
]
