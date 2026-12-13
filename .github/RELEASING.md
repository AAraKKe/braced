# Releasing

## Once, before the first release

In this order:

1. **Settings > Environments:** create `pypi` with required reviewers, and allow only tags `v*`. This comes first,
   because GitHub creates a missing environment by itself, without any protection.
2. **PyPI:** add this repository, the workflow `publish.yml` and the environment `pypi` as a trusted publisher of the
   project.
3. **Settings > Secrets and variables > Actions > Variables:** set `PUBLISH_ENABLED` to `true`.

## Each release

1. Start the workflow `ci` by hand on `main`, with all platforms, and wait for `ok`.
2. Push a tag `v` and the version in `pyproject.toml`, for example `v0.1.0`. The workflow `publish` builds and tests
   the wheels.
3. Approve the job `publish` in the environment `pypi`.
