"""
Exportaciones a Excel de insumos y cursos (laboratorio/views_exportar.py) y
de profesores (solicitudes/views_profesores_excel.py): permisos por rol,
contenido y nombre del archivo.
"""
import io
from datetime import date, time

import pytest
from django.utils.text import slugify
from openpyxl import load_workbook

from inventario.models import EstadoItem, Insumo, ItemInventario
from laboratorio.models import Division, Laboratorio
from solicitudes.models import Curso, Profesor
from users.models import Rol, Usuario

pytestmark = pytest.mark.django_db

URL_INSUMOS = '/laboratorio/exportar/insumos/'
URL_CURSOS = '/laboratorio/exportar/cursos/'
URL_PROFESORES = '/usuarios/profesores/exportar/'


@pytest.fixture
def otro_laboratorio(db):
    return Laboratorio.objects.create(nombre='Laboratorio de Física', ubicacion='Bloque 6')


@pytest.fixture
def laboratorista_de_otro(otro_laboratorio, catalogos):
    usuario = Usuario.objects.create_user(
        username='laboratorista_otro', password='clave12345',
        rol=Rol.objects.get(nombre='Laboratorista'), codigo='LAB_TEST_002',
    )
    otro_laboratorio.laboratoristas.add(usuario)
    return usuario


def _filas(resp):
    """Filas de datos de la primera hoja (sin encabezado ni el pie
    'Generado el ...')."""
    libro = load_workbook(io.BytesIO(b''.join(resp.streaming_content)))
    hoja = libro.active
    filas = [list(f) for f in hoja.iter_rows(values_only=True)]
    encabezado, datos = tuple(filas[0]), filas[1:]
    datos = [f for f in datos if any(c is not None for c in f) and not str(f[0] or '').startswith('Generado el')]
    return encabezado, datos


def _nombre_archivo(resp):
    return resp['Content-Disposition'].split('filename=')[1].strip('"')


def _login(client, request, fixture):
    if fixture != 'anonimo':
        client.force_login(request.getfixturevalue(fixture))


# ── Permisos ─────────────────────────────────────────────────────────────────

MATRIZ_LABORATORIO = [
    ('usuario_admin', 200),
    ('usuario_laboratorista', 200),   # asignado a `laboratorio`
    ('laboratorista_de_otro', 403),
    ('usuario_monitor', 200),         # asignado a `laboratorio`
    ('usuario_estudiante', 403),
    ('anonimo', 302),
]


@pytest.mark.parametrize('url', [URL_INSUMOS, URL_CURSOS])
@pytest.mark.parametrize('fixture, esperado', MATRIZ_LABORATORIO)
def test_permisos_por_laboratorio(request, client, laboratorio, url, fixture, esperado):
    _login(client, request, fixture)

    resp = client.post(url, {'laboratorio': laboratorio.id})

    assert resp.status_code == esperado
    if esperado == 302:
        assert resp.url.startswith('/login/')


@pytest.mark.parametrize('url', [URL_INSUMOS, URL_CURSOS])
class TestLaboratorioEnElServidor:

    def test_administrador_puede_exportar_otro_laboratorio_y_todos(self, client, usuario_admin, otro_laboratorio, url):
        client.force_login(usuario_admin)

        assert client.post(url, {'laboratorio': otro_laboratorio.id}).status_code == 200
        assert client.post(url, {'laboratorio': 'todos'}).status_code == 200

    def test_laboratorista_no_exporta_un_laboratorio_ajeno(self, client, usuario_laboratorista, otro_laboratorio, url):
        client.force_login(usuario_laboratorista)

        assert client.post(url, {'laboratorio': otro_laboratorio.id}).status_code == 403

    def test_monitor_no_exporta_un_laboratorio_ajeno(self, client, usuario_monitor, otro_laboratorio, url):
        client.force_login(usuario_monitor)

        assert client.post(url, {'laboratorio': otro_laboratorio.id}).status_code == 403

    def test_laboratorio_inexistente_404(self, cliente_autenticado, url):
        assert cliente_autenticado.post(url, {'laboratorio': 9999}).status_code == 404
        assert cliente_autenticado.post(url, {'laboratorio': 'abc'}).status_code == 404

    def test_solo_post(self, cliente_autenticado, laboratorio, url):
        assert cliente_autenticado.get(url, {'laboratorio': laboratorio.id}).status_code == 405


@pytest.mark.parametrize('fixture, esperado', [
    ('usuario_admin', 200),
    ('usuario_laboratorista', 403),
    ('laboratorista_de_otro', 403),
    ('usuario_monitor', 403),
    ('usuario_estudiante', 403),
    ('anonimo', 302),
])
def test_permisos_profesores(request, client, fixture, esperado):
    _login(client, request, fixture)

    resp = client.post(URL_PROFESORES)

    assert resp.status_code == esperado


# ── Insumos ──────────────────────────────────────────────────────────────────

class TestInsumos:

    @pytest.fixture
    def inventario(self, laboratorio, otro_laboratorio, catalogos):
        EstadoItem.objects.get_or_create(nombre='Mantenimiento')
        estado = {e.nombre: e for e in EstadoItem.objects.all()}
        multimetro = Insumo.objects.create(nombre='Multímetro', marca='Fluke', descripcion='Digital',
                                           laboratorio=laboratorio, tipo='herramienta')
        for codigo, nombre_estado in [('M-1', 'Disponible'), ('M-2', 'Disponible'), ('M-3', 'Prestado'),
                                      ('M-4', 'Dañado'), ('M-5', 'Mantenimiento'), ('M-6', 'Perdido')]:
            ItemInventario.objects.create(codigo=codigo, insumo=multimetro, estado=estado[nombre_estado],
                                          laboratorio=laboratorio)
        # Ítems del mismo insumo en otro laboratorio: no cuentan.
        ItemInventario.objects.create(codigo='M-OTRO-1', insumo=multimetro, estado=estado['Disponible'],
                                      laboratorio=otro_laboratorio)
        ItemInventario.objects.create(codigo='M-OTRO-2', insumo=multimetro, estado=estado['Dañado'],
                                      laboratorio=otro_laboratorio)
        Insumo.objects.create(nombre='Guantes', marca='', descripcion='', laboratorio=laboratorio, tipo='consumible')
        Insumo.objects.create(nombre='Osciloscopio', laboratorio=otro_laboratorio)
        return multimetro

    def test_conteo_solo_con_items_del_laboratorio(self, cliente_autenticado, laboratorio, inventario):
        encabezado, filas = _filas(cliente_autenticado.post(URL_INSUMOS, {'laboratorio': laboratorio.id}))

        assert encabezado == ('Laboratorio', 'Insumo', 'Marca', 'Descripción', 'Tipo', 'Total',
                              'Disponible', 'Prestado', 'Dañado', 'Mantenimiento', 'Perdido')
        por_nombre = {f[1]: f for f in filas}
        assert set(por_nombre) == {'Multímetro', 'Guantes'}  # Osciloscopio es de otro laboratorio
        assert por_nombre['Multímetro'] == [laboratorio.nombre, 'Multímetro', 'Fluke', 'Digital', 'Herramienta',
                                            6, 2, 1, 1, 1, 1]

    def test_insumo_sin_items_sale_con_cero(self, cliente_autenticado, laboratorio, inventario):
        _, filas = _filas(cliente_autenticado.post(URL_INSUMOS, {'laboratorio': laboratorio.id}))

        guantes = next(f for f in filas if f[1] == 'Guantes')
        assert guantes[4:] == ['Consumible', 0, 0, 0, 0, 0, 0]

    def test_todos_separa_por_laboratorio(self, cliente_autenticado, laboratorio, otro_laboratorio, inventario):
        _, filas = _filas(cliente_autenticado.post(URL_INSUMOS, {'laboratorio': 'todos'}))

        multimetro_otro = next(f for f in filas if f[0] == otro_laboratorio.nombre and f[1] == 'Multímetro')
        assert multimetro_otro[5:] == [2, 1, 0, 1, 0, 0]
        assert {(f[0], f[1]) for f in filas} == {
            (laboratorio.nombre, 'Multímetro'), (laboratorio.nombre, 'Guantes'),
            (otro_laboratorio.nombre, 'Multímetro'), (otro_laboratorio.nombre, 'Osciloscopio'),
        }

    def test_todos_para_el_laboratorista_son_solo_los_suyos(self, client, usuario_laboratorista, laboratorio, inventario):
        client.force_login(usuario_laboratorista)

        _, filas = _filas(client.post(URL_INSUMOS, {'laboratorio': 'todos'}))

        assert {f[0] for f in filas} == {laboratorio.nombre}

    def test_nombre_del_archivo(self, cliente_autenticado, laboratorio):
        resp = cliente_autenticado.post(URL_INSUMOS, {'laboratorio': laboratorio.id})

        hoy = date.today().isoformat()
        assert _nombre_archivo(resp) == f'insumos_{slugify(laboratorio.nombre)}_{hoy}.xlsx'
        assert resp['Content-Type'] == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        assert _nombre_archivo(cliente_autenticado.post(URL_INSUMOS, {'laboratorio': 'todos'})) == f'insumos_todos_{hoy}.xlsx'


# ── Cursos ───────────────────────────────────────────────────────────────────

class TestCursos:

    @pytest.fixture
    def cursos(self, laboratorio, otro_laboratorio, catalogos):
        profesor = Profesor.objects.create(nombre='Ana', apellido='Ruiz', cedula='111')
        salon = Division.objects.create(laboratorio=laboratorio, nombre='Salón A', x=0, y=0, ancho=300, alto=300)
        Curso.objects.create(codigo='QUI-101', nombre='Química I', profesor=profesor, cantidad_estudiantes=20,
                             laboratorio=laboratorio, dias=['lu', 'mi'], hora_inicio=time(8, 0),
                             hora_fin=time(10, 0), seccion=salon)
        Curso.objects.create(codigo='FIS-101', nombre='Física I', profesor=profesor, cantidad_estudiantes=25,
                             laboratorio=otro_laboratorio, dias=['vi'], hora_inicio=time(14, 0),
                             hora_fin=time(16, 0))
        Curso.objects.create(codigo='LIBRE-1', nombre='Sin laboratorio', profesor=profesor, cantidad_estudiantes=5)

    def test_columnas_de_horario_y_seccion_completas(self, cliente_autenticado, laboratorio, cursos):
        encabezado, filas = _filas(cliente_autenticado.post(URL_CURSOS, {'laboratorio': laboratorio.id}))

        assert encabezado == ('Código', 'Nombre', 'Cédula profesor', 'Profesor', 'Cantidad de estudiantes',
                              'Días', 'Hora de inicio', 'Hora de fin', 'Sección', 'Laboratorio')
        assert filas == [['QUI-101', 'Química I', '111', 'Ana Ruiz', 20, 'lu, mi', '08:00', '10:00', 'Salón A',
                          laboratorio.nombre]]

    def test_sin_seccion_la_celda_va_vacia(self, cliente_autenticado, otro_laboratorio, cursos):
        _, filas = _filas(cliente_autenticado.post(URL_CURSOS, {'laboratorio': otro_laboratorio.id}))

        assert filas == [['FIS-101', 'Física I', '111', 'Ana Ruiz', 25, 'vi', '14:00', '16:00', None,
                          otro_laboratorio.nombre]]

    def test_administrador_todos_incluye_cursos_sin_laboratorio(self, cliente_autenticado, cursos):
        _, filas = _filas(cliente_autenticado.post(URL_CURSOS, {'laboratorio': 'todos'}))

        assert {f[0] for f in filas} == {'QUI-101', 'FIS-101', 'LIBRE-1'}

    def test_laboratorista_todos_solo_sus_cursos(self, client, usuario_laboratorista, cursos):
        client.force_login(usuario_laboratorista)

        _, filas = _filas(client.post(URL_CURSOS, {'laboratorio': 'todos'}))

        assert [f[0] for f in filas] == ['QUI-101']

    def test_sin_pie_para_poder_reimportar(self, cliente_autenticado, laboratorio, cursos):
        libro = load_workbook(io.BytesIO(b''.join(
            cliente_autenticado.post(URL_CURSOS, {'laboratorio': laboratorio.id}).streaming_content)))

        assert libro.active.max_row == 2  # encabezado + 1 curso, sin "Generado el ..."

    def test_el_archivo_se_puede_volver_a_importar(self):
        # Los encabezados son los que reconoce la importación de cursos.
        from solicitudes.services.importador_cursos import detectar_columnas
        from utils.excel_export import COLUMNAS_CURSOS

        assert set(detectar_columnas(COLUMNAS_CURSOS).values()) == {
            'codigo', 'nombre', 'cedula_profesor', 'cantidad_estudiantes', 'dias', 'hora_inicio', 'hora_fin',
            'seccion'}

    def test_nombre_del_archivo(self, cliente_autenticado, laboratorio):
        resp = cliente_autenticado.post(URL_CURSOS, {'laboratorio': laboratorio.id})

        assert _nombre_archivo(resp) == f'cursos_{slugify(laboratorio.nombre)}_{date.today().isoformat()}.xlsx'


# ── Profesores ───────────────────────────────────────────────────────────────

class TestProfesores:

    def test_columnas_y_contenido(self, cliente_autenticado):
        Profesor.objects.create(nombre='Ana', apellido='Ruiz', cedula='111', correo='ana@udea.edu.co',
                                programa='Química')
        Profesor.objects.create(nombre='Luis', apellido='Gil', cedula='222', activo=False)

        encabezado, filas = _filas(cliente_autenticado.post(URL_PROFESORES))

        assert encabezado == ('Cédula', 'Nombre', 'Apellido', 'Correo', 'Programa', 'Activo')
        assert filas == [['222', 'Luis', 'Gil', None, None, 'No'],
                         ['111', 'Ana', 'Ruiz', 'ana@udea.edu.co', 'Química', 'Sí']]

    def test_nombre_del_archivo(self, cliente_autenticado):
        resp = cliente_autenticado.post(URL_PROFESORES)

        assert _nombre_archivo(resp) == f'profesores_{date.today().isoformat()}.xlsx'


# ── Botones ──────────────────────────────────────────────────────────────────

def test_botones_de_exportar(cliente_autenticado, laboratorio):
    assert b'id="form-exportar-profesores"' in cliente_autenticado.get('/usuarios/profesores/').content
    assert b'id="btn-importar-profesores"' in cliente_autenticado.get('/usuarios/profesores/').content
    assert b'id="form-exportar-cursos"' in cliente_autenticado.get('/solicitudes/cursos/').content
    assert b'id="form-exportar-insumos"' in cliente_autenticado.get('/inventario/items/').content
    detalle = f'/laboratorio/{laboratorio.id}/'
    assert b'id="form-exportar-insumos"' in cliente_autenticado.get(detalle, {'seccion': 'inventario'}).content
    assert b'id="form-exportar-cursos"' in cliente_autenticado.get(detalle, {'seccion': 'cursos'}).content
