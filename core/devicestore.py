"""
Workaround for a matrix-nio bug (present in 0.26.0): MatrixStore.save_device_keys() inserts new devices and updates the
`deleted` flag and the keys of known ones, but never their display name. A changed name is therefore only updated in
memory and gets detected, applied and logged again after every restart.

This relies on matrix-nio internals. When upgrading matrix-nio, check whether the bug has been fixed (then remove this
file) and otherwise whether the subclass still works, before raising the version cap in requirements.txt and
pyproject.toml.
"""

from typing import Dict

from nio.crypto import OlmDevice
from nio.store import DefaultStore, DeviceKeys
from nio.store.database import use_database_atomic


class DisplayNameStore(DefaultStore):
    """matrix-nio's default store, additionally persisting changed device display names"""

    def save_device_keys(self, device_keys: Dict[str, Dict[str, OlmDevice]]):
        super().save_device_keys(device_keys)
        self._save_display_names(device_keys)

    @use_database_atomic
    def _save_display_names(self, device_keys: Dict[str, Dict[str, OlmDevice]]):
        account = self._get_account()

        for user_id, devices in device_keys.items():
            for device_id, device in devices.items():
                DeviceKeys.update(display_name=device.display_name).where(
                    (DeviceKeys.account == account) & (DeviceKeys.user_id == user_id) & (DeviceKeys.device_id == device_id)
                ).execute()
