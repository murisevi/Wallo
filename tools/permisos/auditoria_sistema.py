#!/usr/bin/env python3
"""T2.4 y T2.6 — Guia de comprobacion de solo lectura para pasos [Tu].

No realiza cambios administrativos ni inspecciona secretos ni datos personales.
Devuelve el listado estructurado de comprobaciones que el propietario puede
ejecutar con sus privilegios y el procedimiento de vuelta atras.
"""

from __future__ import annotations

import json

CHECKLIST = {
    "T2.4_cuenta_administrativa": {
        "requiere_propietario": True,
        "objetivo": "Verificar cuentas administrativas, grupos (sudo, docker), sesiones activas, servicios persistentes y tuneles.",
        "comandos_solo_lectura_propietario": [
            "getent group sudo docker",
            "who -a",
            "systemctl list-units --type=service --state=running",
            "loginctl list-users",
        ],
        "condicion_previa": "Confirmar una via de administracion de respaldo probada antes de retirar permisos.",
        "vuelta_atras": "Restaurar desde la cuenta de respaldo exclusivamente el permiso necesario.",
    },
    "T2.6_proteccion_soportes": {
        "requiere_propietario": True,
        "objetivo": "Relacionar cada ruta sensible (PostgreSQL, claves, copias, registros, carpetas de agentes) con su dispositivo de bloques y verificar cifrado en reposo (p. ej. LUKS).",
        "comandos_solo_lectura_propietario": [
            "lsblk -o NAME,TYPE,FSTYPE,MOUNTPOINT,UUID",
            "findmnt -no SOURCE,FSTYPE,TARGET /var/lib/docker /home",
        ],
        "condicion_previa": "T2.5 (copia cifrada y restauracion verificada) debe estar superada antes de migrar volumenes.",
        "vuelta_atras": "Conservar el origen protegido hasta verificar desbloqueo, reinicio tras corte y restauracion separada.",
    },
}


def main() -> int:
    print(json.dumps(CHECKLIST, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
