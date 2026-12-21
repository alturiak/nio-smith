# Plan: logging in with the device authorization grant (MSC4341)

Draft, on the branch `msc4341-device-code-login`, based on `rust-default` (matrix-rust-sdk as the default client).
Nothing here is implemented yet. Ships with v0.2.0.

## Goal

Let the bot log in to homeservers that use OAuth 2.0 (next-generation auth, MSC3861; e.g. Synapse with the Matrix
Authentication Service, MAS), which don't offer password login. [MSC4341](https://github.com/matrix-org/matrix-spec-proposals/pull/4341)
(accepted, spec v1.19 "device authorisation flow") adds the RFC 8628 Device Authorization Grant for clients without a
browser: the bot prints a URL and a short code, an admin opens it on any device, logs in as the bot's account and
approves, and the bot polls the token endpoint until it gets its access and refresh tokens.

What MSC4341 adds to the spec is small: `urn:ietf:params:oauth:grant-type:device_code` in the server metadata's
`grant_types_supported` and a `device_authorization_endpoint`. No new endpoints, events or unstable prefixes. Clients
and servers using it must also support the refresh token grant. The work for nio-smith is mostly the OAuth plumbing
around it: discovery (MSC2965), client registration (MSC2966), refresh tokens (MSC2964), and everything the bot does
today with its password.

## Scope

- **matrix-rust-sdk backend only** (`matrix.backend: rust`, the default from v0.2.0). matrix-sdk 0.21 (pinned, vendored) has
  `OAuth::login_with_device_code()` and `DeviceCodeLogin` (`authentication/oauth/device_code.rs`), discovery,
  registration and token refresh. matrix-nio has no OAuth support; with `backend: nio` the new login method is
  refused with a config error.
- Password login stays the default, nothing changes for existing setups. No breaking change of its own; it ships in
  v0.2.0, which is a minor release anyway because of the switch to matrix-rust-sdk.
- Out of scope: QR code login (MSC4108), account management links (MSC4191), the authorization code grant with a
  browser redirect.

## Configuration

```yaml
matrix:
  # How the bot logs in: `password` (default) or `device_code` (OAuth 2.0 homeservers, not with `backend: nio`):
  # on its first start the bot shows a URL, a code and a QR code, open it and approve the login as the bot's account
  #login: password
  user_password: ...      # only required with `login: password`
```

- `core/config.py`: `matrix.login` (`password` | `device_code`), `user_password` required only with `password`,
  `device_code` requires `backend: rust` and conflicts with nothing else.
- Possible later: `auto` (device code when the server offers OAuth and no password is set). Not in the first version,
  explicit is easier to support.

## Steps

### 1. Rust module (`rust/src/client.rs`)

- Build the client with `ClientBuilder::handle_refresh_tokens()`.
- New methods:
  - `oauth_supported()` → whether the server metadata lists the device code grant (clear error message otherwise:
    "the homeserver doesn't offer the device authorization grant").
  - `start_device_login(device_name, device_id=None)` → registers the client if needed and requests the codes;
    returns `{verification_uri, verification_uri_complete, user_code, expires_in}`. `device_id` re-uses the bot's
    device (and its keys) when logging in again.
  - `qr_code(text)` → the QR code of a text as a string of Unicode half blocks (`▀▄█`, two modules per character, so
    it stays square in a terminal), with the `qrcode` crate (`default-features = false`, no image support). Added
    dependency: `qrcode` in `rust/Cargo.toml`, nothing on the Python side.
  - `finish_device_login()` → polls until approved; errors for `access_denied` and `expired_token` mapped to
    distinct Python exceptions, so the caller can retry with a new code.
- **Client registration** (MSC2966): metadata with `client_name` "nio-smith", `client_uri` the project page,
  `application_type: native`, grant types device code + refresh token (the SDK adds the device code grant itself).
  The `client_id` is saved with the session and restored with `restore_registered_client()`, so restarts don't
  register a new client each time.
- **Session file**: `session.json` today holds a `MatrixSession`. Add an `"auth": "oauth"` variant holding the
  `OAuthSession` (client ID + tokens); a file without the tag is read as a password session, so existing stores keep
  working. `save_session()` chooses by `sdk.auth_api()`.
- **Refresh**: `set_session_callbacks()` with a save callback rewriting `session.json` (0600, `write_private`)
  after every refresh. If refreshing fails for good (refresh token revoked), report it as `M_UNKNOWN_TOKEN` so the
  existing re-login path in `core/rust_backend.py` runs.
- Device name: MAS names the device after the client; set the configured `device_name` afterwards with
  `PUT /devices/{deviceId}` (allowed without UIA).

### 2. Login flow (`core/rust_backend.py`)

- `__login()`: with `login: device_code`, call `start_device_login`, log the URL, the code and the expiry at WARNING
  level (so it shows in the journal / docker logs even with quiet logging), then `finish_device_login`. On expiry,
  request a new code and log it again, with a growing pause between rounds so an unattended bot doesn't spin; on
  `access_denied` stop with an error.
- **QR code**: when stderr is a terminal (`sys.stderr.isatty()`), print the QR code of `verification_uri_complete`
  (falling back to `verification_uri` if the server doesn't send it) to stderr below the log line, with a blank line
  and a quiet zone around it, so it can be scanned with a phone. Not in the log itself: log files and the journal get
  only the URL and the code, as a QR code made of block characters is unreadable there. Redrawn with each new code.
- `M_UNKNOWN_TOKEN` (session logged out by an admin, refresh token revoked): run the device code flow again with the
  bot's `device_id`, keeping its keys, instead of the password login.
- `rust_migration`: moving from matrix-nio needs a password login on both sides, which OAuth homeservers don't offer.
  With `login: device_code` the migration is skipped with an info message (fresh device, keys from the key backup if a
  recovery key is configured).

### 3. Everything that uses the password today

| Where | Today | With `device_code` |
| --- | --- | --- |
| `bootstrap_cross_signing` (first start, or `replace_cross_signing_keys`) | UIA with the password | First upload: MAS-backed Synapse allows it without UIA when the account has no keys yet; try `bootstrap_cross_signing(None)` first. Replacing existing keys needs MSC4312 ("cross-signing reset" approval in the account management UI): log the approval URL, wait, retry. |
| `delete_device` (removing matrix-nio's device after the migration) | UIA with the password | Not reached (migration skipped). If ever needed: log which device to remove in the account management UI. |
| `crosssigning.py`, `nio_backend.py` | matrix-nio | Unchanged, refused with `device_code`. |

MSC4312 support is a step of its own; the first version may stop with a clear message ("replacing cross-signing keys
on an OAuth homeserver isn't supported yet, reset them in the account management UI") and leave the rest working.

### 4. Tests (`tests/testenv.py`, `tests/release_tests.py`, `docs/TESTING.md`)

- The test environment needs a MAS instance next to one of the two Synapses (Synapse's
  `matrix_authentication_service` setting), and MAS needs PostgreSQL. Both are installed natively (decided
  2026-12-21); a third homeserver keeps the existing two untouched.
  - PostgreSQL: Debian's `postgresql` package (17). `testenv.py setup` doesn't touch the system cluster: it creates
    its own cluster in the environment directory with `initdb`, on its own port and Unix socket, started and stopped
    with the environment (`pg_ctl`), so no root is needed after the package is installed.
  - MAS: the release binary `mas-cli` (pinned version, like `SYNAPSE_VERSION`, e.g. `MAS_VERSION = "1.31.1"`),
    downloaded by `testenv.py setup` into the environment directory, checksum checked, with its config generated by
    `mas-cli config generate` and adjusted (Synapse homeserver, short access token lifetime, password login enabled
    so the test can log in as the bot).
  - `docs/TESTING.md` lists the PostgreSQL package as a new requirement, next to `openssl`.
- Approving the login without a browser: script the MAS web flow over HTTP (log in, consent form with CSRF token),
  or use MAS's admin API / `mas-cli` if it can approve a device code. To research; MAS ships `misc/device-code-grant.sh`
  as a reference for the client side.
- Checks: first login with device code, restart restores the OAuth session without a new code, token refresh (MAS
  with a short access token lifetime), re-login as the same device after revoking the session, expired code → new code,
  cross-signing on a fresh account, `backend: nio` + `device_code` → config error, existing password setups unchanged.

### 5. Documentation

- `sample.config.yaml`, `docs/SETUP.md` (section "Homeservers with OAuth 2.0 / MAS": what the admin sees, how to
  approve, what to do after a revoked session).
- `docs/MSCs.md` via `tools/msc_table.py`: MSC4341 ✔ for matrix-rust-sdk (in the SDK + nio-smith), and the OAuth
  base MSCs it relies on (MSC2964, MSC2965, MSC2966, MSC3861) ◐ for matrix-rust-sdk.
- `docs/BREAKING.md`: no entry, the new option breaks nothing (the release raises the patch version unless other
  entries exist).

## Commits

1. Rust module: OAuth session file format, refresh handling, device code methods (+ unit tests where the SDK's mocks
   allow).
2. Config option + login flow + re-login + migration skip.
3. Cross-signing without password (fresh accounts), clear stop for replacements.
4. Test environment with MAS, release test checks, `docs/TESTING.md`.
5. Docs (setup, sample config, MSCs).
6. Later, separately: MSC4312 cross-signing reset.

## Decisions (2026-12-21)

1. Based on `rust-default`; merged together with it.
2. MAS and PostgreSQL installed natively for the test environment.
3. A QR code in the terminal when there is one; no pending-login file.
4. Ships with v0.2.0.
