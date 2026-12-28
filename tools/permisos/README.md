# Permisos por operación para agentes

`PermissionBroker` recibe solicitudes de los agentes para nueve operaciones sensibles. El
propietario decide cada una y el ejecutor la realiza una sola vez. Wallo no depende de este
servicio: si está apagado, solo se cancelan las operaciones sensibles de los agentes.

| Archivo | Contenido |
|---|---|
| `alcance.py` | Parámetros, reducciones y salida permitida de cada operación |
| `broker.py` | Solicitud, decisión, consumo único y ejecución |
| `fugas.py` | Búsqueda de secretos en la salida |
| `probar_permisos.py` | Pruebas con dobles de los destinos: `make permisos-test` |

## Qué es fiable

El solicitante solo declara. Al crear el ejecutor, quien lo instala fija las fuentes con las
que se comprueba lo declarado:

| Dato | Fuente | Si falta |
|---|---|---|
| Hora | `clock`, por defecto el reloj del sistema | No aplica |
| Estado del recurso | `state_sources`, una lectura por operación | Se rechaza un `expected_state_hash`. El propietario ve que el estado no está comprobado |
| Identidad del solicitante | `identity_verifier` | El propietario la ve como declarada |
| Entorno | `environment` | El propietario lo ve como declarado |
| Reversibilidad | La calcula el ejecutor | No aplica |

`describe_for_owner` muestra por separado lo comprobado y lo declarado.

## Contrato de `publicar_en_github`

Los seis parámetros son obligatorios y exactos. No se admite ninguno más y el propietario no
puede reducirlos: aprueba la publicación entera o la deniega.

| Campo | Valor |
|---|---|
| `destino` | URL exacta del receptor, sin credenciales, parámetros ni fragmento. Una ruta local vale para simular |
| `nombre_destino` | Nombre del destino en la política del publicador |
| `rama` | Referencia completa, `refs/heads/...` |
| `base_sha` | Commit actual de la rama en el destino, o `None` si aún no existe |
| `candidato_sha` | Commit completo que se publica |
| `digest_commits` | SHA-256 en hexadecimal de la lista de commits pendientes |

1. El publicador registra un manejador `(parametros, almacen) -> dict` en `handlers`.
2. El agente llama a `request_operation`. El propietario decide con `owner_decide`.
3. El agente llama a `execute_approved` con los mismos seis parámetros. El permiso se consume y
   se confirma en disco antes de llamar al manejador.
4. El manejador compara los parámetros con su plan y su política, vuelve a leer la rama en el
   destino y entrega. Un rechazo suyo también gasta el permiso.

La salida solo puede tener estos campos, todos con valores simples: `estado`, `motivo`,
`codigo_salida`, `enviado`, `destino`, `nombre_destino`, `rama`, `referencia`, `base_sha`,
`candidato_sha`, `digest_commits`, `sha_final_receptor` y `commits_enviados_recuento`. Los
demás se descartan y se cuentan en `omitted_fields`. Un valor que contradiga lo aprobado
bloquea la salida.

`status: "executed"` significa que el manejador terminó. El resultado de la entrega está en
`result["estado"]`.

## Errores

| Error | Significado |
|---|---|
| `ScopeValidationError` | La solicitud no describe un alcance válido |
| `ServiceUnavailableError` | El servicio, su registro o la lectura del estado no responden. No se ejecutó nada |
| `AuthorizationDeniedError` | No se ejecutó, salvo con `output_not_authorized` y `secret_output_blocked`: ahí se ejecutó, pero la salida está bloqueada |
| `OperationFailedError` | El permiso se gastó y el efecto es incierto |

Tras un `OperationFailedError`, consulta `request_outcome` y el destino antes de pedir otro
permiso. `started` y `failed_uncertain` indican que el efecto pudo producirse. El texto de la
excepción original no se entrega ni se registra.

## Límites

Este código no crea por sí solo la separación entre el agente y el propietario. Depende de que
la instalación cumpla lo siguiente, y el código no puede comprobarlo:

- **Proceso separado.** El ejecutor, su clave, sus secretos y su registro deben pertenecer a otra
  identidad del sistema. Quien pueda leer la clave del propietario puede aprobar. Quien pueda
  escribir el registro puede restaurar un permiso ya gastado.
- **Identidad del solicitante.** `RequesterContext`, incluido `is_delegated`, es una declaración
  sin `identity_verifier`. Ese verificador debe usar algo que el agente no controle, como las
  credenciales del proceso conectado al socket. Un identificador de hilo no autentica a nadie.
- **Identidad del propietario.** La clave demuestra que alguien la tenía, no quién era. `approver`
  es una etiqueta. El segundo factor corresponde al canal de aprobación.
- **Reloj.** Un reloj atrasado antes de la solicitud invalida el permiso, pero quien controle la
  hora del sistema puede alargarlo dentro de ese margen.
- **Estado.** Se lee justo antes de consumir el permiso. El manejador debe volver a comprobarlo
  dentro de su propia transacción.
- **Tiempo de ejecución.** No se interrumpe a un manejador. Cada uno necesita su propio límite.
- **Fugas.** La búsqueda reconoce los secretos del almacén también troceados, escapados o
  codificados en Base64 y hexadecimal. No reconoce uno cifrado o resumido. Un manejador no debe
  escribir secretos en la consola ni en registros propios.
