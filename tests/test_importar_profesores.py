"""
Importación de Profesores habilitados (solicitudes/services/importador_profesores.py
y solicitudes/views_profesores_excel.py, /usuarios/profesores/importar/...):
solo Administrador, reglas por fila y todo o nada.
"""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from laboratorio.models import Laboratorio
from solicitudes.models import Curso, Profesor
from solicitudes.views_profesores_excel import SESION_IMPORTACION
from users.models import Rol, Usuario

pytestmark = pytest.mark.django_db

URL = '/usuarios/profesores/importar/'
ENCABEZADO = 'cedula,nombre,apellido,correo,programa,activo'


def _csv(*filas):
    return '\n'.join([ENCABEZADO, *filas]).encode()


def _subir(client, contenido, nombre='profesores.csv'):
    return client.post(URL, {'archivo': SimpleUploadedFile(nombre, contenido)})


def _confirmar_mapeo(client):
    datos = client.session[SESION_IMPORTACION]
    return client.post(f'{URL}mapear/', {f'col_{i}': datos['mapeo'].get(col, '')
                                         for i, col in enumerate(datos['columnas'])})


def _importar(client, contenido, nombre='profesores.csv'):
    """Sube, confirma el mapeo, valida y guarda. Devuelve la respuesta de Validar."""
    assert _subir(client, contenido, nombre).status_code == 200
    assert _confirmar_mapeo(client).status_code == 302
    validacion = client.get(f'{URL}validar/')
    client.post(f'{URL}confirmar/')
    return validacion


def _errores(validacion):
    return [(e['fila'], e['columna']) for e in validacion.context['resumen']['errores']]


@pytest.fixture
def laboratorista_de_otro(catalogos):
    otro = Laboratorio.objects.create(nombre='Lab Física', ubicacion='B6')
    usuario = Usuario.objects.create_user(username='lab_otro', password='clave12345',
                                          rol=Rol.objects.get(nombre='Laboratorista'), codigo='LAB_OTRO')
    otro.laboratoristas.add(usuario)
    return usuario


# ── Permisos ─────────────────────────────────────────────────────────────────

class TestPermisos:

    def test_administrador_importa(self, cliente_autenticado):
        assert cliente_autenticado.get(URL).status_code == 200

        _importar(cliente_autenticado, _csv('111,Ana,Ruiz,ana@udea.edu.co,Química,sí'))

        assert Profesor.objects.get().nombre_completo == 'Ana Ruiz'

    @pytest.mark.parametrize('fixture_usuario', [
        'usuario_laboratorista', 'laboratorista_de_otro', 'usuario_monitor', 'usuario_estudiante',
    ])
    @pytest.mark.parametrize('ruta, metodo', [
        ('', 'get'), ('', 'post'), ('mapear/', 'get'), ('mapear/', 'post'), ('validar/', 'get'),
        ('confirmar/', 'get'), ('confirmar/', 'post'), ('cancelar/', 'post'),
    ])
    def test_otros_roles_reciben_403_en_todos_los_pasos(self, request, client, fixture_usuario, ruta, metodo):
        client.force_login(request.getfixturevalue(fixture_usuario))

        assert getattr(client, metodo)(f'{URL}{ruta}').status_code == 403

    def test_no_administrador_no_guarda_aunque_tenga_la_sesion(self, client, cliente_autenticado,
                                                               usuario_laboratorista):
        # Sesión preparada por un Administrador; luego entra un Laboratorista.
        _subir(cliente_autenticado, _csv('111,Ana,Ruiz,ana@udea.edu.co,,'))
        _confirmar_mapeo(cliente_autenticado)
        cliente_autenticado.force_login(usuario_laboratorista)

        assert cliente_autenticado.post(f'{URL}confirmar/').status_code == 403
        assert not Profesor.objects.exists()

    def test_anonimo_va_al_login(self, client):
        resp = client.get(URL)
        assert resp.status_code == 302
        assert resp.url.startswith('/login/')


# ── Reglas por fila ──────────────────────────────────────────────────────────

class TestFilas:

    def test_crea_profesores(self, cliente_autenticado):
        validacion = _importar(cliente_autenticado, _csv(
            '111,Ana,Ruiz,Ana.Ruiz@UdeA.edu.co,Química,sí',
            '222,Luis,Gil,luis@udea.edu.co,,no',
            '333,Eva,Paz,eva@udea.edu.co,,',          # activo vacío: nuevo queda activo
        ))

        assert _errores(validacion) == []
        assert len(validacion.context['resumen']['nuevos']) == 3
        por_cedula = {p.cedula: p for p in Profesor.objects.all()}
        assert (por_cedula['111'].correo, por_cedula['111'].programa, por_cedula['111'].activo) == (
            'ana.ruiz@udea.edu.co', 'Química', True)
        assert por_cedula['222'].activo is False
        assert por_cedula['333'].activo is True

    def test_cedula_existente_se_actualiza(self, cliente_autenticado):
        existente = Profesor.objects.create(nombre='Viejo', apellido='Nombre', cedula='111',
                                            correo='viejo@udea.edu.co', programa='Física')

        validacion = _importar(cliente_autenticado, _csv('111,Ana,Ruiz,ana@udea.edu.co,Química,no'))

        assert len(validacion.context['resumen']['actualizados']) == 1
        assert Profesor.objects.count() == 1
        existente.refresh_from_db()
        assert (existente.nombre, existente.apellido, existente.correo, existente.programa, existente.activo) == (
            'Ana', 'Ruiz', 'ana@udea.edu.co', 'Química', False)

    def test_activo_vacio_conserva_el_estado_del_existente(self, cliente_autenticado):
        inactivo = Profesor.objects.create(nombre='Luis', apellido='Gil', cedula='222', activo=False)

        _importar(cliente_autenticado, _csv('222,Luis,Gil,luis@udea.edu.co,,'))

        inactivo.refresh_from_db()
        assert inactivo.activo is False

    def test_cedula_repetida_en_el_archivo(self, cliente_autenticado):
        validacion = _importar(cliente_autenticado, _csv(
            '111,Ana,Ruiz,ana@udea.edu.co,,',
            '111,Otra,Persona,otra@udea.edu.co,,',
        ))

        assert _errores(validacion) == [(3, 'Cédula')]
        assert 'fila 2' in validacion.context['resumen']['errores'][0]['mensaje']
        assert not Profesor.objects.exists()

    @pytest.mark.parametrize('cedula', ['', '12A45', '1' * 21])
    def test_cedula_invalida(self, cliente_autenticado, cedula):
        validacion = _importar(cliente_autenticado, _csv(
            f'{cedula},Ana,Ruiz,ana@udea.edu.co,,',
        ))

        assert _errores(validacion) == [(2, 'Cédula')]
        assert not Profesor.objects.exists()

    @pytest.mark.parametrize('correo', ['ana@gmail.com', 'no-es-correo', ''])
    def test_correo_invalido(self, cliente_autenticado, correo):
        validacion = _importar(cliente_autenticado, _csv(
            f'111,Ana,Ruiz,{correo},,',
        ))

        assert _errores(validacion) == [(2, 'Correo')]
        assert not Profesor.objects.exists()

    def test_nombre_y_apellido_vacios(self, cliente_autenticado):
        validacion = _importar(cliente_autenticado, _csv(
            '111,,Ruiz,ana@udea.edu.co,,',
            '222,Luis,,luis@udea.edu.co,,',
        ))

        assert _errores(validacion) == [(2, 'Nombre'), (3, 'Apellido')]
        assert not Profesor.objects.exists()

    @pytest.mark.parametrize('activo', ['tal vez', '2', 'activa?'])
    def test_activo_invalido(self, cliente_autenticado, activo):
        validacion = _importar(cliente_autenticado, _csv(f'111,Ana,Ruiz,ana@udea.edu.co,,{activo}'))

        assert _errores(validacion) == [(2, 'Activo')]
        assert not Profesor.objects.exists()

    def test_tabla_de_errores_por_fila(self, cliente_autenticado):
        validacion = _importar(cliente_autenticado, _csv('111,Ana,Ruiz,ana@gmail.com,,quizás'))

        html = validacion.content.decode()
        assert 'id="tabla-errores"' in html
        assert '<td>2</td><td>Correo</td>' in html
        assert '<td>2</td><td>Activo</td>' in html
        assert 'disabled' in html.split('id="form-confirmar"')[1].split('</form>')[0]


class TestTodoONada:

    def test_un_error_no_guarda_ninguna_fila(self, cliente_autenticado):
        existente = Profesor.objects.create(nombre='Viejo', apellido='Nombre', cedula='111')

        _importar(cliente_autenticado, _csv(
            '111,Ana,Ruiz,ana@udea.edu.co,,',       # actualización válida
            '222,Luis,Gil,luis@udea.edu.co,,',      # nuevo válido
            '333,Eva,Paz,eva@hotmail.com,,',        # correo inválido
        ))

        assert list(Profesor.objects.values_list('cedula', flat=True)) == ['111']
        existente.refresh_from_db()
        assert existente.nombre == 'Viejo'

    def test_confirmar_con_errores_vuelve_a_validar(self, cliente_autenticado):
        _subir(cliente_autenticado, _csv('111,,Ruiz,ana@udea.edu.co,,'))
        _confirmar_mapeo(cliente_autenticado)

        resp = cliente_autenticado.post(f'{URL}confirmar/')

        assert resp.status_code == 302
        assert resp.url == f'{URL}validar/'
        assert not Profesor.objects.exists()
        assert SESION_IMPORTACION in cliente_autenticado.session

    def test_se_revalida_al_guardar(self, cliente_autenticado):
        # Entre Validar y Guardar alguien crea el profesor: se actualiza, no se duplica.
        _subir(cliente_autenticado, _csv('111,Ana,Ruiz,ana@udea.edu.co,,'))
        _confirmar_mapeo(cliente_autenticado)
        assert len(cliente_autenticado.get(f'{URL}validar/').context['resumen']['nuevos']) == 1
        Profesor.objects.create(nombre='Creado', apellido='Antes', cedula='111')

        cliente_autenticado.post(f'{URL}confirmar/')

        assert list(Profesor.objects.values_list('cedula', 'nombre')) == [('111', 'Ana')]

    def test_nunca_borra_profesores_ni_cursos(self, cliente_autenticado):
        fuera = Profesor.objects.create(nombre='No', apellido='Está', cedula='555')
        curso = Curso.objects.create(codigo='C1', nombre='Curso', profesor=fuera, cantidad_estudiantes=5)

        _importar(cliente_autenticado, _csv('111,Ana,Ruiz,ana@udea.edu.co,,'))

        assert set(Profesor.objects.values_list('cedula', flat=True)) == {'111', '555'}
        assert Curso.objects.filter(id=curso.id, profesor=fuera).exists()


# ── Formatos y otros pasos ───────────────────────────────────────────────────

def test_excel_y_reimportar_lo_exportado(cliente_autenticado):
    # El Excel que genera la exportación se puede volver a importar tal cual.
    Profesor.objects.create(nombre='Ana', apellido='Ruiz', cedula='111', correo='ana@udea.edu.co',
                            programa='Química')
    Profesor.objects.create(nombre='Luis', apellido='Gil', cedula='222', correo='luis@udea.edu.co', activo=False)
    exportado = b''.join(cliente_autenticado.post('/usuarios/profesores/exportar/').streaming_content)

    validacion = _importar(cliente_autenticado, exportado, nombre='profesores.xlsx')

    assert _errores(validacion) == []
    assert len(validacion.context['resumen']['actualizados']) == 2
    assert dict(Profesor.objects.values_list('cedula', 'activo')) == {'111': True, '222': False}


def test_excel_con_cedula_numerica(cliente_autenticado):
    from openpyxl import Workbook
    libro = Workbook()
    libro.active.append(ENCABEZADO.split(','))
    libro.active.append([1234567890, 'Ana', 'Ruiz', 'ana@udea.edu.co', None, 'Sí'])
    archivo = io.BytesIO()
    libro.save(archivo)

    _importar(cliente_autenticado, archivo.getvalue(), nombre='profesores.xlsx')

    assert Profesor.objects.get().cedula == '1234567890'


def test_mapeo_incompleto_no_avanza(cliente_autenticado):
    _subir(cliente_autenticado, _csv('111,Ana,Ruiz,ana@udea.edu.co,,'))

    resp = cliente_autenticado.post(f'{URL}mapear/', {'col_0': 'cedula', 'col_1': 'nombre'})

    assert resp.status_code == 200
    assert any('Correo' in e for e in resp.context['errores'])
    assert cliente_autenticado.get(f'{URL}validar/').status_code == 302


def test_cancelar_descarta_el_archivo(cliente_autenticado):
    _subir(cliente_autenticado, _csv('111,Ana,Ruiz,ana@udea.edu.co,,'))

    resp = cliente_autenticado.post(f'{URL}cancelar/', {'paso': 'importar'})

    assert resp.status_code == 302
    assert SESION_IMPORTACION not in cliente_autenticado.session
    assert not Profesor.objects.exists()


def test_pdf_no_se_acepta(cliente_autenticado):
    resp = _subir(cliente_autenticado, b'%PDF-1.4', nombre='profesores.pdf')

    assert 'archivo' in resp.context['form'].errors
