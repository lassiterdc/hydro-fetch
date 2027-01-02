"""Start-up file of the environment the documentation steps run in, and of no other.

`site` imports it in every Python process of that environment, so a command in a `bash` step is
reached too. With `HYDRO_FETCH_CHECK_CALLS` naming a folder, the calls of the package are recorded
there. With `HYDRO_FETCH_CHECK_STORED` naming a folder, its files stand in for every source.
The package itself reads neither variable.
"""

import os
from pathlib import Path

_calls = os.environ.get("HYDRO_FETCH_CHECK_CALLS")
if _calls:
    import observe

    observe.write_to(_calls)

_folder = os.environ.get("HYDRO_FETCH_CHECK_STORED")
if _folder:
    from hydro_fetch.acquisition import source

    source.stored_files = Path(_folder).resolve()
