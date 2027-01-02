# Write a page
<!-- passage: write-a-page
system: documentation-and-examples
relies: [file:docs/pages.yaml, file:scripts/docs/build.py]
-->

The guide is the Markdown files in `docs/`. Write for a reader who has the package and has not read its code. A new page needs a row in `docs/pages.yaml`, which holds the pages in reading order, each with its title in the menus. The build refuses a page that has no row. Use ordinary Markdown only, without the notes, blocks or other special forms of one site program. A public function, written in full as inline code, becomes a link to its page in the reference.

## The form of a passage
<!-- passage: the-form-of-a-passage
system: documentation-and-examples
relies: [file:scripts/docs/passages.py, file:scripts/docs/uses.py]
-->

A passage is a heading with its text up to the next heading. Directly under the heading stands its mark, an HTML comment that readers do not see. This is the start of a page with one passage:

````markdown
# Deliver a product
<!-- passage: deliver-a-product
system: delivery
needs: [product]
relies: [function:hydro_fetch.delivery.deliver.deliver, form:csv]
-->

`hydro_fetch.delivery.deliver.deliver` writes one product in the form that a model reads.
````

| Key | What it holds |
| --- | --- |
| `passage` | The name of the passage: small letters, digits and hyphens, once on its page. |
| `system` | The part of the package that the passage is about, such as `delivery`, by its name in `tests/equivalence/register/systems.toml`. |
| `needs` | Other systems that what it says depends on. It may be left out. |
| `relies` | What makes the passage wrong when it changes: entries of the code such as `function:`, `option:`, `form:` or `project-file:`, and `script:PATH` or `file:PATH` for a script or another file. |

A passage that relies on no entry says `relies: nothing` and gives the reason under `because`.

## Code on a page
<!-- passage: code-on-a-page
system: documentation-and-examples
relies: [file:scripts/docs/steps.py, file:scripts/docs/run_pages.py, file:scripts/docs/start_files.py,
  file:scripts/docs/by_hand.py, file:docs/pages.yaml]
-->

The checks run the code of a page as a reader would. A block in `python` or `bash` is one of three:

- A step is run, in the order of the page, in a folder of its own and with the package installed. Every
  `python` block is a step, and so is a `bash` block that is neither of the other two.
- A checkout command is a `bash` block that calls `git`, `gh`, `uv`, or a file or module that the
  installed package does not hold. It is not run: `bash` has to read it, each file it names has to be
  tracked, and a script has to know each option.
- A run by hand is a `bash` block with the mark `by-hand`, for what needs a cluster. A person runs it
  and stores the outcome with `scripts/docs/by_hand.py`, which records it in `docs/by_hand.yaml`. The
  record expires when the step, the example files, the lock file, the image recipe or what the page
  relies on changes. An expired record stops a version that holds the page.

Type no result. What a step prints is put below it, with each picture. These marks are HTML comments:

| Mark | Where it stands | What it does |
| --- | --- | --- |
| `<!-- value: NAME -->` | in a sentence | puts in the value of a Python name after the last step of the passage |
| `<!-- file: PATH -->` | on a line of its own | shows a file of `docs/examples/` |
| `<!-- output: hidden -->` | before a step | runs the step and shows nothing of it |
| `<!-- by-hand: NAME, needs: cluster -->` | before a `bash` block | names a run by hand |

In `docs/pages.yaml`, `start` lists the files a page begins with: files of `docs/examples/`, or ones
that `scripts/docs/start_files.py` makes. The page offers them for download. `example: true` says that
the page has to have a step.

## What the checks ask
<!-- passage: what-the-checks-ask
system: documentation-and-examples
relies: [file:scripts/check.py, file:scripts/docs/build.py, file:scripts/docs/text_check.py,
  file:scripts/docs/repeats.py, file:scripts/docs/review.py]
-->

```bash
python3 scripts/check.py docs style scan
```

The step `docs` runs the tests of the documentation scripts and then these checks:

- Every step of a page passes, and every run by hand is recorded as successful.
- The site builds without a warning, and every link inside it leads somewhere.
- Every public text, such as a page, a docstring or a message, is of a known kind; `scripts/docs/kinds.yaml` lists the kinds.
- The words follow the rules in `styles/`: one word for one thing (`styles/HydroFetch/Terms.yml` lists them), American spelling, and no unfinished text. A finding that has to stand goes into `docs/exceptions.yaml` with its reason.
- No sentence stands twice in the pages and the texts of the code.
- The documentation editor has confirmed each passage against what it relies on and has agreed to each page. Every supported dataset, option and command is named by a passage.

It also lists what changed in the pages made from the code. The step `scan` refuses references into records that are not published, and `style` checks the Python code.

## After you change a page
<!-- passage: after-you-change-a-page
system: documentation-and-examples
relies: [file:scripts/docs/review.py]
-->

A changed page or a changed thing that a passage relies on waits for [the documentation editor](editor.md). This command shows what waits:

```bash
uv run --locked --group docs --python 3.13 python scripts/docs/review.py show
```

Do not confirm your own change. The command that stores a confirmation refuses an editor who made the change. Until the editor has confirmed, the step `docs` fails on the changed passages, so run it again afterwards.
