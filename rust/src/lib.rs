//! Spike of the Matrix layer on matrix-sdk (docs/RUST_REWRITE.md, phase 1): just enough to check the go/no-go items
//! from Python. Values cross the boundary as JSON strings, the real module will offer proper Python classes.

// matrix-sdk's futures are deeply nested
#![recursion_limit = "256"]

use std::{path::PathBuf, sync::Arc, time::Duration};

use futures_util::StreamExt;
use matrix_sdk::{
    Client as SdkClient, LoopCtrl, RoomMemberships,
    authentication::matrix::MatrixSession,
    config::SyncSettings,
    deserialized_responses::{TimelineEvent, TimelineEventKind},
    encryption::verification::{SasState, Verification, VerificationRequest, VerificationRequestState},
    room::Room,
    ruma::{
        OwnedRoomOrAliasId, OwnedServerName, RoomId, RoomVersionId, UserId,
        api::client::{
            room::{Visibility, create_room::v3::Request as CreateRoomRequest},
            uiaa,
        },
        events::{
            InitialStateEvent,
            room::{
                encryption::RoomEncryptionEventContent,
                message::{MessageType, OriginalSyncRoomMessageEvent},
                power_levels::UserPowerLevel,
            },
        },
    },
};
use matrix_sdk_base::crypto::{
    CollectStrategy, DecryptionSettings, TrustRequirement,
    types::{CrossSigningSecrets, SecretsBundle},
};
use pyo3::{exceptions::PyRuntimeError, prelude::*};
use pyo3_async_runtimes::tokio::future_into_py;
use serde_json::{Value, json};
use tokio::sync::{
    Mutex,
    mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel},
};

type Event = (String, String, String);

fn err(e: impl std::fmt::Display) -> PyErr {
    PyRuntimeError::new_err(e.to_string())
}

#[pyclass]
struct Client {
    client: SdkClient,
    password: String,
    sender: UnboundedSender<Event>,
    receiver: Arc<Mutex<UnboundedReceiver<Event>>>,
}

#[pymethods]
impl Client {
    /// Log in, or restore the session saved in `<store_path>/session.json`.
    /// `exclude_insecure_devices`: share room keys only with cross-signed devices, and don't decrypt events from others.
    /// `decrypt_untrusted`: decrypt events from every device anyway, leaving the decision to the caller, who gets the
    /// sender's verification state with each event (`_verification_state`).
    #[staticmethod]
    #[pyo3(signature = (homeserver, user_id, password, store_path, device_name, exclude_insecure_devices=true, decrypt_untrusted=false))]
    fn login<'py>(
        py: Python<'py>,
        homeserver: String,
        user_id: String,
        password: String,
        store_path: String,
        device_name: String,
        exclude_insecure_devices: bool,
        decrypt_untrusted: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        future_into_py(py, async move {
            let store = PathBuf::from(&store_path);
            std::fs::create_dir_all(&store).map_err(err)?;
            let mut builder = SdkClient::builder().homeserver_url(&homeserver).sqlite_store(&store, None);
            if exclude_insecure_devices {
                builder = builder.with_room_key_recipient_strategy(CollectStrategy::IdentityBasedStrategy);
            }
            let requirement = if exclude_insecure_devices && !decrypt_untrusted {
                TrustRequirement::CrossSigned
            } else {
                TrustRequirement::Untrusted
            };
            builder = builder.with_decryption_settings(DecryptionSettings {
                sender_device_trust_requirement: requirement,
            });
            let client = builder.build().await.map_err(err)?;
            let session_file = store.join("session.json");
            if let Ok(saved) = std::fs::read_to_string(&session_file) {
                let session: MatrixSession = serde_json::from_str(&saved).map_err(err)?;
                client.restore_session(session).await.map_err(err)?;
            } else {
                client
                    .matrix_auth()
                    .login_username(&user_id, &password)
                    .initial_device_display_name(&device_name)
                    .await
                    .map_err(err)?;
                let session = client.matrix_auth().session().ok_or_else(|| err("no session after login"))?;
                std::fs::write(&session_file, serde_json::to_string(&session).map_err(err)?).map_err(err)?;
            }
            let (sender, receiver) = unbounded_channel();
            Ok(Client {
                client,
                password,
                sender,
                receiver: Arc::new(Mutex::new(receiver)),
            })
        })
    }

    #[getter]
    fn user_id(&self) -> String {
        self.client.user_id().map(|u| u.to_string()).unwrap_or_default()
    }

    #[getter]
    fn device_id(&self) -> String {
        self.client.device_id().map(|d| d.to_string()).unwrap_or_default()
    }

    /// One sync, without handing events to Python, e.g. to catch up before importing secrets.
    fn sync_once<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            client.sync_once(SyncSettings::default().timeout(Duration::from_secs(0))).await.map_err(err)?;
            Ok(())
        })
    }

    /// Sync in the background, handing timeline events and invites to next_event().
    fn start_sync(&self) -> PyResult<()> {
        let client = self.client.clone();
        let sender = self.sender.clone();
        pyo3_async_runtimes::tokio::get_runtime().spawn(async move {
            let result = client
                .sync_with_callback(SyncSettings::default().timeout(Duration::from_secs(10)), |response| {
                    let sender = sender.clone();
                    async move {
                        for (room_id, update) in response.rooms.joined {
                            for event in update.timeline.events {
                                let _ = sender.send(("timeline".into(), room_id.to_string(), event_json(&event)));
                            }
                        }
                        for (room_id, update) in response.rooms.invited {
                            let state: Vec<Value> = update
                                .invite_state
                                .events
                                .iter()
                                .filter_map(|e| serde_json::from_str(e.json().get()).ok())
                                .collect();
                            let _ = sender.send(("invite".into(), room_id.to_string(), json!(state).to_string()));
                        }
                        LoopCtrl::Continue
                    }
                })
                .await;
            if let Err(e) = result {
                log::error!("sync stopped: {e}");
            }
        });
        Ok(())
    }

    /// The next event from the sync or the verification responder: (kind, room id, JSON).
    fn next_event<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let receiver = self.receiver.clone();
        future_into_py(py, async move { receiver.lock().await.recv().await.ok_or_else(|| err("event channel closed")) })
    }

    fn send_raw<'py>(&self, py: Python<'py>, room_id: String, event_type: String, content: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let room = get_room(&client, &room_id)?;
            let content: Value = serde_json::from_str(&content).map_err(err)?;
            let response = room.send_raw(&event_type, content).await.map_err(err)?;
            Ok(response.response.event_id.to_string())
        })
    }

    /// An event fetched from the homeserver, decrypted if possible.
    fn get_event<'py>(&self, py: Python<'py>, room_id: String, event_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let room = get_room(&client, &room_id)?;
            let event_id = matrix_sdk::ruma::EventId::parse(&event_id).map_err(err)?;
            let event = room.event(&event_id, None).await.map_err(err)?;
            Ok(event_json(&event))
        })
    }

    fn join<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let room_id = RoomId::parse(&room_id).map_err(err)?;
            client.join_room_by_id(&room_id).await.map_err(err)?;
            Ok(())
        })
    }

    #[pyo3(signature = (name, invite, is_direct=false, encrypted=true, room_version=None))]
    fn create_room<'py>(
        &self,
        py: Python<'py>,
        name: String,
        invite: Vec<String>,
        is_direct: bool,
        encrypted: bool,
        room_version: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let mut request = CreateRoomRequest::new();
            request.name = Some(name);
            request.is_direct = is_direct;
            request.visibility = Visibility::Private;
            request.invite = invite.iter().map(|u| UserId::parse(u)).collect::<Result<_, _>>().map_err(err)?;
            if let Some(version) = room_version {
                request.room_version = Some(RoomVersionId::try_from(version.as_str()).map_err(err)?);
            }
            if encrypted {
                request.initial_state = vec![InitialStateEvent::with_empty_state_key(RoomEncryptionEventContent::with_recommended_defaults()).to_raw_any()];
            }
            let room = client.create_room(request).await.map_err(err)?;
            Ok(room.room_id().to_string())
        })
    }

    /// Name, version, members, encryption and power levels of a joined room, from the SDK's store.
    fn room_info<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let room = get_room(&client, &room_id)?;
            let mut levels = serde_json::Map::new();
            for member in room.members(RoomMemberships::JOIN | RoomMemberships::INVITE).await.map_err(err)? {
                let level = match room.get_user_power_level(member.user_id()).await.map_err(err)? {
                    UserPowerLevel::Infinite => json!("infinite"),
                    UserPowerLevel::Int(level) => json!(i64::from(level)),
                    _ => json!(null),
                };
                levels.insert(
                    member.user_id().to_string(),
                    json!({
                        "display_name": member.display_name(),
                        "membership": member.membership().to_string(),
                        "power_level": level,
                    }),
                );
            }
            Ok(json!({
                "name": room.display_name().await.map_err(err)?.to_string(),
                "version": room.version().map(|v| v.to_string()),
                "joined_members": room.joined_members_count(),
                "is_direct": room.is_direct().await.map_err(err)?,
                "encrypted": room.latest_encryption_state().await.map_err(err)?.is_encrypted(),
                "members": levels,
            })
            .to_string())
        })
    }

    /// The preview of a room the bot isn't in, e.g. one it's invited to.
    fn room_preview<'py>(&self, py: Python<'py>, room_id: String, via: Vec<String>) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let id = OwnedRoomOrAliasId::try_from(room_id.as_str()).map_err(err)?;
            let via = via
                .iter()
                .map(|s| OwnedServerName::try_from(s.as_str()))
                .collect::<Result<Vec<_>, _>>()
                .map_err(err)?;
            let preview = client.get_room_preview(&id, via).await.map_err(err)?;
            Ok(json!({
                "room_id": preview.room_id.to_string(),
                "name": preview.name,
                "joined_members": preview.num_joined_members,
                "room_type": preview.room_type.map(|t| t.to_string()),
                "state": preview.state.map(|s| format!("{s:?}")),
            })
            .to_string())
        })
    }

    /// Import the private cross-signing keys (base64 seeds, as in the bot's cross_signing.json). Right after login.
    fn import_cross_signing<'py>(&self, py: Python<'py>, master: String, self_signing: String, user_signing: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let bundle = SecretsBundle {
                cross_signing: CrossSigningSecrets {
                    master_key: master,
                    self_signing_key: self_signing,
                    user_signing_key: user_signing,
                },
                backup: None,
            };
            client.encryption().import_secrets_bundle(&bundle).await.map_err(err)?;
            Ok(())
        })
    }

    /// Import room keys from a key export file: (imported, total).
    fn import_room_keys<'py>(&self, py: Python<'py>, path: String, passphrase: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let result = client.encryption().import_room_keys(PathBuf::from(path), &passphrase).await.map_err(err)?;
            Ok((result.imported_count, result.total_count))
        })
    }

    /// Create cross-signing keys, authenticating with the password.
    fn bootstrap_cross_signing<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        let password = self.password.clone();
        future_into_py(py, async move {
            if let Err(e) = client.encryption().bootstrap_cross_signing(None).await {
                let Some(response) = e.as_uiaa_response() else { return Err(err(e)) };
                let user_id = client.user_id().ok_or_else(|| err("not logged in"))?;
                let mut auth = uiaa::Password::new(uiaa::UserIdentifier::Matrix(uiaa::MatrixUserIdentifier::new(user_id.to_string())), password);
                auth.session = response.session.clone();
                client
                    .encryption()
                    .bootstrap_cross_signing(Some(uiaa::AuthData::Password(auth)))
                    .await
                    .map_err(err)?;
            }
            Ok(())
        })
    }

    /// Set up secret storage and key backup, returning the recovery key.
    fn enable_recovery<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let key = client.encryption().recovery().enable().wait_for_backups_to_upload().await.map_err(err)?;
            Ok(key)
        })
    }

    /// Get the cross-signing keys and backup key from secret storage, then the room keys from the backup.
    fn recover<'py>(&self, py: Python<'py>, recovery_key: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            client.encryption().recovery().recover(&recovery_key).await.map_err(err)?;
            client.encryption().wait_for_e2ee_initialization_tasks().await;
            Ok(())
        })
    }

    /// Download the room keys of a room from the key backup.
    fn download_backup<'py>(&self, py: Python<'py>, room_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let room_id = RoomId::parse(&room_id).map_err(err)?;
            client.encryption().backups().download_room_keys_for_room(&room_id).await.map_err(err)?;
            Ok(())
        })
    }

    /// Which private cross-signing keys the client has, and its recovery and backup state.
    fn crypto_status<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let status = client.encryption().cross_signing_status().await;
            Ok(json!({
                "master": status.as_ref().map(|s| s.has_master),
                "self_signing": status.as_ref().map(|s| s.has_self_signing),
                "user_signing": status.as_ref().map(|s| s.has_user_signing),
                "recovery": format!("{:?}", client.encryption().recovery().state()),
                "backups": format!("{:?}", client.encryption().backups().state()),
            })
            .to_string())
        })
    }

    /// The trust of a device as this client sees it.
    fn device_info<'py>(&self, py: Python<'py>, user_id: String, device_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let user_id = UserId::parse(&user_id).map_err(err)?;
            let device = client.encryption().get_device(&user_id, device_id.as_str().into()).await.map_err(err)?;
            Ok(match device {
                None => json!(null),
                Some(d) => json!({
                    "cross_signed_by_owner": d.is_cross_signed_by_owner(),
                    "verified": d.is_verified(),
                }),
            }
            .to_string())
        })
    }

    /// Whether this client has verified the user's identity, and the identity's master key.
    fn identity_info<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let user_id = UserId::parse(&user_id).map_err(err)?;
            let identity = client.encryption().request_user_identity(&user_id).await.map_err(err)?;
            Ok(match identity {
                None => json!(null),
                Some(i) => json!({
                    "verified": i.is_verified(),
                    "master_key": i.master_key().get_first_key().map(|k| k.to_base64()),
                }),
            }
            .to_string())
        })
    }

    /// Query the user's device keys, e.g. before joining their direct chat: the SDK ignores verification requests from
    /// devices it doesn't know yet.
    fn query_keys<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let user_id = UserId::parse(&user_id).map_err(err)?;
            client.encryption().request_user_identity(&user_id).await.map_err(err)?;
            Ok(())
        })
    }

    /// Answer verification requests the way the bot does: only in direct chats, emoji only, always confirming from the
    /// bot's side. Progress is reported through next_event() as ("verification", room id, JSON).
    fn start_verification_responder(&self) -> PyResult<()> {
        let sender = self.sender.clone();
        self.client
            .add_event_handler(move |event: OriginalSyncRoomMessageEvent, room: Room, client: SdkClient| {
                let sender = sender.clone();
                async move {
                    if !matches!(event.content.msgtype, MessageType::VerificationRequest(_)) {
                        return;
                    }
                    let report = |step: &str, details: Value| {
                        let _ = sender.send((
                            "verification".into(),
                            room.room_id().to_string(),
                            json!({"step": step, "details": details}).to_string(),
                        ));
                    };
                    let mut found = None;
                    for attempt in 0..10 {
                        found = client.encryption().get_verification_request(&event.sender, &event.event_id).await;
                        if found.is_some() {
                            if attempt > 0 {
                                report("request known after retries", json!(attempt));
                            }
                            break;
                        }
                        tokio::time::sleep(Duration::from_millis(500)).await;
                    }
                    let Some(request) = found else {
                        report("unknown request", json!({"age_ms": event.origin_server_ts.get().to_string()}));
                        return;
                    };
                    // a direct chat: the bot and the user, nobody else joined or invited. Counted from the member list, as
                    // the room summary's counts are only sent by Synapse when members are lazy-loaded.
                    let members = room
                        .members(RoomMemberships::JOIN | RoomMemberships::INVITE)
                        .await
                        .map(|m| m.len())
                        .unwrap_or(0);
                    if members != 2 {
                        report(
                            "refused: not a direct chat",
                            json!({"members": members, "summary_joined": room.joined_members_count()}),
                        );
                        let _ = request.cancel().await;
                        return;
                    }
                    report("requested", json!({"sender": event.sender.to_string()}));
                    tokio::spawn(respond(request, sender.clone(), room.room_id().to_string()));
                }
            });
        Ok(())
    }

    /// Verify a user the way a client does, in a direct chat: request, start emoji verification, confirm. Returns the
    /// emoji descriptions once both sides are done.
    fn verify_user<'py>(&self, py: Python<'py>, user_id: String) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            let user_id = UserId::parse(&user_id).map_err(err)?;
            let identity = client
                .encryption()
                .request_user_identity(&user_id)
                .await
                .map_err(err)?
                .ok_or_else(|| err("user has no identity"))?;
            let request = identity.request_verification().await.map_err(err)?;
            let mut changes = request.changes();
            while !request.is_ready() {
                if request.is_cancelled() || request.is_done() {
                    return Err(err(format!("request ended: {:?}", request.cancel_info())));
                }
                if tokio::time::timeout(Duration::from_secs(30), changes.next()).await.is_err() {
                    // a pending request would cancel the next one
                    let _ = request.cancel().await;
                    return Err(err("timeout waiting for ready"));
                }
            }
            let sas = request.start_sas().await.map_err(err)?.ok_or_else(|| err("could not start SAS"))?;
            let mut sas_changes = sas.changes();
            let mut emoji = Vec::new();
            loop {
                match sas.state() {
                    SasState::KeysExchanged { emojis, .. } => {
                        emoji = emojis.map(|e| e.emojis.iter().map(|e| e.description.to_string()).collect()).unwrap_or_default();
                        sas.confirm().await.map_err(err)?;
                    }
                    SasState::Done { .. } => break,
                    SasState::Cancelled(info) => return Err(err(format!("cancelled: {}", info.reason()))),
                    _ => {}
                }
                tokio::time::timeout(Duration::from_secs(30), sas_changes.next())
                    .await
                    .map_err(|_| err(format!("timeout in {:?}", sas.state())))?;
            }
            Ok(emoji)
        })
    }

    fn logout<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client.clone();
        future_into_py(py, async move {
            client.logout().await.map_err(err)?;
            Ok(())
        })
    }
}

/// The bot's side of a verification: accept the request, accept the emoji verification the user starts, confirm.
async fn respond(request: VerificationRequest, sender: UnboundedSender<Event>, room_id: String) {
    let report = |step: &str, details: Value| {
        let _ = sender.send(("verification".into(), room_id.clone(), json!({"step": step, "details": details}).to_string()));
    };
    if let Err(e) = request.accept().await {
        report("error", json!(e.to_string()));
        return;
    }
    let mut changes = request.changes();
    while let Some(state) = changes.next().await {
        match state {
            VerificationRequestState::Transitioned {
                verification: Verification::SasV1(sas),
                ..
            } => {
                if let Err(e) = sas.accept().await {
                    report("error", json!(e.to_string()));
                    return;
                }
                let mut sas_changes = sas.changes();
                while let Some(state) = sas_changes.next().await {
                    match state {
                        SasState::KeysExchanged { emojis, .. } => {
                            let emoji: Vec<String> = emojis
                                .map(|e| e.emojis.iter().map(|e| format!("{} {}", e.symbol, e.description)).collect())
                                .unwrap_or_default();
                            report("emoji", json!(emoji));
                            if let Err(e) = sas.confirm().await {
                                report("error", json!(e.to_string()));
                                return;
                            }
                        }
                        SasState::Done { .. } => {
                            report("done", json!({"user": sas.other_user_id().to_string()}));
                            return;
                        }
                        SasState::Cancelled(info) => {
                            report("cancelled", json!(info.reason()));
                            return;
                        }
                        _ => {}
                    }
                }
                return;
            }
            VerificationRequestState::Done | VerificationRequestState::Cancelled(_) => {
                report("ended", json!(format!("{state:?}")));
                return;
            }
            _ => {}
        }
    }
}

/// The event's JSON, with the sender's verification state (`_verification_state`) if it was decrypted, or why it
/// couldn't be (`_unable_to_decrypt`).
fn event_json(event: &TimelineEvent) -> String {
    let mut value: Value = serde_json::from_str(event.raw().json().get()).unwrap_or_else(|_| json!({}));
    if let Some(info) = event.encryption_info() {
        value["_verification_state"] = json!(format!("{:?}", info.verification_state));
    }
    if let TimelineEventKind::UnableToDecrypt { utd_info, .. } = &event.kind {
        value["_unable_to_decrypt"] = json!(format!("{:?}", utd_info.reason));
    }
    value.to_string()
}

fn get_room(client: &SdkClient, room_id: &str) -> PyResult<Room> {
    let room_id = RoomId::parse(room_id).map_err(err)?;
    client.get_room(&room_id).ok_or_else(|| err(format!("unknown room {room_id}")))
}

#[pymodule]
fn smith_matrix(m: &Bound<'_, PyModule>) -> PyResult<()> {
    pyo3_log::init();
    m.add_class::<Client>()?;
    Ok(())
}
