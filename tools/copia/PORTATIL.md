# Copia al portátil

Herramienta independiente de la copia cifrada. Linux, Python 3.10+, Git y Docker
con la imagen local `postgres:16-alpine`. Ejecutar desde la raíz de la versión
de Wallo que corresponde a la base, con el usuario que puede usar Docker.

```sh
python3 -m tools.copia.portatil crear --contenedor "$DB" --destino "$DESTINO"
python3 -m tools.copia.portatil comprobar "$ARCHIVO"
```

`DB` es el nombre del contenedor PostgreSQL 16 de Wallo (usuario y base
`wallo` por socket local). `DESTINO` es un directorio dedicado ya creado,
privado y fuera del repositorio. `ARCHIVO` es un ZIP de confianza. Una huella
detecta daños, no autentica a quien haya generado un volcado.

Se conservan siete ZIP con hora UTC. Si baja el número de usuarios, cuentas
bancarias o movimientos se interrumpe la publicación. Investigar primero el
origen y los recuentos. Solo si la bajada es legítima, repetir la creación con
`--aceptar-menos`. Las demás bajadas se registran. Ante una nueva columna de
posibles accesos hay que revisar la limpieza y actualizar la prueba antes de
autorizar su exportación. La detección por nombre no identifica credenciales
pegadas en texto libre.

El ZIP **no está cifrado**. Se eliminan los accesos en un PostgreSQL temporal
sin red externa, con datos en tmpfs y sin registros de Docker. La máquina ha
de disponer de memoria para ambos juegos de datos (512 MiB de tmpfs en total)
y para los archivos en memoria. Si el creador muere abruptamente, el contenedor
tiene un límite de diez minutos. Los directorios temporales abandonados solo
pueden contener datos ya depurados, igualmente privados. El siguiente creador
los retira bajo bloqueo antes de volver a empezar.

El ZIP incluye instrucciones, un volcado para PostgreSQL 16, SQLite y CSV.
La verificación restaura en una base vacía, compara tablas y sumas por cuenta
y moneda y vuelve a generar el CSV desde SQLite. El restablecimiento de la
contraseña para entrar en Wallo será una entrega aparte.

## Prueba autónoma

```sh
docker build --target base -t wcpr-deps Backend
python3 -m tools.copia.probar_portatil
```

También se puede definir `WALLO_TEST_IMAGE` con una imagen local que ya
contenga las dependencias del backend. Aplica las migraciones del árbol
actual en un contenedor nuevo, sin red exterior ni base del equipo.

## Recogida automática

Antes de instalar, desde el repositorio ejecutar
`bash tools/copia/director/fijar.sh "$SHA_DESPLEGADO"` con el commit completo
de la versión desplegada. Ejecutar los pasos siguientes desde el directorio
que devuelve. Repetir ambas cosas, fijar e instalar, tras cada despliegue con
migración. Si no, el manifiesto apunta a un código que no sabe restaurar esa
base. La tarea usará esa versión fija aunque cambie la rama del repositorio.
Si el código no conoce la migración de la base, la copia sale igual, porque guarda
los datos, pero con un aviso y con `migracion_conocida` a `false` en su manifiesto.
`comprobar` termina entonces con error, el portátil lo dice en su resultado y la
primera copia no se puede instalar: ese código no sirve para restaurar Wallo. El verificador
también compara las sumas exactas de SQLite con PostgreSQL.

Todo lo que crece va al SSD, montado en `/mnt/data`: las copias, sus temporales y el
estado en `/mnt/data/wallo-copia`, y lo del director (primera copia y versiones fijas)
en `/mnt/data/wallo-portatil`. En `/var/lib/wallo-copia` solo quedan la clave pública y
el programa de entrega, unos pocos KB fijos. La raíz del SSD es del usuario y `sshd`
exige que nadie más pueda cambiar la ruta de la clave. Si el SSD no está montado, cada
orden falla sin escribir nada, y el servicio lo dice en el diario y se reintenta.

El director prepara un único instalador privado con los ajustes del servidor.
En el servidor se instala la clave pública que devuelve el portátil. La cuenta
`wallo-copia` queda sin contraseña utilizable, sin grupos adicionales y sin
permiso para modificar las copias ni su clave. El usuario de Wallo genera el ZIP
diario a las 07:30 locales, con prioridad baja. Los ZIP son privados para ese
usuario y el grupo de entrega. La carpeta tiene el bit setgid para que los ZIP
nuevos hereden el grupo.

En un JSON privado fuera de Git se indican `servidor` y `portatil` (IPv4 de
Tailscale), `clave_servidor` y `clave_portatil` (líneas públicas Ed25519),
`usuario` (quien puede ejecutar Docker) y `contenedor` (PostgreSQL).
La preparación solo requiere los dos campos del servidor. Comprobar la clave
del servidor desde el propio servidor, nunca aceptarla de la red al conectar.

```sh
python3 -m tools.copia.windows.preparar "$AJUSTES" "$PRIVADO/instalar.ps1"
# Tras ejecutar el instalador en Windows y añadir la clave pública al JSON
sudo python3 -I tools/copia/servidor/instalar.py --ajustes "$AJUSTES"
# Para revocar el acceso y retirar las unidades, conservando el usuario y los ZIP
sudo python3 -I tools/copia/servidor/instalar.py --quitar
```

`--quitar` no necesita el SSD: si falta, se lanza desde cualquier copia del repositorio.

En Windows PowerShell 5.1, desde la carpeta donde se guardó el instalador,
usar `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\instalar.ps1`.
Añadir `-Quitar` para retirar la tarea sin borrar las copias ni la clave.
La carpeta es `%USERPROFILE%\WalloCopias`. La clave privada permanece en
`%USERPROFILE%\.wallo-ssh`. Si se pierde el equipo, revocar el acceso en el
servidor. Quien pueda usar esa clave desde la dirección autorizada puede leer
las copias publicadas y confirmar su recepción.

La tarea consulta cada hora durante la sesión y al entrar. `ultima -` descubre
la copia más reciente. `ultima SHA256` también confirma una copia publicada.
Si el servidor ya la ha retirado devuelve 3 y se repite sin acuse.
`dame NOMBRE` solo entrega un ZIP publicado e íntegro. El estado se escribe
en `/mnt/data/wallo-copia/estado/recibida.json` con `fecha` UTC del ZIP y
`sha256`. Comprobarlo cada semana hasta que exista el aviso en Wallo.
Tras una descarga válida se conservan las 30 últimas copias válidas, la primera
disponible de cada mes, la última sin aviso y las referencias del aviso abierto.
Una interrupción deja como máximo un archivo
`.parcial` que no cuenta como copia.

## Prueba aislada del servidor y del empaquetado

```sh
docker build -t wcpr-ssh - < tools/copia/servidor/Dockerfile.prueba
docker run --name wcpr-ssh-$$ --rm --network none -e WCPR_TEST=1 --tmpfs /mnt/data \
  -v "$PWD/tools/copia:/src/tools/copia:ro" -v "$PWD/Backend/app/core:/src/Backend/app/core:ro" -w /src wcpr-ssh \
  python -B -m tools.copia.servidor.probar_ssh
```

El servidor SSH, sus claves efímeras y el cliente de prueba viven en el
contenedor. En el portátil falta comprobar OpenSSH, el puerto 22, la tarea
sin privilegios ni ventana, batería, suspensión, corte de conexión, reintento,
acuse y apertura en Excel. El ensayo del contenedor no ejecuta PowerShell.

## Aviso de historial cambiado

De un movimiento en estado final (`BOOK`, `RJCT` o `CNCL`, sin distinguir
mayúsculas ni espacios alrededor, como en la aplicación) Wallo solo cambia la
categoría, lo que decide el usuario y lo que se calcula. Esas columnas están en
`EDITABLE`, en `portatil.py`. Todas las demás se vigilan, también las que se añadan
después: si una nueva la edita el usuario o la calcula Wallo, hay que añadirla ahí.
Si un movimiento falta, o un dato que tenía desaparece o es otro, la copia se publica
con un aviso y con `historial_cambiado` en su manifiesto. Que se complete un dato
vacío no es un daño. Los pagos pendientes no cuentan, porque se liquidan con otro
importe.

`original_account_id` y `original_status` se vigilan: dicen de dónde salió un
movimiento importado de un extracto, y sin ellas la importación no se puede deshacer.
Aplicar y deshacer un extracto cambian de cuenta movimientos cerrados, así que la
siguiente copia avisa las dos veces. Es legítimo: tras comprobar la operación, repetir
la creación con `--aceptar-menos`.

Cada copia se compara con la anterior. Si algo no coincide, la anterior pasa a ser
referencia y su nombre queda en `referencias`, en el manifiesto. Mientras dure el
aviso, las siguientes se comparan también con las referencias. De cada dato vale lo
que decía la más antigua que lo tenía, así que lo que se dañe durante el aviso no se
oculta al reparar lo primero: añade otra referencia. Las referencias no se borran del
servidor, aunque haya ya siete copias posteriores. El aviso se repite cada día y se
cierra solo cuando todo vuelve a coincidir. Si el cambio es legítimo, repetir la
creación con `--aceptar-menos`, que lo da todo por bueno. La copia nueva pasa a ser
la referencia.

La revisión semanal mira los últimos ocho días del diario. Una copia buena no
deja ninguna de estas líneas.

```sh
journalctl -u wallo-copia.service --since '-8 days' --no-pager \
  | grep -E 'Aviso|Bajada|Falló|Revis|Failed'
```

## Revisión de migraciones y fallos

La consulta independiente al origen y pg_dump leen la misma instantánea. La
creación rechaza una tabla esencial vacía incluso con `--aceptar-menos`.
Solo pasan sin revisar las columnas de tipo `boolean`, `date`, `numeric`,
`double precision` y los dos `timestamp`. Cualquier otra, también `uuid` y los
enteros, se revisa antes de incluir su tipo y nombre en `columnas.json`. También se bloquea al crear la copia porque el portátil guarda
los datos sin cifrar y una migración podría llegar sin pasar las pruebas.
Un JSON solo puede llevar como claves nombres de columnas ya revisadas, que es
lo que Wallo guarda. Los textos de una lista no se revisan. Sigue siendo necesario revisar el
contenido de las migraciones y evitar credenciales en texto libre.

Las copias dañadas y futuras se omiten con aviso y se conservan para investigar.
Si no queda ninguna válida, la copia sale con el aviso de que no se ha podido
comparar con nada.
Si falla el servicio, se reintenta a los diez y veinte minutos. Después systemd
se niega a relanzarlo durante una hora, pero `crear` se puede ejecutar a mano. En Windows
consultar `%USERPROFILE%\.wallo-ssh\resultado.txt` para el último resultado. Dice
`OK`, `AVISO` o `ERROR`, con la fecha UTC de la copia si la hay.
Mantener la revisión semanal del acuse hasta A4.
