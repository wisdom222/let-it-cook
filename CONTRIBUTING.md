# Contributing

Let it Cook targets macOS 14 and later. Use Swift 6 and Python 3.12 or 3.13 for development with local speech support. Keep new paths small and make their data handling easy to audit.

## Local checks

```sh
make venv
make lint
make test-protocol
make test
make bench-memory
make bench RUNS=8 SEED=23
```

`make venv` prepares the development environment only. `make install` builds the app, adds on-device speech dependencies where supported and records a local path in Application Support. `make icon` rebuilds the app icon from the same symbol used by the menu bar and overlay.

- Use synthetic data. Exercise speech, control resolution, confirmation, cancellation and stale-frame behavior without real input. Keep network and paid tests opt-in.
- Validate changed messages in [the protocol](protocol/README.md). Include an example and matching Swift and Python tests.
- Run `app/scripts/test.sh --filter NAME` or `.venv/bin/python -m pytest tests/test_file.py` to focus a test. `make check` runs repository checks and both full suites.
- `make dmg` builds and verifies an Apple silicon disk image with pinned, hash-checked Python and wheels. It mounts the image, checks the signature and exercises a scripted dry run. `app/scripts/e2e_update.sh` tests updates with temporary fixtures. Use dedicated signing credentials only for an authorized release.
- Do not check in local settings, keys, screenshots from real users, machine paths, model weights or packaged artifacts.

## Upstream review

`make upstream-review` fetches [Freefall main](https://github.com/walidboulanouar/freefall) into a remote-tracking ref and compares it with the last reviewed revision. It does not merge, install, execute downloaded code or publish. Review the actual diff and licenses. Adapt relevant changes to the Mac app and include regression coverage. Advance the revision in `scripts/review_upstream.sh` only after review.

The product repository is [wisdom222/let-it-cook](https://github.com/wisdom222/let-it-cook). Keep the upstream copyright and permission notice in source and packaged copies. Document the origin and licensing of any additional dependencies or assets.
