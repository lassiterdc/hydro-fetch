"""The readers of the source files, one module for each format.

A module states ``FIELD``, the keys that prove a field of its files with their types,
``REQUIRED``, the entries of a description it needs, and
``read(files, description, quantity, grid) -> xarray.Dataset``. ``files`` are the ``InputFile``
values ``open_input`` hands over. The result holds one variable, ``number``, with the numbers as
the file holds them and not yet read, on ``time, latitude, longitude``, with ``source_file``
beside ``time`` and the coordinates and coordinate system of the registered grid.

A format of data without a grid gives ``number`` on ``time, feature``. Its module may state
``ENTRY``, the keys of the entry of the product that ``read`` takes as further arguments.
"""

from __future__ import annotations

from hydro_fetch.failures import ProcessingError

__all__ = ["SourceFileError"]


class SourceFileError(ProcessingError):
    """A file is not what the description of its source states."""
