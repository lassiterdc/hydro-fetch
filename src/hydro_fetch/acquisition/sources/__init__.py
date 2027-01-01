"""The adapters of the sources: one module for each source, naming its adapters in ``ADAPTERS``.

``hydro_fetch.acquisition.source`` finds them by scanning this folder. A module here imports nothing
beyond the standard library, ``acquisition.input``, ``acquisition.source`` and the registry at load
time; the transfer is imported when a source is first used.
"""
