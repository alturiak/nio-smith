//! Users verify the bot by comparing emoji, only in a direct chat with it. The bot can't compare the emoji itself: it
//! reports them, Python posts them to the chat, and the bot confirms the match from its side. Requests outside a direct
//! chat, also those sent to the bot's device, are refused.
//!
//! Each step is reported through `Client.next_report()` as {"kind", "room_id", "user_id", ...}: `refused_not_direct`,
//! `refused_not_set_up`, `refused_methods`, `refused_to_device`, `requested` (with `device_cross_signed`), `emoji`
//! (with `emoji`: [[symbol, name]]), `done`, `cancelled` (with `reason`), `error` (with `error`).

use std::{sync::Arc, time::Duration};

use futures_util::StreamExt;
use matrix_sdk::{
    Client as SdkClient, RoomMemberships,
    encryption::verification::{SasState, Verification, VerificationRequest, VerificationRequestState},
    room::Room,
    ruma::{
        OwnedDeviceId, OwnedUserId,
        events::{
            key::verification::{VerificationMethod, request::ToDeviceKeyVerificationRequestEvent},
            room::message::{MessageType, OriginalSyncRoomMessageEvent},
        },
    },
};
use serde_json::{Value, json};
use tokio::sync::Semaphore;

use crate::client::Inner;

/// How many requests outside direct chats are refused at once, those to the bot's device apart from those in rooms, and how
/// long each counts at least. Any others get no answer, so that strangers can't keep the bot busy with refusing.
const REFUSALS: usize = 4;
const REFUSAL_TIME: Duration = Duration::from_secs(10);

fn report(inner: &Inner, kind: &str, room_id: &str, user_id: &str, details: Value) {
    let mut value = json!({"kind": kind, "room_id": room_id, "user_id": user_id});
    if let (Value::Object(target), Value::Object(extra)) = (&mut value, details) {
        target.extend(extra);
    }
    let _ = inner.reports.send(value);
}

/// The handlers run within the sync, which waits for them: they only look for the request, everything else is a task. The
/// SDK knows it by then, or ignores it, e.g. as it's too old or by a device it doesn't know.
pub fn register(inner: Arc<Inner>) {
    let room_requests = Arc::new(Semaphore::new(REFUSALS));
    let device_requests = Arc::new(Semaphore::new(REFUSALS));
    let room_inner = inner.clone();
    inner
        .sdk
        .add_event_handler(move |event: OriginalSyncRoomMessageEvent, room: Room, client: SdkClient| {
            let inner = room_inner.clone();
            let slots = room_requests.clone();
            async move {
                let MessageType::VerificationRequest(content) = &event.content.msgtype else {
                    return;
                };
                let own_user = client.user_id().map(|u| u.to_owned());
                if own_user.as_ref() != Some(&content.to) || Some(&event.sender) == own_user.as_ref() {
                    return;
                }
                let (sender, flow_id, device_id) = (event.sender.clone(), event.event_id.clone(), content.from_device.clone());
                let Some(request) = client.encryption().get_verification_request(&sender, &flow_id).await else {
                    log::debug!(target: "smith_matrix::verification", "Ignoring the verification request {flow_id} of {sender}, which the SDK doesn't know");
                    return;
                };
                tokio::spawn(async move {
                    // from the store: at most too few, then room_request() finds out that it isn't a direct chat. Direct chats
                    // have no limit others could use up: the SDK only allows one verification per user
                    let known = room
                        .members_no_sync(RoomMemberships::JOIN | RoomMemberships::INVITE)
                        .await
                        .map_or(0, |members| members.len());
                    if known <= 2 {
                        room_request(inner, client, room, request, sender, device_id).await;
                    } else if let Ok(slot) = slots.try_acquire_owned() {
                        room_request(inner, client, room, request, sender, device_id).await;
                        tokio::time::sleep(REFUSAL_TIME).await;
                        drop(slot);
                    }
                });
            }
        });
    let device_inner = inner.clone();
    inner
        .sdk
        .add_event_handler(move |event: ToDeviceKeyVerificationRequestEvent, client: SdkClient| {
            let inner = device_inner.clone();
            let slots = device_requests.clone();
            async move {
                let sender = event.sender.clone();
                report(&inner, "refused_to_device", "", sender.as_str(), json!({}));
                let Some(request) = client.encryption().get_verification_request(&sender, &event.content.transaction_id).await else {
                    return;
                };
                if let Ok(slot) = slots.try_acquire_owned() {
                    tokio::spawn(async move {
                        let _ = request.cancel().await;
                        tokio::time::sleep(REFUSAL_TIME).await;
                        drop(slot);
                    });
                }
            }
        });
}

async fn room_request(inner: Arc<Inner>, client: SdkClient, room: Room, request: VerificationRequest, sender: OwnedUserId, device_id: OwnedDeviceId) {
    let room_id = room.room_id().to_string();
    if request.is_done() || request.is_cancelled() || request.is_passive() {
        return;
    }

    // a direct chat: the bot and the user, nobody else joined or invited
    let members: Vec<String> = room
        .members(RoomMemberships::JOIN | RoomMemberships::INVITE)
        .await
        .map(|members| members.iter().map(|m| m.user_id().to_string()).collect())
        .unwrap_or_default();
    let own_user = client.user_id().map(|u| u.to_string()).unwrap_or_default();
    if members.len() != 2 || !members.contains(&own_user) || !members.contains(&sender.to_string()) {
        report(&inner, "refused_not_direct", &room_id, sender.as_str(), json!({"members": members.len()}));
        let _ = request.cancel().await;
        return;
    }

    let set_up = client.encryption().cross_signing_status().await.is_some_and(|status| status.is_complete());
    if !set_up {
        report(&inner, "refused_not_set_up", &room_id, sender.as_str(), json!({}));
        let _ = request.cancel().await;
        return;
    }

    if !request
        .their_supported_methods()
        .is_some_and(|methods| methods.contains(&VerificationMethod::SasV1))
    {
        report(&inner, "refused_methods", &room_id, sender.as_str(), json!({}));
        let _ = request.cancel().await;
        return;
    }

    let device_cross_signed = match client.encryption().get_device(&sender, &device_id).await {
        Ok(Some(device)) => device.is_cross_signed_by_owner(),
        _ => false,
    };
    report(
        &inner,
        "requested",
        &room_id,
        sender.as_str(),
        json!({"device_cross_signed": device_cross_signed, "device_id": device_id.to_string()}),
    );
    tokio::spawn(respond(inner, request, room_id, sender.to_string()));
}

/// The bot's side: accept the request with emoji only, accept the emoji verification the user starts, confirm
async fn respond(inner: Arc<Inner>, request: VerificationRequest, room_id: String, user_id: String) {
    let fail = |e: String| report(&inner, "error", &room_id, &user_id, json!({"error": e}));
    if let Err(e) = request.accept_with_methods(vec![VerificationMethod::SasV1]).await {
        fail(e.to_string());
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
                    fail(e.to_string());
                    return;
                }
                let mut sas_changes = sas.changes();
                while let Some(state) = sas_changes.next().await {
                    match state {
                        SasState::KeysExchanged { emojis, .. } => {
                            let emoji: Vec<Value> = emojis
                                .map(|e| e.emojis.iter().map(|e| json!([e.symbol, e.description])).collect())
                                .unwrap_or_default();
                            if emoji.is_empty() {
                                let _ = sas.cancel().await;
                                report(&inner, "cancelled", &room_id, &user_id, json!({"reason": "Only emoji are supported."}));
                                return;
                            }
                            report(&inner, "emoji", &room_id, &user_id, json!({"emoji": emoji}));
                            if let Err(e) = sas.confirm().await {
                                fail(e.to_string());
                                return;
                            }
                        }
                        SasState::Done { .. } => {
                            report(
                                &inner,
                                "done",
                                &room_id,
                                &user_id,
                                json!({"device_id": sas.other_device().device_id().to_string()}),
                            );
                            return;
                        }
                        SasState::Cancelled(info) => {
                            report(&inner, "cancelled", &room_id, &user_id, json!({"reason": info.reason()}));
                            return;
                        }
                        _ => {}
                    }
                }
                return;
            }
            VerificationRequestState::Transitioned { .. } => {
                let _ = request.cancel().await;
                report(&inner, "cancelled", &room_id, &user_id, json!({"reason": "Only emoji are supported."}));
                return;
            }
            VerificationRequestState::Cancelled(info) => {
                report(&inner, "cancelled", &room_id, &user_id, json!({"reason": info.reason()}));
                return;
            }
            VerificationRequestState::Done => return,
            _ => {}
        }
    }
}
