"""Pruebas unitarias: corren en el pipeline antes de construir la imagen.

No necesitan base de datos: prueban las rutas que no la usan y la validación
de datos, que ocurre antes de conectarse.
"""
import pytest

from app import app, validar_producto


@pytest.fixture
def cliente():
    app.config["TESTING"] = True
    return app.test_client()


def test_inicio_responde_ok(cliente):
    r = cliente.get("/")
    assert r.status_code == 200
    assert r.get_json()["estado"] == "ok"


def test_health_no_depende_de_la_bd(cliente):
    r = cliente.get("/health")
    assert r.status_code == 200
    assert r.get_json() == {"status": "ok"}


def test_cabeceras_cors(cliente):
    r = cliente.get("/")
    assert "Access-Control-Allow-Origin" in r.headers


def test_ruta_inexistente_da_404(cliente):
    assert cliente.get("/no-existe").status_code == 404


@pytest.mark.parametrize("datos", [
    None,
    {},
    {"nombre": "", "precio": 10},
    {"nombre": "Silla", "precio": -1},
    {"nombre": "Silla", "precio": "diez"},
    {"nombre": "Silla", "precio": 10, "stock": -5},
    {"nombre": "x" * 121, "precio": 10},
])
def test_crear_producto_invalido_da_400(cliente, datos):
    r = cliente.post("/api/productos", json=datos)
    assert r.status_code == 400
    assert "error" in r.get_json()


def test_validar_producto_valido():
    producto, error = validar_producto({"nombre": "  Silla  ", "precio": 35.5, "stock": 3})
    assert error is None
    assert producto == {"nombre": "Silla", "precio": 35.5, "stock": 3}
