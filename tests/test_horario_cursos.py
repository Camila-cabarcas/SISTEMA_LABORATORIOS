"""
Horario semanal y sección de los cursos (solicitudes/services/horario_cursos.py):
cruces entre cursos, bloqueo de módulos, API de disponibilidad, reservas de
estudiante e importación con las columnas dias/hora_inicio/hora_fin/seccion.
"""
import json
from datetime import date, time, timedelta

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from laboratorio.models import Division, HorarioLaboratorio, Laboratorio, Modulo
from solicitudes.models import Curso, Profesor, SolicitudReserva
from solicitudes.services.horario_cursos import cursos_en_horario, modulos_bloqueados
from solicitudes.views_importar_cursos import SESION_IMPORTACION

pytestmark = pytest.mark.django_db

URL_IMPORTAR = '/solicitudes/cursos/importar/'
ENCABEZADO = 'codigo,nombre,cedula_profesor,cantidad_estudiantes,dias,hora_inicio,hora_fin,seccion'


def _proximo_lunes():
    dia = date.today() + timedelta(days=1)
    while dia.weekday() != 0:
        dia += timedelta(days=1)
    return dia


# ── Datos ────────────────────────────────────────────────────────────────────

@pytest.fixture
def profesor(db):
    return Profesor.objects.create(nombre='Ana', apellido='Ruiz', cedula='111', correo='ana@udea.edu.co')


@pytest.fixture
def lab_secciones(db):
    """Laboratorio con dos secciones y dos módulos en cada una."""
    lab = Laboratorio.objects.create(nombre='Lab Electrónica', ubicacion='Bloque 20')
    a = Division.objects.create(laboratorio=lab, nombre='Salón A', x=0, y=0, ancho=300, alto=300)
    b = Division.objects.create(laboratorio=lab, nombre='Salón B', x=400, y=0, ancho=300, alto=300)
    modulos = {
        'a1': Modulo.objects.create(nombre='A1', capacidad=2, laboratorio=lab, division=a),
        'a2': Modulo.objects.create(nombre='A2', capacidad=2, laboratorio=lab, division=a),
        'b1': Modulo.objects.create(nombre='B1', capacidad=2, laboratorio=lab, division=b),
        'b2': Modulo.objects.create(nombre='B2', capacidad=2, laboratorio=lab, division=b),
    }
    return {'lab': lab, 'a': a, 'b': b, **modulos}


@pytest.fixture
def lab_sin_secciones(db):
    lab = Laboratorio.objects.create(nombre='Lab Química', ubicacion='Bloque 5')
    modulos = [Modulo.objects.create(nombre=f'M{i}', capacidad=2, laboratorio=lab) for i in range(3)]
    return {'lab': lab, 'modulos': modulos}


def _curso(codigo, lab, profesor, dias=('lu',), inicio=time(8, 0), fin=time(10, 0), seccion=None):
    return Curso.objects.create(
        codigo=codigo, nombre=f'Curso {codigo}', profesor=profesor, cantidad_estudiantes=20,
        laboratorio=lab, dias=list(dias), hora_inicio=inicio, hora_fin=fin, seccion=seccion,
    )


def _nuevo_curso(codigo, lab, profesor, **horario):
    """Curso sin guardar, con horario, para probar Curso.full_clean()."""
    return Curso(codigo=codigo, nombre=f'Curso {codigo}', profesor=profesor, cantidad_estudiantes=20,
                 laboratorio=lab, **horario)


# ── Modelo ───────────────────────────────────────────────────────────────────

class TestModelo:

    def test_hora_fin_debe_ser_posterior(self, lab_sin_secciones, profesor):
        curso = _nuevo_curso('C1', lab_sin_secciones['lab'], profesor,
                             dias=['lu'], hora_inicio=time(10, 0), hora_fin=time(8, 0))
        with pytest.raises(ValidationError) as e:
            curso.full_clean()
        assert 'hora_fin' in e.value.message_dict

    def test_seccion_debe_ser_del_laboratorio_del_curso(self, lab_secciones, lab_sin_secciones, profesor):
        curso = _nuevo_curso('C1', lab_sin_secciones['lab'], profesor, dias=['lu'],
                             hora_inicio=time(8, 0), hora_fin=time(10, 0), seccion=lab_secciones['a'])
        with pytest.raises(ValidationError) as e:
            curso.full_clean()
        assert 'seccion' in e.value.message_dict

    def test_dias_invalidos(self, lab_sin_secciones, profesor):
        curso = _nuevo_curso('C1', lab_sin_secciones['lab'], profesor,
                             dias=['lunes'], hora_inicio=time(8, 0), hora_fin=time(10, 0))
        with pytest.raises(ValidationError) as e:
            curso.full_clean()
        assert 'dias' in e.value.message_dict

    def test_horario_incompleto(self, lab_sin_secciones, profesor):
        curso = _nuevo_curso('C1', lab_sin_secciones['lab'], profesor, dias=['lu'])
        with pytest.raises(ValidationError):
            curso.full_clean()

    def test_sin_horario_es_valido(self, lab_sin_secciones, profesor):
        # Cursos anteriores a la regla: sin horario, no bloquean nada.
        _nuevo_curso('C1', lab_sin_secciones['lab'], profesor).full_clean()

    def test_cruce_en_la_misma_seccion(self, lab_secciones, profesor):
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])
        otro = _nuevo_curso('C2', lab_secciones['lab'], profesor, dias=['lu', 'mi'],
                            hora_inicio=time(9, 0), hora_fin=time(11, 0), seccion=lab_secciones['a'])
        with pytest.raises(ValidationError) as e:
            otro.full_clean()
        assert 'C1' in str(e.value)

    def test_misma_hora_en_otra_seccion_no_se_cruza(self, lab_secciones, profesor):
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])
        _nuevo_curso('C2', lab_secciones['lab'], profesor, dias=['lu'],
                     hora_inicio=time(8, 0), hora_fin=time(10, 0), seccion=lab_secciones['b']).full_clean()

    def test_cruce_en_laboratorio_sin_secciones(self, lab_sin_secciones, profesor):
        _curso('C1', lab_sin_secciones['lab'], profesor)
        otro = _nuevo_curso('C2', lab_sin_secciones['lab'], profesor, dias=['lu'],
                            hora_inicio=time(9, 30), hora_fin=time(12, 0))
        with pytest.raises(ValidationError):
            otro.full_clean()

    @pytest.mark.parametrize('dias, inicio, fin', [
        (['ma'], time(8, 0), time(10, 0)),    # otro día
        (['lu'], time(10, 0), time(12, 0)),   # empieza cuando el otro termina
        (['lu'], time(6, 0), time(8, 0)),     # termina cuando el otro empieza
    ])
    def test_sin_solape_no_es_cruce(self, lab_sin_secciones, profesor, dias, inicio, fin):
        _curso('C1', lab_sin_secciones['lab'], profesor)
        _nuevo_curso('C2', lab_sin_secciones['lab'], profesor,
                     dias=dias, hora_inicio=inicio, hora_fin=fin).full_clean()


# ── Bloqueo de módulos ───────────────────────────────────────────────────────

class TestBloqueo:

    def test_curso_bloquea_su_seccion_y_no_las_otras(self, lab_secciones, profesor):
        curso = _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        bloqueados = modulos_bloqueados(lab_secciones['lab'], _proximo_lunes(), time(9, 0), time(11, 0))

        assert bloqueados == {lab_secciones['a1'].id: curso, lab_secciones['a2'].id: curso}

    def test_sin_secciones_bloquea_todo_el_laboratorio(self, lab_sin_secciones, profesor):
        _curso('C1', lab_sin_secciones['lab'], profesor)

        bloqueados = modulos_bloqueados(lab_sin_secciones['lab'], _proximo_lunes(), time(9, 0), time(11, 0))

        assert set(bloqueados) == {m.id for m in lab_sin_secciones['modulos']}

    def test_fuera_del_horario_o_del_dia_no_bloquea(self, lab_sin_secciones, profesor):
        _curso('C1', lab_sin_secciones['lab'], profesor)
        lunes = _proximo_lunes()

        assert modulos_bloqueados(lab_sin_secciones['lab'], lunes, time(10, 0), time(12, 0)) == {}
        assert modulos_bloqueados(lab_sin_secciones['lab'], lunes + timedelta(days=1), time(8, 0), time(10, 0)) == {}

    def test_curso_sin_horario_no_bloquea(self, lab_sin_secciones, profesor):
        Curso.objects.create(codigo='VIEJO', nombre='Viejo', profesor=profesor, cantidad_estudiantes=5,
                             laboratorio=lab_sin_secciones['lab'])

        assert cursos_en_horario(lab_sin_secciones['lab'], _proximo_lunes()) == []


class TestApiDisponibilidad:

    def _api(self, client, lab, inicio, fin, publica=False):
        ruta = 'disponibles-publica' if publica else 'disponibles'
        resp = client.get(f'/laboratorio/{lab.id}/modulos/{ruta}/',
                          {'fecha': _proximo_lunes().isoformat(), 'hora_inicio': inicio, 'hora_fin': fin})
        assert resp.status_code == 200
        return {m['nombre']: m for m in resp.json()['modulos']}

    def test_modulos_de_la_seccion_del_curso_no_estan_disponibles(self, cliente_autenticado, lab_secciones, profesor):
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        modulos = self._api(cliente_autenticado, lab_secciones['lab'], '09:00', '11:00')

        assert {n: m['estado'] for n, m in modulos.items()} == {
            'A1': 'curso', 'A2': 'curso', 'B1': 'disponible', 'B2': 'disponible'}
        assert modulos['A1']['seleccionable'] is False
        assert modulos['A1']['curso']['codigo'] == 'C1'
        assert modulos['B1']['curso'] is None

    def test_fuera_del_horario_del_curso_estan_disponibles(self, cliente_autenticado, lab_secciones, profesor):
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        modulos = self._api(cliente_autenticado, lab_secciones['lab'], '10:00', '12:00')

        assert {m['estado'] for m in modulos.values()} == {'disponible'}

    def test_api_publica_sin_secciones_bloquea_todo(self, client, lab_sin_secciones, profesor):
        _curso('C1', lab_sin_secciones['lab'], profesor)

        modulos = self._api(client, lab_sin_secciones['lab'], '08:00', '10:00', publica=True)

        assert {m['estado'] for m in modulos.values()} == {'curso'}


# ── Reservas de estudiante ───────────────────────────────────────────────────

class TestReservaEstudiante:

    @pytest.fixture(autouse=True)
    def _base(self, catalogos):
        from users.models import ProgramaAcademico
        ProgramaAcademico.objects.create(nombre='Ingeniería Electrónica')

    def _abrir_lunes(self, lab):
        HorarioLaboratorio.objects.create(laboratorio=lab, dia='lunes', hora_inicio=time(7, 0), hora_fin=time(18, 0))

    def _post(self, client, lab, inicio, fin, modulos=(), necesita_modulo=True):
        datos = {
            'nombre': 'Juan Pérez', 'cedula': '123456', 'email': 'juan@udea.edu.co',
            'programa': 'Ingeniería Electrónica', 'laboratorio': lab.id,
            'fecha_reserva': _proximo_lunes().isoformat(), 'hora_inicio': inicio, 'hora_fin': fin,
            'modulos_ids': ','.join(str(m.id) for m in modulos),
        }
        if necesita_modulo:
            datos['necesita_modulo'] = 'on'
        return client.post('/solicitudes/estudiante/', datos)

    def test_en_horario_de_curso_se_rechaza(self, client, lab_secciones, profesor):
        self._abrir_lunes(lab_secciones['lab'])
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        resp = self._post(client, lab_secciones['lab'], '09:00', '11:00', modulos=[lab_secciones['a1']])

        assert resp.status_code == 200
        assert 'C1' in str(resp.context['form'].non_field_errors())
        assert not SolicitudReserva.objects.exists()

    def test_fuera_del_horario_de_curso_se_acepta(self, client, lab_secciones, profesor):
        self._abrir_lunes(lab_secciones['lab'])
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        resp = self._post(client, lab_secciones['lab'], '10:00', '12:00', modulos=[lab_secciones['a1']])

        assert resp.status_code == 302
        solicitud = SolicitudReserva.objects.get()
        assert solicitud.reserva is not None
        assert list(solicitud.modulos_asignados.all()) == [lab_secciones['a1']]

    def test_misma_hora_en_otra_seccion_se_acepta(self, client, lab_secciones, profesor):
        self._abrir_lunes(lab_secciones['lab'])
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        resp = self._post(client, lab_secciones['lab'], '09:00', '11:00', modulos=[lab_secciones['b1']])

        assert resp.status_code == 302
        assert SolicitudReserva.objects.get().reserva is not None

    def test_laboratorio_sin_secciones_se_rechaza_sin_elegir_modulo(self, client, lab_sin_secciones, profesor):
        self._abrir_lunes(lab_sin_secciones['lab'])
        _curso('C1', lab_sin_secciones['lab'], profesor)

        resp = self._post(client, lab_sin_secciones['lab'], '08:00', '10:00')

        assert resp.status_code == 200
        assert not SolicitudReserva.objects.exists()

    def test_solo_insumos_no_se_bloquea(self, client, lab_sin_secciones, profesor):
        self._abrir_lunes(lab_sin_secciones['lab'])
        _curso('C1', lab_sin_secciones['lab'], profesor)

        resp = self._post(client, lab_sin_secciones['lab'], '08:00', '10:00', necesita_modulo=False)

        assert resp.status_code == 302
        assert SolicitudReserva.objects.get().reserva is not None

    def test_crear_reserva_tambien_lo_valida(self, lab_secciones, profesor):
        # Último control común a todos los flujos (p. ej. la reserva interna).
        from datetime import datetime
        _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])
        solicitud = SolicitudReserva.objects.create(
            tipo_solicitante='estudiante', nombre='Juan', cedula='123456', laboratorio=lab_secciones['lab'],
            fecha_reserva=datetime.combine(_proximo_lunes(), time(9, 0)),
            hora_inicio=time(9, 0), hora_fin=time(11, 0), necesita_modulo=True,
        )
        solicitud.modulos_asignados.set([lab_secciones['a1']])

        with pytest.raises(ValidationError):
            solicitud.crear_reserva()
        solicitud.refresh_from_db()
        assert solicitud.reserva is None


# ── Importación ──────────────────────────────────────────────────────────────

def _csv(*filas):
    return '\n'.join([ENCABEZADO, *filas]).encode()


def _importar(client, lab, contenido):
    """Sube, confirma el mapeo detectado, valida y guarda. Devuelve la
    respuesta de Validar."""
    resp = client.post(URL_IMPORTAR, {'archivo': SimpleUploadedFile('cursos.csv', contenido), 'laboratorio': lab.id})
    assert resp.status_code == 200
    datos = client.session[SESION_IMPORTACION]
    client.post(f'{URL_IMPORTAR}mapear/',
                {f'col_{i}': datos['mapeo'].get(col, '') for i, col in enumerate(datos['columnas'])})
    validacion = client.get(f'{URL_IMPORTAR}validar/')
    assert validacion.status_code == 200
    client.post(f'{URL_IMPORTAR}confirmar/')
    return validacion


def _errores(validacion):
    return [(e['fila'], e['columna']) for e in validacion.context['resumen']['errores']]


class TestImportacion:

    def test_con_secciones_guarda_la_seccion(self, cliente_autenticado, lab_secciones, profesor):
        validacion = _importar(cliente_autenticado, lab_secciones['lab'], _csv(
            'C1,Circuitos,111,20,"lu, mi",08:00,10:00,salón a',  # sin distinguir mayúsculas ni tildes
            'C2,Señales,111,20,lu,08:00,10:00,Salón B',          # misma hora, otra sección: se acepta
        ))

        assert _errores(validacion) == []
        c1, c2 = Curso.objects.order_by('codigo')
        assert (c1.dias, c1.hora_inicio, c1.hora_fin, c1.seccion) == (['lu', 'mi'], time(8, 0), time(10, 0), lab_secciones['a'])
        assert (c2.seccion, c2.laboratorio) == (lab_secciones['b'], lab_secciones['lab'])

    def test_con_secciones_la_seccion_es_obligatoria(self, cliente_autenticado, lab_secciones, profesor):
        validacion = _importar(cliente_autenticado, lab_secciones['lab'], _csv(
            'C1,Circuitos,111,20,lu,08:00,10:00,Salón A',
            'C2,Señales,111,20,ma,08:00,10:00,',
            'C3,Control,111,20,mi,08:00,10:00,Salón Z',
        ))

        assert _errores(validacion) == [(3, 'Sección'), (4, 'Sección')]
        assert 'Salón A, Salón B' in validacion.context['resumen']['errores'][0]['mensaje']
        assert not Curso.objects.exists()

    def test_sin_secciones_la_seccion_va_vacia(self, cliente_autenticado, lab_sin_secciones, profesor):
        validacion = _importar(cliente_autenticado, lab_sin_secciones['lab'], _csv(
            'C1,Química,111,20,lu,08:00,10:00,',
        ))

        assert _errores(validacion) == []
        assert Curso.objects.get().seccion is None

    def test_sin_secciones_una_seccion_es_error(self, cliente_autenticado, lab_sin_secciones, profesor):
        validacion = _importar(cliente_autenticado, lab_sin_secciones['lab'], _csv(
            'C1,Química,111,20,lu,08:00,10:00,Salón A',
        ))

        assert _errores(validacion) == [(2, 'Sección')]
        assert not Curso.objects.exists()

    def test_cruce_en_la_misma_seccion_se_rechaza(self, cliente_autenticado, lab_secciones, profesor):
        _curso('GUARDADO', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        validacion = _importar(cliente_autenticado, lab_secciones['lab'], _csv(
            'C1,Circuitos,111,20,lu,09:00,11:00,Salón A',   # con el guardado
            'C2,Señales,111,20,ma,08:00,10:00,Salón B',
            'C3,Control,111,20,ma,09:00,10:00,Salón B',     # con la fila 3 del archivo
        ))

        assert _errores(validacion) == [(2, 'Horario'), (4, 'Horario')]
        mensajes = [e['mensaje'] for e in validacion.context['resumen']['errores']]
        assert 'GUARDADO' in mensajes[0] and 'fila 3' in mensajes[1]
        assert list(Curso.objects.values_list('codigo', flat=True)) == ['GUARDADO']

    def test_cruce_en_laboratorio_sin_secciones_se_rechaza(self, cliente_autenticado, lab_sin_secciones, profesor):
        validacion = _importar(cliente_autenticado, lab_sin_secciones['lab'], _csv(
            'C1,Química I,111,20,"lu, mi",08:00,10:00,',
            'C2,Química II,111,20,mi,09:00,11:00,',
        ))

        assert _errores(validacion) == [(3, 'Horario')]
        assert not Curso.objects.exists()

    def test_hora_fin_anterior_se_rechaza(self, cliente_autenticado, lab_sin_secciones, profesor):
        validacion = _importar(cliente_autenticado, lab_sin_secciones['lab'], _csv(
            'C1,Química,111,20,lu,10:00,08:00,',
            'C2,Química II,111,20,ma,10:00,10:00,',
        ))

        assert _errores(validacion) == [(2, 'Hora de fin'), (3, 'Hora de fin')]
        assert not Curso.objects.exists()

    @pytest.mark.parametrize('dias, inicio, fin, columna', [
        ('lunes y martes', '08:00', '10:00', 'Días'),
        ('', '08:00', '10:00', 'Días'),
        ('lu', '8am', '10:00', 'Hora de inicio'),
        ('lu', '08:00', '25:00', 'Hora de fin'),
    ])
    def test_dias_y_horas_invalidos(self, cliente_autenticado, lab_sin_secciones, profesor, dias, inicio, fin, columna):
        validacion = _importar(cliente_autenticado, lab_sin_secciones['lab'], _csv(
            f'C1,Química,111,20,{dias},{inicio},{fin},',
            'C9,Otra,111,20,sa,08:00,10:00,',  # así ninguna columna queda vacía entera
        ))

        assert _errores(validacion) == [(2, columna)]
        assert not Curso.objects.exists()

    def test_actualizar_cursos_que_intercambian_horario(self, cliente_autenticado, lab_sin_secciones, profesor):
        # Se compara con el horario NUEVO de los cursos que el archivo actualiza.
        _curso('C1', lab_sin_secciones['lab'], profesor, inicio=time(8, 0), fin=time(10, 0))
        _curso('C2', lab_sin_secciones['lab'], profesor, inicio=time(10, 0), fin=time(12, 0))

        validacion = _importar(cliente_autenticado, lab_sin_secciones['lab'], _csv(
            'C1,Curso C1,111,20,lu,10:00,12:00,',
            'C2,Curso C2,111,20,lu,08:00,10:00,',
        ))

        assert _errores(validacion) == []
        horarios = dict(Curso.objects.values_list('codigo', 'hora_inicio'))
        assert horarios == {'C1': time(10, 0), 'C2': time(8, 0)}


# ── Editor de mapa ───────────────────────────────────────────────────────────

def test_no_se_elimina_una_seccion_con_cursos(cliente_autenticado, lab_secciones, profesor):
    _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])
    b = lab_secciones['b']

    resp = cliente_autenticado.post(
        f'/laboratorio/{lab_secciones["lab"].id}/guardar-mapa/',
        data=json.dumps({'modulos': [], 'divisiones': [
            {'id': b.id, 'nombre': b.nombre, 'x': b.x, 'y': b.y, 'ancho': b.ancho, 'alto': b.alto},
        ]}),
        content_type='application/json',
    )

    assert resp.status_code == 400
    assert 'Salón A' in resp.json()['error']
    assert Division.objects.filter(id=lab_secciones['a'].id).exists()
