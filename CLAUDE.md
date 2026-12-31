# nio-smith

## Git
- Commit directly to `master`, without creating a branch first, except for maintenance releases (see "Maintenance
  releases"). Push only when asked.
- Prefix the subject of commits changing a plugin with `Plugin <pluginname>: `, continuing in lowercase
  (`Plugin dates: fix dates with time zones`), or `Plugins <a> and <b>: ` for several. Commits changing core
  functionality as well keep an unprefixed subject, and their body prefixes the lines about a plugin the same way.
- Some plugins are developed in their own local git repositories inside `plugins/`, ignored through
  `.git/info/exclude`. Follow the `CLAUDE.md` in their directory, and keep their code out of this repository.

## Examples
- Examples in code and documentation (sample messages, names, quotes, test data) and release titles
  (`v<version> – <title>`, e.g. `v0.2.0 – Where we're going, we don't need passwords`) use iconic references to these,
  or similarly nerdy works of fiction and fantasy. Check the titles of earlier releases, so none is used twice:
  - Alien
  - Avatar
  - Back to the Future
  - Breaking Bad
  - Die Hard
  - Ender's Game
  - Futurama
  - Ghostbusters
  - Half-Life
  - The Hitchhiker's Guide to the Galaxy
  - How I Met Your Mother
  - The IT Crowd
  - The Legend of Zelda
  - The Lord of the Rings
  - Mad Max
  - Monty Python and the Holy Grail
  - Mr. Robot
  - Portal
  - Ready Player One
  - Secret of Mana
  - The Sixth Sense
  - Star Fox
  - WarGames

## Testing
- `tests/release_tests.py` tests the bot and its plugins against two local Synapse instances, `docs/TESTING.md`
  describes what it checks and how the test environment is set up.
- When adding or changing functionality (core or plugins), add or adjust the matching checks in
  `tests/release_tests.py` and their description in `docs/TESTING.md` in the same commit: new commands, hooks,
  timers, config options, changed behaviour or messages checked there.
- All tests fail on errors and warnings in the log which they don't expect (`tests/expected_log.py`). Find out where an
  unexpected one comes from before adding it to the expected ones, and don't expect more than the check provokes.
- `tests/testenv.py` sets up, starts and stops the test environment. Keep it in line with the setup described in
  `docs/TESTING.md`.
- When preparing a new release, set up the test environment with `tests/testenv.py setup`, start it and run
  `tests/release_tests.py`. Report which checks passed and which failed before the release is tagged.
- Once a release's arm64 image and Debian package are built, run `tests/package_tests.py image` and `deb` as well
  ("Packages and arm64" in `docs/TESTING.md`), before the release is published. Report their results too.

## Releases
- Release notes are published with the release on code.pack.rocks (https://code.pack.rocks/alturiak/nio-smith/releases),
  where earlier ones can be read for reference, e.g. through
  `https://code.pack.rocks/api/v1/repos/alturiak/nio-smith/releases`. Draft them from the commits since the last tag
  (`git log <last tag>..HEAD`) and the "Unreleased" section of `docs/BREAKING.md`, in this format:

  ```markdown
  **Users:** one or two sentences on what users of the bot will notice: new or changed commands, plugins, messages.

  **Admins:** one or two sentences on what admins running the bot need to know: requirement changes (e.g. a new minimum
  Python version), new config options, changed defaults, required actions. With security fixes, start with
  the number of issues and advise everyone to upgrade: "this release fixes 3 security issues: **please upgrade to v0.3.0 now,
  whichever version you're running**."

  **Developers:** one or two sentences on what plugin developers need to know: new or changed plugin api, hooks,
  helpers, deprecations.

  📦 Install
  ===
  - **Docker or Podman** (amd64, arm64): `docker pull code.pack.rocks/alturiak/nio-smith:<version>`, see [Docker image](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/docs/SETUP.md#docker-image) and the [published packages](https://code.pack.rocks/alturiak/nio-smith/packages)
  - **NixOS** (x86_64, aarch64): there's nothing to download, use the flake `git+https://code.pack.rocks/alturiak/nio-smith?ref=refs/tags/v<version>`, see [NixOS](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/docs/SETUP.md#nixos)
  - **Debian 13 and later, Ubuntu 26.04 and 26.10** (amd64, arm64): from the APT repository, see [Debian package](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/docs/SETUP.md#debian-package), or with the `.deb` files below
  - **From source**: see [SETUP.md](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/docs/SETUP.md), the `.whl` files below are installed through `requirements.txt`

  Upgrading an existing bot? Read the upgrade notes below first.

  ⚠️ Upgrade notes
  ===
  - What admins have to do or will notice: new requirements, changed defaults, removed features, migrations. Point to
    [BREAKING.md](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/docs/BREAKING.md) for details. Leave the section out if there's nothing to note.

  ✨ Features
  ===
  - Describe the change from a user's point of view (https://code.pack.rocks/alturiak/nio-smith/commit/<full hash>)
  - Mention fixed issues as (#39), several commits are comma-separated in the same parentheses

  🔒 Security
  ===
  - [CVSS 8.7](https://www.first.org/cvss/calculator/4.0#CVSS:4.0/<vector>): one entry per fixed security issue, with its number and CVSS 4.0 base score, highest first. All of them are listed here, none under "Bug Fixes", "Plugins" or "Internal": what was possible, and what's different now (found by [<name>](https://code.pack.rocks/<name>), #86, https://code.pack.rocks/alturiak/nio-smith/commit/<full hash>)
  - [<plugin>](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/plugins/<plugin>): those of plugins start with the plugin's name

  🐛 Bug Fixes
  ===
  - ...

  🧩 Plugins
  ===
  #### New plugin: [<name>](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/plugins/<name>)
  what it does, required accounts or keys (https://code.pack.rocks/alturiak/nio-smith/commit/<full hash>)

  #### [<name>](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/plugins/<name>)
  - lowercase entries, one per change (https://code.pack.rocks/alturiak/nio-smith/commit/<full hash>)

  ⚙Internal
  ===
  - Tests, dependencies, refactoring, documentation

  **Full Changelog**: https://code.pack.rocks/alturiak/nio-smith/compare/<last tag>...<new tag>
  ```

  Link files with their full URL, as relative links don't work from the release page: `docs/BREAKING.md` as
  https://code.pack.rocks/alturiak/nio-smith/src/branch/master/docs/BREAKING.md, plugins as
  https://code.pack.rocks/alturiak/nio-smith/src/branch/master/plugins/<name>.
  The summaries for users, admins and developers stay on top, "Install" follows them, as the container image and the
  flake aren't among the files of the release. It names what hasn't been tested, e.g. an architecture.
  Sections without entries, and parts of the summary with nothing to say, are left out, plugins are listed
  alphabetically. Commits only changing instructions for contributors (CLAUDE.md) or formatting aren't listed, and
  nothing about plugins developed in their own repositories.
- Publishing a release on code.pack.rocks copies it to the GitHub mirror (https://github.com/alturiak/nio-smith)
  through the workflow `.forgejo/workflows/github-release.yml`, don't create releases there by hand. Editing a
  published release's notes updates the copy too. If no run of the workflow appears, run it by hand with the tag.
- Versions follow semantic versioning, see "Versions" in `README.md` for the public interface and what raises which part
  of the version. In short: breaking changes to the public interface raise the major version; new plugins, additions to
  the public interface, changed behaviour of the core and deprecations the minor version; changes to bundled plugins,
  including new commands and options, and fixes the patch version. Breaking changes in bundled plugins (a removed plugin,
  command or option, or anything requiring action when upgrading) never raise the major version, but the minor version,
  and get their entry in `docs/BREAKING.md` as usual, so a release with entries there is never a patch release. A release
  adding to `smith_api` raises `smith_api.API_VERSION` by one, however many additions it has, and `docs/PLUGINS.md`
  (`api`) lists what it added.
- The release commit (`Release v<version>`) sets the version with `tools/release.py version <version>`
  (`pyproject.toml`, `rust/Cargo.toml` and `rust/Cargo.lock`, the wheels' URLs in `requirements.txt`,
  `requirements.lock` and `pyproject.toml`, the tag in `docs/SETUP.md`), and updates `docs/BREAKING.md`.
- Build the wheels of `smith_matrix` (x86_64 and aarch64) from the release commit on dev, the only build environment,
  with `tools/release.py wheel` in a clean checkout (`git worktree add --detach <dir> <commit>`). It sets the wheels'
  checksums in `requirements.txt` and `requirements.lock`: commit that and tag this commit. From the tag, build the Debian packages and the
  container image with `tools/release.py deb` and `image`, and test the Nix flake with `nix flake check` (before tagging,
  update `flake.lock` with `nix flake update`, and howlongtobeatpy in `packaging/nix/package.nix` to `requirements.lock`'s
  version). Create the release on code.pack.rocks as a draft, attach
  wheels and packages with `tools/release.py upload v<version>`, and publish the release only then, so its copy on
  GitHub includes them. Publish the image and the APT packages with `tools/release.py push` right after
  that.
- `docs/SETUP.md` ("Upgrade paths") lists, by the release someone comes from, which releases they have to run at least
  once to have their data converted. Keep it up to date with each release: when a release drops the conversion of an
  old format of the bot's or a bundled plugin's data, state or store (e.g. matrix-nio's store with matrix-nio's
  removal), add the last release still converting it, for everyone coming from a release before the format was
  replaced, and name what it converts. Its table shows each path as versions only, the newest starting version first:
  update them with each release, also with those of v0.3, and check each path from its start to its end.
- `docs/BREAKING.md` lists changes that require action when upgrading, newest first:
  - "Unreleased": breaking changes on `master` without a release yet, one `### <title>` each. Add an entry in the same
    commit as the breaking change. Titles of entries only concerning plugins are prefixed like commit subjects
    (`Plugin dates: reminders are posted at 08:00`, `Plugins <a> and <b>: `). Several entries for the same plugin are
    grouped in one entry `Plugin <name>`, with a heading one level down each (`#### Reminders are posted at 08:00`).
    Deprecations are grouped in one entry `Deprecations`, as a list with the same prefixes.
  - "Recent": releases of the last two months, as `### v<version> (<release date>)` with their entries as
    `#### <title>`. With each release, the entries of "Unreleased" move there under the new version's heading, one
    level down. Patch releases aren't listed, as they never contain breaking changes (a note at the top says so).
  - "Past": older releases. Move releases from "Recent" to "Past" once they're older than two months, e.g. when
    preparing a release.

## Dependency security check
- With every release, and every few days in between: check the minimum, installed and locked versions of all
  dependencies (`requirements.txt`, `pyproject.toml`, the plugins' `requirements.txt`, `rust/Cargo.lock`) for known
  vulnerabilities.
- Flag unmaintained dependencies as well. RustSec has advisories for crates; Python packages have none, so check the
  date of the latest release and the state of the project of each direct dependency. Unmaintained crates only used
  through matrix-rust-sdk are reported and accepted. For unmaintained direct dependencies, propose alternatives.

## Maintenance releases
- After 1.0.0, v0.3 is kept alive and secure for six months after 1.0.0's release ("Supported versions" in `README.md`),
  only so that people have a chance to migrate their plugins to `smith_api`. The branch `release-0.3.x` is created from
  the tag `v0.3.0` (`git branch release-0.3.x v0.3.0`) once 1.0.0's work is merged into `master`. Only fixes for serious
  security issues go there: no features, no other fixes, no changed behaviour, no changes to the tests.
- A fix is made on `master` first if it applies there too, and taken over with `git cherry-pick -x`; a fix only for
  v0.3 (e.g. in matrix-nio's code, or raising a requirement only v0.3 has) is committed on `release-0.3.x` directly.
  The branch is never merged back into `master`.
- The release tests aren't run for these releases, and the release notes say so. Otherwise they follow "Releases" on
  the branch: `tools/release.py version 0.3.<n>` in the release commit, the tag, the wheel built from it, the draft with
  the wheel, then publishing. `docs/BREAKING.md` isn't changed, as patch releases have no breaking changes.
- The dependency security check covers the requirements of `release-0.3.x` as well as those of `master`, as v0.3 still
  has matrix-nio, pycryptodome and vodozemac.
- When the six months are over, note the end in "Supported versions" in `README.md` on `master`, and leave the branch as
  it is.
