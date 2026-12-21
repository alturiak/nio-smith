# Plan: logging in with the device authorization grant (MSC4341)

Draft, on the branch `msc4341-device-code-login`. Nothing here is implemented yet.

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

- **matrix-rust-sdk backend only** (`matrix.backend: rust`). matrix-sdk 0.21 (pinned, vendored) has
  `OAuth::login_with_device_code()` and `DeviceCodeLogin` (`authentication/oauth/device_code.rs`), discovery,
  registration and token refresh. matrix-nio has no OAuth support; with `backend: nio` the new login method is
  refused with a config error.
- Password login stays the default, nothing changes for existing setups (no breaking change, minor version bump).
- Out of scope: QR code login (MSC4108), account management links (MSC4191), the authorization code grant with a
  browser redirect.

## Configuration

```yaml
matrix:
  # How the bot logs in: `password` (default) or `device_code` (OAuth 2.0 homeservers, needs `backend: rust`):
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
- Optionally also write the pending URL and code to a file in the store (e.g. `login_pending.txt`, removed after
  login) for setups where the log is hard to reach. Decide in review.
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
  `matrix_authentication_service` setting), and MAS needs PostgreSQL. **This means installing MAS and PostgreSQL
  (or running them in a container): to be decided with the user before anything is installed.** A third homeserver
  keeps the existing two untouched.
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
5. Docs (setup, sample config, MSCs, BREAKING).
6. Later, separately: MSC4312 cross-signing reset.

## Open questions

1. Base branch: `master`, or `rust-default` (v0.2.0, not merged yet)? This plan only touches the Rust backend, so
   building on `rust-default` avoids conflicts if v0.2.0 goes first.
2. MAS + PostgreSQL for the test environment: native install, container, or a MAS instance on another host?
3. Besides the log: write the pending code to a file in the store, or print a QR code of `verification_uri_complete`
   in the terminal?
4. Version: ship with v0.2.0 or as v0.3.0?
