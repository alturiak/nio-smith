//! The Matrix client of nio-smith on matrix-sdk, as the Python module `smith_matrix` (docs/RUST_REWRITE.md, phase 6).
//!
//! The module offers the SDK's operations the bot needs, `core/rust_backend.py` builds the bot's backend
//! (`core.backend.Backend`) on them. Values reach Python as dicts, lists and strings (`convert::Json`), events with
//! their full JSON, which `core/events.py` turns into the types of `smith_api`. Failed requests raise `RequestError`
//! (`ConnectionError` if the homeserver couldn't be reached) with the HTTP status, the Matrix error code and how long to
//! wait if the request was rate-limited.

// matrix-sdk's futures are deeply nested
#![recursion_limit = "256"]

mod client;
mod convert;
mod logging;
mod secrets;
mod verification;

use pyo3::{exceptions::PyException, prelude::*};

pyo3::create_exception!(
    smith_matrix,
    RequestError,
    PyException,
    "A failed request: args are (message, HTTP status, Matrix error code, milliseconds to wait if rate-limited)"
);
pyo3::create_exception!(smith_matrix, ConnectionError, RequestError, "The homeserver couldn't be reached");

#[pymodule]
fn smith_matrix(m: &Bound<'_, PyModule>) -> PyResult<()> {
    logging::init();
    m.add_class::<client::Client>()?;
    m.add("RequestError", m.py().get_type::<RequestError>())?;
    m.add("ConnectionError", m.py().get_type::<ConnectionError>())?;
    m.add_function(wrap_pyfunction!(client::read_secret, m)?)?;
    m.add_function(wrap_pyfunction!(logging::set_log_level, m)?)?;
    m.add_function(wrap_pyfunction!(logging::next_logs, m)?)?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
