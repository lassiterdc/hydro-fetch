# Equivalence records

Tests here show that the new code computes what the files under `_old_code_to_refactor/` computed.
Nothing writes into that folder.

| Path | Holds | Written by |
|---|---|---|
| `manifest.json` | every legacy file, its digest and its items | `python -m hydro_fetch.equivalence.corpus_record` |
| `extractions/{legacy path}/{first}-{last}.txt` | the exact bytes of one item | `extraction_store.write` |
| `extractions/{legacy path}/record.json` | the two digests of each stored text | `extraction_store.write` |
| `extractions/.../{first}-{last}.adapted.txt` and `.diff` | a changed copy a lift runs, and the change | a person |
| `register/{legacy path}.toml` | one verdict per item | a person |

An item is one line range of a legacy file. Python files are divided at `# %%` cell markers and around
each top-level function or class; any other file is one item.

Check the register for one file or folder:

```bash
PYTHONPATH=src python -m hydro_fetch.equivalence.register_checks --only _old_code_to_refactor/local/
```
