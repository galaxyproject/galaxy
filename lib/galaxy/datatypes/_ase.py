"""ASE, an optional dependency that enhances the metadata of molecule datatypes.

It lives in its own module so that importing :mod:`galaxy.datatypes.molecules`
does not import ASE, and with it numpy and scipy. With lazy imports (Python 3.15)
ASE is imported when a molecule dataset first needs it.
"""

__all__ = ["ase_io"]

try:
    from ase import io as ase_io
except ImportError:
    ase_io = None  # type: ignore[assignment, unused-ignore]
