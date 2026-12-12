"""
The old plugin interface, as plugins import it: `from core.plugin import Plugin`. It's implemented in core/compat/plugin.py
and is going to be deprecated in favour of `smith_api` (docs/PLUGINS.md).
"""

from core.compat.plugin import Plugin, PluginButton, PluginCommand, PluginHook

__all__ = ["Plugin", "PluginButton", "PluginCommand", "PluginHook"]
