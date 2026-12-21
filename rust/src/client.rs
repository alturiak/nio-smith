//! The bot's client: login, sync, rooms, sending and reading, membership and the bot's encryption.

use std::{io::Cursor, path::PathBuf, sync::Arc, time::Duration};

use matrix_sdk::{
    Client as SdkClient, RoomMemberships,
    authentication::matrix::MatrixSession,
    config::{RequestConfig, SyncSettings},
    encryption::{BackupDownloadStrategy, EncryptionSettings},
    room::{IncludeRelations, RelationsOptions, Room},
    ruma::{
        OwnedRoomOrAliasId, OwnedServerName, OwnedTransactionId, RoomId, UserId,
        api::{Direction, client::uiaa},
        events::{relation::RelationType, room::power_levels::UserPowerLevel},
    },
};
use matrix_sdk_base::crypto::{
    CollectStrategy, DecryptionSettings, TrustRequirement,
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
    verification,
};

/// the session of the client (access token, device), next to the SDK's store
const SESSION_FILE: &str = "session.json";
/// timeout of requests made without the SDK
const REQUEST_TIMEOUT: Duration = Duration::from_secs(60);
/// the endpoints of room summaries: the specification's (v1.15) and the one servers have offered before
const SUMMARY_ENDPOINTS: [&str; 2] = ["/_matrix/client/v1/room_summary/", "/_matrix/client/unstable/im.nheko.summary/summary/"];

pub struct Inner {
    pub sdk: SdkClient,
    store: PathBuf,
    http: reqwest::Client,
    pub reports: UnboundedSender<Value>,
    report_receiver: Mutex<UnboundedReceiver<Value>>,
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
fn shown_name(member: &matrix_sdk::room::RoomMember) -> String {
    match member.display_name() {
        Some(name) if member.name_ambiguous() => format!("{name} ({})", member.user_id()),
        Some(name) => name.to_owned(),
        None => member.user_id().to_string(),
    }
}

/// A joined room as the bot knows it from its store, see core.backend.RoomInfo
async fn snapshot(room: &Room) -> Value {
    let members = room.members_no_sync(RoomMemberships::JOIN | RoomMemberships::INVITE).await.unwrap_or_default();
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
    /// A request the SDK has no method for, with the bot's access token, without retries
    async fn request(&self, method: Method, path: &str, body: Option<Value>) -> PyResult<Value> {
        let token = self.sdk.access_token().ok_or_else(|| error("not logged in"))?;
        let url = format!("{}{}", self.sdk.homeserver().as_str().trim_end_matches('/'), path);
        let mut request = self.http.request(method.clone(), &url).bearer_auth(token).timeout(REQUEST_TIMEOUT);
        if let Some(body) = body {
            request = request.header("Content-Type", "application/json").body(body.to_string());
        }
        let context = format!("{method} {path}");
        let response = request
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
        let text = response
            .text()
            .await
            .map_err(|e| ConnectionError::new_err((format!("{context}: {e}"), Some(status), None::<String>, None::<u64>)))?;
        let value: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
        if status >= 400 {
            let errcode = value.get("errcode").and_then(Value::as_str).map(str::to_owned);
            let retry = retry_header.or_else(|| value.get("retry_after_ms").and_then(Value::as_u64));
            let detail = value.get("error").and_then(Value::as_str).unwrap_or(text.as_str());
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
        let session = self.sdk.matrix_auth().session().ok_or_else(|| error("no session after login"))?;
        let path = self.store.join(SESSION_FILE);
        let text = serde_json::to_string(&session).map_err(error)?;
        write_private(&path, &text)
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

/// Write a file only the bot's user may read, e.g. with an access token
fn write_private(path: &std::path::Path, text: &str) -> PyResult<()> {
    use std::{io::Write, os::unix::fs::OpenOptionsExt};
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(path)
        .map_err(error)?;
    file.write_all(text.as_bytes()).map_err(error)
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
    #[staticmethod]
    #[pyo3(signature = (homeserver, store_path, passphrase=None, exclude_insecure_devices=true))]
    fn open(py: Python<'_>, homeserver: String, store_path: String, passphrase: Option<String>, exclude_insecure_devices: bool) -> PyResult<Bound<'_, PyAny>> {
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
                .with_encryption_settings(EncryptionSettings {
                    auto_enable_cross_signing: false,
                    auto_enable_backups: false,
                    // keys of events the bot can't decrypt, e.g. from before a lost store, are looked for in the backup
                    backup_download_strategy: BackupDownloadStrategy::AfterDecryptionFailure,
                })
                .with_decryption_settings(DecryptionSettings {
                    sender_device_trust_requirement: TrustRequirement::Untrusted,
                });
            if exclude_insecure_devices {
                builder = builder.with_room_key_recipient_strategy(CollectStrategy::IdentityBasedStrategy);
            }
            let sdk = builder.build().await.map_err(error)?;
            let session_file = store.join(SESSION_FILE);
            if let Ok(saved) = std::fs::read_to_string(&session_file) {
                let session: MatrixSession = serde_json::from_str(&saved).map_err(error)?;
                sdk.restore_session(session).await.map_err(error)?;
            }
            let (reports, report_receiver) = unbounded_channel();
            Ok(Client {
                inner: Arc::new(Inner {
                    sdk,
                    store,
                    http: reqwest::Client::new(),
                    reports,
                    report_receiver: Mutex::new(report_receiver),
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
            let response = room
                .send_raw(&event_type, content)
                .with_transaction_id(&OwnedTransactionId::from(transaction_id))
                .with_request_config(RequestConfig::new().disable_retry())
                .await
                .map_err(|e| sdk_error(&format!("Could not send {event_type} to {room_id}"), &e))?;
            Ok(response.response.event_id.to_string())
        })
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

    /// A user's global profile: {"displayname", "avatar_url"}
    fn profile<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/profile/{}", encode(&user_id));
            Ok(Json(inner.request(Method::GET, &path, None).await?))
        })
    }

    /// The room id of a room address, None if there's no such room
    fn resolve_alias<'py>(&self, py: Python<'py>, alias: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let path = format!("/_matrix/client/v3/directory/room/{}", encode(&alias));
            Ok(match inner.request(Method::GET, &path, None).await {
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
                match inner.request(Method::GET, &format!("{endpoint}{}{query}", encode(&room_id)), None).await {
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

    /// Create new cross-signing keys, replacing those on the server, authenticating with the password
    fn bootstrap_cross_signing<'py>(&self, py: Python<'py>, password: String) -> PyResult<Bound<'py, PyAny>> {
        run!(self, py, |inner| {
            let encryption = inner.sdk.encryption();
            inner
                .with_password(&password, |auth| {
                    let encryption = encryption.clone();
                    async move { encryption.bootstrap_cross_signing(auth).await }
                })
                .await
                .map_err(|e| sdk_error("Could not create cross-signing keys", &e))?;
            Ok(())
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
