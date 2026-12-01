"""API de la tienda en línea (Parcial 2 - Programación V).

Se ejecuta en contenedores de ECS Fargate detrás de un Application Load
Balancer y guarda los datos en Amazon RDS for PostgreSQL.
"""
import logging
import os

import psycopg2
from flask import Flask, jsonify, request
from psycopg2.extras import RealDictCursor
from werkzeug.exceptions import HTTPException

# Los logs salen por stdout; ECS los envía a CloudWatch Logs (driver awslogs).
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("mi-tienda")

app = Flask(__name__)

VERSION = os.getenv("APP_VERSION", "local")
ALLOWED_ORIGIN = os.getenv("ALLOWED_ORIGIN", "*")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS productos (
    id      SERIAL PRIMARY KEY,
    nombre  VARCHAR(120)   NOT NULL,
    precio  NUMERIC(10, 2) NOT NULL CHECK (precio >= 0),
    stock   INTEGER        NOT NULL DEFAULT 0 CHECK (stock >= 0),
    creado  TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);
"""

PRODUCTOS_INICIALES = [
    ("Teclado mecánico", 49.99, 25),
    ("Mouse inalámbrico", 19.90, 40),
    ("Monitor 24 pulgadas", 139.00, 10),
]

_bd_inicializada = False


def conectar():
    """Abre una conexión a PostgreSQL con los datos de las variables de entorno.

    En AWS, DB_PASSWORD no está en el código ni en la plantilla: ECS la lee de
    AWS Secrets Manager al arrancar la tarea.
    """
    return psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "tienda"),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode=os.getenv("DB_SSLMODE", "require"),  # cifrado en tránsito hacia RDS
        connect_timeout=5,
    )


def inicializar_bd():
    """Crea la tabla y carga productos de ejemplo una sola vez.

    pg_advisory_xact_lock evita que dos contenedores que arrancan al mismo
    tiempo creen la tabla o inserten los datos de ejemplo dos veces.
    """
    global _bd_inicializada
    if _bd_inicializada:
        return
    with conectar() as con, con.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(4242);")
        cur.execute(ESQUEMA)
        cur.execute("SELECT COUNT(*) FROM productos;")
        if cur.fetchone()[0] == 0:
            cur.executemany(
                "INSERT INTO productos (nombre, precio, stock) VALUES (%s, %s, %s);",
                PRODUCTOS_INICIALES,
            )
            log.info("Base de datos inicializada con %d productos", len(PRODUCTOS_INICIALES))
    _bd_inicializada = True


@app.after_request
def cors(respuesta):
    """Permite que el frontend alojado en S3 (otro dominio) llame a la API."""
    respuesta.headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
    respuesta.headers["Access-Control-Allow-Headers"] = "Content-Type"
    respuesta.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return respuesta


@app.route("/")
def inicio():
    return jsonify(servicio="mi-tienda-api", version=VERSION, estado="ok")


@app.route("/health")
def health():
    """Health check del balanceador.

    No consulta la base de datos a propósito: si RDS tiene un problema, el ALB
    no debe matar contenedores sanos; esa falla la reportan las alarmas.
    """
    return jsonify(status="ok")


@app.route("/db")
def estado_bd():
    try:
        with conectar() as con, con.cursor() as cur:
            cur.execute("SELECT NOW(), version();")
            ahora, version = cur.fetchone()
        return jsonify(conexion="exitosa", hora_servidor=ahora.isoformat(), motor=version)
    except psycopg2.Error as error:
        log.error("ERROR de conexión a la base de datos: %s", error)
        return jsonify(conexion="fallida", detalle="No se pudo conectar a la base de datos"), 503


@app.route("/api/productos", methods=["GET"])
def listar_productos():
    inicializar_bd()
    with conectar() as con, con.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, nombre, precio::float AS precio, stock FROM productos ORDER BY id;")
        productos = cur.fetchall()
    return jsonify(productos=productos, total=len(productos))


def validar_producto(datos):
    """Devuelve (producto, None) si es válido o (None, mensaje_de_error)."""
    if not isinstance(datos, dict):
        return None, "El cuerpo debe ser un objeto JSON"
    nombre = datos.get("nombre")
    precio = datos.get("precio")
    stock = datos.get("stock", 0)
    if not isinstance(nombre, str) or not nombre.strip() or len(nombre) > 120:
        return None, "nombre es obligatorio (máximo 120 caracteres)"
    if isinstance(precio, bool) or not isinstance(precio, (int, float)) or precio < 0:
        return None, "precio debe ser un número mayor o igual a 0"
    if isinstance(stock, bool) or not isinstance(stock, int) or stock < 0:
        return None, "stock debe ser un entero mayor o igual a 0"
    return {"nombre": nombre.strip(), "precio": precio, "stock": stock}, None


@app.route("/api/productos", methods=["POST"])
def crear_producto():
    producto, error = validar_producto(request.get_json(silent=True))
    if error:
        return jsonify(error=error), 400
    inicializar_bd()
    with conectar() as con, con.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "INSERT INTO productos (nombre, precio, stock) VALUES (%(nombre)s, %(precio)s, %(stock)s) "
            "RETURNING id, nombre, precio::float AS precio, stock;",
            producto,
        )
        creado = cur.fetchone()
    log.info("Producto creado id=%s", creado["id"])
    return jsonify(creado), 201


@app.errorhandler(Exception)
def error_inesperado(error):
    if isinstance(error, HTTPException):  # 404, 405, etc. no son fallas del servidor
        return jsonify(error=error.description), error.code
    # La palabra ERROR la cuenta un filtro de métricas de CloudWatch -> alarma.
    log.exception("ERROR no controlado: %s", error)
    return jsonify(error="Error interno del servidor"), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
