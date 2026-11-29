# nio-smith

## Git
- Commit directly to `master`, without creating a branch first. Push only when asked.
- Prefix the subject of commits changing a plugin with `Plugin <pluginname>: `, continuing in lowercase
  (`Plugin dates: fix dates with time zones`), or `Plugins <a> and <b>: ` for several. Commits changing core
  functionality as well keep an unprefixed subject, and their body prefixes the lines about a plugin the same way.
- Some plugins are developed in their own local git repositories inside `plugins/`, ignored through
  `.git/info/exclude`. Follow the `CLAUDE.md` in their directory, and keep their code out of this repository.

## Testing
- `tests/release_tests.py` tests the bot and its plugins against two local Synapse instances, `docs/TESTING.md`
  describes what it checks and how the test environment is set up.
- When adding or changing functionality (core or plugins), add or adjust the matching checks in
  `tests/release_tests.py` and their description in `docs/TESTING.md` in the same commit: new commands, hooks,
  timers, config options, changed behaviour or messages checked there.
- `tests/testenv.py` sets up, starts and stops the test environment. Keep it in line with the setup described in
  `docs/TESTING.md`.
- When preparing a new release, set up the test environment with `tests/testenv.py setup`, start it and run
  `tests/release_tests.py`. Report which checks passed and which failed before the release is tagged.
