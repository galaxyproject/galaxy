"""Compatibility re-export for Tool Shed tools.

The MAF utilities are owned by :mod:`galaxy.datatypes.util.maf_utilities`.
Some Tool Shed tools still import this path.
"""

from galaxy.datatypes.util.maf_utilities import *  # noqa: F401,F403
