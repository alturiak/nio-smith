"""Exceptions plugins raise or handle"""


class UserError(Exception):
    """
    Raised by a handler to tell the user what went wrong, e.g. a URL that isn't one. The message is posted as a notice to
    the room of the command or event, the handler ends there. Raised in a timer, it's logged as a warning.
    """


class MatrixRequestError(Exception):
    """
    The homeserver refused or failed a request, e.g. sending a message to a room the bot isn't allowed to post in

    :param message: what went wrong
    :param status: the HTTP status of the response, if there was one
    :param errcode: the Matrix error code (e.g. `M_FORBIDDEN`), if there was one
    """

    def __init__(self, message: str, status: int | None = None, errcode: str | None = None):
        super().__init__(message)
        self.status: int | None = status
        self.errcode: str | None = errcode


class MatrixConnectionError(MatrixRequestError):
    """The homeserver couldn't be reached"""


class PrivilegeError(PermissionError):
    """A plugin used a service only privileged plugins may use (`Plugin(..., privileged=True)`), e.g. leaving rooms"""


class ConfigError(Exception):
    """A plugin's configuration doesn't match what it declares, it isn't loaded"""


class DeclarationError(TypeError):
    """A plugin declares something the interface doesn't support, e.g. a handler that isn't a coroutine function"""
