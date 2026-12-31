//! The bot's client: login, sync, rooms, sending and reading, membership and the bot's encryption.

use std::{collections::HashMap, io::Cursor, path::PathBuf, sync::Arc, time::Duration};

use matrix_sdk::{
    AuthSession, Client as SdkClient, RoomMemberships,
    authentication::{
        matrix::MatrixSession,
        oauth::{
            ClientId, ClientRegistrationData, CsrfToken, DeviceCodeLogin, DeviceCodeLoginError, OAuth, OAuthError, OAuthSession,
            error::{BasicErrorResponseType, OAuthAuthorizationCodeError, RequestTokenError},
            registration::{ApplicationType, ClientMetadata, Localized, OAuthGrantType},
        },
    },
    config::{RequestConfig, SyncSettings},
    encryption::{BackupDownloadStrategy, EncryptionSettings},
    room::{IncludeRelations, RelationsOptions, Room, RoomMember},
    ruma::{
        OwnedDeviceId, OwnedRoomOrAliasId, OwnedServerName, OwnedTransactionId, RoomId, UserId,
        api::{Direction, client::uiaa},
        events::{relation::RelationType, room::power_levels::UserPowerLevel},
        serde::Raw,
    },
    utils::UrlOrQuery,
};
use matrix_sdk_base::crypto::{
    CollectStrategy, DecryptionSettings, OlmError, SessionRecipientCollectionError, TrustRequirement,
    types::{CrossSigningSecrets, SecretsBundle},
};
use percent_encoding::{NON_ALPHANUMERIC, utf8_percent_encode};
use pyo3::prelude::*;
use pyo3_async_runtimes::tokio::future_into_py;
use reqwest::Method;
use serde_json::{Value, json};
use tokio::sync::{
    Mutex,
    mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel},
};

use crate::{
    ConnectionError, RequestError,
    convert::{Json, error, http_error, sdk_error, timeline_event},
    secrets::{Secrets, write_private_file},
    verification,
};

/// the session of the client (access token, device), next to the SDK's store
const SESSION_FILE: &str = "session.json";
/// the client the bot registered with the homeserver's OAuth 2.0 server, by the server's issuer: kept across logins, so
/// logging in again doesn't register another client. See RegisteredClient
const OAUTH_CLIENT_FILE: &str = "oauth_client.json";
/// the redirect URI registered for the login with a browser: the server has to allow any port with it (RFC 8252, 7.3)
const REDIRECT_URI: &str = "http://127.0.0.1/";
/// the client's URI registered with the OAuth 2.0 server, shown to the user approving the login
const CLIENT_URI: &str = "https://code.pack.rocks/alturiak/nio-smith";
/// timeout of requests made without the SDK
const REQUEST_TIMEOUT: Duration = Duration::from_secs(60);
/// The largest profile the Matrix specification allows
const MAX_PROFILE_BYTES: usize = 64 * 1024;
/// The largest answer about a room's address, which names servers in the room, or with its summary
const MAX_ROOM_ANSWER_BYTES: usize = 1024 * 1024;
/// the endpoints of room summaries: the specification's (v1.15) and the one servers have offered before
const SUMMARY_ENDPOINTS: [&str; 2] = ["/_matrix/client/v1/room_summary/", "/_matrix/client/unstable/im.nheko.summary/summary/"];

pub struct Inner {
    pub sdk: SdkClient,
    store: PathBuf,
    secrets: Arc<Secrets>,
    http: reqwest::Client,
    pub reports: UnboundedSender<Value>,
    report_receiver: Mutex<UnboundedReceiver<Value>>,
    /// a login with the device authorization grant waiting for the user's approval, see start_device_login()
    device_login: Mutex<Option<DeviceCodeLogin>>,
    /// the state of a login with a browser waiting for the user's approval, see start_browser_login()
    browser_login: Mutex<Option<CsrfToken>>,
    /// the device of a saved session that wasn't restored, as it can't go on with the configured login, see open()
    previous_device_id: Option<String>,
}

#[pyclass(frozen)]
pub struct Client {
    inner: Arc<Inner>,
}

fn encode(segment: &str) -> String {
    utf8_percent_encode(segment, NON_ALPHANUMERIC).to_string()
}

fn room_of(client: &SdkClient, room_id: &str) -> PyResult<Room> {
    let id = RoomId::parse(room_id).map_err(error)?;
    client.get_room(&id).ok_or_else(|| error(format!("{room_id} is not known to the bot")))
}

fn user(user_id: &str) -> PyResult<matrix_sdk::ruma::OwnedUserId> {
    UserId::parse(user_id).map_err(error)
}

/// The display name of a member as clients show it, with their user id if another member has the same name
fn shown_name(member: &RoomMember) -> String {
    match member.display_name() {
        Some(name) if member.name_ambiguous() => format!("{name} ({})", member.user_id()),
        Some(name) => name.to_owned(),
        None => member.user_id().to_string(),
    }
}

/// The joined and invited members of a room from the store. Versions up to 1.0.0 stored member events the SDK can't read
/// back. Whoever left with one still counts as a member in such a store, also for the keys of encrypted rooms: get the
/// members from the homeserver again
async fn members(room: &Room) -> Vec<RoomMember> {
    let active = RoomMemberships::JOIN | RoomMemberships::INVITE;
    let err = match room.members_no_sync(active).await {
        Ok(members) => return members,
        Err(err) => err,
    };
    let room_id = room.room_id();
    log::warn!(target: "smith_matrix::client", "Requesting the members of {room_id} again, the stored ones can't be read: {err}");
    // if the request fails now, the SDK repeats it before it encrypts something for the room
    room.mark_members_missing();
    room.members(active).await.unwrap_or_else(|err| {
        log::warn!(target: "smith_matrix::client", "Could not get the members of {room_id}: {err}");
        Vec::new()
    })
}

/// A joined room as the bot knows it from its store, see core.backend.RoomInfo
async fn snapshot(room: &Room) -> Value {
    let members = members(room).await;
    let mut users = serde_json::Map::new();
    for member in &members {
        users.insert(member.user_id().to_string(), json!([member.membership().to_string(), shown_name(member)]));
    }
    let name = match room.display_name().await {
        Ok(name) => name.to_string(),
        Err(_) => room.room_id().to_string(),
    };
    let encrypted = match room.latest_encryption_state().await {
        Ok(state) => state.is_encrypted(),
        Err(_) => room.encryption_state().is_encrypted(),
    };
    json!({
        "room_id": room.room_id().to_string(),
        "name": name,
        "version": room.version().map(|v| v.to_string()).unwrap_or_else(|| "1".into()),
        "encrypted": encrypted,
        // joined and invited, as smith_api's Room.member_count and matrix-nio count them. Counted from the member list:
        // the summary's counts are only sent with lazy-loaded members
        "member_count": members.len(),
        "named": room.name().is_some() || room.canonical_alias().is_some(),
        "members": users,
        "replacement_room": room.successor_room().map(|successor| successor.room_id.to_string()),
    })
}

impl Inner {
    async fn withdraw_verification(&self, user_id: &UserId) -> PyResult<()> {
        let identity = self
            .sdk
            .encryption()
            .get_user_identity(user_id)
            .await
            .map_err(|e| error(format!("Could not read the identity of {user_id}: {e}")))?;
        if let Some(identity) = identity
            && identity.has_verification_violation()
        {
            identity
                .withdraw_verification()
                .await
                .map_err(|e| error(format!("Could not withdraw the verification of {user_id}: {e}")))?;
            let _ = self
                .reports
                .send(json!({"kind": "identity_changed", "room_id": "", "user_id": user_id.to_string()}));
        }
        Ok(())
    }

    /// A request the SDK has no method for, with the bot's access token, without retries
    async fn request(&self, method: Method, path: &str, body: Option<Value>) -> PyResult<Value> {
        self.request_limited(method, path, body, usize::MAX).await
    }

    /// A request whose answer may come from another server: it fails if the answer has more than `max_bytes`, unpacked
    async fn request_limited(&self, method: Method, path: &str, body: Option<Value>, max_bytes: usize) -> PyResult<Value> {
        let token = self.sdk.access_token().ok_or_else(|| error("not logged in"))?;
        let url = format!("{}{}", self.sdk.homeserver().as_str().trim_end_matches('/'), path);
        let mut request = self.http.request(method.clone(), &url).bearer_auth(token).timeout(REQUEST_TIMEOUT);
        if let Some(body) = body {
            request = request.header("Content-Type", "application/json").body(body.to_string());
        }
        let context = format!("{method} {path}");
        let mut response = request
            .send()
            .await
            .map_err(|e| ConnectionError::new_err((format!("{context}: {e}"), None::<u16>, None::<String>, None::<u64>)))?;
        let status = response.status().as_u16();
        let retry_header: Option<u64> = response
            .headers()
            .get("Retry-After")
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.trim().parse::<f64>().ok())
            .map(|seconds| (seconds * 1000.0) as u64);
        let mut data: Vec<u8> = Vec::new();
        while let Some(chunk) = response
            .chunk()
            .await
            .map_err(|e| ConnectionError::new_err((format!("{context}: {e}"), Some(status), None::<String>, None::<u64>)))?
        {
            if chunk.len() > max_bytes - data.len() {
                return Err(error(format!("{context}: the answer has more than {max_bytes} bytes")));
            }
            data.extend_from_slice(&chunk);
        }
        let text = String::from_utf8_lossy(&data);
        let value: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
        if status >= 400 {
            let errcode = value.get("errcode").and_then(Value::as_str).map(str::to_owned);
            let retry = retry_header.or_else(|| value.get("retry_after_ms").and_then(Value::as_u64));
            let detail = value.get("error").and_then(Value::as_str).unwrap_or(&text);
            return Err(RequestError::new_err((
                format!("{context}: {status} {} {detail}", errcode.clone().unwrap_or_default()),
                Some(status),
                errcode,
                retry,
            )));
        }
        Ok(value)
    }

    fn save_session(&self) -> PyResult<()> {
        save_session(&self.sdk, &self.store, &self.secrets).map_err(error)
    }

    /// Ask for the password once the homeserver requires user-interactive authentication
    async fn with_password<T, F, Fut>(&self, password: &str, call: F) -> Result<T, matrix_sdk::Error>
    where
        F: Fn(Option<uiaa::AuthData>) -> Fut,
        Fut: Future<Output = Result<T, matrix_sdk::Error>>,
    {
        match call(None).await {
            Err(e) => {
                let Some(response) = e.as_uiaa_response() else { return Err(e) };
                let user_id = self.sdk.user_id().map(|u| u.to_string()).unwrap_or_default();
                let mut auth = uiaa::Password::new(uiaa::UserIdentifier::Matrix(uiaa::MatrixUserIdentifier::new(user_id)), password.to_owned());
                auth.session = response.session.clone();
                call(Some(uiaa::AuthData::Password(auth))).await
            }
            result => result,
        }
    }
}

/// The users because of whose changed identities the SDK didn't send an event
fn changed_identities(err: &matrix_sdk::Error) -> Vec<matrix_sdk::ruma::OwnedUserId> {
    if let matrix_sdk::Error::OlmError(err) = err
        && let OlmError::SessionRecipientCollectionError(SessionRecipientCollectionError::VerifiedUserChangedIdentity(users)) = &**err
    {
        return users.clone();
    }
    Vec::new()
}

/// The content of a file with a secret without opening the store, None if it doesn't exist, see secrets.rs
#[pyfunction]
#[pyo3(signature = (path, passphrase=None))]
pub fn read_secret(path: PathBuf, passphrase: Option<&str>) -> PyResult<Option<String>> {
    Secrets::new(passphrase).map_err(error)?.read(&path).map_err(error)
}

/// Write a file only the bot's user may read, e.g. with an access token
fn write_private(path: &std::path::Path, text: &str) -> PyResult<()> {
    write_private_file(path, text).map_err(error)
}

/// Save the client's session: a password login's as the SDK serializes it (the format of earlier versions), an
/// OAuth 2.0 login's as {"auth": "oauth", "session": ...}. Also called by the SDK after refreshing the access token.
fn save_session(sdk: &SdkClient, store: &std::path::Path, secrets: &Secrets) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let text = match sdk.session() {
        Some(AuthSession::Matrix(session)) => serde_json::to_string(&session)?,
        Some(AuthSession::OAuth(session)) => serde_json::to_string(&json!({"auth": "oauth", "session": *session}))?,
        Some(_) => return Err("unknown kind of session".into()),
        None => return Err("no session after login".into()),
    };
    secrets.write(&store.join(SESSION_FILE), &text)
}

/// A saved session, see save_session()
fn saved_session(text: &str) -> Result<AuthSession, serde_json::Error> {
    let value: Value = serde_json::from_str(text)?;
    if value.get("auth").and_then(Value::as_str) == Some("oauth") {
        let session: OAuthSession = serde_json::from_value(value.get("session").cloned().unwrap_or(Value::Null))?;
        return Ok(AuthSession::OAuth(Box::new(session)));
    }
    Ok(AuthSession::Matrix(serde_json::from_value::<MatrixSession>(value)?))
}

/// An entry of OAUTH_CLIENT_FILE
#[derive(Clone, Debug, PartialEq)]
enum RegisteredClient {
    /// a client ID: registered for the device authorization grant only, by the login with a device code
    DeviceCode(String),
    /// {"client_id": ..., "browser": true}: registered for the login with a browser too
    Browser(String),
    /// null: the server refused the client, e.g. as it was set up again. A session of it isn't restored, as the SDK can't
    /// give a client another ID
    Refused,
}

impl RegisteredClient {
    fn parse(value: &Value) -> Option<Self> {
        match value {
            Value::Null => Some(Self::Refused),
            Value::String(id) => Some(Self::DeviceCode(id.clone())),
            Value::Object(client) if client.get("browser") == Some(&Value::Bool(true)) => {
                client.get("client_id").and_then(Value::as_str).map(|id| Self::Browser(id.to_owned()))
            }
            _ => None,
        }
    }

    fn json(&self) -> Value {
        match self {
            Self::DeviceCode(id) => json!(id),
            Self::Browser(id) => json!({"client_id": id, "browser": true}),
            Self::Refused => Value::Null,
        }
    }

    /// The client ID, if the client can be used for the login
    fn id_for(&self, browser: bool) -> Option<&str> {
        match self {
            Self::DeviceCode(id) if !browser => Some(id),
            Self::Browser(id) => Some(id),
            _ => None,
        }
    }
}

/// The clients in OAUTH_CLIENT_FILE by issuer, none if there's no such file
fn registered_clients(store: &std::path::Path) -> HashMap<String, RegisteredClient> {
    std::fs::read_to_string(store.join(OAUTH_CLIENT_FILE))
        .ok()
        .and_then(|text| serde_json::from_str::<HashMap<String, Value>>(&text).ok())
        .map(|clients| {
            clients
                .iter()
                .filter_map(|(issuer, client)| Some((issuer.clone(), RegisteredClient::parse(client)?)))
                .collect()
        })
        .unwrap_or_default()
}

fn save_client(store: &std::path::Path, issuer: &str, client: &RegisteredClient) -> PyResult<()> {
    write_private(&store.join(OAUTH_CLIENT_FILE), &json!({issuer: client.json()}).to_string())
}

/// Whether a saved session of an OAuth 2.0 login can go on with the login the bot is configured for. Not if the server
/// refused its client, nor with a browser if the client isn't registered for that: the bot couldn't log in again as the
/// same device once the session ends. With a device code, a client missing in the file doesn't matter.
fn oauth_session_usable(clients: &HashMap<String, RegisteredClient>, client_id: &str, browser: bool) -> bool {
    if clients.values().any(|client| *client == RegisteredClient::Refused) {
        return false;
    }
    !browser || clients.values().any(|client| client.id_for(true) == Some(client_id))
}

/// The client metadata registered with the OAuth 2.0 server: a native client, named after the bot's device
fn client_metadata(device_name: &str, grants: Vec<OAuthGrantType>) -> PyResult<Raw<ClientMetadata>> {
    let uri = url::Url::parse(CLIENT_URI).map_err(error)?;
    let mut metadata = ClientMetadata::new(ApplicationType::Native, grants, Localized::new(uri, None));
    metadata.client_name = Some(Localized::new(device_name.to_owned(), None));
    Raw::new(&metadata).map_err(error)
}

/// How to register the bot, or the client it has registered before
fn registration(metadata: Raw<ClientMetadata>, issuer: &url::Url, client_id: Option<&str>) -> ClientRegistrationData {
    let mut registration = ClientRegistrationData::new(metadata);
    if let Some(client_id) = client_id {
        registration.static_registrations = Some(HashMap::from([(issuer.clone(), ClientId::new(client_id.to_owned()))]));
    }
    registration
}

/// A failed login as `RequestError` with an error code of its own
fn login_error(message: String, errcode: &str) -> PyErr {
    RequestError::new_err((message, None::<u16>, Some(errcode.to_owned()), None::<u64>))
}

/// After an OAuth 2.0 login: save the session, unless the user approved it with another account than the bot's (error
/// code `wrong_account`), e.g. as they were logged in as themselves in the browser. The session is ended then
async fn finish_oauth_login(inner: &Inner, oauth: &OAuth, user_id: &str) -> PyResult<()> {
    let logged_in = inner.sdk.user_id().map(|user| user.to_string()).unwrap_or_default();
    if logged_in != user_id {
        if let Err(e) = oauth.logout().await {
            log::warn!(target: "smith_matrix::client", "Could not end the session of {logged_in}: {e}");
        }
        return Err(login_error(format!("The login was approved as {logged_in}, not as {user_id}"), "wrong_account"));
    }
    inner.save_session()
}

/// A failed login with the device authorization grant as `RequestError`, its Matrix error code `access_denied` or
/// `expired_token` (the OAuth 2.0 error codes) when the user denied the login or didn't approve it in time,
/// `client_refused` if the server doesn't accept the bot's client, `wrong_account` as in finish_oauth_login()
fn device_login_error(context: &str, err: &DeviceCodeLoginError) -> PyErr {
    let message = format!("{context}: {err}");
    let errcode = match err {
        DeviceCodeLoginError::AccessDenied => "access_denied",
        DeviceCodeLoginError::ExpiredToken => "expired_token",
        DeviceCodeLoginError::DeviceAuthorization(RequestTokenError::ServerResponse(response))
            if matches!(
                response.error(),
                BasicErrorResponseType::InvalidClient | BasicErrorResponseType::UnauthorizedClient
            ) =>
        {
            "client_refused"
        }
        // logging in again while the session of the bot's account is still loaded: the new one is another account's
        DeviceCodeLoginError::SessionLoad(e) if is_oauth_error(e, |e| matches!(e, OAuthError::SessionMismatch)) => "wrong_account",
        _ => return error(message),
    };
    login_error(message, errcode)
}

fn is_oauth_error(err: &matrix_sdk::Error, kind: impl Fn(&OAuthError) -> bool) -> bool {
    matches!(err, matrix_sdk::Error::OAuth(oauth) if kind(oauth))
}

/// A failed login with a browser as `RequestError`, with the error code `access_denied` when the user denied it
fn browser_login_error(context: &str, err: &matrix_sdk::Error) -> PyErr {
    if is_oauth_error(err, |e| matches!(e, OAuthError::AuthorizationCode(OAuthAuthorizationCodeError::Cancelled))) {
        return login_error(format!("{context}: {err}"), "access_denied");
    }
    sdk_error(context, err)
}

macro_rules! run {
    ($self:ident, $py:ident, |$inner:ident| $body:expr) => {{
        let $inner = $self.inner.clone();
        future_into_py($py, async move { $body })
    }};
}

#[pymethods]
impl Client {
    /// Open the client's store, restoring the session of the last run if there is one (see `logged_in`)
    ///
    /// `exclude_insecure_devices`: share room keys only with devices cross-signed by their owners (MSC4153). Events
    /// are decrypted from every device anyway, each comes with how the bot can trust its sender, see convert::verification().
    ///
    /// `login`: how the bot logs in, `password` (login()), `device_code` (start_device_login()) or `browser`
    /// (start_browser_login()). A saved session is only restored if it can go on with it: the SDK can't switch a client
    /// between passwords and OAuth 2.0, nor between OAuth 2.0 clients (see oauth_session_usable()). Its device is
    /// `previous_device_id` otherwise, to log in as again, keeping its keys.
    #[staticmethod]
    #[pyo3(signature = (homeserver, store_path, passphrase=None, exclude_insecure_devices=true, login="password".to_owned(), key_backup=true))]
    fn open(
        py: Python<'_>,
        homeserver: String,
        store_path: String,
        passphrase: Option<String>,
        exclude_insecure_devices: bool,
        login: String,
        key_backup: bool,
    ) -> PyResult<Bound<'_, PyAny>> {
        future_into_py(py, async move {
            let store = PathBuf::from(&store_path);
            std::fs::create_dir_all(&store).map_err(error)?;
            {
                use std::os::unix::fs::PermissionsExt;
                std::fs::set_permissions(&store, std::fs::Permissions::from_mode(0o700)).map_err(error)?;
            }
            let mut builder = SdkClient::builder()
                .homeserver_url(&homeserver)
                .sqlite_store(&store, passphrase.as_deref())
                // requests are retried a few times by the SDK, e.g. while the homeserver rate-limits them; sending, joining
                // and leaving are retried by the bot itself (core/rust_backend.py)
                .request_config(RequestConfig::new().retry_limit(3))
                // OAuth 2.0 logins get short-lived access tokens, refreshed by the SDK with the refresh token
                .handle_refresh_tokens()
                .with_encryption_settings(EncryptionSettings {
                    auto_enable_cross_signing: false,
                    auto_enable_backups: false,
                    // keys of events the bot can't decrypt, e.g. from before a lost store, are looked for in the backup
                    backup_download_strategy: BackupDownloadStrategy::AfterDecryptionFailure,
                    // the SDK resumes a backup from an earlier start by itself, also after matrix.key_backup was turned off
                    disable_backup_uploads: !key_backup,
                })
                .with_decryption_settings(DecryptionSettings {
                    sender_device_trust_requirement: TrustRequirement::Untrusted,
                });
            if exclude_insecure_devices {
                builder = builder.with_room_key_recipient_strategy(CollectStrategy::IdentityBasedStrategy);
            }
            let sdk = builder.build().await.map_err(error)?;
            let secrets = Arc::new(Secrets::new(passphrase.as_deref()).map_err(error)?);
            let saving_store = store.clone();
            let saving_secrets = secrets.clone();
            sdk.set_session_callbacks(
                // only needed when several processes share the store
                Box::new(|_| Err("reloading the session isn't supported".into())),
                // the refreshed tokens of an OAuth 2.0 login
                Box::new(move |client| save_session(&client, &saving_store, &saving_secrets)),
            )
            .map_err(error)?;
            let session_file = store.join(SESSION_FILE);
            let mut previous_device_id = None;
            if let Some(saved) = secrets.read(&session_file).map_err(error)? {
                let session = saved_session(&saved).map_err(error)?;
                let device_id = match &session {
                    AuthSession::OAuth(oauth_session) => Some(oauth_session.user.meta.device_id.to_string()),
                    AuthSession::Matrix(matrix_session) => Some(matrix_session.meta.device_id.to_string()),
                    _ => None,
                };
                let usable = match &session {
                    AuthSession::OAuth(oauth_session) => {
                        login != "password" && oauth_session_usable(&registered_clients(&store), oauth_session.client_id.as_str(), login == "browser")
                    }
                    _ => login == "password",
                };
                if usable {
                    sdk.restore_session(session).await.map_err(error)?;
                } else {
                    previous_device_id = device_id;
                }
            }
            let (reports, report_receiver) = unbounded_channel();
            Ok(Client {
                inner: Arc::new(Inner {
                    sdk,
                    store,
                    secrets,
                    http: reqwest::Client::new(),
                    reports,
                    report_receiver: Mutex::new(report_receiver),
                    device_login: Mutex::new(None),
                    browser_login: Mutex::new(None),
                    previous_device_id,
                }),
            })
        })
    }

    /// Whether the client has a session, restored or from login()
    #[getter]
    fn logged_in(&self) -> bool {
        self.inner.sdk.session_meta().is_some()
    }

    #[getter]
    fn user_id(&self) -> String {
        self.inner.sdk.user_id().map(|u| u.to_string()).unwrap_or_default()
    }

    #[getter]
    fn device_id(&self) -> String {
        self.inner.sdk.device_id().map(|d| d.to_string()).unwrap_or_default()
    }

    /// Log in with a password, as a new device or as `device_id` (e.g. after the access token was invalidated, keeping
    /// the device and its keys), and save the session
    #[pyo3(signature = (user_id, password, device_name, device_id=None))]
    fn login<'py>(&self, py: Python<'py>, user_id: String, password: String, device_name: String, device_id: Option<String>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let auth = inner.sdk.matrix_auth();
            let mut login = auth.login_username(&user_id, &password).initial_device_display_name(&device_name);
            if let Some(device_id) = device_id.as_deref() {
                login = login.device_id(device_id);
            }
            login.await.map_err(|e| sdk_error("Could not log in", &e))?;
            inner.save_session()?;
            Ok(())
        })
    }

    /// Whether the homeserver offers logging in with the device authorization grant (MSC4341): False if it has no
    /// OAuth 2.0 server, or its server doesn't support the grant
    fn device_login_supported<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            Ok(match inner.sdk.oauth().server_metadata().await {
                Ok(metadata) => metadata.device_authorization_endpoint.is_some(),
                Err(e) => {
                    log::info!(target: "smith_matrix::client", "No OAuth 2.0 server metadata: {e}");
                    false
                }
            })
        })
    }

    /// Start logging in with the device authorization grant (MSC4341), as a new device or as `device_id` (keeping the
    /// device and its keys): registers the bot as a client of the homeserver's OAuth 2.0 server if it isn't yet, and
    /// requests the codes. Returns {"verification_uri", "verification_uri_complete", "user_code", "expires_in" (seconds),
    /// "device_id"}: the user opens the URI, enters the code and approves, while finish_device_login() waits for it
    #[pyo3(signature = (device_name, device_id=None))]
    fn start_device_login<'py>(&self, py: Python<'py>, device_name: String, device_id: Option<String>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let oauth = inner.sdk.oauth();
            let metadata = oauth
                .server_metadata()
                .await
                .map_err(|e| error(format!("The homeserver has no OAuth 2.0 server to log in with: {e}")))?;
            let clients = registered_clients(&inner.store);
            let saved_client = clients.get(metadata.issuer.as_str()).and_then(|client| client.id_for(false));
            let registration = registration(client_metadata(&device_name, vec![OAuthGrantType::DeviceCode])?, &metadata.issuer, saved_client);
            let device_id = device_id.map(OwnedDeviceId::from);
            let login = match oauth.login_with_device_code(device_id, Some(registration), None).await {
                Ok(login) => login,
                Err(e) => {
                    // e.g. the OAuth 2.0 server was reset and doesn't know the client anymore: once the store is opened again,
                    // the bot registers again
                    if saved_client.is_some() {
                        save_client(&inner.store, metadata.issuer.as_str(), &RegisteredClient::Refused)?;
                    }
                    return Err(device_login_error("Could not start logging in", &e));
                }
            };
            if saved_client.is_none()
                && let Some(client_id) = oauth.client_id()
            {
                save_client(&inner.store, metadata.issuer.as_str(), &RegisteredClient::DeviceCode(client_id.to_string()))?;
            }
            let result = json!({
                "verification_uri": login.verification_uri().as_str(),
                "verification_uri_complete": login.verification_uri_complete().map(|uri| uri.as_str()),
                "user_code": login.user_code(),
                "expires_in": login.expires_in().as_secs(),
                "device_id": login.device_id().as_str(),
            });
            *inner.device_login.lock().await = Some(login);
            Ok(Json(result))
        })
    }

    /// Wait until the user approves the login started with start_device_login(), and save the session. Fails with the
    /// error code `access_denied` if the user denied it, `expired_token` if the codes expired first, `wrong_account` if
    /// it was approved by another user than `user_id`
    fn finish_device_login<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let login = inner.device_login.lock().await.take().ok_or_else(|| error("no login started"))?;
            login.finish().await.map_err(|e| device_login_error("Could not log in", &e))?;
            finish_oauth_login(&inner, &inner.sdk.oauth(), &user_id).await
        })
    }

    /// Whether the homeserver has an OAuth 2.0 server, which the login with a browser needs
    fn browser_login_supported<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            Ok(match inner.sdk.oauth().server_metadata().await {
                Ok(_) => true,
                Err(e) => {
                    log::info!(target: "smith_matrix::client", "No OAuth 2.0 server metadata: {e}");
                    false
                }
            })
        })
    }

    /// Start logging in with a browser (the OAuth 2.0 authorization code grant, MSC2964), as a new device or as
    /// `device_id` (keeping the device and its keys): registers the bot as a client of the homeserver's OAuth 2.0 server
    /// if it isn't yet, or not for this login. Fails with the error code `client_refused` if the server doesn't accept the
    /// client registered before: once the store is opened again, the bot registers again. Returns {"url", "state"}: the
    /// user opens the URL and approves, the server then redirects the browser to http://127.0.0.1:`port`/ with a query to
    /// hand to finish_browser_login(), if it has the state
    #[pyo3(signature = (user_id, device_name, port, device_id=None))]
    fn start_browser_login<'py>(
        &self,
        py: Python<'py>,
        user_id: String,
        device_name: String,
        port: u16,
        device_id: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let oauth = inner.sdk.oauth();
            let metadata = oauth
                .server_metadata()
                .await
                .map_err(|e| error(format!("The homeserver has no OAuth 2.0 server to log in with: {e}")))?;
            let registered_uri = url::Url::parse(REDIRECT_URI).map_err(error)?;
            let mut redirect_uri = registered_uri.clone();
            redirect_uri.set_port(Some(port)).map_err(|_| error("invalid redirect URI"))?;
            // also for device codes if the server has them, so the bot can change to them without logging in again
            let mut grants = vec![OAuthGrantType::AuthorizationCode {
                redirect_uris: vec![registered_uri],
            }];
            if metadata.device_authorization_endpoint.is_some() {
                grants.push(OAuthGrantType::DeviceCode);
            }
            let clients = registered_clients(&inner.store);
            let saved_client = clients.get(metadata.issuer.as_str()).and_then(|client| client.id_for(true));
            let registration = registration(client_metadata(&device_name, grants)?, &metadata.issuer, saved_client);
            let user_id = user(&user_id)?;
            let login = oauth
                .login(redirect_uri, device_id.map(OwnedDeviceId::from), Some(registration), None)
                .user_id_hint(&user_id)
                .build()
                .await
                .map_err(|e| error(format!("Could not start logging in: {e}")))?;
            if saved_client.is_some() {
                // a server which doesn't know the client anymore, e.g. as it was set up again, would only tell the browser
                let status = inner
                    .http
                    .get(login.url.clone())
                    .timeout(REQUEST_TIMEOUT)
                    .send()
                    .await
                    .map(|response| response.status().as_u16());
                if let Ok(status @ (400 | 401)) = status {
                    save_client(&inner.store, metadata.issuer.as_str(), &RegisteredClient::Refused)?;
                    return Err(login_error(
                        format!("The OAuth 2.0 server refused the bot's client ({status})"),
                        "client_refused",
                    ));
                }
            } else if let Some(client_id) = oauth.client_id() {
                save_client(&inner.store, metadata.issuer.as_str(), &RegisteredClient::Browser(client_id.to_string()))?;
            }
            let result = json!({"url": login.url.as_str(), "state": login.state.secret()});
            *inner.browser_login.lock().await = Some(login.state);
            Ok(Json(result))
        })
    }

    /// Finish the login started with start_browser_login() with the query of the address the browser was redirected to, and
    /// save the session. Fails with the error code `access_denied` if the user denied it, `wrong_account` if it was
    /// approved by another user than `user_id`
    fn finish_browser_login<'py>(&self, py: Python<'py>, user_id: String, query: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            drop(inner.browser_login.lock().await.take().ok_or_else(|| error("no login started"))?);
            let oauth = inner.sdk.oauth();
            if let Err(e) = oauth.finish_login(UrlOrQuery::Query(query)).await {
                // logging in again while the session of the bot's account is still loaded: the new one is another account's
                if is_oauth_error(&e, |e| matches!(e, OAuthError::SessionMismatch)) {
                    let _ = oauth.logout().await;
                    return Err(login_error(format!("The login wasn't approved as {user_id}"), "wrong_account"));
                }
                return Err(browser_login_error("Could not log in", &e));
            }
            finish_oauth_login(&inner, &oauth, &user_id).await
        })
    }

    /// Give up the login started with start_browser_login(), e.g. as nobody approved it in time
    fn abort_browser_login<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            if let Some(state) = inner.browser_login.lock().await.take() {
                inner.sdk.oauth().abort_login(&state).await;
            }
            Ok(())
        })
    }

    /// The device of a saved session which open() didn't restore, see there
    #[getter]
    fn previous_device_id(&self) -> Option<String> {
        self.inner.previous_device_id.clone()
    }

    /// Whether the session is an OAuth 2.0 login (see start_device_login()), not a password login
    #[getter]
    fn oauth_session(&self) -> bool {
        matches!(self.inner.sdk.session(), Some(AuthSession::OAuth(_)))
    }

    /// Upload the bot's device keys again if the homeserver doesn't have them anymore, and sign the device with the
    /// bot's self-signing key: logging out a session deletes its device with its keys, which the SDK doesn't notice when
    /// logging in again as the same device. Returns whether they were missing
    fn restore_device_keys<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let user_id = inner.sdk.user_id().ok_or_else(|| error("not logged in"))?.to_string();
            let device_id = inner.sdk.device_id().ok_or_else(|| error("not logged in"))?.to_string();
            let query = json!({"device_keys": {&user_id: [&device_id]}});
            let keys = inner.request(Method::POST, "/_matrix/client/v3/keys/query", Some(query)).await?;
            if keys["device_keys"][&user_id].get(&device_id).is_some() {
                return Ok(false);
            }
            let encryption = inner.sdk.encryption();
            let device = encryption
                .get_own_device()
                .await
                .map_err(error)?
                .ok_or_else(|| error("the bot's device isn't known yet"))?;
            let device_keys = serde_json::to_value(device.as_device_keys()).map_err(error)?;
            inner
                .request(Method::POST, "/_matrix/client/v3/keys/upload", Some(json!({"device_keys": device_keys})))
                .await?;
            if encryption.cross_signing_status().await.is_some_and(|status| status.has_self_signing) {
                device.verify().await.map_err(|e| error(format!("Could not sign the bot's device: {e}")))?;
            }
            Ok(true)
        })
    }

    /// Rename one of the account's devices, e.g. the bot's own after logging in
    fn set_device_name<'py>(&self, py: Python<'py>, device_id: String, name: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/devices/{}", encode(&device_id));
            inner.request(Method::PUT, &path, Some(json!({"display_name": name}))).await?;
            Ok(())
        })
    }

    /// One sync, waiting up to timeout_ms for something new. Returns
    /// `{"events": [{"room_id", "event", "verification", "utd_reason"}], "invites": [{"room_id", "events"}],
    /// "rooms": {room id: snapshot}, "left": [room id]}` with the joined rooms that changed
    ///
    /// `since`: continue from this token instead of the client's last one, e.g. matrix-nio's, with `full_state` to get
    /// the rooms' complete state the client doesn't have yet
    #[pyo3(signature = (timeout_ms, since=None, full_state=false))]
    fn sync<'py>(&self, py: Python<'py>, timeout_ms: u64, since: Option<String>, full_state: bool) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let mut settings = SyncSettings::default().timeout(Duration::from_millis(timeout_ms)).full_state(full_state);
            if let Some(token) = since {
                settings = settings.token(token);
            }
            let response = inner.sdk.sync_once(settings).await.map_err(|e| sdk_error("Sync failed", &e))?;
            let mut events = Vec::new();
            let mut rooms = serde_json::Map::new();
            for (room_id, update) in &response.rooms.joined {
                for event in &update.timeline.events {
                    let mut value = timeline_event(event);
                    value["room_id"] = json!(room_id.to_string());
                    events.push(value);
                }
                if let Some(room) = inner.sdk.get_room(room_id) {
                    rooms.insert(room_id.to_string(), snapshot(&room).await);
                }
            }
            let invites: Vec<Value> = response
                .rooms
                .invited
                .iter()
                .map(|(room_id, update)| {
                    let state: Vec<Value> = update
                        .invite_state
                        .events
                        .iter()
                        .filter_map(|e| serde_json::from_str(e.json().get()).ok())
                        .collect();
                    json!({"room_id": room_id.to_string(), "events": state})
                })
                .collect();
            let left: Vec<String> = response.rooms.left.keys().map(|id| id.to_string()).collect();
            Ok(Json(json!({"events": events, "invites": invites, "rooms": rooms, "left": left})))
        })
    }

    /// The joined rooms as the bot knows them from its store, by room id, e.g. on start before the first sync
    fn room_snapshots<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let mut rooms = serde_json::Map::new();
            for room in inner.sdk.joined_rooms() {
                rooms.insert(room.room_id().to_string(), snapshot(&room).await);
            }
            Ok(Json(Value::Object(rooms)))
        })
    }

    /// The power level of a user, None for the infinite level of the creators of version 12 rooms
    fn power_level<'py>(&self, py: Python<'py>, room_id: String, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let room = room_of(&inner.sdk, &room_id)?;
            let level = room
                .get_user_power_level(&user(&user_id)?)
                .await
                .map_err(|e| sdk_error(&format!("Could not get the power level of {user_id} in {room_id}"), &e))?;
            Ok(match level {
                UserPowerLevel::Int(level) => Some(i64::from(level)),
                _ => None,
            })
        })
    }

    /// Send an event, encrypted in encrypted rooms, without retries: the bot retries rate-limited events itself
    fn send<'py>(&self, py: Python<'py>, room_id: String, event_type: String, content: String, transaction_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let room = room_of(&inner.sdk, &room_id)?;
            let content: Value = serde_json::from_str(&content).map_err(error)?;
            let transaction_id = OwnedTransactionId::from(transaction_id);
            let send = |content: Value| {
                room.send_raw(&event_type, content)
                    .with_transaction_id(&transaction_id)
                    .with_request_config(RequestConfig::new().disable_retry())
                    .into_future()
            };
            let mut result = send(content.clone()).await;
            // the SDK refuses to send to a room while the identity of a member the bot had verified has changed
            let changed = result.as_ref().err().map(changed_identities).unwrap_or_default();
            if !changed.is_empty() {
                for user_id in &changed {
                    inner.withdraw_verification(user_id).await?;
                }
                result = send(content).await;
            }
            let response = result.map_err(|e| sdk_error(&format!("Could not send {event_type} to {room_id}"), &e))?;
            Ok(response.response.event_id.to_string())
        })
    }

    /// Forget that the bot has verified a user whose identity changed since: their new one is one the bot hasn't verified.
    /// Without it, the SDK refuses to send to encrypted rooms with them. Reported as `identity_changed`
    fn withdraw_verification<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| inner.withdraw_verification(&user(&user_id)?).await)
    }

    /// The content of a file with a secret, None if it doesn't exist, see secrets.rs
    fn read_secret(&self, path: PathBuf) -> PyResult<Option<String>> {
        self.inner.secrets.read(&path).map_err(error)
    }

    /// Write a file with a secret, encrypted if the store has a passphrase
    fn write_secret(&self, path: PathBuf, text: &str) -> PyResult<()> {
        self.inner.secrets.write(&path, text).map_err(error)
    }

    /// Send an event without encrypting it, also to an encrypted room, e.g. a notice for a device that can't read the
    /// bot's encrypted messages
    fn send_unencrypted<'py>(
        &self,
        py: Python<'py>,
        room_id: String,
        event_type: String,
        content: String,
        transaction_id: String,
    ) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let content: Value = serde_json::from_str(&content).map_err(error)?;
            let path = format!(
                "/_matrix/client/v3/rooms/{}/send/{}/{}",
                encode(&room_id),
                encode(&event_type),
                encode(&transaction_id)
            );
            let response = inner.request(Method::PUT, &path, Some(content)).await?;
            Ok(response.get("event_id").and_then(Value::as_str).unwrap_or_default().to_owned())
        })
    }

    /// Redact an event, without retries
    fn redact<'py>(&self, py: Python<'py>, room_id: String, event_id: String, reason: String, transaction_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!(
                "/_matrix/client/v3/rooms/{}/redact/{}/{}",
                encode(&room_id),
                encode(&event_id),
                encode(&transaction_id)
            );
            let body = if reason.is_empty() { json!({}) } else { json!({"reason": reason}) };
            inner.request(Method::PUT, &path, Some(body)).await?;
            Ok(())
        })
    }

    fn typing<'py>(&self, py: Python<'py>, room_id: String, typing: bool, timeout_ms: u64) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let user_id = inner.sdk.user_id().map(|u| u.to_string()).unwrap_or_default();
            let path = format!("/_matrix/client/v3/rooms/{}/typing/{}", encode(&room_id), encode(&user_id));
            let body = if typing {
                json!({"typing": true, "timeout": timeout_ms})
            } else {
                json!({"typing": false})
            };
            inner.request(Method::PUT, &path, Some(body)).await?;
            Ok(())
        })
    }

    /// Upload a file: (its mxc:// address, the keys to decrypt it as the `file` of an event if it's encrypted)
    fn upload<'py>(&self, py: Python<'py>, data: Vec<u8>, content_type: String, encrypt: bool) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            if encrypt {
                let file = inner
                    .sdk
                    .upload_encrypted_file(&mut Cursor::new(data))
                    .await
                    .map_err(|e| sdk_error("Could not upload the file", &e))?;
                let keys = serde_json::to_value(&file).map_err(error)?;
                return Ok((file.url.to_string(), Json(keys)));
            }
            let mime: mime::Mime = content_type.parse().map_err(error)?;
            let response = inner
                .sdk
                .media()
                .upload(&mime, data, None)
                .await
                .map_err(|e| sdk_error("Could not upload the file", &e))?;
            Ok((response.content_uri.to_string(), Json(Value::Null)))
        })
    }

    /// Request a room's members from the homeserver, so the bot knows them and their devices before posting
    fn sync_members<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let room = room_of(&inner.sdk, &room_id)?;
            room.sync_members()
                .await
                .map_err(|e| sdk_error(&format!("Could not get the members of {room_id}"), &e))?;
            Ok(())
        })
    }

    /// An event of a room: decrypted ({"event", "verification", "utd_reason"}, see sync()), or as received ({"event"})
    fn get_event<'py>(&self, py: Python<'py>, room_id: String, event_id: String, decrypt: bool) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let known = RoomId::parse(&room_id).ok().and_then(|id| inner.sdk.get_room(&id));
            if let (true, Some(room)) = (decrypt, known) {
                let id = matrix_sdk::ruma::EventId::parse(&event_id).map_err(error)?;
                let event = room
                    .event(&id, None)
                    .await
                    .map_err(|e| sdk_error(&format!("Could not get {event_id} in {room_id}"), &e))?;
                return Ok(Json(timeline_event(&event)));
            }
            let path = format!("/_matrix/client/v3/rooms/{}/event/{}", encode(&room_id), encode(&event_id));
            let event = inner.request(Method::GET, &path, None).await?;
            Ok(Json(json!({"event": event, "verification": null, "utd_reason": null})))
        })
    }

    /// One page of the edits of a message, newest first: (events as in sync(), the token of the next page or None)
    #[pyo3(signature = (room_id, event_id, from_token=None))]
    fn replacements<'py>(&self, py: Python<'py>, room_id: String, event_id: String, from_token: Option<String>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let room = room_of(&inner.sdk, &room_id)?;
            let id = matrix_sdk::ruma::EventId::parse(&event_id).map_err(error)?;
            let options = RelationsOptions {
                from: from_token,
                dir: Direction::Backward,
                include_relations: IncludeRelations::RelationsOfType(RelationType::Replacement),
                ..Default::default()
            };
            let relations = room
                .relations(id, options)
                .await
                .map_err(|e| sdk_error(&format!("Could not get the edits of {event_id} in {room_id}"), &e))?;
            let events: Vec<Value> = relations.chunk.iter().map(timeline_event).collect();
            Ok((Json(Value::Array(events)), relations.next_batch_token))
        })
    }

    /// The current state events of a room, requested from the homeserver
    fn room_state<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/rooms/{}/state", encode(&room_id));
            Ok(Json(inner.request(Method::GET, &path, None).await?))
        })
    }

    /// The joined members of a room, requested from the homeserver: {user id: {"display_name", "avatar_url"}}
    fn joined_members<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/rooms/{}/joined_members", encode(&room_id));
            let response = inner.request(Method::GET, &path, None).await?;
            Ok(Json(response.get("joined").cloned().unwrap_or_else(|| json!({}))))
        })
    }

    /// A user's global profile: {"displayname", "avatar_url"}, those that are text. Nothing else of it, as the homeserver passes
    /// on whatever another one answers
    fn profile<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/profile/{}", encode(&user_id));
            let response = inner.request_limited(Method::GET, &path, None, MAX_PROFILE_BYTES).await?;
            let known: serde_json::Map<String, Value> = ["displayname", "avatar_url"]
                .into_iter()
                .filter_map(|field| {
                    response
                        .get(field)
                        .filter(|value| value.is_string())
                        .map(|value| (field.to_owned(), value.clone()))
                })
                .collect();
            Ok(Json(Value::Object(known)))
        })
    }

    /// The room id of a room address, None if there's no such room or the answer is too large
    fn resolve_alias<'py>(&self, py: Python<'py>, alias: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/directory/room/{}", encode(&alias));
            Ok(match inner.request_limited(Method::GET, &path, None, MAX_ROOM_ANSWER_BYTES).await {
                Ok(response) => response.get("room_id").and_then(Value::as_str).map(str::to_owned),
                Err(_) => None,
            })
        })
    }

    /// The number of joined members of a room from its summary, None if the homeserver couldn't tell
    fn joined_member_count<'py>(&self, py: Python<'py>, room_id: String, via: Option<String>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let query = via.map(|server| format!("?via={}", encode(&server))).unwrap_or_default();
            for endpoint in SUMMARY_ENDPOINTS {
                let path = format!("{endpoint}{}{query}", encode(&room_id));
                match inner.request_limited(Method::GET, &path, None, MAX_ROOM_ANSWER_BYTES).await {
                    Ok(summary) => return Ok(summary.get("num_joined_members").and_then(Value::as_i64)),
                    Err(e) => log::info!(target: "smith_matrix::client", "Room summary of {room_id} from {endpoint} failed: {e}"),
                }
            }
            Ok(None)
        })
    }

    /// Join a room by its id or address, asking `via` about it if the bot's homeserver doesn't know it
    #[pyo3(signature = (room, via=Vec::new()))]
    fn join<'py>(&self, py: Python<'py>, room: String, via: Vec<String>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let id = OwnedRoomOrAliasId::try_from(room.as_str()).map_err(error)?;
            let servers: Vec<OwnedServerName> = via.iter().filter_map(|s| OwnedServerName::try_from(s.as_str()).ok()).collect();
            inner
                .sdk
                .join_room_by_id_or_alias(&id, &servers)
                .await
                .map_err(|e| sdk_error(&format!("Could not join {room}"), &e))?;
            Ok(())
        })
    }

    /// Leave a room or reject an invite, without retries
    fn leave<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/rooms/{}/leave", encode(&room_id));
            inner.request(Method::POST, &path, Some(json!({}))).await?;
            Ok(())
        })
    }

    /// Forget a room the bot has left
    fn forget<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/rooms/{}/forget", encode(&room_id));
            inner.request(Method::POST, &path, Some(json!({}))).await?;
            if let Some(room) = RoomId::parse(&room_id).ok().and_then(|id| inner.sdk.get_room(&id)) {
                // the room's data in the store; fails if the bot hasn't noticed that it left yet
                let _ = room.forget().await;
            }
            Ok(())
        })
    }

    /// Query a user's devices and identity, e.g. before joining their direct chat: the SDK ignores verification
    /// requests from devices it doesn't know yet
    fn query_keys<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            inner
                .sdk
                .encryption()
                .request_user_identity(&user(&user_id)?)
                .await
                .map_err(|e| error(format!("Could not query the keys of {user_id}: {e}")))?;
            Ok(())
        })
    }

    // the bot's encryption

    /// The bot's cross-signing and backup: which private keys it has, whether its identity is on the server, whether
    /// its device is cross-signed, the state of recovery and backup
    fn encryption_status<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let encryption = inner.sdk.encryption();
            encryption.wait_for_e2ee_initialization_tasks().await;
            let status = encryption.cross_signing_status().await;
            let own_user = inner.sdk.user_id().ok_or_else(|| error("not logged in"))?.to_owned();
            let identity = encryption
                .request_user_identity(&own_user)
                .await
                .map_err(|e| error(format!("Could not query the bot's cross-signing keys: {e}")))?;
            let device = encryption.get_own_device().await.map_err(error)?;
            let backup_on_server = encryption.backups().fetch_exists_on_server().await.ok();
            Ok(Json(json!({
                "has_master": status.as_ref().is_some_and(|s| s.has_master),
                "has_self_signing": status.as_ref().is_some_and(|s| s.has_self_signing),
                "has_user_signing": status.as_ref().is_some_and(|s| s.has_user_signing),
                "identity_on_server": identity.is_some(),
                "master_key": identity.as_ref().and_then(|i| i.master_key().get_first_key().map(|k| k.to_base64())),
                "device_cross_signed": device.as_ref().is_some_and(|d| d.is_cross_signed_by_owner()),
                "recovery": format!("{:?}", encryption.recovery().state()),
                "backups": format!("{:?}", encryption.backups().state()),
                "backup_on_server": backup_on_server,
            })))
        })
    }

    /// Create new cross-signing keys, replacing those on the server, authenticating with the password.
    ///
    /// Without a password (an OAuth 2.0 login), the homeserver accepts new keys if the account has none yet, or if the
    /// user approved replacing them in their account settings (MSC4312). Returns None once the keys are uploaded, else
    /// the URL where the user approves it ("" if the homeserver didn't name one), to try again after approving.
    #[pyo3(signature = (password=None))]
    fn bootstrap_cross_signing<'py>(&self, py: Python<'py>, password: Option<String>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let encryption = inner.sdk.encryption();
            let Some(password) = password else {
                return match encryption.bootstrap_cross_signing(None).await {
                    Ok(()) => Ok(None),
                    Err(e) => match e.as_uiaa_response() {
                        Some(response) => Ok(Some(approval_url(response).unwrap_or_default())),
                        None => Err(sdk_error("Could not create cross-signing keys", &e)),
                    },
                };
            };
            inner
                .with_password(&password, |auth| {
                    let encryption = encryption.clone();
                    async move { encryption.bootstrap_cross_signing(auth).await }
                })
                .await
                .map_err(|e| sdk_error("Could not create cross-signing keys", &e))?;
            Ok(None::<String>)
        })
    }

    /// Import the private cross-signing keys (unpadded base64 seeds, as in the bot's cross_signing.json on matrix-nio)
    /// and sign the bot's device with them
    fn import_cross_signing<'py>(&self, py: Python<'py>, master: String, self_signing: String, user_signing: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let bundle = SecretsBundle {
                cross_signing: CrossSigningSecrets {
                    master_key: master,
                    self_signing_key: self_signing,
                    user_signing_key: user_signing,
                },
                backup: None,
            };
            let encryption = inner.sdk.encryption();
            encryption
                .import_secrets_bundle(&bundle)
                .await
                .map_err(|e| error(format!("Could not import the cross-signing keys: {e}")))?;
            sign_own_device(&inner.sdk).await
        })
    }

    /// Sign the bot's device with its self-signing key, if it isn't yet
    fn sign_own_device<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| sign_own_device(&inner.sdk).await)
    }

    /// Set up secret storage and key backup, returning the new recovery key
    fn enable_recovery<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let key = inner
                .sdk
                .encryption()
                .recovery()
                .enable()
                .await
                .map_err(|e| error(format!("Could not set up secret storage and key backup: {e}")))?;
            Ok(key)
        })
    }

    /// Replace secret storage and the key backup with new ones the bot can read, returning the new recovery key
    fn reset_recovery<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let encryption = inner.sdk.encryption();
            // the backups on the server, also those the bot never had the key of, e.g. with a new store: the SDK's
            // Recovery::disable() only deletes a backup the bot has enabled. Enabling recovery then replaces the default
            // key of secret storage
            encryption
                .backups()
                .disable_and_delete()
                .await
                .map_err(|e| error(format!("Could not remove the key backup: {e}")))?;
            let recovery = encryption.recovery();
            let key = recovery
                .enable()
                .await
                .map_err(|e| error(format!("Could not set up secret storage and key backup: {e}")))?;
            Ok(key)
        })
    }

    /// Get the cross-signing keys and the backup key from secret storage with the recovery key, turning the backup on
    fn recover<'py>(&self, py: Python<'py>, recovery_key: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let encryption = inner.sdk.encryption();
            encryption
                .recovery()
                .recover(&recovery_key)
                .await
                .map_err(|e| error(format!("Could not recover the bot's keys with the recovery key: {e}")))?;
            encryption.wait_for_e2ee_initialization_tasks().await;
            Ok(())
        })
    }

    /// Import room keys from a key export file: (imported, total)
    fn import_room_keys<'py>(&self, py: Python<'py>, path: String, passphrase: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let result = inner
                .sdk
                .encryption()
                .import_room_keys(PathBuf::from(path), &passphrase)
                .await
                .map_err(|e| error(format!("Could not import the room keys: {e}")))?;
            Ok((result.imported_count, result.total_count))
        })
    }

    /// The account's sessions: [{"device_id", "display_name", "last_seen_ts"}]
    fn devices<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let response = inner.request(Method::GET, "/_matrix/client/v3/devices", None).await?;
            Ok(Json(response.get("devices").cloned().unwrap_or_else(|| json!([]))))
        })
    }

    /// Log out another session of the account, authenticating with the password
    fn delete_device<'py>(&self, py: Python<'py>, device_id: String, password: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let devices = vec![matrix_sdk::ruma::OwnedDeviceId::from(device_id.as_str())];
            let sdk = inner.sdk.clone();
            let result = match sdk.delete_devices(&devices, None).await {
                Err(e) => match e.as_uiaa_response() {
                    Some(response) => {
                        let user_id = sdk.user_id().map(|u| u.to_string()).unwrap_or_default();
                        let mut auth = uiaa::Password::new(uiaa::UserIdentifier::Matrix(uiaa::MatrixUserIdentifier::new(user_id)), password);
                        auth.session = response.session.clone();
                        sdk.delete_devices(&devices, Some(uiaa::AuthData::Password(auth))).await.map(|_| ())
                    }
                    None => Err(e),
                },
                Ok(_) => Ok(()),
            };
            result.map_err(|e| http_error(&format!("Could not log out the session {device_id}"), &e))
        })
    }

    // verification

    /// Answer verification requests in direct chats with emoji and refuse others, reporting each step through
    /// next_report(), see src/verification.rs
    fn start_verification(&self) {
        verification::register(self.inner.clone());
    }

    /// The next report of a verification: {"kind", "room_id", "user_id", ...}
    fn next_report<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let report = inner.report_receiver.lock().await.recv().await;
            Ok(Json(report.unwrap_or(Value::Null)))
        })
    }
}

/// Where the user approves replacing the cross-signing keys, from the homeserver's user-interactive authentication
/// (MSC4312: the stage `m.oauth`, before `org.matrix.cross_signing_reset`)
fn approval_url(response: &uiaa::UiaaInfo) -> Option<String> {
    let params: Value = serde_json::from_str(response.params.as_ref()?.get()).ok()?;
    ["m.oauth", "org.matrix.cross_signing_reset"]
        .iter()
        .find_map(|stage| params.get(stage)?.get("url")?.as_str().map(str::to_owned))
}

async fn sign_own_device(sdk: &SdkClient) -> PyResult<()> {
    let device = sdk
        .encryption()
        .get_own_device()
        .await
        .map_err(error)?
        .ok_or_else(|| error("the bot's device isn't known yet"))?;
    if !device.is_cross_signed_by_owner() {
        device.verify().await.map_err(|e| error(format!("Could not sign the bot's device: {e}")))?;
    }
    Ok(())
}
