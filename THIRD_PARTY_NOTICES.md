# Third-party notices

Hydro-Fetch is licensed under the GNU Affero General Public License v3.0 or
later (see `LICENSE`). This file records the licence audit of the four scripts
absorbed from `multidriver-swg` into
`_old_code_to_refactor/from_multidriver_swg/` and reproduces the MIT notice
for each script whose source and licence are confirmed.

## Licence audit

Each script was compared with `multidriver-swg` at commit
`1fba5826d024cf10ffb5d31ebd268b2900c48651`. Every edit from that source is
listed below; all other lines are byte-identical. The licence declared at that
commit is `license = {text = "MIT"}` in `pyproject.toml`. That tree has no
licence file; the later tag `legacy-corpus-1` carries the MIT licence text in
`_old_code_to_refactor/LICENSE` (`Copyright (c) 2022 Daniel Lassiter`).

| Script | Source path and full commit | Edits | Stored extracts | Declared licence and where it is declared | Result |
|---|---|---|---|---|---|
| `_a2_dwnld_aorc_pre_mrms.py` | `_old_code_to_refactor/_a2_dwnld_aorc_pre_mrms.py` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`multidriver-swg`) | Provenance header comment added; `from _inputs import *` -> `from _paths import *`; `from _utils import *` -> `from _local_utils import *` | `1-29`, `50-68`, `69-71`, `72-99` | MIT, declared in `pyproject.toml` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`license = {text = "MIT"}`); no licence file in that tree; later tag `legacy-corpus-1` holds `_old_code_to_refactor/LICENSE`, an MIT text (Copyright (c) 2022 Daniel Lassiter) | confirmed |
| `_a_dwnld_and_process_water-level-data.py` | `_old_code_to_refactor/_a_dwnld_and_process_water-level-data.py` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`multidriver-swg`) | Provenance header comment added; `from _inputs import *` -> `from _paths import *` | `10-74`, `75-122`, `123-206`, `207-273`, `308-317`, `318-346`, `347-355`, `356-385` | MIT, declared in `pyproject.toml` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`license = {text = "MIT"}`); no licence file in that tree; later tag `legacy-corpus-1` holds `_old_code_to_refactor/LICENSE`, an MIT text (Copyright (c) 2022 Daniel Lassiter) | confirmed |
| `_b_gen_wshed-precip-tseries-from-mrms.py` | `_old_code_to_refactor/_b_gen_wshed-precip-tseries-from-mrms.py` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`multidriver-swg`) | Provenance header comment added; `from _inputs import *` -> `from _paths import *` | `27-46`, `47-50`, `51-117`, `139-143`, `144-149`, `150-175`, `182-207`, `208-245`, `252-258`, `261-294`, `295-299`, `300-307`, `308-335`, `336-346` | MIT, declared in `pyproject.toml` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`license = {text = "MIT"}`); no licence file in that tree; later tag `legacy-corpus-1` holds `_old_code_to_refactor/LICENSE`, an MIT text (Copyright (c) 2022 Daniel Lassiter) | confirmed |
| `_c_gen_ncei_hrly_and_daily_data.py` | `_old_code_to_refactor/_c_gen_ncei_hrly_and_daily_data.py` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`multidriver-swg`) | Provenance header comment added; the broken `from _inputs import def_inputs_for_c` import and unpacking replaced with five direct imports from `_paths` (`f_daily_summaries`, `f_hourlyprecip`, `fld_out_c_plts`, `fld_out_c_processed_data`, `min_record_length`) | `36-45`, `46-50`, `51-100`, `101-107` | MIT, declared in `pyproject.toml` at `1fba5826d024cf10ffb5d31ebd268b2900c48651` (`license = {text = "MIT"}`); no licence file in that tree; later tag `legacy-corpus-1` holds `_old_code_to_refactor/LICENSE`, an MIT text (Copyright (c) 2022 Daniel Lassiter) | confirmed |

## Notices

All four scripts have confirmed source and licence, so the MIT licence notice
is reproduced once for each.

### `_a2_dwnld_aorc_pre_mrms.py`

Absorbed from `multidriver-swg` at `1fba5826d024cf10ffb5d31ebd268b2900c48651`,
source `_old_code_to_refactor/_a2_dwnld_aorc_pre_mrms.py`.

MIT License

Copyright (c) 2022 Daniel Lassiter

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

### `_a_dwnld_and_process_water-level-data.py`

Absorbed from `multidriver-swg` at `1fba5826d024cf10ffb5d31ebd268b2900c48651`,
source `_old_code_to_refactor/_a_dwnld_and_process_water-level-data.py`.

MIT License

Copyright (c) 2022 Daniel Lassiter

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

### `_b_gen_wshed-precip-tseries-from-mrms.py`

Absorbed from `multidriver-swg` at `1fba5826d024cf10ffb5d31ebd268b2900c48651`,
source `_old_code_to_refactor/_b_gen_wshed-precip-tseries-from-mrms.py`.

MIT License

Copyright (c) 2022 Daniel Lassiter

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

### `_c_gen_ncei_hrly_and_daily_data.py`

Absorbed from `multidriver-swg` at `1fba5826d024cf10ffb5d31ebd268b2900c48651`,
source `_old_code_to_refactor/_c_gen_ncei_hrly_and_daily_data.py`.

MIT License

Copyright (c) 2022 Daniel Lassiter

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
