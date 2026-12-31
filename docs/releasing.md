# Releasing

A version tag on a commit of `main` publishes a version. The workflow `publish.yml` does the rest and asks for your approval before each upload.

A version whose number ends in `rc` and a digit, such as `0.2.0rc1`, is a trial. It goes to the test site of PyPI, never to PyPI, and gets a GitHub release marked as a pre-release.

## Once, before the first release

- Switch on the repository in the GitHub settings of your Zenodo account. Zenodo then archives each GitHub release.
- At [PyPI](https://pypi.org) and at [the test site](https://test.pypi.org), check the trusted publisher of `hydro-fetch`: workflow `publish.yml`, with the environment `pypi` or `testpypi`.
- Compare the GitHub settings with `.github/settings.yaml`: `python3 scripts/check_settings.py`.

## Prepare the version

On `develop`, through a pull request:

1. State the version and the date in `CITATION.cff` and in the newest heading of `HISTORY.md`, as `## VERSION - YYYY-MM-DD`. The date may not be after the day you set the tag.
2. For a trial, the `message` of `CITATION.cff` is `This is a trial release. Do not cite it.` and no identifier is stated except that of the software as a whole, `10.5281/zenodo.25849674`. A release has another message, and states its identifier in `CITATION.cff`, `README.md` and `docs/index.md`.
3. Renew the list of finished systems from the planning records:

    ```bash
    uv run --locked python -m hydro_fetch.equivalence.release_check --planning DIR --write
    ```

4. Name every unfinished system under the version's heading in `HISTORY.md`. The documentation may not describe one.
5. Check the statements and the release decision:

    ```bash
    python3 scripts/check.py statements
    PYTHONPATH=src python3 -m hydro_fetch.equivalence.environment run -- -m hydro_fetch.equivalence.release_check --tag vVERSION
    ```

Then merge `develop` into `main` through a pull request.

## Publish

```bash
git switch main && git pull
git tag -a vVERSION -m "VERSION"
git push origin vVERSION
```

The workflow runs these jobs, and each starts only when all before it have passed:

| Job | What it does |
| --- | --- |
| `conditions` | the tag is a version, its commit is in `main`, and the files agree with the tag |
| `checks` | every check; it builds the package files and tries them |
| `equivalence` | the release decision of the comparison tests |
| `files` | the stored files have the right checksums, their text agrees with the tag, and the test runs passed |
| `testpypi` | your approval, then the upload to the test site |
| `install` | installation from the test site, with the newest and with the locked libraries |
| `pypi` | not for a trial: your approval, then the upload to PyPI |
| `release` or `trial-release` | the GitHub release with both files, `SHA256SUMS` and `uv.lock` |

The summary of the run shows the checksums of the files you approve.

## After a release

1. On PyPI, mark `0.1.0` as withdrawn (yank it), once `0.2.0` is published.
2. Merge `main` back into `develop` through a pull request.
3. Check that the package from PyPI and the archive at Zenodo state the identifier of the software, that the identifier leads to the new version, and that the release page shows the identifier of that version alone.

## When a job fails

**Start the failed jobs again** when the cause was outside the repository, such as a site that did not answer. They take the files stored by the first start. A file the site already holds is passed over, and another file under the same version stops the job. The stored files are kept for 90 days.

**A wrong tag or commit, before any upload:** version tags cannot be moved or deleted. Switch off the rule `version-tags-fixed` on GitHub, delete the tag, and switch the rule on again with `python3 scripts/check_settings.py --apply version-tags-fixed`. Then correct the commit and set the tag again.

**After an upload**, the version is taken: prepare the next number.
