from unittest.mock import MagicMock

import pytest

from app.core.security import CurrentDomiciliario
from app.services.pedidos import devolver_pedido_asignado, resolver_novedad_pedido


@pytest.fixture
def actor():
    return CurrentDomiciliario(id_empleado=7, empresa_id=3, sucursal_id=11,
                              usuario="mateo", cargo="domiciliario")


def result(*, scalar=None, rows=None, row=None):
    r = MagicMock()
    r.scalar_one_or_none.return_value = scalar
    r.scalar_one.return_value = scalar
    r.mappings.return_value.all.return_value = rows
    r.mappings.return_value.one_or_none.return_value = row
    r.mappings.return_value.one.return_value = row
    return r


@pytest.mark.parametrize("estado", ["asignado", "en_ruta"])
def test_devolver_limpia_asignacion_y_audita(actor, estado):
    db = MagicMock()
    pedido = dict(id_pedido=1, numero_pedido=100, sucursal_id=11,
                  id_entrega=2, estado_actual=estado)
    db.execute.side_effect = [result(scalar=1), result(rows=[pedido]),
                              result(), result(), result()]
    response = devolver_pedido_asignado(db, numero_pedido=100, domiciliario=actor)
    assert response["estado"] == "pendiente"
    assert response["domiciliario_id"] is None
    calls = db.execute.call_args_list
    lookup = str(calls[1].args[0])
    assert "ee.codigo in ('asignado', 'en_ruta')" in lookup
    assert "e.domiciliarioid = :domiciliario_id" in lookup
    assert "p.empresa_id = :empresa_id" in lookup
    assert calls[1].args[1] == dict(empresa_id=3, numero_pedido=100,
                                  domiciliario_id=7, sucursal_id=11)
    update = str(calls[3].args[0])
    for field in ("domiciliarioid", "fechaasignacion", "fechasalida"):
        assert f"{field} = null" in update
    assert "DEVOLVER_DOMICILIO" in str(calls[4].args[0])
    assert calls[4].args[1]["estado_anterior"] == estado
    assert calls[4].args[1]["actor_login"] == "mateo"
    db.commit.assert_called_once()


def test_devolver_rechaza_sucursal_distinta(actor):
    db = MagicMock()
    response = devolver_pedido_asignado(db, numero_pedido=100,
                                       domiciliario=actor, sucursal_id=12)
    assert response["status"] == "not_found"
    db.execute.assert_not_called()


def test_devolver_sin_candidato_no_escribe(actor):
    db = MagicMock()
    db.execute.side_effect = [result(scalar=1), result(rows=[])]
    assert devolver_pedido_asignado(db, numero_pedido=100,
                                   domiciliario=actor)["status"] == "not_found"
    db.commit.assert_not_called()
    assert db.execute.call_count == 2


def test_devolver_novedad_abierta_exige_resolucion(actor):
    db = MagicMock()
    db.execute.side_effect = [result(scalar=1), result(rows=[{"id_entrega": 2}]),
                              result(scalar=1)]
    response = devolver_pedido_asignado(db, numero_pedido=100, domiciliario=actor)
    assert response["status"] == "not_found"
    assert "Resuelva" in response["message"]
    db.commit.assert_not_called()


def novedad(estado="no_entregado", propietario=7):
    return dict(id_novedad=9, estado_novedad="abierta", domiciliarioid=propietario,
                estado_actual=estado, entrega_id=2, pedido_id=1, sucursal_id=11)


@pytest.mark.parametrize("estado,propietario", [
    ("entregado", 7), ("cancelado", 7), ("cancelada", 7), ("en_ruta", 8),
])
def test_resolver_no_libera_finalizados_o_reasignados(actor, estado, propietario):
    db = MagicMock()
    db.execute.return_value = result(row=novedad(estado, propietario))
    response = resolver_novedad_pedido(db, numero_pedido=100, id_novedad=9,
        domiciliario=actor, solucion="Devolver", nuevo_estado_pedido="pendiente")
    assert response["status"] == "invalid_transition"
    assert db.execute.call_count == 1
    db.commit.assert_not_called()


def test_resolver_libera_y_resuelve_en_un_commit(actor):
    db = MagicMock()
    db.execute.side_effect = [result(row=novedad()), result(scalar=1), result(),
                              result(scalar=22), result(row={"resuelta_en": "2026-12-05"})]
    response = resolver_novedad_pedido(db, numero_pedido=100, id_novedad=9,
        domiciliario=actor, solucion="Devolver", nuevo_estado_pedido="pendiente")
    assert response["estado_pedido"] == "pendiente"
    assert response["estado_novedad"] == "resuelta"
    calls = db.execute.call_args_list
    update = str(calls[2].args[0])
    for field in ("domiciliarioid", "fechaasignacion", "fechasalida"):
        assert f"{field} = null" in update
    assert "fechaentrega = null" not in update  # Preserve legacy scheduled date.
    assert calls[3].args[1]["estado_anterior"] == "no_entregado"
    assert calls[3].args[1]["actor_login"] == "mateo"
    assert "estado = 'resuelta'" in str(calls[4].args[0])
    db.commit.assert_called_once()


def test_fallo_resolviendo_no_confirma_devolucion(actor):
    db = MagicMock()
    db.execute.side_effect = [result(row=novedad()), result(scalar=1), result(),
                              result(scalar=22), RuntimeError("fallo al resolver")]
    with pytest.raises(RuntimeError):
        resolver_novedad_pedido(db, numero_pedido=100, id_novedad=9,
            domiciliario=actor, solucion="Devolver", nuevo_estado_pedido="pendiente")
    db.commit.assert_not_called()
