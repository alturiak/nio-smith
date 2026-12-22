# Plan: log in with a browser (MSC2964, #72)

Written 2026-12-22, on the branch `browser-login` off `1.0`, done the same day and released with 1.0.0. What differs from
the plan is listed under [As built](#as-built). `matrix.login: browser` lets the bot log in to homeservers using
OAuth 2.0 whose server offers no device codes, with the authorization code grant
([MSC2964](https://github.com/matrix-org/matrix-spec-proposals/pull/2964)). This completes
[MSC3861](https://github.com/matrix-org/matrix-spec-proposals/pull/3861). Where both work, `device_code` stays the
recommended login for a bot.

## Tried out
Against MAS 1.31.1 of the test environment (hs3), without the bot:

- A client registered with `http://127.0.0.1/` may use any port, as RFC 8252 asks for. Another path is refused (400).
- The code comes in the query (`/?state=...&code=...`), so a listener gets it. In a fragment it wouldn't: `response_mode`
  isn't set, which matrix-rust-sdk doesn't do either.
- "Cancel" on MAS's page is a link to `/?error=access_denied&state=...`: a denied login reaches the bot as well.
- **A client registered for device codes only is refused** (`client has no redirect_uri registered`). Every bot that has
  logged in with a device code before this has such a client, see [Registration](#registration).

matrix-rust-sdk 0.21.0 has the rest: `OAuth::login()` (URL, PKCE, state), `finish_login()`, `abort_login()`.

## Test coverage today
| Login | Covered by the release tests |
|---|---|
| device code: denied, approved, cross-signing, restart, token refresh, session ended, keys uploaded again | yes, 13 checks |
| device code: code expires, homeserver without device codes, OAuth 2.0 server doesn't know the client anymore | no |
| password: new login, session ended (the test bot restores a session from an earlier run) | no |
| switching between password and OAuth 2.0 (`matrix.login` changed) | no |

The flow the new login copies is covered well. The branches it shares with the other logins (`__login()` and `run()` in
`core/rust_backend.py`, `open()` in `rust/src/client.rs`) aren't, so step 1 closes that gap first, on the unchanged code.

## Steps
### 1. Tests for the logins as they are
Run against the code of `1.0`, so that they show what the change breaks. They need homeservers accepting passwords (hs1) and
OAuth 2.0 (hs3), and bots of their own with new stores, so the main bot's session isn't touched:

- password: new login, restart, session ended by an admin: logged in again as the same device
- homeserver without OAuth 2.0 and `login: device_code`: the bot says so and stops
- the OAuth 2.0 server doesn't know the client anymore: the bot registers again
- switching: hs3 doesn't accept passwords, so a saved password session (`session.json`) is planted; the bot has to log in
  again as that device

### 2. Rust module
- `start_browser_login(redirect_uri, device_name, device_id)`: registers if needed, returns `url` and `state`
- `finish_browser_login(query)`: checks the state, exchanges the code, saves the session; `access_denied` as error code
- `abort_browser_login()`: when it expired
- The client's metadata declares both grants, `http://127.0.0.1/` as redirect URI

#### Registration
`oauth_client.json` maps the issuer to the client ID. New entries also say which grants the client has; an entry that's only a
string has device codes only. The SDK can't change a client's ID once it has a session, so:

- `device_code` → `browser` with a client for device codes only: `open()` doesn't restore the session, as it does when switching
  from a password today. The bot registers again and logs in as the same device, keeping its keys.
- `browser` → `device_code`, or a client with both grants: the session goes on, no new login.
- Bots staying on `device_code` keep their client and session. **Nothing changes for them.**

### 3. Core
- `core/config.py`: `matrix.login: browser`, `matrix.login_port` (default: any free port)
- `core/rust_backend.py`: `__browser_login()` next to `__device_login()`. The three places choosing between password and device
  code go through one method, `__log_in(device_id)`
- Listener (new, `core/loginlistener.py`, asyncio only, no new requirement):
  - only on 127.0.0.1, only `GET /`, only while a login is waiting
  - a request without the right state is answered with 400 and changes nothing, the login goes on waiting
  - answers with a short page: logged in, denied, or failed
  - never logs the address, as it holds the code
- After 20 minutes without approval, a new URL with the pauses `device_code` uses. Denied: the bot stops
- What the bot logs:
  ```
  Log in the bot as @bot:example.org: open https://auth.example.org/authorize?... in a browser and log in as @bot:example.org, within 20 minutes. If the browser runs on another machine, it ends at an address starting with http://127.0.0.1:41234/ it can't open: copy it and run on the bot's machine: curl '<address>'
  ```

### 4. Tests for the new login
`device_code_login()` becomes a function of the login method, so both logins get the same 13 checks. In addition:

- wrong state, no state, another path, another method: refused, and the login still works afterwards
- the port is closed after the login, and never listens on another address
- the code is in none of the bot's output
- a client for device codes only, as v0.3 leaves it: registers again, same device
- `browser` → `device_code`: no new login

### 5. Docs
`docs/SETUP.md`, `sample.config.yaml`, `docs/TESTING.md`, `docs/MSCs.md` (2964 and 3861 supported: 27 of 28), release notes.
Not in `docs/BREAKING.md`, as nothing has to be done when upgrading.

## Into 1.0.0, or 1.1.0
Into 1.0.0 (2026-12-24 12:24) only if all of this is true by 2026-12-23 20:00:

- step 1 passes on the unchanged code, or what it finds is understood
- the release tests pass twice in full, with the key backup on and off
- the checks of the device code login pass unchanged
- a bot which logged in with a device code on v0.3.0 starts on the branch without a new login
- the diff has been reviewed once more as a whole, above all the listener and `open()`

Then: merge into `1.0`, release commit and tag again (the tag is only local until the timer pushes it), new wheel, replace the one
in the draft, `publish-release v1.0.0 --check`. The timer stays as it is. #72 and its two table entries move to 1.0.0.

Otherwise 1.0.0 is released as prepared (tag `v1.0.0`, 2450fe5), which this branch doesn't touch, and the login follows in 1.1.0.

## As built
- Step 1 found two bugs in the logins as they were, both fixed:
  - Password: matrix-sdk panicked when the bot logged in again after its session had ended, so it stopped, and again after
    each restart. In all releases since matrix-rust-sdk was added (v0.1.1). Fixed in the vendored matrix-sdk.
  - Device code: a client the OAuth 2.0 server didn't know anymore was only registered again after the bot had given up and
    been started again, now at once.
- A login approved by another account than the bot's is undone, with both OAuth 2.0 logins: MAS takes the account the
  browser is logged in with, so an admin easily approves as themselves.
- Bots logging in with a device code go on registering for that only. Only `browser` registers for both, for device codes
  if the server has them.
- `browser` checks a client registered before by requesting the login's address itself, as the server would only tell the
  browser that it doesn't know the client.
- Both OAuth 2.0 logins have the same checks, 20 for a device code and 23 for a browser. The release tests run the
  checks of all three logins at the same time.
