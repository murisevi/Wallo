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
pueden contener datos ya depurados, igualmente privados.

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
