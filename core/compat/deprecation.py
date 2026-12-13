"""
Finding the uses of matrix-nio in plugins of the old plugin interface, which is deprecated: they stop working first when
it's removed. They're found in the plugins' source, as the compatibility layer itself hands nio's objects around.
"""

import ast
import logging
import os

logger = logging.getLogger(__name__)

# attributes of a command which are matrix-nio's objects
COMMAND_PARTS: dict[str, str] = {"client": "command.client", "room": "command.room", "event": "command.event"}
# registrations whose handlers get matrix-nio's client, and rooms or events
HANDLER_PARTS: dict[str, str] = {
    "add_hook": "hooks, whose handlers get an AsyncClient and nio's events",
    "add_timer": "timers, whose handlers get an AsyncClient",
    "add_button": "buttons, whose handlers get an AsyncClient and nio's events",
    "add_room_upgrade_handler": "room upgrade handlers, which get an AsyncClient",
}


def source_files(folder: str) -> list[str]:
    """:return: the Python files of a plugin, in its folder and the folders below"""

    return sorted(
        os.path.join(directory, name)
        for directory, subdirectories, names in os.walk(folder)
        if "__pycache__" not in directory.split(os.sep)
        for name in names
        if name.endswith(".py")
    )


def nio_uses(tree: ast.AST) -> list[str]:
    """
    :param tree: the syntax tree of a module of a plugin
    :return: the parts of matrix-nio it uses, e.g. `from nio import AsyncClient`, `command.client`
    """

    uses: list[str] = []
    # the names commands are known by: parameters named command or annotated with Command
    commands: set[str] = {"command"}
    for node in ast.walk(tree):
        if isinstance(node, ast.arg) and isinstance(node.annotation, (ast.Name, ast.Attribute, ast.Constant)):
            annotation: str = ast.unparse(node.annotation).strip("'\"")
            if annotation.split(".")[-1] == "Command":
                commands.add(node.arg)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "nio":
            uses.append(f"from {node.module} import {', '.join(alias.name for alias in node.names)}")
        elif isinstance(node, ast.Import):
            uses += [f"import {alias.name}" for alias in node.names if alias.name.split(".")[0] == "nio"]
        elif isinstance(node, ast.Attribute) and node.attr in COMMAND_PARTS and isinstance(node.value, ast.Name) and node.value.id in commands:
            uses.append(COMMAND_PARTS[node.attr])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "get_client":
                uses.append("plugin.get_client()")
            elif node.func.attr in HANDLER_PARTS:
                uses.append(HANDLER_PARTS[node.func.attr])
    return uses


def warn_deprecated(plugin_name: str, folder: str) -> None:
    """
    Log that a plugin uses the old plugin interface, and each part of matrix-nio it uses once

    :param plugin_name: the plugin's name
    :param folder: the plugin's own folder, containing its modules
    """

    logger.warning(
        f"Plugin {plugin_name} uses the old plugin interface (core.plugin), which is deprecated and will be removed in a future release. "
        f"docs/PLUGINS.md describes smith_api, which replaces it."
    )
    uses: list[str] = []
    for path in source_files(folder):
        try:
            with open(path, encoding="utf-8") as file:
                tree: ast.AST = ast.parse(file.read(), path)
        except (OSError, SyntaxError, ValueError) as err:
            logger.debug(f"Could not read {path} to find its uses of matrix-nio: {err}")
            continue
        uses += nio_uses(tree)
    for use in dict.fromkeys(uses):
        logger.warning(f"Plugin {plugin_name} uses matrix-nio ({use}), which stops working first when the old plugin interface is removed.")
