"""Pointer models (OS-13): Dexter-1 client and a static test double.

Importing this package needs only the base install (websockets is a base dependency;
Pillow, used to JPEG-encode frames, is imported lazily).
"""

from .dexter import (
    DexterAuthError,
    DexterBusy,
    DexterConnectionLost,
    DexterError,
    DexterPointer,
    DexterStep,
    DexterTimeout,
    DexterUnavailable,
    DexterViewRefused,
    build_pointer_from_env,
)
from .protocol import CaptureRect, DexterProtocol, DexterProtocolError, ServerConfig
from .static import StaticPointer

__all__ = [
    "CaptureRect",
    "DexterAuthError",
    "DexterBusy",
    "DexterConnectionLost",
    "DexterError",
    "DexterPointer",
    "DexterProtocol",
    "DexterProtocolError",
    "DexterStep",
    "DexterTimeout",
    "DexterUnavailable",
    "DexterViewRefused",
    "ServerConfig",
    "StaticPointer",
    "build_pointer_from_env",
]
