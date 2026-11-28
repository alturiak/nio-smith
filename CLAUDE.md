# nio-smith

## Testing
- `docs/TESTING.md` documents manual tests of the bot and all plugins, run against two local Synapse instances.
- When adding or changing functionality (core or plugins), update the matching tests in `docs/TESTING.md` in the same
  commit: new commands, hooks, timers, config options, changed behaviour or log messages referenced there.
- `tests/release_tests.py` scripts the part of these tests that doesn't need a real client. Extend it along with
  `docs/TESTING.md` where a new or changed feature can be checked by a script.
- `tests/testenv.py` sets up, starts and stops the test environment. Keep it in line with the setup described in
  `docs/TESTING.md`.
- When preparing a new release, set up the test environment with `tests/testenv.py setup` and run all tests: the script, then the
  remaining manual ones (as far as possible without a real client, e.g. with a short nio script). Report which passed,
  which failed and which couldn't be run (e.g. missing API keys) before the release is tagged.
