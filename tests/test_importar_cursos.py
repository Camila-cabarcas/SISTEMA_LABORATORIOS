"""
Importación de cursos (fase 4): solicitudes/services/importador_cursos.py y
solicitudes/views_importar_cursos.py (/solicitudes/cursos/importar/...).

Permisos (users.helpers.puede_importar_cursos + laboratorio comprobado en el
servidor en cada paso), reglas por fila y todo o nada.
"""
import io
from datetime import time

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from laboratorio.models import Laboratorio
from solicitudes.models import Curso, Profesor
from solicitudes.services.importador_cursos import ImportadorCursos, detectar_columnas
from solicitudes.views_importar_cursos import SESION_IMPORTACION

pytestmark = pytest.mark.django_db

URL = '/solicitudes/cursos/importar/'
ENCABEZADO = 'codigo,nombre,cedula_profesor,cantidad_estudiantes,dias,hora_inicio,hora_fin,seccion'
MAPEO = {'codigo': 'codigo', 'nombre': 'nombre', 'cedula_profesor': 'cedula_profesor',
         'cantidad_estudiantes': 'cantidad_estudiantes', 'dias': 'dias',
         'hora_inicio': 'hora_inicio', 'hora_fin': 'hora_fin', 'seccion': 'seccion'}


def _csv(*filas):
    """Filas de 4 columnas (codigo,nombre,cedula,cantidad) reciben un horario
    propio que no se cruza con el de las demás (lunes, una hora distinta por
    fila) y sección vacía (el `laboratorio` de las pruebas no tiene
    secciones). Las filas que ya traen las 8 columnas se dejan tal cual. Las
    pruebas de horario y secciones están en tests/test_horario_cursos.py."""
    completas = []
    for i, fila in enumerate(filas):
        if fila.count(',') == 3:
            fila += f',lu,{7 + i:02d}:00,{8 + i:02d}:00,'
        completas.append(fila)
    return '\n'.join([ENCABEZADO, *completas]).encode()


@pytest.fixture
def profesor(db):
    return Profesor.objects.create(nombre='Ana', apellido='Ruiz', cedula='111', correo='ana@udea.edu.co')


@pytest.fixture
def profesor_inactivo(db):
    return Profesor.objects.create(nombre='Luis', apellido='Gil', cedula='222', activo=False)


@pytest.fixture
def otro_laboratorio(db):
    return Laboratorio.objects.create(nombre='Laboratorio de Física', ubicacion='Bloque 6')


@pytest.fixture
def laboratorista_de_otro(otro_laboratorio, catalogos):
    from users.models import Rol, Usuario
    usuario = Usuario.objects.create_user(
        username='laboratorista_otro', password='clave12345',
        rol=Rol.objects.get(nombre='Laboratorista'), codigo='LAB_TEST_002',
    )
    otro_laboratorio.laboratoristas.add(usuario)
    return usuario


def _subir(client, laboratorio, contenido, nombre='cursos.csv'):
    return client.post(URL, {'archivo': SimpleUploadedFile(nombre, contenido), 'laboratorio': laboratorio.id})


def _confirmar_mapeo(client):
    """Envía el mapeo detectado (columna i → campo) como lo haría el formulario."""
    datos = client.session[SESION_IMPORTACION]
    post = {f'col_{i}': datos['mapeo'].get(col, '') for i, col in enumerate(datos['columnas'])}
    return client.post(f'{URL}mapear/', post)


def _importar(client, laboratorio, contenido, nombre='cursos.csv'):
    """Sube, confirma el mapeo, valida y guarda. Devuelve la respuesta de Validar."""
    assert _subir(client, laboratorio, contenido, nombre).status_code == 200
    assert _confirmar_mapeo(client).status_code == 302
    validacion = client.get(f'{URL}validar/')
    client.post(f'{URL}confirmar/')
    return validacion


# ── Permisos ─────────────────────────────────────────────────────────────────

class TestPermisos:

    def test_administrador_importa_en_cualquier_laboratorio(self, client, usuario_admin, otro_laboratorio, profesor):
        client.force_login(usuario_admin)
        assert client.get(URL).status_code == 200

        _importar(client, otro_laboratorio, _csv('FIS101,Física I,111,30'))

        curso = Curso.objects.get(codigo='FIS101')
        assert curso.laboratorio == otro_laboratorio

    def test_laboratorista_asignado_importa_en_su_laboratorio(self, client, usuario_laboratorista, laboratorio, otro_laboratorio, profesor):
        client.force_login(usuario_laboratorista)
        resp = client.get(URL)
        assert resp.status_code == 200
        # Solo se le ofrecen sus laboratorios.
        assert list(resp.context['form'].fields['laboratorio'].queryset) == [laboratorio]

        _importar(client, laboratorio, _csv('QUI101,Química I,111,25'))

        assert Curso.objects.get(codigo='QUI101').laboratorio == laboratorio

    def test_laboratorista_de_otro_laboratorio_recibe_403(self, client, laboratorista_de_otro, laboratorio, profesor):
        client.force_login(laboratorista_de_otro)

        resp = _subir(client, laboratorio, _csv('QUI101,Química I,111,25'))

        assert resp.status_code == 403
        assert SESION_IMPORTACION not in client.session
        assert not Curso.objects.exists()

    @pytest.mark.parametrize('paso, metodo', [
        ('mapear/', 'get'), ('mapear/', 'post'), ('validar/', 'get'), ('confirmar/', 'post'),
    ])
    def test_laboratorio_se_revalida_en_cada_paso(self, client, usuario_laboratorista, laboratorio,
                                                  otro_laboratorio, profesor, paso, metodo):
        # Sesión alterada (o asignación retirada): el laboratorio de la
        # importación ya no es del usuario → 403 en cualquier paso.
        client.force_login(usuario_laboratorista)
        _subir(client, laboratorio, _csv('QUI101,Química I,111,25'))
        _confirmar_mapeo(client)
        sesion = client.session
        sesion[SESION_IMPORTACION]['laboratorio_id'] = otro_laboratorio.id
        sesion.save()

        resp = getattr(client, metodo)(f'{URL}{paso}')

        assert resp.status_code == 403
        assert SESION_IMPORTACION not in client.session
        assert not Curso.objects.exists()

    def test_quitar_la_asignacion_corta_la_importacion(self, client, usuario_laboratorista, laboratorio, profesor):
        client.force_login(usuario_laboratorista)
        _subir(client, laboratorio, _csv('QUI101,Química I,111,25'))
        _confirmar_mapeo(client)
        laboratorio.laboratoristas.remove(usuario_laboratorista)

        assert client.post(f'{URL}confirmar/').status_code == 403
        assert not Curso.objects.exists()

    @pytest.mark.parametrize('fixture_usuario', ['usuario_monitor', 'usuario_estudiante'])
    @pytest.mark.parametrize('ruta, metodo', [
        ('', 'get'), ('', 'post'), ('mapear/', 'get'), ('validar/', 'get'),
        ('confirmar/', 'get'), ('confirmar/', 'post'), ('cancelar/', 'post'),
    ])
    def test_monitor_y_estudiante_reciben_403(self, request, client, laboratorio, fixture_usuario, ruta, metodo):
        client.force_login(request.getfixturevalue(fixture_usuario))
        datos = {'laboratorio': laboratorio.id} if metodo == 'post' else None

        assert getattr(client, metodo)(f'{URL}{ruta}', datos).status_code == 403

    def test_anonimo_va_al_login(self, client):
        resp = client.get(URL)
        assert resp.status_code == 302
        assert resp.url.startswith('/login/')

    def test_lista_de_cursos_enlaza_la_importacion(self, cliente_autenticado):
        assert b'id="btn-importar-cursos"' in cliente_autenticado.get('/solicitudes/cursos/').content


# ── Reglas por fila ──────────────────────────────────────────────────────────

class TestFilasValidas:

    def test_csv_crea_los_cursos_en_el_laboratorio_elegido(self, cliente_autenticado, laboratorio, profesor):
        validacion = _importar(cliente_autenticado, laboratorio, _csv(
            'QUI101,Química I,111,25',
            'QUI102,Química II,111,30',
        ))

        assert validacion.status_code == 200
        assert len(validacion.context['resumen']['nuevos']) == 2
        cursos = {c.codigo: c for c in Curso.objects.all()}
        assert set(cursos) == {'QUI101', 'QUI102'}
        assert (cursos['QUI102'].nombre, cursos['QUI102'].profesor, cursos['QUI102'].cantidad_estudiantes,
                cursos['QUI102'].laboratorio) == ('Química II', profesor, 30, laboratorio)

        reporte = cliente_autenticado.get(f'{URL}confirmar/')
        assert reporte.status_code == 200
        assert reporte.context['resumen']['laboratorio'] == laboratorio.nombre
        assert SESION_IMPORTACION not in cliente_autenticado.session

    def test_excel(self, cliente_autenticado, laboratorio, profesor):
        from openpyxl import Workbook
        libro = Workbook()
        hoja = libro.active
        hoja.append(ENCABEZADO.split(','))
        # Números como números y horas como celdas de hora de Excel
        # (llegan como "08:00:00").
        hoja.append(['QUI101', 'Química I', 111, 25, 'Lu, Mi', time(8, 0), time(10, 0), None])
        archivo = io.BytesIO()
        libro.save(archivo)

        _importar(cliente_autenticado, laboratorio, archivo.getvalue(), nombre='cursos.xlsx')

        curso = Curso.objects.get(codigo='QUI101')
        assert (curso.profesor, curso.cantidad_estudiantes) == (profesor, 25)
        assert (curso.dias, curso.hora_inicio, curso.hora_fin, curso.seccion) == (
            ['lu', 'mi'], time(8, 0), time(10, 0), None)

    def test_detecta_las_columnas_del_formato(self):
        assert detectar_columnas(ENCABEZADO.split(',')) == MAPEO

    def test_pdf_no_se_acepta(self, cliente_autenticado, laboratorio):
        resp = _subir(cliente_autenticado, laboratorio, b'%PDF-1.4', nombre='cursos.pdf')

        assert resp.status_code == 200
        assert 'archivo' in resp.context['form'].errors
        assert SESION_IMPORTACION not in cliente_autenticado.session


class TestActualizacion:

    def test_codigo_del_mismo_laboratorio_se_actualiza(self, cliente_autenticado, laboratorio, profesor):
        anterior = Profesor.objects.create(nombre='Pedro', apellido='Mora', cedula='333')
        curso = Curso.objects.create(codigo='QUI101', nombre='Viejo', profesor=anterior,
                                     cantidad_estudiantes=10, laboratorio=laboratorio)

        validacion = _importar(cliente_autenticado, laboratorio, _csv('QUI101,Química I,111,40'))

        assert len(validacion.context['resumen']['actualizados']) == 1
        assert Curso.objects.count() == 1
        curso.refresh_from_db()
        assert (curso.nombre, curso.profesor, curso.cantidad_estudiantes, curso.laboratorio) == (
            'Química I', profesor, 40, laboratorio)

    def test_codigo_sin_distinguir_mayusculas_actualiza_el_mismo_curso(self, cliente_autenticado, laboratorio, profesor):
        curso = Curso.objects.create(codigo='QUI101', nombre='Viejo', profesor=profesor,
                                     cantidad_estudiantes=10, laboratorio=laboratorio)

        _importar(cliente_autenticado, laboratorio, _csv('qui101,Química I,111,40'))

        assert list(Curso.objects.values_list('codigo', flat=True)) == ['QUI101']
        curso.refresh_from_db()
        assert curso.nombre == 'Química I'


class TestErrores:

    def _errores(self, validacion):
        return [(e['fila'], e['columna']) for e in validacion.context['resumen']['errores']]

    def test_profesor_inexistente(self, cliente_autenticado, laboratorio, profesor):
        validacion = _importar(cliente_autenticado, laboratorio, _csv('QUI101,Química I,999,25'))

        assert self._errores(validacion) == [(2, 'Cédula del profesor')]
        assert '999' in validacion.context['resumen']['errores'][0]['mensaje']
        assert not Curso.objects.exists()

    def test_profesor_inactivo(self, cliente_autenticado, laboratorio, profesor_inactivo):
        validacion = _importar(cliente_autenticado, laboratorio, _csv('QUI101,Química I,222,25'))

        assert self._errores(validacion) == [(2, 'Cédula del profesor')]
        assert 'no está activo' in validacion.context['resumen']['errores'][0]['mensaje']
        assert not Curso.objects.exists()

    def test_codigo_existente_en_otro_laboratorio(self, cliente_autenticado, laboratorio, otro_laboratorio, profesor):
        ajeno = Curso.objects.create(codigo='FIS101', nombre='Física I', profesor=profesor,
                                     cantidad_estudiantes=20, laboratorio=otro_laboratorio)

        validacion = _importar(cliente_autenticado, laboratorio, _csv('FIS101,Física cambiada,111,99'))

        assert self._errores(validacion) == [(2, 'Código')]
        assert otro_laboratorio.nombre in validacion.context['resumen']['errores'][0]['mensaje']
        ajeno.refresh_from_db()
        assert (ajeno.nombre, ajeno.cantidad_estudiantes, ajeno.laboratorio) == ('Física I', 20, otro_laboratorio)

    def test_codigo_existente_sin_laboratorio(self, cliente_autenticado, laboratorio, profesor):
        Curso.objects.create(codigo='GEN101', nombre='General', profesor=profesor, cantidad_estudiantes=20)

        validacion = _importar(cliente_autenticado, laboratorio, _csv('GEN101,General,111,20'))

        assert self._errores(validacion) == [(2, 'Código')]
        assert Curso.objects.get(codigo='GEN101').laboratorio is None

    @pytest.mark.parametrize('cantidad', ['0', '-3', 'abc', '2.5', ''])
    def test_cantidad_invalida(self, cliente_autenticado, laboratorio, profesor, cantidad):
        # La fila 3 es válida: así la columna nunca queda vacía entera (el
        # lector descarta las columnas sin ningún dato).
        validacion = _importar(cliente_autenticado, laboratorio, _csv(
            f'QUI101,Química I,111,{cantidad}',
            'QUI109,Otra,111,5',
        ))

        assert self._errores(validacion) == [(2, 'Cantidad de estudiantes')]
        assert not Curso.objects.exists()

    def test_codigo_y_nombre_obligatorios(self, cliente_autenticado, laboratorio, profesor):
        validacion = _importar(cliente_autenticado, laboratorio, _csv(
            ',,111,25',
            'QUI102,,111,25',
            'QUI103,Química III,111,25',
        ))

        assert self._errores(validacion) == [(2, 'Código'), (2, 'Nombre'), (3, 'Nombre')]
        assert not Curso.objects.exists()

    def test_codigo_repetido_en_el_archivo(self, cliente_autenticado, laboratorio, profesor):
        validacion = _importar(cliente_autenticado, laboratorio, _csv(
            'QUI101,Química I,111,25',
            'qui101,Química I bis,111,25',
        ))

        assert self._errores(validacion) == [(3, 'Código')]
        assert 'fila 2' in validacion.context['resumen']['errores'][0]['mensaje']
        assert not Curso.objects.exists()

    def test_tabla_de_errores_muestra_fila_columna_y_motivo(self, cliente_autenticado, laboratorio, profesor):
        validacion = _importar(cliente_autenticado, laboratorio, _csv('QUI101,Química I,999,0'))

        html = validacion.content.decode()
        assert 'id="tabla-errores"' in html
        assert '<td>2</td><td>Cédula del profesor</td>' in html
        assert '<td>2</td><td>Cantidad de estudiantes</td>' in html
        # El botón Guardar queda deshabilitado mientras haya errores.
        assert 'disabled' in html.split('id="form-confirmar"')[1].split('</form>')[0]


class TestTodoONada:

    def test_un_error_no_guarda_ninguna_fila(self, cliente_autenticado, laboratorio, profesor):
        existente = Curso.objects.create(codigo='QUI100', nombre='Viejo', profesor=profesor,
                                         cantidad_estudiantes=10, laboratorio=laboratorio)

        validacion = _importar(cliente_autenticado, laboratorio, _csv(
            'QUI100,Actualizado,111,50',   # válida (actualización)
            'QUI101,Química I,111,25',     # válida (nueva)
            'QUI102,Química II,999,25',    # profesor inexistente
        ))

        assert self._filas_con_error(validacion) == {4}
        assert list(Curso.objects.values_list('codigo', flat=True)) == ['QUI100']
        existente.refresh_from_db()
        assert (existente.nombre, existente.cantidad_estudiantes) == ('Viejo', 10)

    def test_confirmar_con_errores_vuelve_a_validar_sin_guardar(self, cliente_autenticado, laboratorio, profesor):
        _subir(cliente_autenticado, laboratorio, _csv('QUI101,Química I,111,25', 'QUI102,Química II,999,25'))
        _confirmar_mapeo(cliente_autenticado)

        resp = cliente_autenticado.post(f'{URL}confirmar/')

        assert resp.status_code == 302
        assert resp.url == f'{URL}validar/'
        assert not Curso.objects.exists()
        # La importación sigue en curso para revisar los errores.
        assert SESION_IMPORTACION in cliente_autenticado.session

    def test_se_revalida_al_guardar(self, cliente_autenticado, laboratorio, profesor):
        # Entre Validar y Guardar el profesor se desactiva: no se guarda nada.
        _subir(cliente_autenticado, laboratorio, _csv('QUI101,Química I,111,25'))
        _confirmar_mapeo(cliente_autenticado)
        assert not cliente_autenticado.get(f'{URL}validar/').context['resumen']['errores']
        profesor.activo = False
        profesor.save()

        cliente_autenticado.post(f'{URL}confirmar/')

        assert not Curso.objects.exists()

    @staticmethod
    def _filas_con_error(validacion):
        return {e['fila'] for e in validacion.context['resumen']['errores']}


# ── Servicio y cancelar ──────────────────────────────────────────────────────

def test_servicio_guardar_con_errores_no_escribe(laboratorio, profesor):
    archivo = SimpleUploadedFile('c.csv', _csv('QUI101,Química I,111,25', 'QUI102,Química II,111,0'))

    resultado = ImportadorCursos(archivo).guardar(MAPEO, laboratorio)

    assert resultado.guardado is False
    assert [e['fila'] for e in resultado.errores] == [3]
    assert not Curso.objects.exists()


def test_mapeo_incompleto_no_avanza(cliente_autenticado, laboratorio, profesor):
    _subir(cliente_autenticado, laboratorio, _csv('QUI101,Química I,111,25'))

    resp = cliente_autenticado.post(f'{URL}mapear/', {'col_0': 'codigo', 'col_1': 'nombre'})

    assert resp.status_code == 200
    assert any('Cédula del profesor' in e for e in resp.context['errores'])
    assert cliente_autenticado.get(f'{URL}validar/').status_code == 302


def test_cancelar_descarta_el_archivo(cliente_autenticado, laboratorio, profesor):
    _subir(cliente_autenticado, laboratorio, _csv('QUI101,Química I,111,25'))

    resp = cliente_autenticado.post(f'{URL}cancelar/', {'paso': 'importar'})

    assert resp.status_code == 302
    assert SESION_IMPORTACION not in cliente_autenticado.session
    assert not Curso.objects.exists()
