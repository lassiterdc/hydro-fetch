# Releasing
<!-- passage: releasing
system: packaging-and-release
relies: [file:.github/workflows/publish.yml]
-->

A version tag on a commit of `main` publishes a version. The workflow `publish.yml` does the rest and asks for your approval before each upload to PyPI and to its test site.

A version whose number ends in `rc` and a digit, such as `0.2.0rc1`, is a trial. It goes to the test site of PyPI, never to PyPI, and gets a GitHub release marked as a pre-release.

## Once, before the first release
<!-- passage: before-the-first-release
system: packaging-and-release
relies: [file:.github/workflows/publish.yml, file:.github/settings.yaml, file:scripts/check_settings.py]
-->

- Switch on the repository in the GitHub settings of your Zenodo account. Zenodo then archives each GitHub release.
- At [PyPI](https://pypi.org) and at [the test site](https://test.pypi.org), check the trusted publisher of `hydro-fetch`: workflow `publish.yml`, with the environment `pypi` or `testpypi`.
- Compare the GitHub settings with `.github/settings.yaml`: `python3 scripts/check_settings.py`.

## Prepare the version
<!-- passage: prepare-the-version
system: packaging-and-release
needs: [equivalence]
relies: [script:scripts/check_statements.py, file:src/hydro_fetch/equivalence/release_check.py,
  script:scripts/docs/reading.py]
-->

On `develop`, through a pull request:

1. State the version and the date in `CITATION.cff` and in the newest heading of `HISTORY.md`, as `## VERSION - YYYY-MM-DD`. The date may not be after the day you set the tag.
2. For a trial, the `message` of `CITATION.cff` is `This is a trial release. Do not cite it.` and no identifier is stated except that of the software as a whole, `10.5281/zenodo.25849674`. A release has another message, such as `If you use this software, please cite it with the metadata in this file.` It states one identifier, the same in `CITATION.cff`, `README.md` and `docs/index.md`: that of the software as a whole, because Zenodo gives a version its own identifier only after the release.
3. Renew the list of finished systems, the parts of the package whose work is complete, in `tests/equivalence/register/systems.toml`. `DIR` is the folder of the maintainer's planning records, which are not part of the repository:

    ```bash
    uv run --locked python -m hydro_fetch.equivalence.release_check --planning DIR --write
    ```

4. Name every unfinished system under the version's heading in `HISTORY.md`. The site of a version leaves out the passages of `docs/` that are about an unfinished system or need one. `README.md` may neither have such a passage nor name an unfinished system, for a trial too.
5. Check the statements, and the release decision: whether each finished system passes the tests that compare it with the old code it replaces.

    ```bash
    python3 scripts/check.py statements
    PYTHONPATH=src python3 -m hydro_fetch.equivalence.environment run -- -m hydro_fetch.equivalence.release_check --tag vVERSION
    ```

6. After the last change of a page, have [all pages read](contributing/editor.md#read-all-pages-before-a-release) and commit the record. This check has to pass:

    ```bash
    uv run --locked --group docs --python 3.13 python scripts/docs/reading.py check
    ```

Then merge `develop` into `main` through a pull request.

## Publish
<!-- passage: publish
system: packaging-and-release
relies: [file:.github/workflows/publish.yml, script:scripts/release.py]
-->

```bash
git switch main && git pull
git tag -a vVERSION -m "VERSION"
git push origin vVERSION
```

The workflow runs these jobs. `conditions`, `checks` and `equivalence` start together, `documentation` starts when `checks` has passed, `files` starts only when all four have passed, and each later job waits for the ones before it:

| Job | What it does |
| --- | --- |
| `conditions` | the tag is a version, its commit is in `main`, the files agree with the tag, and the pages of a release or trial have been read |
| `checks` | every check; it builds the package files and tries them |
| `equivalence` | the release decision of the comparison tests |
| `documentation` | the stored folder of the site answers for the commit: its steps ran with the real sources and the stored wheel, and no run by hand of its pages has expired |
| `files` | the stored package files, the wheel and the source file, have the right checksums, their text agrees with the tag, and the test runs passed |
| `testpypi` | your approval, then the upload to the test site |
| `install` | installation from the test site, with the newest and with the locked libraries |
| `pypi` | not for a trial: your approval, then the upload to PyPI |
| `release` or `trial-release` | the GitHub release with the two package files, `SHA256SUMS`, `uv.lock` and the folder of the site |
| `site` or `trial-site` | the site of all versions, uploaded, compared and then made public |

The summary of the run shows the checksums of the files you approve.

## After a release
<!-- passage: after-a-release
system: packaging-and-release
relies: [file:.github/workflows/publish.yml]
-->

1. Once, after `0.2.0` is published: on PyPI, mark `0.1.0` as withdrawn (yank it).
2. Merge `main` back into `develop` through a pull request.
3. Check that the package from PyPI and the archive at Zenodo state the identifier of the software, that the identifier leads to the new version, and that the release page shows the identifier of that version alone.

## When a job fails
<!-- passage: when-a-job-fails
system: packaging-and-release
relies: [file:.github/workflows/publish.yml, file:.github/settings.yaml]
-->

**Start the failed jobs again** when the cause was outside the repository, such as a site that did not answer. They take the files stored by the first start. A file the site already holds is passed over, and another file under the same version stops the job. The stored files are kept for 90 days.

**A wrong tag or commit, before any upload:** version tags cannot be moved or deleted. In the settings of the repository on GitHub, under Rules and Rulesets, switch off the rule `version-tags-fixed`. Delete the tag on GitHub and in your clone with `git push origin :refs/tags/vVERSION` and `git tag -d vVERSION`. Switch the rule on again with `python3 scripts/check_settings.py --apply version-tags-fixed`. Then correct the commit and set the tag again.

**After an upload**, the version is taken: prepare the next number.
