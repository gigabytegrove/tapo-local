"""Shared runtime errors for TP-Link Local."""


class TPLinkLocalRuntimeError(Exception):
    """Expected local transport/runtime failure."""


class TPLinkLocalAuthError(TPLinkLocalRuntimeError):
    """The saved authorization was refused; only the owner can fix this."""
