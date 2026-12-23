# Contributing

## How work flows

1. **Issue first.** Every change starts from an issue that says what and why.
2. **Branch per issue.** `feat/...`, `fix/...`, `chore/...` from `main`.
3. **Pull request.** Reference the issue (`Closes #N`), say how you checked the change, and what reviewers should look at.
4. **Checks.** CI runs the full test suite, including integration tests on PostgreSQL 16 + Apache AGE 1.6.0. It must pass.
5. **Review.** [CodeRabbit](https://coderabbit.ai) reviews every pull request automatically and again on each push. Answer each comment: fix it, or reply why not. Reply `@coderabbitai` in a comment to ask it a question `@coderabbitai review` to review commits it has not seen, or `@coderabbitai full review` to review the whole PR again. Automatic review skips draft PRs and titles containing "WIP" or "do not merge"; once such a PR is ready, mark it ready or retitle it, or comment `@coderabbitai review`.
6. **Merge.** A maintainer merges once CI is green, CodeRabbit has posted a completed review for the latest commit, and its comments are resolved. CI passing with no comments is not enough: check that the review ran. If CodeRabbit reports nothing to review, ask for `@coderabbitai full review`; do not merge a PR that changes code under `src/` without a completed review.

### Releases

There is no separate release PR. The feature PR that is released carries, as a commit of its own if you like:

1. The new version in `pyproject.toml`, `src/governed_ontology/__init__.py`, `uv.lock`, `server.json` (three times: the last is the tag of the image), `charts/governed-ontology/Chart.yaml` (`appVersion`, and the chart's own `version`), and the image tags in `docs/guide*.md`.
2. The `CHANGELOG.md` entry, dated.

After it merges and CI on `main` is green, a maintainer publishes the GitHub release `vX.Y.Z` from `main`. That runs `release.yml`: PyPI and the container image, then the MCP registry, which lists both. If other PRs go into the same release, the last one to merge carries the version.

### Maintainers and outside contributors

- **Outside contributors:** every CodeRabbit comment is answered (fixed, or replied to with a reason) before a maintainer merges.
- **Maintainers:** CI must pass. CodeRabbit reviews once when the PR opens; fix Major findings, and fix Minor ones or file them as issues. A maintainer may merge their own PR once CI is green.

## Local setup

```bash
uv sync --all-extras
uv run pytest            # needs Docker for the integration tests
```

## What a change to access control needs

Changes to `policy.py`, `governance.py` or the loader need a test that tries the leak or bypass the change is meant to prevent, run as a non-superuser role. `governed-ontology audit` should report zero leaks on the example.

## Data

Examples and tests use synthetic data only. Do not commit real schemas, data or role names from any organization.
