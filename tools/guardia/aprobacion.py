"""T1.6 — Une el broker de permisos con el publicador.

Lo configura quien instala el ejecutor, fuera del candidato y del alcance del agente:

    approval = BrokerApproval()
    broker = PermissionBroker(..., handlers={PUBLISH_OPERATION: approval.handler})
    execute_approved_publish(
        ..., consume_approval=approval.consumer(broker, request_id=..., requester=...)
    )

La solicitud se crea con ``parameters=approval_scope(plan)``. El broker comprueba firma del
propietario, solicitante, alcance exacto y caducidad, consume el permiso y ejecuta la entrega
como manejador de ese mismo consumo. Asi su registro refleja si el envio se completo.
"""

from __future__ import annotations

import threading
from typing import Any

from tools.guardia.guard import ControlError
from tools.guardia.publicar import ApprovalConsumer, ApprovalDenied, Deliver, DeliveryFailed
from tools.permisos.broker import (
    AuthorizationDeniedError,
    OperationFailedError,
    PermissionBroker,
    PermissionErrorBase,
    RequesterContext,
    SecretVault,
    ServiceUnavailableError,
)

PUBLISH_OPERATION = "publicar_en_github"


class BrokerApproval:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: tuple[dict[str, str | None], Deliver] | None = None

    def handler(self, params: dict[str, Any], _vault: SecretVault) -> dict[str, Any]:
        """Manejador del broker: ejecuta la entrega ya revisada, y ninguna otra."""
        pending, self._pending = self._pending, None
        if pending is None or pending[0] != params:
            raise AuthorizationDeniedError(
                "delivery_not_prepared", "No hay una entrega revisada para este permiso."
            )
        try:
            return pending[1]()
        except DeliveryFailed as exc:
            raise OperationFailedError(exc.code, "La entrega no se completo.") from None

    def consumer(
        self, broker: PermissionBroker, *, request_id: str, requester: RequesterContext
    ) -> ApprovalConsumer:
        def consume(scope: dict[str, str | None], deliver: Deliver) -> None:
            with self._lock:
                self._pending = (dict(scope), deliver)
                try:
                    broker.execute_approved(
                        request_id=request_id, requester=requester, parameters=dict(scope)
                    )
                except ServiceUnavailableError as exc:
                    raise ControlError(exc.code, "Servicio de permisos no disponible.") from None
                except PermissionErrorBase as exc:
                    raise ApprovalDenied(exc.code) from None
                finally:
                    self._pending = None

        return consume
