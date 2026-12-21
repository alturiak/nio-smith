# Plan: logging in with the device authorization grant (MSC4341)

Developed on the branch `msc4341-device-code-login`, based on `rust-default` (matrix-rust-sdk as the default client),
both merged into `master`. Implemented, released with v0.2.0 (2026-12-21); see [Implementation notes](#implementation-notes) for what turned out differently from the plan.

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
  # on its first start the bot logs a URL and a code, open it and approve the login as the bot's account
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
6. Later, separately: MSC4312 cross-signing reset (done right away instead, see [Implementation notes](#implementation-notes)).

## Decisions (2026-12-21)

1. Based on `rust-default`; merged together with it.
2. MAS and PostgreSQL installed natively for the test environment.
3. Only the URL and the code, in the log: no QR code (a bot running as a service has no terminal to show it), no
   pending-login file.
4. Ships with v0.2.0.

## Implementation notes

- **As planned:** `matrix.login`, the Rust module's `device_login_supported()`, `start_device_login()`,
  `finish_device_login()`, `set_device_name()`, the OAuth session in `session.json` (`{"auth": "oauth", ...}`), refreshed
  tokens saved by the SDK's session callback, the client ID kept per issuer in `oauth_client.json`, growing pauses
  between expired codes, re-login as the same device, the migration from matrix-nio skipped.
- **MSC4312 done right away:** without a password, `bootstrap_cross_signing()` returns the approval URL from the
  homeserver's user-interactive authentication (`m.oauth`, `org.matrix.cross_signing_reset`); the bot logs it and tries
  again every 15 seconds for 30 minutes.
- **Refresh failures:** a rejected refresh token (`invalid_grant`) is reported as `M_UNKNOWN_TOKEN`, so the existing
  re-login path runs; the SDK's own check for it isn't public.
- **Switching `matrix.login`:** the SDK can't switch a client between a password and an OAuth session (it panics), so
  `Client.open(..., oauth)` only restores a session of the configured kind and offers the other's device as
  `previous_device_id`, which the bot logs in as again.
- **Device keys after the session ended:** ending a session deletes the device on the homeserver with its keys, and
  logging in again as the same device doesn't make the SDK upload them again. `restore_device_keys()` uploads them
  again and signs the device; it runs after every re-login as the same device, also with a password, which had the same
  gap. matrix-rust-sdk clients pick the device up again, matrix-nio keeps it marked deleted (the release tests work
  around it in alice's client).
- **Existing bug found on the way:** `reset_recovery()` failed with a new store ("backups are not enabled"), as the
  SDK's `Recovery::disable()` only deletes a backup the bot has enabled; it now deletes the server's backups itself.
- **Tests:** PostgreSQL from Debian's package (its service disabled), MAS 1.31.1 downloaded and checksum-checked by
  `testenv.py setup`; hs3 on `8083`/`8483`, MAS on `8493`, PostgreSQL on `8494` (Unix socket only). The script approves
  logins over HTTP on MAS's pages (`/login`, `/link`, the consent form) and allows replacing cross-signing keys through
  MAS's GraphQL API (`allowUserCrossSigningReset`, with same-origin headers). Not scripted: codes expiring (MAS's
  20 minutes).

