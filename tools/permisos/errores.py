"""Errores del servicio de permisos. Sus mensajes son fijos y no incluyen datos."""

from __future__ import annotations


class PermissionErrorBase(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class ServiceUnavailableError(PermissionErrorBase):
    """El servicio o su almacen no responden. No se ha ejecutado nada."""


class AuthorizationDeniedError(PermissionErrorBase):
    """La operacion no esta autorizada, o su salida no lo esta."""


class ScopeValidationError(PermissionErrorBase):
    """La solicitud no describe un alcance valido."""


class OperationFailedError(PermissionErrorBase):
    """El permiso se consumio y la operacion fallo: su efecto es incierto.

    Antes de pedir otro permiso hay que consultar el resultado registrado con
    `PermissionBroker.request_outcome`.
    """
