# The documentation editor
<!-- passage: the-documentation-editor
system: documentation-and-examples
relies: [file:scripts/docs/review.py]
-->

Every new or changed page needs the agreement of an editor who did not make the change: a person, or an agent session that had no part in it. `docs/reviews.yaml` names both with the date. Read [how a page is written](pages.md) first.

## What to ask of a page
<!-- passage: what-to-ask-of-a-page
system: documentation-and-examples
relies: nothing
because: it is the task of a person, which no code carries out
-->

Read the page as someone who knows only what the pages before it say. Refuse it when one of these is not met, and name the place:

1. What the reader must know first is on the page, or the page links to where it stands.
2. The page says where the reader goes next.
3. Each name in an example is defined there, or the page says where it comes from.
4. Each term is explained where it first stands, or links to its explanation.
5. Each claim agrees with what the passage relies on.
6. Every number that comes from a run stands as a `value` mark.

## The statements
<!-- passage: the-statements
system: documentation-and-examples
relies: [file:scripts/docs/review.py]
-->

`docs/statements.yaml` lists what has been decided that a page must say about each system, a part of the package. A row names the `system` and the `statement`. Once a passage says it, add `said_by: {page: PAGE, passage: NAME}`. A row without a passage is reported, and it fails once its system is finished: `complete = true` in `tests/equivalence/register/systems.toml`. The repository is public, so a row cites no private record.

## Confirm, decide and agree
<!-- passage: confirm-decide-and-agree
system: documentation-and-examples
relies: [file:scripts/docs/review.py]
-->

Each command takes the name of who made the change and of the editor. `confirm` and `decide` also take `--by`, the name of who did the look behind the answer, which may be the editor. Run them with `uv run --locked --group docs --python 3.13 python`:

```bash
scripts/docs/review.py show
scripts/docs/review.py confirm PAGE#PASSAGE THING --change-by NAME --by NAME --editor NAME \
    --looked-at TEXT --led-to unchanged
scripts/docs/review.py decide FUNCTION --behaviour same --evidence TEXT --change-by NAME --by NAME --editor NAME
scripts/docs/review.py agree PAGE --change-by NAME --editor NAME
```

`show` prints what waits; take `THING` and `FUNCTION` as it names them. `TEXT` is your own words: what you looked at, or why the behavior is the same. `confirm` says that one passage still fits one thing it relies on; use `--led-to corrected` when you had to change the passage, and `unchanged` when not. `decide` answers a change in a function that a thing uses further down: with `different`, each passage above it has to be confirmed again. `agree` accepts a whole page as it stands.

## Read all pages before a release
<!-- passage: read-all-pages-before-a-release
system: documentation-and-examples
relies: [file:scripts/docs/reading.py, file:.github/workflows/publish.yml]
-->

The reader has not worked on the changes and sees only the pages. Write them into an empty folder:

```bash
uv run --locked --group docs --python 3.13 python scripts/docs/reading.py pages --output DIR
```

The command prints the digest of the pages. The reader reads every page and notes each place where something had to be guessed. Answer each question, or repair the page and let the repaired pages be read again. Then add a record to `docs/readings.yaml`, where `commit` is the commit whose pages were read:

```yaml
- commit: 1a2b3c4
  pages: THE DIGEST THAT WAS PRINTED
  by: name of the reader
  date: "2026-01-05"
  questions:
  - place: python/deliver.md, Deliver a product
    question: Which clock does the run period use?
    answer: The one that `clock` names, as the same passage says.
```

`reading.py check` passes when a record has the digest of the present pages and each of its questions has an answer. A changed page makes the record void; a commit that adds only the record does not. The workflow that publishes a version stops a release and a trial version without a valid record.
