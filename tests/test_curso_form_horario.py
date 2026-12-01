"""
Horario semanal y sección en el formulario manual de cursos (CursoForm,
/solicitudes/cursos/crear/ y /editar/) y estado «Curso» en el mapa del
laboratorio (/laboratorio/<id>/mapa/).
"""
from datetime import date, time, timedelta

import pytest

from laboratorio.models import CategoriaModulo, Division, Laboratorio, Modulo
from solicitudes.forms import CursoForm
from solicitudes.models import Curso, Profesor

pytestmark = pytest.mark.django_db


def _proximo_lunes():
    dia = date.today() + timedelta(days=1)
    while dia.weekday() != 0:
        dia += timedelta(days=1)
    return dia


@pytest.fixture
def profesor(db):
    return Profesor.objects.create(nombre='Ana', apellido='Ruiz', cedula='111')


@pytest.fixture
def lab_secciones(db):
    lab = Laboratorio.objects.create(nombre='Lab Electrónica', ubicacion='Bloque 20')
    a = Division.objects.create(laboratorio=lab, nombre='Salón A', x=0, y=0, ancho=300, alto=300)
    b = Division.objects.create(laboratorio=lab, nombre='Salón B', x=400, y=0, ancho=300, alto=300)
    return {'lab': lab, 'a': a, 'b': b}


@pytest.fixture
def lab_sin_secciones(db):
    return Laboratorio.objects.create(nombre='Lab Química', ubicacion='Bloque 5')


def _datos(profesor, lab, codigo='C1', dias='lu, mi', inicio='08:00', fin='10:00', seccion=None, **extra):
    datos = {
        'nombre': f'Curso {codigo}', 'codigo': codigo, 'profesor': profesor.id,
        'cantidad_estudiantes': 20, 'laboratorio': lab.id if lab else '',
        'dias': dias, 'hora_inicio': inicio, 'hora_fin': fin,
        'seccion': seccion.id if seccion else '',
    }
    datos.update(extra)
    return datos


def _curso(codigo, lab, profesor, dias=('lu',), inicio=time(8, 0), fin=time(10, 0), seccion=None):
    return Curso.objects.create(
        codigo=codigo, nombre=f'Curso {codigo}', profesor=profesor, cantidad_estudiantes=20,
        laboratorio=lab, dias=list(dias), hora_inicio=inicio, hora_fin=fin, seccion=seccion,
    )


# ── Formulario ───────────────────────────────────────────────────────────────

class TestCrear:

    def test_con_horario_y_seccion_validos(self, profesor, lab_secciones):
        form = CursoForm(data=_datos(profesor, lab_secciones['lab'], dias='Mi; LU', seccion=lab_secciones['a']))

        assert form.is_valid(), form.errors
        curso = form.save()
        assert (curso.dias, curso.hora_inicio, curso.hora_fin, curso.seccion) == (
            ['lu', 'mi'], time(8, 0), time(10, 0), lab_secciones['a'])

    def test_por_la_vista(self, cliente_autenticado, profesor, lab_secciones):
        resp = cliente_autenticado.post('/solicitudes/cursos/crear/',
                                        _datos(profesor, lab_secciones['lab'], seccion=lab_secciones['b']))

        assert resp.status_code == 302
        assert Curso.objects.get().seccion == lab_secciones['b']

    def test_el_formulario_muestra_los_campos(self, cliente_autenticado, lab_secciones):
        html = cliente_autenticado.get('/solicitudes/cursos/crear/').content.decode()

        for campo in ('name="dias"', 'name="hora_inicio"', 'name="hora_fin"', 'name="seccion"'):
            assert campo in html
        # Cada sección lleva su laboratorio, para filtrarlas en la página.
        assert f'data-laboratorio="{lab_secciones["lab"].id}"' in html

    def test_sin_horario_sigue_siendo_valido(self, profesor, lab_sin_secciones):
        form = CursoForm(data=_datos(profesor, lab_sin_secciones, dias='', inicio='', fin=''))

        assert form.is_valid(), form.errors
        curso = form.save()
        assert (curso.dias, curso.hora_inicio, curso.hora_fin) == ([], None, None)


class TestCruces:

    def test_cruce_en_la_misma_seccion_se_rechaza(self, profesor, lab_secciones):
        _curso('OTRO', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        form = CursoForm(data=_datos(profesor, lab_secciones['lab'], dias='lu', inicio='09:00', fin='11:00',
                                     seccion=lab_secciones['a']))

        assert not form.is_valid()
        assert 'OTRO' in ' '.join(form.non_field_errors())
        assert Curso.objects.count() == 1

    def test_misma_hora_en_otra_seccion_se_acepta(self, profesor, lab_secciones):
        _curso('OTRO', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        form = CursoForm(data=_datos(profesor, lab_secciones['lab'], dias='lu', seccion=lab_secciones['b']))

        assert form.is_valid(), form.errors

    def test_terminar_cuando_el_otro_empieza_no_es_cruce(self, profesor, lab_sin_secciones):
        _curso('OTRO', lab_sin_secciones, profesor, inicio=time(8, 0), fin=time(10, 0))

        form = CursoForm(data=_datos(profesor, lab_sin_secciones, dias='lu', inicio='10:00', fin='12:00'))

        assert form.is_valid(), form.errors

    def test_cruce_en_laboratorio_sin_secciones(self, profesor, lab_sin_secciones):
        _curso('OTRO', lab_sin_secciones, profesor)

        form = CursoForm(data=_datos(profesor, lab_sin_secciones, dias='lu', inicio='09:30', fin='11:00'))

        assert not form.is_valid()
        assert 'OTRO' in ' '.join(form.non_field_errors())


class TestSeccion:

    def test_sin_secciones_y_seccion_vacia_se_acepta(self, profesor, lab_sin_secciones):
        form = CursoForm(data=_datos(profesor, lab_sin_secciones))

        assert form.is_valid(), form.errors
        assert form.save().seccion is None

    def test_sin_secciones_y_seccion_llena_se_rechaza(self, profesor, lab_sin_secciones, lab_secciones):
        form = CursoForm(data=_datos(profesor, lab_sin_secciones, seccion=lab_secciones['a']))

        assert not form.is_valid()
        assert 'no tiene secciones' in form.errors['seccion'][0]

    def test_con_secciones_la_seccion_es_obligatoria(self, profesor, lab_secciones):
        form = CursoForm(data=_datos(profesor, lab_secciones['lab']))

        assert not form.is_valid()
        assert 'obligatoria' in form.errors['seccion'][0]
        assert 'Salón A, Salón B' in form.errors['seccion'][0]

    def test_seccion_de_otro_laboratorio_se_rechaza(self, profesor, lab_secciones):
        otro = Laboratorio.objects.create(nombre='Lab Física', ubicacion='Bloque 6')
        ajena = Division.objects.create(laboratorio=otro, nombre='Salón F', x=0, y=0, ancho=300, alto=300)

        form = CursoForm(data=_datos(profesor, lab_secciones['lab'], seccion=ajena))

        assert not form.is_valid()
        assert form.errors['seccion'] == ['La sección "Salón F" no es de Lab Electrónica.']


class TestErroresPorCampo:

    def test_hora_fin_anterior_a_hora_inicio(self, profesor, lab_sin_secciones):
        form = CursoForm(data=_datos(profesor, lab_sin_secciones, inicio='10:00', fin='08:00'))

        assert not form.is_valid()
        assert form.errors['hora_fin'] == ['La hora de fin debe ser posterior a la hora de inicio.']

    def test_hora_fin_igual_a_hora_inicio(self, profesor, lab_sin_secciones):
        form = CursoForm(data=_datos(profesor, lab_sin_secciones, inicio='10:00', fin='10:00'))

        assert not form.is_valid()
        assert 'hora_fin' in form.errors

    @pytest.mark.parametrize('campo, valor', [
        ('dias', 'lunes y martes'), ('hora_inicio', '8am'), ('hora_fin', '25:00'),
    ])
    def test_formato_invalido(self, profesor, lab_sin_secciones, campo, valor):
        form = CursoForm(data=_datos(profesor, lab_sin_secciones, **{campo: valor}))

        assert not form.is_valid()
        assert list(form.errors) == [campo]
        assert valor in form.errors[campo][0]

    def test_horario_incompleto_marca_el_campo_que_falta(self, profesor, lab_sin_secciones):
        form = CursoForm(data=_datos(profesor, lab_sin_secciones, dias='lu', inicio='08:00', fin=''))

        assert not form.is_valid()
        assert list(form.errors) == ['hora_fin']
        assert 'Indica la hora de fin' in form.errors['hora_fin'][0]

    def test_horario_sin_laboratorio(self, profesor):
        form = CursoForm(data=_datos(profesor, None))

        assert not form.is_valid()
        assert list(form.errors) == ['laboratorio']


class TestEditar:

    def test_precarga_y_conserva_los_valores(self, cliente_autenticado, profesor, lab_secciones):
        curso = _curso('C1', lab_secciones['lab'], profesor, dias=('mi', 'lu'), inicio=time(8, 0),
                       fin=time(10, 30), seccion=lab_secciones['b'])

        resp = cliente_autenticado.get(f'/solicitudes/cursos/{curso.id}/editar/')
        form = resp.context['form']
        assert (form['dias'].value(), form['hora_inicio'].value(), form['hora_fin'].value(),
                form['seccion'].value()) == ('lu, mi', '08:00', '10:30', lab_secciones['b'].id)
        html = resp.content.decode()
        assert 'value="lu, mi"' in html and 'value="08:00"' in html and 'value="10:30"' in html

        # Se reenvía lo que el formulario muestra, cambiando solo el nombre.
        datos = {nombre: form[nombre].value() for nombre in form.fields}
        datos['nombre'] = 'Nombre nuevo'
        assert cliente_autenticado.post(f'/solicitudes/cursos/{curso.id}/editar/', datos).status_code == 302

        curso.refresh_from_db()
        assert curso.nombre == 'Nombre nuevo'
        assert (curso.dias, curso.hora_inicio, curso.hora_fin, curso.seccion) == (
            ['lu', 'mi'], time(8, 0), time(10, 30), lab_secciones['b'])

    def test_editar_no_se_cruza_consigo_mismo(self, profesor, lab_sin_secciones):
        curso = _curso('C1', lab_sin_secciones, profesor)

        form = CursoForm(data=_datos(profesor, lab_sin_secciones, codigo='C1', dias='lu', inicio='08:00',
                                     fin='11:00'), instance=curso)

        assert form.is_valid(), form.errors
        assert form.save().hora_fin == time(11, 0)

    def test_editar_con_horario_y_seccion_validos(self, profesor, lab_secciones):
        curso = _curso('C1', lab_secciones['lab'], profesor, seccion=lab_secciones['a'])

        form = CursoForm(data=_datos(profesor, lab_secciones['lab'], codigo='C1', dias='vi', inicio='14:00',
                                     fin='16:00', seccion=lab_secciones['b']), instance=curso)

        assert form.is_valid(), form.errors
        form.save()
        curso.refresh_from_db()
        assert (curso.dias, curso.hora_inicio, curso.seccion) == (['vi'], time(14, 0), lab_secciones['b'])


# ── Mapa del laboratorio ─────────────────────────────────────────────────────

class TestMapa:

    @pytest.fixture
    def mapa(self, lab_secciones, profesor):
        lab = lab_secciones['lab']
        cat = CategoriaModulo.objects.create(nombre='Categoría de prueba', color='#0d6efd', forma='cuadrado')
        modulos = {
            'a1': Modulo.objects.create(nombre='A1', capacidad=2, laboratorio=lab, division=lab_secciones['a'],
                                        categoria=cat),
            'a2': Modulo.objects.create(nombre='A2', capacidad=2, laboratorio=lab, division=lab_secciones['a']),
            'b1': Modulo.objects.create(nombre='B1', capacidad=2, laboratorio=lab, division=lab_secciones['b'],
                                        categoria=cat),
        }
        _curso('ELEC-101', lab, profesor, dias=('lu', 'mi'), seccion=lab_secciones['a'])
        return {**lab_secciones, **modulos, 'categoria': cat}

    def _get(self, client, mapa, inicio='09:00', fin='11:00', **filtros):
        params = {'fecha': _proximo_lunes().isoformat(), 'hora_inicio': inicio, 'hora_fin': fin, **filtros}
        resp = client.get(f'/laboratorio/{mapa["lab"].id}/mapa/', params)
        assert resp.status_code == 200
        return resp

    @staticmethod
    def _estados(resp):
        return {i['modulo'].nombre: (i['estado'], i['color']) for i in resp.context['modulos_data']}

    def test_modulo_bloqueado_muestra_estado_curso(self, cliente_autenticado, mapa):
        resp = self._get(cliente_autenticado, mapa)

        assert self._estados(resp) == {
            'A1': ('curso', 'curso'), 'A2': ('curso', 'curso'), 'B1': ('disponible', 'success')}
        item = next(i for i in resp.context['modulos_data'] if i['modulo'].nombre == 'A1')
        assert item['curso'] == {'codigo': 'ELEC-101', 'nombre': 'Curso ELEC-101',
                                 'dias': 'Lunes, Miércoles', 'horario': '08:00–10:00'}

    def test_html_lleva_estado_color_y_tooltip(self, cliente_autenticado, mapa):
        html = self._get(cliente_autenticado, mapa).content.decode()

        bloque_a1 = html.split(f'data-id="{mapa["a1"].id}"')[1].split('></div>')[0]
        assert 'data-estado="curso"' in bloque_a1
        assert 'data-color="curso"' in bloque_a1
        assert 'data-curso-codigo="ELEC-101"' in bloque_a1
        assert 'data-curso-nombre="Curso ELEC-101"' in bloque_a1
        assert 'data-curso-dias="Lunes, Miércoles"' in bloque_a1
        assert 'data-curso-horario="08:00–10:00"' in bloque_a1
        # Tooltip (title) y ficha del módulo con el curso.
        assert 'div.title = textoCurso(d)' in html
        assert 'id="modal-curso-section"' in html
        assert "curso:      'Curso'" in html

    def test_modulo_libre_no_cambia(self, cliente_autenticado, mapa):
        html = self._get(cliente_autenticado, mapa).content.decode()

        bloque_b1 = html.split(f'data-id="{mapa["b1"].id}"')[1].split('></div>')[0]
        assert 'data-estado="disponible"' in bloque_b1
        assert 'data-color="success"' in bloque_b1
        assert 'data-curso-codigo' not in bloque_b1

    def test_fuera_del_horario_no_hay_estado_curso(self, cliente_autenticado, mapa):
        resp = self._get(cliente_autenticado, mapa, inicio='10:00', fin='12:00')

        assert {estado for estado, _ in self._estados(resp).values()} == {'disponible'}

    def test_leyenda_incluye_el_estado_curso(self, cliente_autenticado, mapa):
        html = self._get(cliente_autenticado, mapa).content.decode()

        assert '<span class="leyenda-estado" id="leyenda-estado-curso"><span class="punto bg-curso"></span>Curso</span>' in html

    def test_color_propio_en_la_hoja_de_estilos(self):
        from django.contrib.staticfiles import finders
        css = open(finders.find('css/modulo_figura.css'), encoding='utf-8').read()

        assert '.bg-curso' in css

    @pytest.mark.parametrize('filtro, esperado', [
        ('a', {'A1': 'curso', 'A2': 'curso'}),
        ('b', {'B1': 'disponible'}),
    ])
    def test_filtro_por_seccion(self, cliente_autenticado, mapa, filtro, esperado):
        resp = self._get(cliente_autenticado, mapa, division=mapa[filtro].id)

        assert {n: e for n, (e, _) in self._estados(resp).items()} == esperado

    def test_filtro_por_categoria(self, cliente_autenticado, mapa):
        resp = self._get(cliente_autenticado, mapa, categoria=mapa['categoria'].id)

        assert {n: e for n, (e, _) in self._estados(resp).items()} == {'A1': 'curso', 'B1': 'disponible'}

    def test_modulo_inactivo_sigue_inactivo(self, cliente_autenticado, mapa):
        mapa['a2'].disponible = False
        mapa['a2'].save()

        resp = self._get(cliente_autenticado, mapa)

        assert self._estados(resp)['A2'] == ('inactivo', 'secondary')
