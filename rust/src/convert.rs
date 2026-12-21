//! Values crossing into Python: JSON as dicts and lists, errors as `RequestError`.

use std::time::{Duration, SystemTime};

use matrix_sdk::{
    HttpError, RefreshTokenError,
    authentication::oauth::{
        OAuthError,
        error::{BasicErrorResponseType, RequestTokenError},
    },
    deserialized_responses::{TimelineEvent, TimelineEventKind},
    ruma::api::error::{ErrorBody, ErrorKind, RetryAfter},
};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList},
};
use serde_json::{Value, json};

use crate::{ConnectionError, RequestError};

/// JSON, converted to Python objects when it's returned to Python
pub struct Json(pub Value);

impl<'py> IntoPyObject<'py> for Json {
    type Target = PyAny;
    type Output = Bound<'py, PyAny>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        to_py(py, &self.0)
    }
}

pub fn to_py<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        Value::Null => py.None().into_bound(py),
        Value::Bool(b) => b.into_pyobject(py)?.to_owned().into_any(),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                i.into_pyobject(py)?.into_any()
            } else if let Some(u) = n.as_u64() {
                u.into_pyobject(py)?.into_any()
            } else {
                n.as_f64().unwrap_or_default().into_pyobject(py)?.into_any()
            }
        }
        Value::String(s) => s.into_pyobject(py)?.into_any(),
        Value::Array(items) => {
            let list = PyList::empty(py);
            for item in items {
                list.append(to_py(py, item)?)?;
            }
            list.into_any()
        }
        Value::Object(map) => {
            let dict = PyDict::new(py);
            for (key, item) in map {
                dict.set_item(key, to_py(py, item)?)?;
            }
            dict.into_any()
        }
    })
}

/// A `RequestError` with nothing but a message, e.g. for a room the bot doesn't know
pub fn error(message: impl std::fmt::Display) -> PyErr {
    RequestError::new_err((message.to_string(), None::<u16>, None::<String>, None::<u64>))
}

fn retry_after_ms(kind: &ErrorKind) -> Option<u64> {
    let ErrorKind::LimitExceeded(data) = kind else { return None };
    match data.retry_after.as_ref()? {
        RetryAfter::Delay(delay) => Some(delay.as_millis() as u64),
        RetryAfter::DateTime(time) => Some(time.duration_since(SystemTime::now()).unwrap_or(Duration::ZERO).as_millis() as u64),
    }
}

/// A failed request of the SDK as `RequestError`, `ConnectionError` if the homeserver couldn't be reached
pub fn http_error(context: &str, err: &HttpError) -> PyErr {
    let message = format!("{context}: {err}");
    if let HttpError::Reqwest(_) = err {
        return ConnectionError::new_err((message, None::<u16>, None::<String>, None::<u64>));
    }
    if let HttpError::RefreshToken(refresh) = err
        && session_rejected(refresh)
    {
        // the access token expired and the refresh token isn't accepted anymore: the session has ended, as for an
        // access token rejected with M_UNKNOWN_TOKEN, so the bot logs in again
        return RequestError::new_err((message, Some(401u16), Some("M_UNKNOWN_TOKEN".to_owned()), None::<u64>));
    }
    let Some(client_error) = err.as_client_api_error() else {
        return error(message);
    };
    let (errcode, retry) = match &client_error.body {
        ErrorBody::Standard(standard) => (Some(standard.kind.errcode().to_string()), retry_after_ms(&standard.kind)),
        ErrorBody::Json(value) => (value.get("errcode").and_then(Value::as_str).map(str::to_owned), None),
        _ => (None, None),
    };
    RequestError::new_err((message, Some(client_error.status_code.as_u16()), errcode, retry))
}

/// Whether refreshing the access token failed because the session has ended (the SDK's own check isn't public)
fn session_rejected(err: &RefreshTokenError) -> bool {
    match err {
        RefreshTokenError::RefreshTokenRequired => true,
        RefreshTokenError::MatrixAuth(http) => matches!(http.client_api_error_kind(), Some(ErrorKind::UnknownToken(_))),
        RefreshTokenError::OAuth(oauth) => matches!(
            &**oauth,
            OAuthError::RefreshToken(RequestTokenError::ServerResponse(response)) if *response.error() == BasicErrorResponseType::InvalidGrant
        ),
    }
}

/// An error of the SDK as `RequestError`, see http_error()
pub fn sdk_error(context: &str, err: &matrix_sdk::Error) -> PyErr {
    match err {
        matrix_sdk::Error::Http(http) => http_error(context, http),
        _ => error(format!("{context}: {err}")),
    }
}

/// How the bot can trust the sender of an event, None if it wasn't encrypted:
/// `verified`, `unverified_identity` (cross-signed by an identity the bot hasn't verified), `verification_violation`
/// (an identity the bot had verified changed), `unsigned_device` (not cross-signed by its owner), `unknown_device`,
/// `insecure_source` (from a key export or a backup), `mismatched_sender`, or `undecryptable`
pub fn verification(event: &TimelineEvent) -> Option<String> {
    use matrix_sdk::deserialized_responses::{DeviceLinkProblem, VerificationLevel, VerificationState};
    if let TimelineEventKind::UnableToDecrypt { .. } = &event.kind {
        return Some("undecryptable".into());
    }
    let info = event.encryption_info()?;
    Some(
        match &info.verification_state {
            VerificationState::Verified => "verified",
            VerificationState::Unverified(level) => match level {
                VerificationLevel::UnverifiedIdentity => "unverified_identity",
                VerificationLevel::VerificationViolation => "verification_violation",
                VerificationLevel::UnsignedDevice => "unsigned_device",
                VerificationLevel::None(DeviceLinkProblem::MissingDevice) => "unknown_device",
                VerificationLevel::None(DeviceLinkProblem::InsecureSource) => "insecure_source",
                VerificationLevel::MismatchedSender => "mismatched_sender",
            },
        }
        .into(),
    )
}

/// An event's JSON, decrypted if it was encrypted and could be decrypted
pub fn event_json(event: &TimelineEvent) -> Value {
    serde_json::from_str(event.raw().json().get()).unwrap_or_else(|_| json!({}))
}

/// Why an event couldn't be decrypted, for the log
pub fn utd_reason(event: &TimelineEvent) -> Option<String> {
    let TimelineEventKind::UnableToDecrypt { utd_info, .. } = &event.kind else {
        return None;
    };
    Some(format!("{:?}", utd_info.reason))
}

/// An event with how the bot can trust its sender: {"event": ..., "verification": ...}
pub fn timeline_event(event: &TimelineEvent) -> Value {
    json!({"event": event_json(event), "verification": verification(event), "utd_reason": utd_reason(event)})
}
