# Matrix Spec Change Proposals (MSCs)

The accepted [MSCs](https://github.com/matrix-org/matrix-spec-proposals) as of 2026-12-04, whether they're relevant for
a bot like nio-smith and whether it supports them. Accepted MSCs are those merged into the proposals repository, most of
them are part of the specification already. Left out: MSCs marked obsolete or rejected, and the earlier default room
versions, superseded by MSC4239.

- **Relevant for a bot**
  - high: affects what the bot does in rooms, its encryption, or whether it can log in at all
  - medium: a feature users or admins of the bot would notice
  - low: rarely needed by a bot, or only by some plugins
  - none: only concerns homeservers, federation, identity servers, application services, calls, widgets or the spec
    process, nothing for a bot to implement
- **Supported**: ✔ yes, ◐ partly, ❌ no, – nothing to support. Support through matrix-nio counts.
- **Implemented in**, for supported MSCs: matrix-nio, nio-smith where matrix-nio doesn't cover them, or both

Sorted by relevance, then by support, then by number.

## Implemented in nio-smith

matrix-nio doesn't cover these MSCs, or not completely, so nio-smith implements them itself. Some of them rely on
matrix-nio's internals (see [STRUCTURE.md](STRUCTURE.md)), which have to be checked before upgrading matrix-nio. The
commits implementing them follow each MSC.

- [MSC1717](https://github.com/matrix-org/matrix-spec-proposals/pull/1717): Common definitions for key verification methods: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657)
- [MSC1756](https://github.com/matrix-org/matrix-spec-proposals/pull/1756): Cross-signing devices using a master identity key: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657), [48111b0](https://codeberg.org/alturiak/nio-smith/commit/48111b00f763aca5733044ede7c6cfee823ab0cc)
- [MSC2241](https://github.com/matrix-org/matrix-spec-proposals/pull/2241): Key verification in DMs: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657)
- [MSC2366](https://github.com/matrix-org/matrix-spec-proposals/pull/2366): Key verification flow additions: m.key.verification.ready and m.key.verification.done: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657)
- [MSC2530](https://github.com/matrix-org/matrix-spec-proposals/pull/2530): Body field as media caption: [c93f55f](https://codeberg.org/alturiak/nio-smith/commit/c93f55f7e360fb9fc1acf04fcc361eefb5a15a1a), [8bc7974](https://codeberg.org/alturiak/nio-smith/commit/8bc7974e30dfafd6a6552869d0d581535f0267e6)
- [MSC2630](https://github.com/matrix-org/matrix-spec-proposals/pull/2630): Checking public keys in SAS verification: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657)
- [MSC2674](https://github.com/matrix-org/matrix-spec-proposals/pull/2674): Event Relationships (with matrix-nio): [74e1c40](https://codeberg.org/alturiak/nio-smith/commit/74e1c40afd2d5a6a578dff1e3db2a468e60932e9), [fab4efa](https://codeberg.org/alturiak/nio-smith/commit/fab4efa57a635fa0d6024b053917033afdbe92e7)
- [MSC2676](https://github.com/matrix-org/matrix-spec-proposals/pull/2676): Message editing: [fab4efa](https://codeberg.org/alturiak/nio-smith/commit/fab4efa57a635fa0d6024b053917033afdbe92e7), [226bb6c](https://codeberg.org/alturiak/nio-smith/commit/226bb6c4a59466c80fb70c7c38a0b7a4f55df173)
- [MSC2677](https://github.com/matrix-org/matrix-spec-proposals/pull/2677): Annotations and reactions (with matrix-nio): [74e1c40](https://codeberg.org/alturiak/nio-smith/commit/74e1c40afd2d5a6a578dff1e3db2a468e60932e9), [7e9163f](https://codeberg.org/alturiak/nio-smith/commit/7e9163f5dcf885ad033ef536a8b9142b7d64a923), [0d7b981](https://codeberg.org/alturiak/nio-smith/commit/0d7b981adba456ffd9293ed23dadd492a4f19906)
- [MSC2781](https://github.com/matrix-org/matrix-spec-proposals/pull/2781): Remove the reply fallbacks from the specification: [c96e3d0](https://codeberg.org/alturiak/nio-smith/commit/c96e3d02156054d6ad4bd182d8e5d40c86a3bfa4)
- [MSC2801](https://github.com/matrix-org/matrix-spec-proposals/pull/2801): Make it explicit that event bodies are untrusted data
- [MSC3122](https://github.com/matrix-org/matrix-spec-proposals/pull/3122): Deprecate starting verifications without requesting first: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657)
- [MSC3266](https://github.com/matrix-org/matrix-spec-proposals/pull/3266): Room summary API: [ecc2aa8](https://codeberg.org/alturiak/nio-smith/commit/ecc2aa84ed62029b985d5dfbbdf1a266b5fe340d)
- [MSC3267](https://github.com/matrix-org/matrix-spec-proposals/pull/3267): Reference relations: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657)
- [MSC3676](https://github.com/matrix-org/matrix-spec-proposals/pull/3676): Transitioning away from reply fallbacks: [c96e3d0](https://codeberg.org/alturiak/nio-smith/commit/c96e3d02156054d6ad4bd182d8e5d40c86a3bfa4)
- [MSC3783](https://github.com/matrix-org/matrix-spec-proposals/pull/3783): Fixed base64 for SAS verification: [a3f5933](https://codeberg.org/alturiak/nio-smith/commit/a3f59338ec5e71eb2f7014920233cd78d90f7657)
- [MSC4041](https://github.com/matrix-org/matrix-spec-proposals/pull/4041): Http header Retry-After for http code 429 (with matrix-nio): [87d1be9](https://codeberg.org/alturiak/nio-smith/commit/87d1be9b484a2d8f1eca902e0e488956518fc7ad), [9dba604](https://codeberg.org/alturiak/nio-smith/commit/9dba604da1717505c571db41f22a61b61950a9e9)
- [MSC4095](https://github.com/matrix-org/matrix-spec-proposals/pull/4095): Bundled URL previews: [2d9a0b1](https://codeberg.org/alturiak/nio-smith/commit/2d9a0b1f1de24f07345996289483b2ec60c74cd7)
- [MSC4147](https://github.com/matrix-org/matrix-spec-proposals/pull/4147): Including device keys with Olm-encrypted events: [bb4b324](https://codeberg.org/alturiak/nio-smith/commit/bb4b324af38803b155728cd022455e0cbbd71847)
- [MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153): Exclude non-cross-signed devices: [bb4b324](https://codeberg.org/alturiak/nio-smith/commit/bb4b324af38803b155728cd022455e0cbbd71847), [87d0f37](https://codeberg.org/alturiak/nio-smith/commit/87d0f37142fd89855b947b368eb7a115b7d2028a)
- [MSC4156](https://github.com/matrix-org/matrix-spec-proposals/pull/4156): Migrate server_name to via: [cf364f5](https://codeberg.org/alturiak/nio-smith/commit/cf364f501a0e2b56acdfd83b43b37cac000aa521)
- [MSC4213](https://github.com/matrix-org/matrix-spec-proposals/pull/4213): Remove server_name parameter from `join` and `knock` endpoints: [cf364f5](https://codeberg.org/alturiak/nio-smith/commit/cf364f501a0e2b56acdfd83b43b37cac000aa521)
- [MSC4289](https://github.com/matrix-org/matrix-spec-proposals/pull/4289): Explicitly privilege room creators: [cfe5f8e](https://codeberg.org/alturiak/nio-smith/commit/cfe5f8ecec6b0d84311606f8a1d10faa1cf44341)
- [MSC4291](https://github.com/matrix-org/matrix-spec-proposals/pull/4291): Room IDs as hashes of the create event (with matrix-nio): [cf364f5](https://codeberg.org/alturiak/nio-smith/commit/cf364f501a0e2b56acdfd83b43b37cac000aa521), [3bda703](https://codeberg.org/alturiak/nio-smith/commit/3bda703bf397f773e7f711038d89bc2e5eeef546)
- [MSC4304](https://github.com/matrix-org/matrix-spec-proposals/pull/4304): Room Version 12 (with matrix-nio): [cf364f5](https://codeberg.org/alturiak/nio-smith/commit/cf364f501a0e2b56acdfd83b43b37cac000aa521), [cfe5f8e](https://codeberg.org/alturiak/nio-smith/commit/cfe5f8ecec6b0d84311606f8a1d10faa1cf44341), [3bda703](https://codeberg.org/alturiak/nio-smith/commit/3bda703bf397f773e7f711038d89bc2e5eeef546)

## All accepted MSCs

| MSC | Title | Relevant for a bot | Supported | Implemented in | Notes |
|-----|-------|--------------------|-----------|----------------|-------|
| [MSC1717](https://github.com/matrix-org/matrix-spec-proposals/pull/1717) | Common definitions for key verification methods | high | ✔ | nio-smith | emoji verification, `core/verification.py` |
| [MSC1719](https://github.com/matrix-org/matrix-spec-proposals/pull/1719) | Olm session unwedging | high | ✔ | matrix-nio |  |
| [MSC1756](https://github.com/matrix-org/matrix-spec-proposals/pull/1756) | Cross-signing devices using a master identity key | high | ✔ | nio-smith | the bot's cross-signing keys, `core/crosssigning.py` |
| [MSC2241](https://github.com/matrix-org/matrix-spec-proposals/pull/2241) | Key verification in DMs | high | ✔ | nio-smith | verification in direct chats only |
| [MSC2366](https://github.com/matrix-org/matrix-spec-proposals/pull/2366) | Key verification flow additions: m.key.verification.ready and m.key.verification.done | high | ✔ | nio-smith |  |
| [MSC2530](https://github.com/matrix-org/matrix-spec-proposals/pull/2530) | Body field as media caption | high | ✔ | nio-smith | images with captions |
| [MSC2630](https://github.com/matrix-org/matrix-spec-proposals/pull/2630) | Checking public keys in SAS verification | high | ✔ | nio-smith |  |
| [MSC2674](https://github.com/matrix-org/matrix-spec-proposals/pull/2674) | Event Relationships | high | ✔ | both |  |
| [MSC2677](https://github.com/matrix-org/matrix-spec-proposals/pull/2677) | Annotations and reactions | high | ✔ | both | the bot reacts, plugins use reactions as buttons; matrix-nio sends reactions unencrypted, nio-smith encrypts them in encrypted rooms |
| [MSC3122](https://github.com/matrix-org/matrix-spec-proposals/pull/3122) | Deprecate starting verifications without requesting first | high | ✔ | nio-smith | verifications started without a request are refused |
| [MSC3267](https://github.com/matrix-org/matrix-spec-proposals/pull/3267) | Reference relations | high | ✔ | nio-smith | verification events |
| [MSC3783](https://github.com/matrix-org/matrix-spec-proposals/pull/3783) | Fixed base64 for SAS verification | high | ✔ | nio-smith | `hkdf-hmac-sha256.v2` |
| [MSC4147](https://github.com/matrix-org/matrix-spec-proposals/pull/4147) | Including device keys with Olm-encrypted events | high | ✔ | nio-smith | added to matrix-nio's Olm machine |
| [MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153) | Exclude non-cross-signed devices | high | ✔ | nio-smith | on by default, `matrix.exclude_insecure_devices` |
| [MSC4289](https://github.com/matrix-org/matrix-spec-proposals/pull/4289) | Explicitly privilege room creators | high | ✔ | nio-smith | power levels of room creators, `core/powerlevels.py` |
| [MSC4291](https://github.com/matrix-org/matrix-spec-proposals/pull/4291) | Room IDs as hashes of the create event | high | ✔ | both | room ids without server names, also for room upgrades; matrix-nio handles the room ids, nio-smith joins upgraded rooms through their server |
| [MSC4304](https://github.com/matrix-org/matrix-spec-proposals/pull/4304) | Room Version 12 | high | ✔ | both | matrix-nio doesn't know the power levels of room creators yet, `core/powerlevels.py` |
| [MSC2676](https://github.com/matrix-org/matrix-spec-proposals/pull/2676) | Message editing | high | ◐ | nio-smith | the bot edits its messages, but recognizes edits it receives by their `* ` fallback only |
| [MSC3700](https://github.com/matrix-org/matrix-spec-proposals/pull/3700) | Deprecate plaintext sender key | high | ◐ | matrix-nio | matrix-nio still sends the sender key and needs it to decrypt |
| [MSC4041](https://github.com/matrix-org/matrix-spec-proposals/pull/4041) | Http header Retry-After for http code 429 | high | ◐ | both | the bot waits as long as `retry_after_ms` says, matrix-nio doesn't read the `Retry-After` header; matrix-nio reads `retry_after_ms`, nio-smith waits and tries again |
| [MSC2732](https://github.com/matrix-org/matrix-spec-proposals/pull/2732) | Olm fallback keys | high | ❌ |  | matrix-nio: a bot offline for long can run out of one-time keys |
| [MSC2964](https://github.com/matrix-org/matrix-spec-proposals/pull/2964) | Usage of OAuth 2.0 authorization code grant and refresh token grant | high | ❌ |  |  |
| [MSC2965](https://github.com/matrix-org/matrix-spec-proposals/pull/2965) | OAuth 2.0 Authorization Server Metadata discovery | high | ❌ |  |  |
| [MSC2966](https://github.com/matrix-org/matrix-spec-proposals/pull/2966) | Usage of OAuth 2.0 Dynamic Client Registration in Matrix | high | ❌ |  |  |
| [MSC2967](https://github.com/matrix-org/matrix-spec-proposals/pull/2967) | API scopes | high | ❌ |  |  |
| [MSC3861](https://github.com/matrix-org/matrix-spec-proposals/pull/3861) | Next-generation auth for Matrix, based on OAuth 2.0/OIDC | high | ❌ |  | password login only, which homeservers using OAuth 2.0 don't offer |
| [MSC4341](https://github.com/matrix-org/matrix-spec-proposals/pull/4341) | Support for RFC 8628 Device Authorization Grant | high | ❌ |  | the login suited for bots without a browser |
| [MSC4381](https://github.com/matrix-org/matrix-spec-proposals/pull/4381) | Remove plaintext sender key | high | ❌ |  | matrix-nio can't decrypt messages without the plaintext sender key |
| [MSC2781](https://github.com/matrix-org/matrix-spec-proposals/pull/2781) | Remove the reply fallbacks from the specification | medium | ✔ | nio-smith | the bot doesn't send replies, commands in replies work with and without fallback |
| [MSC2801](https://github.com/matrix-org/matrix-spec-proposals/pull/2801) | Make it explicit that event bodies are untrusted data | medium | ✔ | nio-smith | HTML from users isn't rendered or executed |
| [MSC3266](https://github.com/matrix-org/matrix-spec-proposals/pull/3266) | Room summary API | medium | ✔ | nio-smith | checking invites to direct chats, `core/roomsummary.py` |
| [MSC3676](https://github.com/matrix-org/matrix-spec-proposals/pull/3676) | Transitioning away from reply fallbacks | medium | ✔ | nio-smith |  |
| [MSC4095](https://github.com/matrix-org/matrix-spec-proposals/pull/4095) | Bundled URL previews | medium | ✔ | nio-smith | `m.url_previews: []` to suppress link previews |
| [MSC1946](https://github.com/matrix-org/matrix-spec-proposals/pull/1946) | Secure Secret Storage and Sharing | medium | ❌ |  | needed for key backup and recovery, see README |
| [MSC2399](https://github.com/matrix-org/matrix-spec-proposals/pull/2399) | Reporting that decryption keys are withheld | medium | ❌ |  | matrix-nio neither sends nor understands withheld notices |
| [MSC2472](https://github.com/matrix-org/matrix-spec-proposals/pull/2472) | Symmetric SSSS | medium | ❌ |  |  |
| [MSC2526](https://github.com/matrix-org/matrix-spec-proposals/pull/2526) | Add ability to delete key backups | medium | ❌ |  | no key backup |
| [MSC2874](https://github.com/matrix-org/matrix-spec-proposals/pull/2874) | Single SSSS | medium | ❌ |  |  |
| [MSC2918](https://github.com/matrix-org/matrix-spec-proposals/pull/2918) | Refresh tokens | medium | ❌ |  | matrix-nio |
| [MSC3440](https://github.com/matrix-org/matrix-spec-proposals/pull/3440) | Threading via `m.thread` relation | medium | ❌ |  | commands in threads are answered in the main timeline |
| [MSC3824](https://github.com/matrix-org/matrix-spec-proposals/pull/3824) | OAuth 2.0 API aware clients | medium | ❌ |  |  |
| [MSC3952](https://github.com/matrix-org/matrix-spec-proposals/pull/3952) | Intentional Mentions | medium | ❌ |  | mentions of plugins (e.g. reminders) are links only, without `m.mentions` |
| [MSC4186](https://github.com/matrix-org/matrix-spec-proposals/pull/4186) | Simplified Sliding Sync | medium | ❌ |  | matrix-nio uses `/sync`, which is still supported |
| [MSC4210](https://github.com/matrix-org/matrix-spec-proposals/pull/4210) | Remove legacy mentions | medium | ❌ |  | the bot's mentions won't notify once clients drop the legacy ones |
| [MSC4222](https://github.com/matrix-org/matrix-spec-proposals/pull/4222) | Adding `state_after` to `/sync` | medium | ❌ |  | matrix-nio |
| [MSC4312](https://github.com/matrix-org/matrix-spec-proposals/pull/4312) | Resetting cross-signing keys in the OAuth world | medium | ❌ |  | the bot's cross-signing keys are uploaded with its password |
| [MSC4508](https://github.com/matrix-org/matrix-spec-proposals/pull/4508) | Sliding Sync Extensions: Common format and Typing | medium | ❌ |  |  |
| [MSC4538](https://github.com/matrix-org/matrix-spec-proposals/pull/4538) | Sliding Sync Extensions: To-Device messages | medium | ❌ |  |  |
| [MSC4543](https://github.com/matrix-org/matrix-spec-proposals/pull/4543) | Sliding Sync Extensions: End-to-end encryption | medium | ❌ |  |  |
| [MSC4548](https://github.com/matrix-org/matrix-spec-proposals/pull/4548) | Sliding Sync Extensions: Account data | medium | ❌ |  |  |
| [MSC4551](https://github.com/matrix-org/matrix-spec-proposals/pull/4551) | Sliding Sync Extensions: Receipts | medium | ❌ |  |  |
| [MSC3916](https://github.com/matrix-org/matrix-spec-proposals/pull/3916) | Authentication for media | low | ✔ | matrix-nio | matrix-nio downloads media from the authenticated endpoints, the bot only uploads |
| [MSC4126](https://github.com/matrix-org/matrix-spec-proposals/pull/4126) | Deprecation of query string auth | low | ✔ | matrix-nio | matrix-nio sends the access token in a header |
| [MSC4127](https://github.com/matrix-org/matrix-spec-proposals/pull/4127) | Removal of query string auth | low | ✔ | matrix-nio |  |
| [MSC4156](https://github.com/matrix-org/matrix-spec-proposals/pull/4156) | Migrate server_name to via | low | ✔ | nio-smith | joins upgraded rooms with `via` |
| [MSC4213](https://github.com/matrix-org/matrix-spec-proposals/pull/4213) | Remove server_name parameter from `join` and `knock` endpoints | low | ✔ | nio-smith |  |
| [MSC1544](https://github.com/matrix-org/matrix-spec-proposals/pull/1544) | Key verification using QR codes | low | ❌ |  | emoji only |
| [MSC1767](https://github.com/matrix-org/matrix-spec-proposals/pull/1767) | Extensible event types & fallback in Matrix (v2) | low | ❌ |  |  |
| [MSC2010](https://github.com/matrix-org/matrix-spec-proposals/pull/2010) | Add client-side spoilers | low | ❌ |  |  |
| [MSC2191](https://github.com/matrix-org/matrix-spec-proposals/pull/2191) | Markup for mathematical messages | low | ❌ |  |  |
| [MSC2244](https://github.com/matrix-org/matrix-spec-proposals/pull/2244) | Mass redactions | low | ❌ |  |  |
| [MSC2246](https://github.com/matrix-org/matrix-spec-proposals/pull/2246) | Asynchronous media uploads | low | ❌ |  |  |
| [MSC2285](https://github.com/matrix-org/matrix-spec-proposals/pull/2285) | Private read receipts | low | ❌ |  | the bot sends no read receipts |
| [MSC2313](https://github.com/matrix-org/matrix-spec-proposals/pull/2313) | Moderation policies as rooms (ban lists) | low | ❌ |  | no moderation policies |
| [MSC2403](https://github.com/matrix-org/matrix-spec-proposals/pull/2403) | Add "knock" feature | low | ❌ |  | the bot neither knocks nor handles knocks |
| [MSC2414](https://github.com/matrix-org/matrix-spec-proposals/pull/2414) | Make reason and score parameters optional for reporting content | low | ❌ |  |  |
| [MSC2545](https://github.com/matrix-org/matrix-spec-proposals/pull/2545) | Image Packs (Emoticons & Stickers) | low | ❌ |  |  |
| [MSC2557](https://github.com/matrix-org/matrix-spec-proposals/pull/2557) | Proposal to clarify spoilers | low | ❌ |  |  |
| [MSC2666](https://github.com/matrix-org/matrix-spec-proposals/pull/2666) | Get rooms in common with another user | low | ❌ |  |  |
| [MSC3030](https://github.com/matrix-org/matrix-spec-proposals/pull/3030) | Jump to date API endpoint | low | ❌ |  |  |
| [MSC3381](https://github.com/matrix-org/matrix-spec-proposals/pull/3381) | Polls (mk II) | low | ❌ |  |  |
| [MSC3765](https://github.com/matrix-org/matrix-spec-proposals/pull/3765) | Rich text in room topics | low | ❌ |  |  |
| [MSC3784](https://github.com/matrix-org/matrix-spec-proposals/pull/3784) | Using room type of `m.policy` for policy rooms | low | ❌ |  |  |
| [MSC3823](https://github.com/matrix-org/matrix-spec-proposals/pull/3823) | Account Suspension | low | ❌ |  | suspension and locking of the bot's account aren't detected |
| [MSC3939](https://github.com/matrix-org/matrix-spec-proposals/pull/3939) | Account locking | low | ❌ |  |  |
| [MSC4115](https://github.com/matrix-org/matrix-spec-proposals/pull/4115) | Membership information on events | low | ❌ |  |  |
| [MSC4133](https://github.com/matrix-org/matrix-spec-proposals/pull/4133) | Extending User Profile API with Key:Value Pairs | low | ❌ |  |  |
| [MSC4140](https://github.com/matrix-org/matrix-spec-proposals/pull/4140) | Cancellable delayed events | low | ❌ |  |  |
| [MSC4151](https://github.com/matrix-org/matrix-spec-proposals/pull/4151) | Reporting rooms (Client-Server API) | low | ❌ |  | no reporting, e.g. for moderation plugins |
| [MSC4175](https://github.com/matrix-org/matrix-spec-proposals/pull/4175) | Profile field for user time zone | low | ❌ |  | e.g. for the dates plugin |
| [MSC4191](https://github.com/matrix-org/matrix-spec-proposals/pull/4191) | Account management for OAuth 2.0 API | low | ❌ |  |  |
| [MSC4230](https://github.com/matrix-org/matrix-spec-proposals/pull/4230) | Flag for animated images | low | ❌ |  |  |
| [MSC4254](https://github.com/matrix-org/matrix-spec-proposals/pull/4254) | Usage of RFC7009 Token Revocation for Matrix client logout | low | ❌ |  |  |
| [MSC4260](https://github.com/matrix-org/matrix-spec-proposals/pull/4260) | Reporting users (Client-Server API) | low | ❌ |  |  |
| [MSC4268](https://github.com/matrix-org/matrix-spec-proposals/pull/4268) | Sharing room keys for past messages | low | ❌ |  | the bot can't read messages from before it joined |
| [MSC4277](https://github.com/matrix-org/matrix-spec-proposals/pull/4277) | Harmonizing the reporting endpoints | low | ❌ |  |  |
| [MSC4287](https://github.com/matrix-org/matrix-spec-proposals/pull/4287) | Sharing key backup preference between clients | low | ❌ |  | no key backup |
| [MSC4354](https://github.com/matrix-org/matrix-spec-proposals/pull/4354) | Sticky Events | low | ❌ |  |  |
| [MSC1659](https://github.com/matrix-org/matrix-spec-proposals/pull/1659) | Proposal: Change Event IDs to Hashes | none | – |  |  |
| [MSC1692](https://github.com/matrix-org/matrix-spec-proposals/pull/1692) | Terms of service at registration | none | – |  |  |
| [MSC1693](https://github.com/matrix-org/matrix-spec-proposals/pull/1693) | Specify how to handle rejected events in new state res | none | – |  |  |
| [MSC1704](https://github.com/matrix-org/matrix-spec-proposals/pull/1704) | Adding ?via= to matrix.to permalinks to help with routing | none | – |  |  |
| [MSC1708](https://github.com/matrix-org/matrix-spec-proposals/pull/1708) | .well-known support for server name resolution | none | – |  |  |
| [MSC1711](https://github.com/matrix-org/matrix-spec-proposals/pull/1711) | X.509 certificate verification for federation connections | none | – |  |  |
| [MSC1721](https://github.com/matrix-org/matrix-spec-proposals/pull/1721) | Rename m.login.cas to m.login.sso | none | – |  |  |
| [MSC1730](https://github.com/matrix-org/matrix-spec-proposals/pull/1730) | Mechanism for redirecting to an alternative server during login | none | – |  |  |
| [MSC1753](https://github.com/matrix-org/matrix-spec-proposals/pull/1753) | Client-server capabilities API | none | – |  |  |
| [MSC1759](https://github.com/matrix-org/matrix-spec-proposals/pull/1759) | Room v2 proposal | none | – |  |  |
| [MSC1772](https://github.com/matrix-org/matrix-spec-proposals/pull/1772) | Matrix spaces | none | – |  |  |
| [MSC1779](https://github.com/matrix-org/matrix-spec-proposals/pull/1779) | Proposal for Open Governance for Matrix.org (v2) | none | – |  |  |
| [MSC1794](https://github.com/matrix-org/matrix-spec-proposals/pull/1794) | Federation v2 Invite API | none | – |  |  |
| [MSC1802](https://github.com/matrix-org/matrix-spec-proposals/pull/1802) | Remove the '200' value from some federation responses | none | – |  |  |
| [MSC1804](https://github.com/matrix-org/matrix-spec-proposals/pull/1804) | Advertising capable room versions to clients | none | – |  |  |
| [MSC1813](https://github.com/matrix-org/matrix-spec-proposals/pull/1813) | Federation Make Membership Room Version | none | – |  |  |
| [MSC1819](https://github.com/matrix-org/matrix-spec-proposals/pull/1819) | Remove Presence Lists | none | – |  |  |
| [MSC1831](https://github.com/matrix-org/matrix-spec-proposals/pull/1831) | Change the order of .well-known and SRV discovery techniques | none | – |  |  |
| [MSC1866](https://github.com/matrix-org/matrix-spec-proposals/pull/1866) | Add proposal for invite error code for unsupported room version | none | – |  |  |
| [MSC1884](https://github.com/matrix-org/matrix-spec-proposals/pull/1884) | Proposal to replace slashes in event IDs | none | – |  |  |
| [MSC1915](https://github.com/matrix-org/matrix-spec-proposals/pull/1915) | Add a 3PID unbind API | none | – |  |  |
| [MSC1929](https://github.com/matrix-org/matrix-spec-proposals/pull/1929) | Homeserver Admin Contact and Support page | none | – |  |  |
| [MSC1930](https://github.com/matrix-org/matrix-spec-proposals/pull/1930) | Add a push rule for m.room.tombstone events | none | – |  |  |
| [MSC1954](https://github.com/matrix-org/matrix-spec-proposals/pull/1954) | Proposal to remove prev_content from the essential keys list | none | – |  |  |
| [MSC1957](https://github.com/matrix-org/matrix-spec-proposals/pull/1957) | Integration manager discovery | none | – |  |  |
| [MSC1960](https://github.com/matrix-org/matrix-spec-proposals/pull/1960) | OpenID information exchange with widgets | none | – |  |  |
| [MSC1961](https://github.com/matrix-org/matrix-spec-proposals/pull/1961) | Integration manager authentication APIs | none | – |  |  |
| [MSC1983](https://github.com/matrix-org/matrix-spec-proposals/pull/1983) | Supporting a reason for leaving rooms | none | – |  |  |
| [MSC2002](https://github.com/matrix-org/matrix-spec-proposals/pull/2002) | Proposal for adopting MSC1884 as v4 rooms | none | – |  |  |
| [MSC2033](https://github.com/matrix-org/matrix-spec-proposals/pull/2033) | Adding a device_id to /account/whoami | none | – |  |  |
| [MSC2076](https://github.com/matrix-org/matrix-spec-proposals/pull/2076) | Enforce key-validity periods when validating event signatures | none | – |  |  |
| [MSC2077](https://github.com/matrix-org/matrix-spec-proposals/pull/2077) | Room v5 | none | – |  |  |
| [MSC2078](https://github.com/matrix-org/matrix-spec-proposals/pull/2078) | Sending Third-Party Request Tokens via the Homeserver | none | – |  |  |
| [MSC2134](https://github.com/matrix-org/matrix-spec-proposals/pull/2134) | Identity Hash Lookups | none | – |  |  |
| [MSC2140](https://github.com/matrix-org/matrix-spec-proposals/pull/2140) | Terms of Service for ISes and IMs | none | – |  |  |
| [MSC2174](https://github.com/matrix-org/matrix-spec-proposals/pull/2174) | Move the `redacts` key to a sane place | none | – |  |  |
| [MSC2175](https://github.com/matrix-org/matrix-spec-proposals/pull/2175) | Remove the `creator` field from `m.room.create` events | none | – |  |  |
| [MSC2176](https://github.com/matrix-org/matrix-spec-proposals/pull/2176) | Update the redaction rules | none | – |  |  |
| [MSC2181](https://github.com/matrix-org/matrix-spec-proposals/pull/2181) | Add an Error Code for Signaling a Deactivated User | none | – |  |  |
| [MSC2184](https://github.com/matrix-org/matrix-spec-proposals/pull/2184) | Allow the use of the HTML <details> tag | none | – |  |  |
| [MSC2197](https://github.com/matrix-org/matrix-spec-proposals/pull/2197) | Search Filtering in Federation /publicRooms | none | – |  |  |
| [MSC2209](https://github.com/matrix-org/matrix-spec-proposals/pull/2209) | Alter auth rules to check notifications in m.room.power_levels | none | – |  |  |
| [MSC2230](https://github.com/matrix-org/matrix-spec-proposals/pull/2230) | Store Identity Server in Account Data | none | – |  |  |
| [MSC2240](https://github.com/matrix-org/matrix-spec-proposals/pull/2240) | Room version 6 | none | – |  |  |
| [MSC2249](https://github.com/matrix-org/matrix-spec-proposals/pull/2249) | Require users to have visibility on an event when submitting reports | none | – |  |  |
| [MSC2263](https://github.com/matrix-org/matrix-spec-proposals/pull/2263) | Give homeservers the ability to handle their own 3PID registrations/password resets | none | – |  |  |
| [MSC2264](https://github.com/matrix-org/matrix-spec-proposals/pull/2264) | Add an unstable feature flag to MSC2140 for clients to detect support | none | – |  |  |
| [MSC2265](https://github.com/matrix-org/matrix-spec-proposals/pull/2265) | Proposal for mandating case folding when processing e-mail address localparts | none | – |  |  |
| [MSC2284](https://github.com/matrix-org/matrix-spec-proposals/pull/2284) | Making the identity server optional during discovery | none | – |  |  |
| [MSC2290](https://github.com/matrix-org/matrix-spec-proposals/pull/2290) | Separate Endpoints for Threepid Binding | none | – |  |  |
| [MSC2312](https://github.com/matrix-org/matrix-spec-proposals/pull/2312) | Matrix URI scheme proposal | none | – |  |  |
| [MSC2320](https://github.com/matrix-org/matrix-spec-proposals/pull/2320) | Versions information for identity servers | none | – |  |  |
| [MSC2324](https://github.com/matrix-org/matrix-spec-proposals/pull/2324) | Facilitating early releases of software dependent on spec | none | – |  |  |
| [MSC2367](https://github.com/matrix-org/matrix-spec-proposals/pull/2367) | Add reason field to all membership events | none | – |  |  |
| [MSC2409](https://github.com/matrix-org/matrix-spec-proposals/pull/2409) | Proposal to send typing, presence and receipts to appservices | none | – |  |  |
| [MSC2422](https://github.com/matrix-org/matrix-spec-proposals/pull/2422) | Allow color on font tag | none | – |  |  |
| [MSC2432](https://github.com/matrix-org/matrix-spec-proposals/pull/2432) | Updated semantics for publishing room aliases | none | – |  |  |
| [MSC2451](https://github.com/matrix-org/matrix-spec-proposals/pull/2451) | Remove `query_auth` federation endpoint. | none | – |  |  |
| [MSC2454](https://github.com/matrix-org/matrix-spec-proposals/pull/2454) | Support UI auth for SSO | none | – |  |  |
| [MSC2457](https://github.com/matrix-org/matrix-spec-proposals/pull/2457) | Invalidating devices during password modification | none | – |  |  |
| [MSC2540](https://github.com/matrix-org/matrix-spec-proposals/pull/2540) | Stricter event validation: JSON compliance | none | – |  |  |
| [MSC2582](https://github.com/matrix-org/matrix-spec-proposals/pull/2582) | Remove mimetype from EncryptedFile object | none | – |  |  |
| [MSC2604](https://github.com/matrix-org/matrix-spec-proposals/pull/2604) | Accept device information for the login fallback endpoint | none | – |  |  |
| [MSC2610](https://github.com/matrix-org/matrix-spec-proposals/pull/2610) | Remove `m.login.oauth2` User-Interactive Authentication type from the specification | none | – |  |  |
| [MSC2611](https://github.com/matrix-org/matrix-spec-proposals/pull/2611) | Remove `m.login.token` User-Interactive Authentication type from the specification | none | – |  |  |
| [MSC2659](https://github.com/matrix-org/matrix-spec-proposals/pull/2659) | Application service ping endpoint | none | – |  |  |
| [MSC2663](https://github.com/matrix-org/matrix-spec-proposals/pull/2663) | Errors for dealing with non-existent push rules | none | – |  |  |
| [MSC2675](https://github.com/matrix-org/matrix-spec-proposals/pull/2675) | Serverside aggregations of message relationships | none | – |  |  |
| [MSC2689](https://github.com/matrix-org/matrix-spec-proposals/pull/2689) | Fix E2EE for guests | none | – |  |  |
| [MSC2701](https://github.com/matrix-org/matrix-spec-proposals/pull/2701) | Clarifying `Content-Type` usage in the media repo | none | – |  |  |
| [MSC2702](https://github.com/matrix-org/matrix-spec-proposals/pull/2702) | Specifying semantics for Content-Disposition on media | none | – |  |  |
| [MSC2705](https://github.com/matrix-org/matrix-spec-proposals/pull/2705) | Animated thumbnails for media | none | – |  |  |
| [MSC2713](https://github.com/matrix-org/matrix-spec-proposals/pull/2713) | Remove deprecated v1 Identity Service API | none | – |  |  |
| [MSC2746](https://github.com/matrix-org/matrix-spec-proposals/pull/2746) | Improved VoIP Signalling | none | – |  |  |
| [MSC2758](https://github.com/matrix-org/matrix-spec-proposals/pull/2758) | Proposal for a common identifier grammar | none | – |  |  |
| [MSC2765](https://github.com/matrix-org/matrix-spec-proposals/pull/2765) | Widget avatars | none | – |  |  |
| [MSC2774](https://github.com/matrix-org/matrix-spec-proposals/pull/2774) | Expose the widget ID to the widget | none | – |  |  |
| [MSC2778](https://github.com/matrix-org/matrix-spec-proposals/pull/2778) | Providing authentication method for appservice users | none | – |  |  |
| [MSC2832](https://github.com/matrix-org/matrix-spec-proposals/pull/2832) | HS -> AS authorization header | none | – |  |  |
| [MSC2844](https://github.com/matrix-org/matrix-spec-proposals/pull/2844) | Global version number for the whole spec | none | – |  |  |
| [MSC2858](https://github.com/matrix-org/matrix-spec-proposals/pull/2858) | Multiple SSO Identity Providers | none | – |  |  |
| [MSC2867](https://github.com/matrix-org/matrix-spec-proposals/pull/2867) | Marking rooms as unread | none | – |  |  |
| [MSC2870](https://github.com/matrix-org/matrix-spec-proposals/pull/2870) | Protect server ACLs from redaction | none | – |  |  |
| [MSC2946](https://github.com/matrix-org/matrix-spec-proposals/pull/2946) | Spaces Summary | none | – |  |  |
| [MSC2998](https://github.com/matrix-org/matrix-spec-proposals/pull/2998) | Room Version 7 | none | – |  |  |
| [MSC3069](https://github.com/matrix-org/matrix-spec-proposals/pull/3069) | Allow guests to use /account/whoami | none | – |  |  |
| [MSC3077](https://github.com/matrix-org/matrix-spec-proposals/pull/3077) | Support for multi-stream VoIP | none | – |  |  |
| [MSC3083](https://github.com/matrix-org/matrix-spec-proposals/pull/3083) | Restricting room membership based on membership in other rooms | none | – |  |  |
| [MSC3173](https://github.com/matrix-org/matrix-spec-proposals/pull/3173) | Expose stripped state events to any potential joiner | none | – |  |  |
| [MSC3231](https://github.com/matrix-org/matrix-spec-proposals/pull/3231) | Token authenticated registration | none | – |  |  |
| [MSC3283](https://github.com/matrix-org/matrix-spec-proposals/pull/3283) | Expose capabilities for profile actions | none | – |  |  |
| [MSC3288](https://github.com/matrix-org/matrix-spec-proposals/pull/3288) | Add room type to `/_matrix/identity/v2/store-invite` API | none | – |  |  |
| [MSC3289](https://github.com/matrix-org/matrix-spec-proposals/pull/3289) | Room version 8 | none | – |  |  |
| [MSC3291](https://github.com/matrix-org/matrix-spec-proposals/pull/3291) | Muting in VoIP calls | none | – |  |  |
| [MSC3316](https://github.com/matrix-org/matrix-spec-proposals/pull/3316) | Add timestamp massaging to the spec | none | – |  |  |
| [MSC3375](https://github.com/matrix-org/matrix-spec-proposals/pull/3375) | Room version 9 | none | – |  |  |
| [MSC3383](https://github.com/matrix-org/matrix-spec-proposals/pull/3383) | Include destination in X-Matrix Auth Header | none | – |  |  |
| [MSC3419](https://github.com/matrix-org/matrix-spec-proposals/pull/3419) | Allow guests to send more event types | none | – |  |  |
| [MSC3442](https://github.com/matrix-org/matrix-spec-proposals/pull/3442) | Move the `prev_content` key to `unsigned` | none | – |  |  |
| [MSC3550](https://github.com/matrix-org/matrix-spec-proposals/pull/3550) | Allow HTTP 403 as a response to profile lookups | none | – |  |  |
| [MSC3567](https://github.com/matrix-org/matrix-spec-proposals/pull/3567) | Allow requesting events from the start/end of the room history | none | – |  |  |
| [MSC3582](https://github.com/matrix-org/matrix-spec-proposals/pull/3582) | Remove m.room.message.feedback | none | – |  |  |
| [MSC3604](https://github.com/matrix-org/matrix-spec-proposals/pull/3604) | Room Version 10 | none | – |  |  |
| [MSC3666](https://github.com/matrix-org/matrix-spec-proposals/pull/3666) | Bundled aggregations for server side search | none | – |  |  |
| [MSC3667](https://github.com/matrix-org/matrix-spec-proposals/pull/3667) | Enforce integer power levels | none | – |  |  |
| [MSC3706](https://github.com/matrix-org/matrix-spec-proposals/pull/3706) | Extensions to `/_matrix/federation/v2/send_join/{roomId}/{eventId}` for partial state | none | – |  |  |
| [MSC3715](https://github.com/matrix-org/matrix-spec-proposals/pull/3715) | Add a pagination direction parameter to `/relations` | none | – |  |  |
| [MSC3743](https://github.com/matrix-org/matrix-spec-proposals/pull/3743) | Standardized error response for unknown endpoints | none | – |  |  |
| [MSC3758](https://github.com/matrix-org/matrix-spec-proposals/pull/3758) | Add `event_property_is` push rule condition kind | none | – |  |  |
| [MSC3771](https://github.com/matrix-org/matrix-spec-proposals/pull/3771) | Read receipts for threads | none | – |  |  |
| [MSC3773](https://github.com/matrix-org/matrix-spec-proposals/pull/3773) | Notifications for threads | none | – |  |  |
| [MSC3786](https://github.com/matrix-org/matrix-spec-proposals/pull/3786) | Add a default push rule to ignore `m.room.server_acl` events | none | – |  |  |
| [MSC3787](https://github.com/matrix-org/matrix-spec-proposals/pull/3787) | Allowing knocks to restricted rooms | none | – |  |  |
| [MSC3816](https://github.com/matrix-org/matrix-spec-proposals/pull/3816) | Clarify Thread Participation | none | – |  |  |
| [MSC3818](https://github.com/matrix-org/matrix-spec-proposals/pull/3818) | Copy room type on upgrade | none | – |  |  |
| [MSC3820](https://github.com/matrix-org/matrix-spec-proposals/pull/3820) | Room version 11 | none | – |  |  |
| [MSC3821](https://github.com/matrix-org/matrix-spec-proposals/pull/3821) | Update the redaction rules, again | none | – |  |  |
| [MSC3827](https://github.com/matrix-org/matrix-spec-proposals/pull/3827) | Filtering of `/publicRooms` by room type | none | – |  |  |
| [MSC3828](https://github.com/matrix-org/matrix-spec-proposals/pull/3828) | Content Repository CORP Headers | none | – |  |  |
| [MSC3844](https://github.com/matrix-org/matrix-spec-proposals/pull/3844) | Remove unused policy room sharing mechanism | none | – |  |  |
| [MSC3856](https://github.com/matrix-org/matrix-spec-proposals/pull/3856) | Threads List API | none | – |  |  |
| [MSC3860](https://github.com/matrix-org/matrix-spec-proposals/pull/3860) | Media Download Redirects | none | – |  |  |
| [MSC3873](https://github.com/matrix-org/matrix-spec-proposals/pull/3873) | Event_match dotted keys | none | – |  |  |
| [MSC3882](https://github.com/matrix-org/matrix-spec-proposals/pull/3882) | Allow an existing session to sign in a new session | none | – |  |  |
| [MSC3905](https://github.com/matrix-org/matrix-spec-proposals/pull/3905) | Application services should only be interested in local users | none | – |  |  |
| [MSC3923](https://github.com/matrix-org/matrix-spec-proposals/pull/3923) | Bringing Matrix into the IETF process | none | – |  |  |
| [MSC3925](https://github.com/matrix-org/matrix-spec-proposals/pull/3925) | M.replace aggregation with full event | none | – |  |  |
| [MSC3930](https://github.com/matrix-org/matrix-spec-proposals/pull/3930) | Polls push rules/notifications | none | – |  |  |
| [MSC3938](https://github.com/matrix-org/matrix-spec-proposals/pull/3938) | Remove keyId from `/keys` endpoints | none | – |  |  |
| [MSC3943](https://github.com/matrix-org/matrix-spec-proposals/pull/3943) | Partial joins to nameless rooms should include heroes' memberships | none | – |  |  |
| [MSC3958](https://github.com/matrix-org/matrix-spec-proposals/pull/3958) | Suppress notifications from message edits | none | – |  |  |
| [MSC3966](https://github.com/matrix-org/matrix-spec-proposals/pull/3966) | `event_property_contains` push rule condition | none | – |  |  |
| [MSC3967](https://github.com/matrix-org/matrix-spec-proposals/pull/3967) | Do not require UIA when first uploading cross signing keys | none | – |  |  |
| [MSC3970](https://github.com/matrix-org/matrix-spec-proposals/pull/3970) | Scope transaction IDs to devices | none | – |  |  |
| [MSC3980](https://github.com/matrix-org/matrix-spec-proposals/pull/3980) | Dotted Field Consistency | none | – |  |  |
| [MSC3981](https://github.com/matrix-org/matrix-spec-proposals/pull/3981) | `/relations` recursion | none | – |  |  |
| [MSC3987](https://github.com/matrix-org/matrix-spec-proposals/pull/3987) | Push actions clean-up | none | – |  |  |
| [MSC3989](https://github.com/matrix-org/matrix-spec-proposals/pull/3989) | Redact `origin` property on events | none | – |  |  |
| [MSC4009](https://github.com/matrix-org/matrix-spec-proposals/pull/4009) | Expanding the Matrix ID grammar to enable E.164 IDs | none | – |  |  |
| [MSC4010](https://github.com/matrix-org/matrix-spec-proposals/pull/4010) | Push rules and account data | none | – |  |  |
| [MSC4025](https://github.com/matrix-org/matrix-spec-proposals/pull/4025) | Local user erasure requests | none | – |  |  |
| [MSC4026](https://github.com/matrix-org/matrix-spec-proposals/pull/4026) | Allow `/versions` to optionally accept authentication | none | – |  |  |
| [MSC4040](https://github.com/matrix-org/matrix-spec-proposals/pull/4040) | Update SRV service name to IANA registration | none | – |  |  |
| [MSC4077](https://github.com/matrix-org/matrix-spec-proposals/pull/4077) | Improved process for handling deprecated HTML features | none | – |  |  |
| [MSC4132](https://github.com/matrix-org/matrix-spec-proposals/pull/4132) | Deprecate Linking to an Event Against a Room Alias | none | – |  |  |
| [MSC4138](https://github.com/matrix-org/matrix-spec-proposals/pull/4138) | Update allowed HTTP methods in CORS responses | none | – |  |  |
| [MSC4142](https://github.com/matrix-org/matrix-spec-proposals/pull/4142) | Remove unintentional intentional mentions in replies | none | – |  |  |
| [MSC4143](https://github.com/matrix-org/matrix-spec-proposals/pull/4143) | MatrixRTC – Real-time communication over Matrix | none | – |  |  |
| [MSC4159](https://github.com/matrix-org/matrix-spec-proposals/pull/4159) | Remove the deprecated name attribute on HTML anchor elements | none | – |  |  |
| [MSC4163](https://github.com/matrix-org/matrix-spec-proposals/pull/4163) | Make ACLs apply to EDUs | none | – |  |  |
| [MSC4169](https://github.com/matrix-org/matrix-spec-proposals/pull/4169) | Backwards-compatible redaction sending using `/send` | none | – |  |  |
| [MSC4170](https://github.com/matrix-org/matrix-spec-proposals/pull/4170) | 403 error responses for profile APIs | none | – |  |  |
| [MSC4178](https://github.com/matrix-org/matrix-spec-proposals/pull/4178) | Additional Error Codes for requestToken endpoint | none | – |  |  |
| [MSC4183](https://github.com/matrix-org/matrix-spec-proposals/pull/4183) | Additional Error Codes for submitToken endpoint | none | – |  |  |
| [MSC4189](https://github.com/matrix-org/matrix-spec-proposals/pull/4189) | Allowing guests to access uploaded media | none | – |  |  |
| [MSC4190](https://github.com/matrix-org/matrix-spec-proposals/pull/4190) | Device management for application services | none | – |  |  |
| [MSC4195](https://github.com/matrix-org/matrix-spec-proposals/pull/4195) | LiveKit transport for MatrixRTC | none | – |  |  |
| [MSC4196](https://github.com/matrix-org/matrix-spec-proposals/pull/4196) | Voice and video calling application for MatrixRTC | none | – |  |  |
| [MSC4225](https://github.com/matrix-org/matrix-spec-proposals/pull/4225) | Specification of an order in which one-time-keys should be issued | none | – |  |  |
| [MSC4239](https://github.com/matrix-org/matrix-spec-proposals/pull/4239) | Room version 11 as the default room version | none | – |  |  |
| [MSC4267](https://github.com/matrix-org/matrix-spec-proposals/pull/4267) | Automatically forgetting rooms on leave | none | – |  |  |
| [MSC4278](https://github.com/matrix-org/matrix-spec-proposals/pull/4278) | Media preview controls | none | – |  |  |
| [MSC4284](https://github.com/matrix-org/matrix-spec-proposals/pull/4284) | Policy Servers | none | – |  |  |
| [MSC4297](https://github.com/matrix-org/matrix-spec-proposals/pull/4297) | State Resolution 2.1 | none | – |  |  |
| [MSC4307](https://github.com/matrix-org/matrix-spec-proposals/pull/4307) | Validate that `auth_events` are in the correct room | none | – |  |  |
| [MSC4311](https://github.com/matrix-org/matrix-spec-proposals/pull/4311) | Ensuring the create event is available on invites | none | – |  |  |
| [MSC4313](https://github.com/matrix-org/matrix-spec-proposals/pull/4313) | Require HTML `<ol>` `start` Attribute support | none | – |  |  |
| [MSC4319](https://github.com/matrix-org/matrix-spec-proposals/pull/4319) | Room member events for invite and knock rooms in the `/sync` response | none | – |  |  |
| [MSC4323](https://github.com/matrix-org/matrix-spec-proposals/pull/4323) | User suspension & locking endpoints | none | – |  |  |
| [MSC4326](https://github.com/matrix-org/matrix-spec-proposals/pull/4326) | Device masquerading for appservices | none | – |  |  |
| [MSC4335](https://github.com/matrix-org/matrix-spec-proposals/pull/4335) | M_USER_LIMIT_EXCEEDED error code | none | – |  |  |
| [MSC4356](https://github.com/matrix-org/matrix-spec-proposals/pull/4356) | Recently used emoji | none | – |  |  |
| [MSC4376](https://github.com/matrix-org/matrix-spec-proposals/pull/4376) | Remove /v1/send_join and /v1/send_leave | none | – |  |  |
| [MSC4380](https://github.com/matrix-org/matrix-spec-proposals/pull/4380) | Invite blocking | none | – |  |  |
| [MSC4388](https://github.com/matrix-org/matrix-spec-proposals/pull/4388) | Secure out-of-band channel for sign in with QR | none | – |  |  |
| [MSC4402](https://github.com/matrix-org/matrix-spec-proposals/pull/4402) | Consistent redirects for .well-known-files | none | – |  |  |
| [MSC4409](https://github.com/matrix-org/matrix-spec-proposals/pull/4409) | Clarify thumbnailing behavior in E2EE | none | – |  |  |
| [MSC4423](https://github.com/matrix-org/matrix-spec-proposals/pull/4423) | Undefine order of room directory | none | – |  |  |
| [MSC4436](https://github.com/matrix-org/matrix-spec-proposals/pull/4436) | Make server ACLs case insensitive | none | – |  |  |
| [MSC4437](https://github.com/matrix-org/matrix-spec-proposals/pull/4437) | Endpoint to replace entire profile | none | – |  |  |
| [MSC4452](https://github.com/matrix-org/matrix-spec-proposals/pull/4452) | Preview URL capabilities API | none | – |  |  |
| [MSC4458](https://github.com/matrix-org/matrix-spec-proposals/pull/4458) | Handling incoming JSON in the server-server API | none | – |  |  |
| [MSC4492](https://github.com/matrix-org/matrix-spec-proposals/pull/4492) | Clarify that pagination tokens are directionless | none | – |  |  |
| [MSC4576](https://github.com/matrix-org/matrix-spec-proposals/pull/4576) | Only allow data publishing when also allowing audio/video publishing on LiveKit transports | none | – |  |  |
