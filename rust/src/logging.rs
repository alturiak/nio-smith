//! Log records of the SDK (its `tracing` output, through the `log` crate) and of this module, handed to Python's
//! `logging` through a queue that Python empties (`next_logs()`). Nothing calls into Python from the SDK's threads, so
//! a background task logging while Python shuts down can't crash the interpreter (see "Spike results" in
//! docs/RUST_REWRITE.md).

use std::sync::OnceLock;

use log::{Level, LevelFilter, Log, Metadata, Record};
use pyo3::prelude::*;
use pyo3_async_runtimes::tokio::future_into_py;
use tokio::sync::{
    Mutex,
    mpsc::{Receiver, Sender, channel},
};

/// (Python level, logger name, message)
type Entry = (u8, String, String);

/// records waiting for Python; further ones are dropped while it's full, e.g. if Python stopped reading
const QUEUE_SIZE: usize = 10_000;
/// records handed to Python at once
const BATCH_SIZE: usize = 500;

struct Queue {
    sender: Sender<Entry>,
    receiver: Mutex<Receiver<Entry>>,
}

static QUEUE: OnceLock<Queue> = OnceLock::new();

fn queue() -> &'static Queue {
    QUEUE.get_or_init(|| {
        let (sender, receiver) = channel(QUEUE_SIZE);
        Queue {
            sender,
            receiver: Mutex::new(receiver),
        }
    })
}

struct Bridge;

impl Log for Bridge {
    fn enabled(&self, metadata: &Metadata) -> bool {
        metadata.level() <= log::max_level()
    }

    fn log(&self, record: &Record) {
        if !self.enabled(record.metadata()) {
            return;
        }
        let ours = record.target().starts_with("smith_matrix");
        let level: u8 = match record.level() {
            Level::Error => 40,
            Level::Warn => 30,
            // the SDK's routine lines, e.g. about each sync or room key, at DEBUG
            Level::Info if ours => 20,
            Level::Info | Level::Debug => 10,
            Level::Trace => 5,
        };
        let _ = queue().sender.try_send((level, record.target().replace("::", "."), record.args().to_string()));
    }

    fn flush(&self) {}
}

pub fn init() {
    queue();
    if log::set_logger(&Bridge).is_ok() {
        log::set_max_level(LevelFilter::Warn);
    }
}

/// Pass on the SDK's records from this Python level on (`logging.DEBUG` = 10, `INFO` = 20, ...)
#[pyfunction]
pub fn set_log_level(level: u32) {
    log::set_max_level(match level {
        0..=5 => LevelFilter::Trace,
        // the SDK's INFO lines are logged at DEBUG
        6..=10 => LevelFilter::Debug,
        11..=30 => LevelFilter::Warn,
        _ => LevelFilter::Error,
    });
}

/// The next records, waiting for at least one: a list of (level, logger name, message)
#[pyfunction]
pub fn next_logs(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
    future_into_py(py, async move {
        let mut receiver = queue().receiver.lock().await;
        let mut entries: Vec<Entry> = Vec::new();
        if let Some(first) = receiver.recv().await {
            entries.push(first);
        }
        while entries.len() < BATCH_SIZE {
            match receiver.try_recv() {
                Ok(entry) => entries.push(entry),
                Err(_) => break,
            }
        }
        Ok(entries)
    })
}
