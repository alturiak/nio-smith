//! nio-smith: makes events safe for the rest of the SDK before it gets them (rust/vendor/README.md)
//!
//! Anyone who may write to one of the bot's rooms, or invite it, decides what is in an event. A single one the SDK can't
//! handle fails the whole sync, before its token is saved, so the next sync brings the same event again. Therefore:
//!
//! - nesting deeper than [`MAX_DEPTH`] is cut off: ruma panics while evaluating push rules if an event is nested deeper
//!   than serde_json's limit of 128 levels (`FlattenedJson::from_raw()`)
//! - state events and redactions only keep numbers canonical JSON has: the SQLite store can't redact them otherwise
//! - `m.room.member` events lose optional fields of the wrong type: the SDK can't read them back from its store otherwise
//! - events without a type, or which can't be repaired, are dropped
//!
//! Other events aren't touched.

use std::borrow::Cow;

use ruma::{
    api::client::sync::sync_events::v3::{Response, State, Timeline},
    events::room::member::{StrippedRoomMemberEvent, SyncRoomMemberEvent},
    serde::Raw,
};
use serde_json::{Value, value::to_raw_value};
use tracing::warn;

/// How deep events may be nested. Synapse allows about 125 levels, serde_json 127; the SDK puts events into others, e.g. a
/// decrypted edit into the `unsigned` object of its original, which adds a few.
const MAX_DEPTH: usize = 100;

/// The largest integer of canonical JSON
const MAX_INT: i64 = (1 << 53) - 1;

/// Optional fields of the content of `m.room.member` events
const MEMBER_FIELDS: [&str; 6] = [
    "avatar_url",
    "displayname",
    "is_direct",
    "third_party_invite",
    "reason",
    "join_authorised_via_users_server",
];

/// Whether JSON is nested deeper than the SDK can handle, e.g. for push rules
pub(crate) fn is_too_deep(json: &str) -> bool {
    matches!(limit_depth(json), Cow::Owned(_))
}

/// Make all events of a sync safe
pub(crate) fn sync_response(response: &mut Response) {
    events(&mut response.account_data.events, |_| false);
    events(&mut response.presence.events, |_| false);
    events(&mut response.to_device.events, |_| false);
    for room in response.rooms.join.values_mut() {
        state(&mut room.state);
        timeline(&mut room.timeline);
        events(&mut room.account_data.events, |_| false);
        events(&mut room.ephemeral.events, |_| false);
    }
    for room in response.rooms.leave.values_mut() {
        state(&mut room.state);
        timeline(&mut room.timeline);
        events(&mut room.account_data.events, |_| false);
    }
    for room in response.rooms.invite.values_mut() {
        events(&mut room.invite_state.events, |event| {
            state_event(event, is_stripped_member)
        });
    }
    for room in response.rooms.knock.values_mut() {
        events(&mut room.knock_state.events, |event| {
            state_event(event, is_stripped_member)
        });
    }
}

/// Make the members requested from the homeserver safe
pub(crate) fn members<T>(members: &mut Vec<Raw<T>>) {
    events(members, |event| state_event(event, is_member));
}

/// Remove the redactions from a sync, returning how many there were
pub(crate) fn remove_redactions(response: &mut Response) -> usize {
    let timelines = response.rooms.join.values_mut().map(|room| &mut room.timeline);
    let timelines = timelines.chain(response.rooms.leave.values_mut().map(|room| &mut room.timeline));
    let mut removed = 0;
    for timeline in timelines {
        let before = timeline.events.len();
        timeline
            .events
            .retain(|event| event.get_field::<String>("type").ok().flatten().as_deref() != Some("m.room.redaction"));
        removed += before - timeline.events.len();
    }
    removed
}

/// A stored `m.room.member` event as it should have been stored, None if it's fine or can't be repaired
pub(crate) fn repaired_member<T>(event: &Raw<T>, stripped: bool) -> Option<Raw<T>> {
    let mut repaired = vec![event.clone()];
    events(&mut repaired, |event| {
        state_event(event, if stripped { is_stripped_member } else { is_member })
    });
    repaired
        .pop()
        .filter(|repaired| repaired.json().get() != event.json().get())
}

fn state(state: &mut State) {
    if let State::Before(state) | State::After(state) = state {
        events(&mut state.events, |event| state_event(event, is_member));
    }
}

fn timeline(timeline: &mut Timeline) {
    events(&mut timeline.events, |event| {
        if event.get("state_key").is_some() {
            return state_event(event, is_member);
        }
        match event["type"].as_str() {
            Some("m.room.redaction") => canonical_numbers(event),
            // the SDK would decrypt these events too, whose depth nobody can check before, and put them into this one. The
            // bot requests what it needs of them.
            Some("m.room.encrypted") => event
                .get_mut("unsigned")
                .and_then(Value::as_object_mut)
                .is_some_and(|unsigned| unsigned.remove("m.relations").is_some()),
            _ => false,
        }
    });
}

/// Limit the depth of events, and change them with `repair`, which returns whether it changed something
fn events<T>(events: &mut Vec<Raw<T>>, repair: impl Fn(&mut Value) -> bool) {
    events.retain_mut(|raw| {
        let json = limit_depth(raw.json().get());
        let mut changed = matches!(json, Cow::Owned(_));
        let mut event: Value = match serde_json::from_str(&json) {
            Ok(event) => event,
            Err(error) => {
                warn!("Dropping an event that can't be read: {error}");
                return false;
            }
        };
        if !event.get("type").is_some_and(Value::is_string) {
            warn!("Dropping an event without a type");
            return false;
        }
        changed |= repair(&mut event);
        if event.is_null() {
            warn!("Dropping a membership that can't be read");
            return false;
        }
        if changed {
            let Ok(repaired) = to_raw_value(&event) else {
                return false;
            };
            *raw = Raw::from_json(repaired);
        }
        true
    });
}

fn is_member(event: &Value) -> bool {
    serde_json::from_value::<SyncRoomMemberEvent>(event.clone()).is_ok()
}

fn is_stripped_member(event: &Value) -> bool {
    serde_json::from_value::<StrippedRoomMemberEvent>(event.clone()).is_ok()
}

/// Repair a state event, null if that's not possible
fn state_event(event: &mut Value, is_readable: fn(&Value) -> bool) -> bool {
    let mut changed = canonical_numbers(event);
    if event["type"] != "m.room.member" || is_readable(event) {
        return changed;
    }
    changed = true;
    // the content it replaced may be the one that can't be read
    if let Some(unsigned) = event.get_mut("unsigned").and_then(Value::as_object_mut) {
        unsigned.remove("prev_content");
    }
    for field in MEMBER_FIELDS {
        if is_readable(event) {
            return changed;
        }
        let Some(value) = event
            .get_mut("content")
            .and_then(Value::as_object_mut)
            .and_then(|content| content.remove(field))
        else {
            continue;
        };
        // put it back if it's fine on its own
        let mut alone = serde_json::json!({
            "type": "m.room.member", "sender": "@a:a", "state_key": "@a:a", "content": {"membership": "join"},
        });
        alone["content"][field] = value.clone();
        if is_stripped_member(&alone) {
            event["content"][field] = value;
        }
    }
    if !is_readable(event) {
        // without it, the user wouldn't count as a member: keep what matters, e.g. if the time is negative
        let mut minimal = serde_json::json!({
            "type": "m.room.member", "sender": event["sender"], "state_key": event["state_key"],
            "content": {"membership": event["content"]["membership"]},
        });
        if event.get("event_id").is_some() {
            minimal["event_id"] = event["event_id"].clone();
            minimal["origin_server_ts"] = event["origin_server_ts"].as_u64().unwrap_or(0).into();
        }
        // only sent outside of a sync, where the SDK requires it
        if event.get("room_id").is_some() {
            minimal["room_id"] = event["room_id"].clone();
        }
        *event = if is_readable(&minimal) { minimal } else { Value::Null };
    }
    changed
}

/// Turn numbers canonical JSON doesn't have into integers, or null if they're too large
fn canonical_numbers(value: &mut Value) -> bool {
    match value {
        Value::Number(number) => {
            if number.as_i64().is_some_and(|n| (-MAX_INT..=MAX_INT).contains(&n)) {
                return false;
            }
            *value = match number.as_f64() {
                Some(n) if n.abs() <= MAX_INT as f64 && !number.is_i64() => Value::from(n as i64),
                _ => Value::Null,
            };
            true
        }
        Value::Array(items) => items
            .iter_mut()
            .fold(false, |changed, item| canonical_numbers(item) | changed),
        Value::Object(fields) => fields
            .values_mut()
            .fold(false, |changed, field| canonical_numbers(field) | changed),
        _ => false,
    }
}

/// Replace what is nested deeper than [`MAX_DEPTH`] with null. Works on the text, as serde_json can't read deeper JSON
fn limit_depth(json: &str) -> Cow<'_, str> {
    let bytes = json.as_bytes();
    let mut limited: Option<String> = None;
    let (mut depth, mut copied, mut position) = (0usize, 0usize, 0usize);
    let mut cut_at = 0usize;
    while position < bytes.len() {
        match bytes[position] {
            b'"' => {
                position += 1;
                while position < bytes.len() && bytes[position] != b'"' {
                    position += if bytes[position] == b'\\' { 2 } else { 1 };
                }
            }
            b'[' | b'{' => {
                depth += 1;
                if depth == MAX_DEPTH + 1 {
                    cut_at = position;
                }
            }
            b']' | b'}' => {
                if depth == MAX_DEPTH + 1 {
                    let text = limited.get_or_insert_with(String::new);
                    text.push_str(&json[copied..cut_at]);
                    text.push_str("null");
                    copied = position + 1;
                }
                depth = depth.saturating_sub(1);
            }
            _ => {}
        }
        position += 1;
    }
    match limited {
        Some(mut text) => {
            text.push_str(&json[copied..]);
            Cow::Owned(text)
        }
        None => Cow::Borrowed(json),
    }
}
