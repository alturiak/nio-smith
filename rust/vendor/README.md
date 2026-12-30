Patched dependencies
===

## matrix-sdk

`matrix-sdk/` is matrix-sdk 0.21.0 from crates.io (Apache-2.0, https://github.com/matrix-org/matrix-rust-sdk), its
`src/`, `build.rs`, `Cargo.toml` and `README.md`, with `matrix-sdk.patch` applied. `Cargo.toml` (`[patch.crates-io]`)
builds the module with it instead of the release on crates.io. The patch changes four things, and drops the integration
tests from `Cargo.toml`, which aren't vendored.

**Encrypted reactions:** the patch makes matrix-sdk encrypt reactions (`m.reaction`) in encrypted rooms, like every other event: matrix-sdk sends
them unencrypted ("Reactions are currently famously not encrypted", `prepare_message_like_event()` in
`src/room/futures.rs`), and offers no public way to encrypt an event otherwise. Element encrypts reactions, and the bot
ignores unencrypted events in encrypted rooms, as their sender's device can't be checked (MSC4153), so other instances
of the bot would ignore its reactions, e.g. on buttons. The bot did the same on matrix-nio, before
1.0.0.

**Turning the key backup off:** the patch adds `EncryptionSettings::disable_backup_uploads`, which the module sets with
`matrix.key_backup: false`. matrix-sdk keeps the key of a backup in its store and resumes the backup by itself, already
while the bot starts, so a bot which had it on would go on uploading its room keys. Its only way to stop
(`Backups::disable()`) deletes the backup on the homeserver. `Backups::backup_room_keys()`, which all uploads go
through, uploads nothing with the setting; keys can still be downloaded, and turning the backup on again uploads the
missing ones.

**Logging in again with a password:** the patch lets a client which has a session log in again with a password as the same
device, after its session ended: only its tokens are replaced, as matrix-sdk does for OAuth 2.0
(`OAuth::load_session()`). Without it, matrix-sdk panics ("Client authentication data was already set", `set_session()`
in `src/authentication/matrix/mod.rs`), which ends the bot.

**Events the SDK can't handle:** anyone who may write to one of the bot's rooms, or invite it, decides what is in an
event. matrix-sdk fails the whole sync, or panics, if it can't handle a single one, before it saves the sync's token, so
the next sync brings the same event again, also after a restart. The patch adds `src/sanitize.rs`, which `sync_once()`
(`src/client/mod.rs`) applies to a sync before anything else sees it, and `request_members()` (`src/room/mod.rs`) to the
members of a room:

- nesting deeper than 100 levels is cut off, as evaluating push rules panics from 128 on (`FlattenedJson::from_raw()` in
  ruma-common), and the SDK can't read a room back from its store at the next start if its latest event is nested that
  deep. What's in an encrypted event is only known later: if it's nested deeper, it gets no push rules, and isn't stored
  as the room's latest event (`LatestEvent::store()` in `src/latest_events/latest_event/mod.rs`)
- state events and redactions only keep numbers canonical JSON has, as the SQLite store can't redact them otherwise
- `m.room.member` events lose optional fields of the wrong type, and are reduced to the membership if that isn't enough,
  as the SDK can't read them back from its store otherwise. They're never dropped as long as the membership can be read:
  whoever left would still count as a member, and get the room keys
- events without a type, or which can't be repaired, are dropped with a warning, and the event handlers skip events
  without a type (`src/event_handler/mod.rs`)
- encrypted events lose the events bundled with them (`m.relations`), which the SDK would decrypt and put into them

Everything else is passed on unchanged. If a sync fails nevertheless, e.g. as the store of an earlier version has such an
event, the bot's own membership is repaired in the store, and the sync is tried once more without its redactions.

### Upgrading matrix-sdk

With every new release of matrix-sdk, check in its `src/room/futures.rs` (`prepare_message_like_event()`) and its
changelog whether it still skips encrypting reactions, and in `src/encryption/backups/mod.rs` whether a backup can be
stopped without deleting it, and in `src/authentication/matrix/mod.rs` (`set_session()`) whether it still panics if the
client has a session. The syncs still need `src/sanitize.rs` if `test_odd_events()` in `tests/unit_tests.py` fails without it.

Also check whether matrix-sdk-crypto still sends the deprecated `sender_key` and `device_id` with encrypted messages
(MSC4381, `encrypt_inner()` in its `src/olm/group_sessions/outbound.rs`). They aren't patched out, as clients on
matrix-nio, including those of the release tests, need them. Once it leaves them out, update `docs/MSCs.md`.

- If no part of the patch is needed anymore, remove `matrix-sdk/`, `matrix-sdk.patch` and the `[patch.crates-io]` entry in
  `Cargo.toml`, and this section.
- Otherwise, replace `matrix-sdk/` with the new release and apply the patch again, adjusting it if needed:
  ```shell
  cd rust/vendor
  rm -r matrix-sdk && mkdir matrix-sdk
  cp -r ~/.cargo/registry/src/*/matrix-sdk-<version>/{src,build.rs,Cargo.toml,README.md} matrix-sdk/
  patch -d matrix-sdk -p1 < matrix-sdk.patch
  ```
  Then update the version in this file, `matrix-sdk = "=<version>"` in `Cargo.toml` and `Cargo.lock`
  (`cargo update -p matrix-sdk`), and regenerate the patch from the changed files if it had to be adjusted.
