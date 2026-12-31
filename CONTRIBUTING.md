# Contributing

## The checks

You need Python 3.11 or newer and [`uv`](https://docs.astral.sh/uv/).

```bash
python3 scripts/check.py               # every check
python3 scripts/check.py style tests   # some of them
```

The steps are `style`, `tests`, `corpus`, `docs`, `scan`, `package`, `forms`, `history` and `statements`. GitHub runs the same command on every push and pull request.

## The hook

A hook scans what you are about to push for references into private records, and refuses the push if it finds one. What has been pushed to a public repository stays public, so switch the hook on once in your copy:

```bash
git config core.hooksPath .githooks
```

## Landing a change

A change reaches `develop` or `main` through a pull request whose check `checks-passed` has passed on the newest state of the target branch. Push your branch, then run these four commands (use `--base main` for a release):

```bash
git push -u origin HEAD

gh pr create --base develop --fill
git fetch origin && git merge origin/develop && git push   # brings the branch up to date with its target
gh pr checks --watch                 # waits for the checks; run it again if none are listed yet
gh pr merge --merge
```
