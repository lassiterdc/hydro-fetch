# Equivalence records

Tests here show that the new code computes what the files under `_old_code_to_refactor/` computed.
Nothing writes into that folder, with one exception: the 15 lines of three files that held a path on
drive `D:` (`local/__filepaths.py`, `local/a0_qaqc_bias_corrected_mrms_data.py` and
`local/b_generate_visualizations_of_gaga_vs_mrms_events.py`) were changed once to paths below `data/`.

| Path | Holds | Written by |
|---|---|---|
| `manifest.json` | every legacy file, its digest and its items | `python -m hydro_fetch.equivalence.corpus_record` |
| `extractions/{legacy path}/{first}-{last}.txt` | the exact bytes of one item | `extraction_store.write` |
| `extractions/{legacy path}/record.json` | the two digests of each stored text | `extraction_store.write` |
| `extractions/.../{first}-{last}.adapted.txt` and `.diff` | a changed copy a lift runs, and the change | a person |
| `register/{legacy path}.toml` | one verdict per item | a person |
| `register/systems.toml` | the fixed list of 16 systems and whether each is complete | a person, through `release_check --planning DIR --write` |

An item is one line range of a legacy file. Python files are divided at `# %%` cell markers and around
each top-level function or class; any other file is one item.

A `scope-in` row can name parts of the item that another system adopts, each by its line range, its
system and what it holds:

```toml
parts = [{lines = [220, 223], system = "correction", holds = "surge from level and tide"}]
```

`register.owners(row)` is the one function that says which system answers for which lines: each part,
and the lines no part names with the system of the row. A comparison states its lines in its lift
declaration with `@lift(..., lines=((220, 223),))`; empty means the lines the row keeps for itself, and
all lines of one declaration must belong to one system. Each table entry in
`tests/equivalence/new_code/{system}.py` names the same lines with `@entry(item, lines=...)` and stands
in the table of the system that owns them. A part's case name is the old case name and a word for the
part, such as `default_surge`, because stored values are kept by item, case and side. An unreached line
needs its reason in `tests/equivalence/unreached/{system}.toml` of the system that owns the line.

Check the register for one file or folder:

```bash
PYTHONPATH=src python -m hydro_fetch.equivalence.register_checks --only _old_code_to_refactor/local/
```

## Decide a release

A system in `register/systems.toml` is complete (`complete = true`) when it has at least one plan and
all its plans are complete. Those systems are the released ones. The planning records are not in the
package, so a person preparing a release compares the field with them first, and `--write` updates it.
`DIR` is the directory holding one subfolder per system, each with its `records` folder:

```bash
PYTHONPATH=src python -m hydro_fetch.equivalence.release_check --planning DIR --write
```

The release check itself runs the corpus in the locked test environment and reads
`.equivalence/report.json`, never pytest's exit code:

```bash
PYTHONPATH=src python -m hydro_fetch.equivalence.release_check
```

For each released system it requires every scope-in row and all its declared cases to be covered by
green tests, and it stops on a waiting, skipped, failed or missing test, a VOID, a missing, outdated
or damaged stored value, an old-against-today difference without a ruling, and an old text that never
ran and has no ruling. Problems in another system are printed with its waiting and evidence counts
and do not stop the release. A wrong environment always stops it.

With `--tag TAG`, `HISTORY.md` must name every unreleased system under that version's heading, and
no passage of the user documentation (`docs/` and `README.md`) may be about an unreleased system or
need one. The check reads this from the mark of each passage, through `scripts/docs/passages.py`, and
a passage with an absent or wrong mark stops the release too. The README is part of the package, so its
text is searched for the names of the systems as well. A trial version (`rc`) only reports what it
finds in `docs/` and in the marks; what the README says of an unreleased system stops it too:

```bash
PYTHONPATH=src python -m hydro_fetch.equivalence.release_check --tag v0.1.0
```
