"""
Permisos del editor de mapa (laboratorio/views.py: editar_mapa_laboratorio y
guardar_mapa_laboratorio; regla en users.helpers.puede_editar_mapa):

- Administrador: cualquier laboratorio.
- Laboratorista: solo los laboratorios a los que está asignado.
- Monitor: nunca (403), aunque esté asignado al laboratorio.
"""
import json

import pytest
from django.db import connection

from laboratorio.models import Laboratorio, Modulo
from users.models import Rol, Usuario

pytestmark = pytest.mark.django_db


@pytest.fixture
def otro_laboratorio(db):
    return Laboratorio.objects.create(nombre='Laboratorio de Física', ubicacion='Bloque 6 - Piso 1')


@pytest.fixture
def laboratorista_de_otro(otro_laboratorio, catalogos):
    """Laboratorista asignado solo a `otro_laboratorio`."""
    usuario = Usuario.objects.create_user(
        username='laboratorista_otro',
        password='clave12345',
        rol=Rol.objects.get(nombre='Laboratorista'),
        codigo='LAB_TEST_002',
    )
    otro_laboratorio.laboratoristas.add(usuario)
    return usuario


@pytest.fixture
def modulo(laboratorio):
    return Modulo.objects.create(nombre='M1', capacidad=2, laboratorio=laboratorio, posicion_x=10, posicion_y=10)


def _usuario(request, nombre):
    return request.getfixturevalue(nombre)


def _editar(client, laboratorio):
    return client.get(f'/laboratorio/{laboratorio.id}/editar-mapa/')


def _guardar(client, laboratorio, modulo, x=300, y=300):
    return client.post(
        f'/laboratorio/{laboratorio.id}/guardar-mapa/',
        data=json.dumps({'modulos': [{'id': modulo.id, 'x': x, 'y': y}]}),
        content_type='application/json',
    )


# ── La base de las pruebas ───────────────────────────────────────────────────

def test_las_pruebas_usan_sqlite_en_memoria():
    # config/settings_test.py: nunca db.sqlite3 ni PostgreSQL.
    assert connection.vendor == 'sqlite'
    assert 'memory' in str(connection.settings_dict['NAME'])


# ── Editor (/laboratorio/<id>/editar-mapa/) ──────────────────────────────────

@pytest.mark.parametrize('fixture_usuario, esperado', [
    ('usuario_admin', 200),
    ('usuario_laboratorista', 200),
    ('laboratorista_de_otro', 403),
    ('usuario_monitor', 403),
])
def test_editor_de_mapa(request, client, laboratorio, fixture_usuario, esperado):
    client.force_login(_usuario(request, fixture_usuario))

    assert _editar(client, laboratorio).status_code == esperado


def test_admin_entra_al_editor_de_cualquier_laboratorio(client, usuario_admin, laboratorio, otro_laboratorio):
    client.force_login(usuario_admin)

    assert _editar(client, laboratorio).status_code == 200
    assert _editar(client, otro_laboratorio).status_code == 200


def test_laboratorista_solo_entra_al_editor_de_su_laboratorio(client, laboratorista_de_otro, laboratorio, otro_laboratorio):
    client.force_login(laboratorista_de_otro)

    assert _editar(client, otro_laboratorio).status_code == 200
    assert _editar(client, laboratorio).status_code == 403


# ── Guardado (/laboratorio/<id>/guardar-mapa/) ───────────────────────────────

@pytest.mark.parametrize('fixture_usuario, esperado', [
    ('usuario_admin', 200),
    ('usuario_laboratorista', 200),
    ('laboratorista_de_otro', 403),
    ('usuario_monitor', 403),
])
def test_guardar_mapa(request, client, laboratorio, modulo, fixture_usuario, esperado):
    client.force_login(_usuario(request, fixture_usuario))

    response = _guardar(client, laboratorio, modulo)

    assert response.status_code == esperado
    modulo.refresh_from_db()
    if esperado == 200:
        assert response.json()['status'] == 'ok'
        assert (modulo.posicion_x, modulo.posicion_y) == (300, 300)
    else:
        # Un 403 no toca nada.
        assert (modulo.posicion_x, modulo.posicion_y) == (10, 10)


def test_admin_guarda_el_mapa_de_cualquier_laboratorio(client, usuario_admin, otro_laboratorio):
    modulo_otro = Modulo.objects.create(nombre='F1', capacidad=2, laboratorio=otro_laboratorio, posicion_x=10, posicion_y=10)
    client.force_login(usuario_admin)

    assert _guardar(client, otro_laboratorio, modulo_otro).status_code == 200


def test_laboratorista_guarda_el_mapa_de_su_laboratorio(client, laboratorista_de_otro, otro_laboratorio):
    modulo_otro = Modulo.objects.create(nombre='F1', capacidad=2, laboratorio=otro_laboratorio, posicion_x=10, posicion_y=10)
    client.force_login(laboratorista_de_otro)

    assert _guardar(client, otro_laboratorio, modulo_otro).status_code == 200
    modulo_otro.refresh_from_db()
    assert (modulo_otro.posicion_x, modulo_otro.posicion_y) == (300, 300)
