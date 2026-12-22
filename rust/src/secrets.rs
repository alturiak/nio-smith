//! Files with secrets next to the SDK's store, the session and the recovery key: only the bot's user may read them, and with
//! a passphrase for the store they're encrypted with it as well, the way the SDK encrypts its store.
//!
//! An encrypted file is JSON: `{"encrypted": {"cipher": the key, encrypted with the passphrase, "value": the content}}`.
//! Files written without a passphrase, or by an earlier version, are encrypted when they're read the next time.

use std::path::Path;

use matrix_sdk_store_encryption::{EncryptedValueBase64, StoreCipher};
use serde_json::{Value, json};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;

struct Cipher {
    cipher: StoreCipher,
    /// the cipher's key, encrypted with the passphrase
    exported: Vec<u8>,
}

pub struct Secrets {
    passphrase: Option<String>,
    cipher: Option<Cipher>,
}

/// Write a file only the bot's user may read, in one step, so that an interrupted write doesn't lose the previous content
pub fn write_private_file(path: &Path, text: &str) -> std::io::Result<()> {
    use std::{io::Write, os::unix::fs::OpenOptionsExt};
    let mut temporary = path.as_os_str().to_owned();
    temporary.push(".tmp");
    let _ = std::fs::remove_file(&temporary);
    let mut file = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&temporary)?;
    file.write_all(text.as_bytes())?;
    file.sync_all()?;
    std::fs::rename(&temporary, path)
}

impl Secrets {
    pub fn new(passphrase: Option<&str>) -> Result<Self> {
        let cipher = match passphrase {
            Some(passphrase) => {
                let cipher = StoreCipher::new()?;
                let exported = cipher.export(passphrase)?;
                Some(Cipher { cipher, exported })
            }
            None => None,
        };
        Ok(Self {
            passphrase: passphrase.map(str::to_owned),
            cipher,
        })
    }

    pub fn write(&self, path: &Path, text: &str) -> Result<()> {
        let content = match &self.cipher {
            Some(Cipher { cipher, exported }) => {
                let value = cipher.encrypt_value_base64_data(text.as_bytes().to_vec())?;
                json!({"encrypted": {"cipher": exported, "value": value}}).to_string()
            }
            None => text.to_owned(),
        };
        write_private_file(path, &content)?;
        Ok(())
    }

    /// The content of a file, None if it doesn't exist. Encrypts it if it isn't yet and there's a passphrase
    pub fn read(&self, path: &Path) -> Result<Option<String>> {
        let content = match std::fs::read_to_string(path) {
            Ok(content) => content,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(format!("Could not read {}: {e}", path.display()).into()),
        };
        let encrypted = serde_json::from_str::<Value>(&content).ok().and_then(|value| value.get("encrypted").cloned());
        let Some(encrypted) = encrypted else {
            if self.cipher.is_some() {
                self.write(path, &content)?;
                log::info!(target: "smith_matrix::secrets", "Encrypted {} with storage.store_passphrase", path.display());
            }
            return Ok(Some(content));
        };
        let Some(passphrase) = &self.passphrase else {
            return Err(format!("{} is encrypted, but storage.store_passphrase isn't set", path.display()).into());
        };
        let damaged = || format!("{} is damaged", path.display());
        let exported: Vec<u8> = serde_json::from_value(encrypted.get("cipher").cloned().ok_or_else(damaged)?)?;
        let value: EncryptedValueBase64 = serde_json::from_value(encrypted.get("value").cloned().ok_or_else(damaged)?)?;
        let cipher = StoreCipher::import(passphrase, &exported).map_err(|_| format!("storage.store_passphrase doesn't open {}", path.display()))?;
        Ok(Some(String::from_utf8(cipher.decrypt_value_base64_data(value)?)?))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encrypts_reads_and_converts() {
        let folder = std::env::temp_dir().join(format!("smith-secrets-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let path = folder.join("session.json");
        let plain = Secrets::new(None).unwrap();
        let secrets = Secrets::new(Some("The cake is a lie")).unwrap();
        assert_eq!(secrets.read(&path).unwrap(), None);
        plain.write(&path, r#"{"token": "GLaDOS"}"#).unwrap();
        assert_eq!(plain.read(&path).unwrap().unwrap(), r#"{"token": "GLaDOS"}"#);
        // written without a passphrase: still read, and encrypted from then on
        assert_eq!(secrets.read(&path).unwrap().unwrap(), r#"{"token": "GLaDOS"}"#);
        assert!(!std::fs::read_to_string(&path).unwrap().contains("GLaDOS"));
        // by another start of the bot, with a new cipher
        assert_eq!(
            Secrets::new(Some("The cake is a lie")).unwrap().read(&path).unwrap().unwrap(),
            r#"{"token": "GLaDOS"}"#
        );
        assert!(plain.read(&path).is_err());
        assert!(Secrets::new(Some("cake")).unwrap().read(&path).is_err());
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
