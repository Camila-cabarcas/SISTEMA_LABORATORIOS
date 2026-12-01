"""
Columnas vacías en todas las filas (lector común de las importaciones,
inventario/services/importador.py::_armar_tabla).

Una columna CON encabezado se conserva aunque no tenga ningún dato: aparece
en la vista previa y en el mapeo para que el usuario la asigne, y si el campo
es obligatorio la validación marca cada fila. Solo se descartan las columnas
sin encabezado ni datos.
"""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from inventario.services.importador import ImportadorInventario
from laboratorio.models import Division
from solicitudes.models import Curso, Profesor
from solicitudes.services.importador_cursos import ImportadorCursos
from solicitudes.services.importador_profesores import ImportadorProfesores

pytestmark = pytest.mark.django_db


def _archivo(texto, nombre='datos.csv'):
    return SimpleUploadedFile(nombre, texto.encode())


# ── Lector ───────────────────────────────────────────────────────────────────

class TestLector:

    def test_columna_con_encabezado_y_sin_datos_se_conserva(self):
        importador = ImportadorInventario(_archivo('Código,Nombre,Marca\nM-1,Multímetro,\nM-2,Osciloscopio,\n'))

        preview = importador.preview()

        assert [c['nombre'] for c in preview['columnas']] == ['Código', 'Nombre', 'Marca']
        assert preview['mapeo'] == {'Código': 'codigo', 'Nombre': 'nombre', 'Marca': 'marca'}
        assert preview['filas_numeradas'] == [(2, ['M-1', 'Multímetro', '']), (3, ['M-2', 'Osciloscopio', ''])]

    def test_columna_sin_encabezado_ni_datos_se_descarta(self):
        importador = ImportadorInventario(_archivo('Código,,Nombre\nM-1,,Multímetro\n'))

        assert list(importador.leer().columns) == ['Código', 'Nombre']

    def test_columna_sin_encabezado_con_datos_se_conserva(self):
        importador = ImportadorInventario(_archivo('Código,Nombre,\nM-1,Multímetro,nota\n'))

        assert list(importador.leer().columns) == ['Código', 'Nombre', 'Columna 3']

    def test_en_excel_tambien(self):
        from openpyxl import Workbook
        libro = Workbook()
        libro.active.append(['codigo', 'nombre', 'cedula_profesor', 'cantidad_estudiantes'])
        libro.active.append(['QUI101', 'Química', '111', None])
        archivo = io.BytesIO()
        libro.save(archivo)

        importador = ImportadorCursos(SimpleUploadedFile('cursos.xlsx', archivo.getvalue()))

        assert 'cantidad_estudiantes' in importador.preview()['mapeo'].values()

    def test_datos_de_sesion_conservan_la_columna(self):
        datos = ImportadorProfesores(_archivo('cedula,nombre,apellido,correo\n111,Ana,Ruiz,\n')).datos_sesion()

        assert datos['columnas'] == ['cedula', 'nombre', 'apellido', 'correo']
        assert datos['mapeo']['correo'] == 'correo'
        assert ImportadorProfesores.validar_mapeo(datos['mapeo'], datos['columnas']) == []


# ── Importaciones completas ──────────────────────────────────────────────────

def _flujo(client, url, archivo, datos_extra=None):
    """Sube, muestra el paso Mapear, confirma el mapeo detectado, valida y
    guarda. Devuelve (respuesta de Mapear, respuesta de Validar)."""
    from django.conf import settings  # noqa: F401
    resp = client.post(url, {'archivo': archivo, **(datos_extra or {})})
    assert resp.status_code == 200
    mapear = client.get(f'{url}mapear/')
    assert mapear.status_code == 200
    columnas = mapear.context['columnas']
    assert client.post(f'{url}mapear/', {f'col_{c["indice"]}': c['campo'] for c in columnas}).status_code == 302
    validacion = client.get(f'{url}validar/')
    client.post(f'{url}confirmar/')
    return mapear, validacion


def _errores(validacion):
    return [(e['fila'], e['columna']) for e in validacion.context['resumen']['errores']]


class TestCursos:

    URL = '/solicitudes/cursos/importar/'
    ENCABEZADO = 'codigo,nombre,cedula_profesor,cantidad_estudiantes,dias,hora_inicio,hora_fin,seccion'

    @pytest.fixture
    def profesor(self, db):
        return Profesor.objects.create(nombre='Ana', apellido='Ruiz', cedula='111')

    def test_obligatoria_vacia_aparece_en_el_mapeo_y_marca_cada_fila(self, cliente_autenticado, laboratorio,
                                                                     profesor):
        archivo = _archivo('\n'.join([self.ENCABEZADO,
                                      'QUI101,Química I,111,,lu,08:00,10:00,',
                                      'QUI102,Química II,111,,ma,08:00,10:00,']))

        mapear, validacion = _flujo(cliente_autenticado, self.URL, archivo, {'laboratorio': laboratorio.id})

        campos = {c['nombre']: c['campo'] for c in mapear.context['columnas']}
        assert campos['cantidad_estudiantes'] == 'cantidad_estudiantes'
        assert _errores(validacion) == [(2, 'Cantidad de estudiantes'), (3, 'Cantidad de estudiantes')]
        assert not Curso.objects.exists()

    def test_seccion_vacia_en_laboratorio_sin_secciones(self, cliente_autenticado, laboratorio, profesor):
        archivo = _archivo('\n'.join([self.ENCABEZADO, 'QUI101,Química I,111,20,lu,08:00,10:00,']))

        mapear, validacion = _flujo(cliente_autenticado, self.URL, archivo, {'laboratorio': laboratorio.id})

        assert 'seccion' in [c['campo'] for c in mapear.context['columnas']]
        assert _errores(validacion) == []
        assert Curso.objects.get().seccion is None

    def test_seccion_vacia_en_laboratorio_con_secciones(self, cliente_autenticado, laboratorio, profesor):
        Division.objects.create(laboratorio=laboratorio, nombre='Salón A', x=0, y=0, ancho=300, alto=300)
        archivo = _archivo('\n'.join([self.ENCABEZADO,
                                      'QUI101,Química I,111,20,lu,08:00,10:00,',
                                      'QUI102,Química II,111,20,ma,08:00,10:00,']))

        _, validacion = _flujo(cliente_autenticado, self.URL, archivo, {'laboratorio': laboratorio.id})

        assert _errores(validacion) == [(2, 'Sección'), (3, 'Sección')]
        assert not Curso.objects.exists()


class TestProfesores:

    URL = '/usuarios/profesores/importar/'

    def test_obligatoria_vacia_marca_cada_fila(self, cliente_autenticado):
        archivo = _archivo('cedula,nombre,apellido,correo,programa,activo\n111,Ana,Ruiz,,,\n222,Luis,Gil,,,\n')

        mapear, validacion = _flujo(cliente_autenticado, self.URL, archivo)

        assert [c['campo'] for c in mapear.context['columnas']] == [
            'cedula', 'nombre', 'apellido', 'correo', 'programa', 'activo']
        assert _errores(validacion) == [(2, 'Correo'), (3, 'Correo')]
        assert not Profesor.objects.exists()

    def test_opcionales_vacias_no_estorban(self, cliente_autenticado):
        archivo = _archivo('cedula,nombre,apellido,correo,programa,activo\n111,Ana,Ruiz,ana@udea.edu.co,,\n')

        _, validacion = _flujo(cliente_autenticado, self.URL, archivo)

        assert _errores(validacion) == []
        profesor = Profesor.objects.get()
        assert (profesor.programa, profesor.activo) == ('', True)


class TestInventario:

    def test_columna_opcional_vacia_se_importa(self, cliente_autenticado, laboratorio, catalogos):
        from inventario.models import ItemInventario

        archivo = _archivo('Código,Nombre,Marca\nM-1,Multímetro,\n')
        resp = cliente_autenticado.post('/inventario/importar/', {'archivo': archivo, 'laboratorio': laboratorio.id})

        assert resp.context['preview']['mapeo']['Marca'] == 'marca'
        cliente_autenticado.post('/inventario/importar/mapear/',
                                 {'col_0': 'codigo', 'col_1': 'nombre', 'col_2': 'marca'})
        cliente_autenticado.post('/inventario/importar/confirmar/')
        assert ItemInventario.objects.get().insumo.marca == ''
