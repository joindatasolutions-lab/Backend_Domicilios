"""Verifica devoluciones en PostgreSQL usando solo tablas temporales y rollback."""
from datetime import date

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import CurrentDomiciliario
from app.db.session import engine
from app.services.pedidos import (
    devolver_pedido_asignado, listar_pedidos_asignados,
    listar_pedidos_disponibles, resolver_novedad_pedido,
)


def verificar():
    actor = CurrentDomiciliario(id_empleado=7, empresa_id=3, sucursal_id=11,
                               usuario="prueba_devolucion", cargo="domiciliario")
    tablas = ("pedido", "entrega", "estado_entrega", "estado_pedido", "produccion",
              "estado_produccion", "barrio", "pedido_detalle", "producto",
              "producto_sucursal", "domicilio_auditoria", "domicilio_novedad")
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            schema = connection.dialect.identifier_preparer.quote(settings.db_schema)
            for tabla in tablas:
                connection.execute(text(f"CREATE TEMP TABLE {tabla} (LIKE {schema}.{tabla})"))
                # LIKE copies NOT NULL, but intentionally no production defaults/FKs.
                columns = connection.execute(text("""
                    select attname from pg_attribute
                    where attrelid = to_regclass(:tabla) and attnotnull and attnum > 0
                """), {"tabla": "pg_temp." + tabla}).scalars().all()
                for column in columns:
                    quoted = connection.dialect.identifier_preparer.quote(column)
                    connection.execute(text(f"ALTER TABLE pg_temp.{tabla} ALTER COLUMN {quoted} DROP NOT NULL"))
            connection.execute(text("CREATE TEMP SEQUENCE prueba_auditoria_seq"))
            connection.execute(text("ALTER TABLE pg_temp.domicilio_auditoria ALTER COLUMN id_audit SET DEFAULT nextval('pg_temp.prueba_auditoria_seq')"))
            fixture = [
                "INSERT INTO estado_entrega (id_estado_entrega,codigo) VALUES (1,'pendiente'),(2,'asignado'),(3,'en_ruta'),(4,'no_entregado'),(5,'entregado'),(6,'cancelado')",
                "INSERT INTO estado_pedido (id_estado_pedido,nombre_estado) VALUES (1,'Aprobado')",
                "INSERT INTO estado_produccion (id_estado_produccion,codigo,nombre) VALUES (1,'terminado','Terminado')",
                "INSERT INTO pedido (id_pedido,numero_pedido,empresa_id,sucursal_id,estado_pedido_id) VALUES (1,100,3,11,1)",
                "INSERT INTO produccion (id_produccion,pedido_id,empresa_id,sucursal_id,estado_produccion_id) VALUES (1,1,3,11,1)",
                "INSERT INTO entrega (id_entrega,pedido_id,produccionid,empresa_id,domiciliarioid,estadoentregaid,fechaentrega,fechaasignacion,fechasalida,direccion) VALUES (2,1,1,3,7,2,CURRENT_DATE,now(),now(),'Calle prueba')",
            ]
            for sql in fixture:
                connection.execute(text(sql))
            with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
                def disponibles():
                    return listar_pedidos_disponibles(db, empresa_id=3, sucursal_id=11, fecha=date.today())
                def asignados():
                    return listar_pedidos_asignados(db, domiciliario=actor, fecha=date.today())
                for estado in (2, 3):
                    db.execute(text("UPDATE entrega SET domiciliarioid=7, estadoentregaid=:estado, fechaasignacion=now(), fechasalida=now()"), {"estado": estado})
                    assert len(asignados()) == 1 and not disponibles()
                    assert devolver_pedido_asignado(db, numero_pedido=100, domiciliario=actor)["status"] == "ok"
                    assert not asignados() and len(disponibles()) == 1
                    row = db.execute(text("SELECT domiciliarioid,fechaasignacion,fechasalida FROM entrega")).one()
                    assert tuple(row) == (None, None, None)
                for estado in (5, 6):
                    db.execute(text("UPDATE entrega SET domiciliarioid=7, estadoentregaid=:estado"), {"estado": estado})
                    assert devolver_pedido_asignado(db, numero_pedido=100, domiciliario=actor)["status"] == "not_found"
                db.execute(text("UPDATE entrega SET domiciliarioid=7, estadoentregaid=4"))
                db.execute(text("INSERT INTO domicilio_novedad (id_novedad,empresa_id,sucursal_id,pedido_id,entrega_id,domiciliario_id,estado) VALUES (9,3,11,1,2,7,'abierta')"))
                response = resolver_novedad_pedido(db, numero_pedido=100, id_novedad=9,
                    domiciliario=actor, solucion="Verificacion temporal", nuevo_estado_pedido="pendiente")
                assert response["estado_novedad"] == "resuelta"
                assert not asignados() and len(disponibles()) == 1
                assert db.execute(text("SELECT count(*) FROM domicilio_auditoria WHERE actor_login='prueba_devolucion' AND estado_nuevo='pendiente'")).scalar_one() == 3
            print("OK: asignado/en_ruta -> disponibles; finales rechazados; novedad resuelta y liberada; auditoria verificada")
        finally:
            transaction.rollback()


if __name__ == "__main__":
    verificar()
