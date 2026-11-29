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

## Releases
- Release notes are published with the release on Codeberg (https://codeberg.org/alturiak/nio-smith/releases), where
  earlier ones can be read for reference, e.g. through `https://codeberg.org/api/v1/repos/alturiak/nio-smith/releases`.
  Draft them from the commits since the last tag (`git log <last tag>..HEAD`) and the "Unreleased" section of
  `docs/BREAKING.md`, in this format:

  ```markdown
  One or two sentences on the release's highlights and requirement changes, e.g. a new minimum Python or matrix-nio version.

  ⚠️ Upgrade notes
  ===
  - What admins have to do or will notice: new requirements, changed defaults, removed features, migrations. Point to
    docs/BREAKING.md for details. Leave the section out if there's nothing to note.

  ✨ Features
  ===
  - Describe the change from a user's point of view (https://codeberg.org/alturiak/nio-smith/commit/<full hash>)
  - Mention fixed issues as (#39), several commits are comma-separated in the same parentheses

  🔒 Security
  ===
  - ...

  🐛 Bug Fixes
  ===
  - ...

  🧩 Plugins
  ===
  #### New plugin: [<name>](plugins/<name>)
  what it does, required accounts or keys (https://codeberg.org/alturiak/nio-smith/commit/<full hash>)

  #### [<name>](plugins/<name>)
  - lowercase entries, one per change (https://codeberg.org/alturiak/nio-smith/commit/<full hash>)

  ⚙Internal
  ===
  - Tests, dependencies, refactoring, documentation

  **Full Changelog**: https://codeberg.org/alturiak/nio-smith/compare/<last tag>...<new tag>
  ```

  Sections without entries are left out, plugins are listed alphabetically. Commits only changing instructions for
  contributors (CLAUDE.md) or formatting aren't listed, and nothing about plugins developed in their own repositories.
- The release commit (`Release v<version>`) sets the version in `pyproject.toml` and the tag in `docs/SETUP.md`
  (`git clone --branch`, `git checkout`), and updates `docs/BREAKING.md`.
- `docs/BREAKING.md` lists changes that require action when upgrading, newest first:
  - "Unreleased": breaking changes on `master` without a release yet, under `### master`. Add an entry (`#### <title>`)
    in the same commit as the breaking change.
  - "Recent": releases of the last two months, as `### v<version> (<release date>)`, "No breaking changes." if a release
    has none. With each release, `### master` becomes the new version's heading under "Recent", and an empty
    `### master` stays under "Unreleased".
  - "Past": older releases. Move releases from "Recent" to "Past" once they're older than two months, e.g. when
    preparing a release.
