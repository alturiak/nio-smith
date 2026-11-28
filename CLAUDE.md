# nio-smith

## Testing
- `docs/TESTING.md` documents manual tests of the bot and all plugins, run against two local Synapse instances.
- When adding or changing functionality (core or plugins), update the matching tests in `docs/TESTING.md` in the same
  commit: new commands, hooks, timers, config options, changed behaviour or log messages referenced there.
- When preparing a new release, set up the test environment described there and run all tests. Report which passed,
  which failed and which couldn't be run (e.g. missing API keys) before the release is tagged.
