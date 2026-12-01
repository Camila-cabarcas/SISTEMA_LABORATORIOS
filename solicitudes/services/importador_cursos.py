"""
importador_cursos.py — solicitudes
Importación de cursos desde Excel (.xlsx) o CSV (fase 4). Sigue el patrón
del importador de inventario (inventario/services/importador.py) y reutiliza
su lector: detección de encabezados, limpieza de celdas, números de fila y
el paso de la tabla por la sesión.

Flujo (ver solicitudes/views_importar_cursos.py):
1. preview(): lee el archivo y detecta qué columna es cada campo.
2. El usuario corrige el mapeo columna → campo (validar_mapeo()).
3. validar(): simula la importación sin escribir — cursos nuevos, cursos
   que se actualizan y errores por fila (fila, columna, motivo).
4. guardar(): repite la validación contra la BD actual y, solo si no hay
   ningún error, crea y actualiza todo en una transacción. Todo o nada:
   con un solo error no se guarda ninguna fila.

Columnas: codigo, nombre, cedula_profesor, cantidad_estudiantes, dias,
hora_inicio, hora_fin, seccion. El laboratorio no viene en el archivo: es el
elegido en el formulario.

Reglas por fila:
- codigo: obligatorio (texto libre, máx. 50). Si ya existe en el mismo
  laboratorio, se actualizan nombre, profesor, cantidad_estudiantes,
  horario y sección. Si existe en otro laboratorio (o en un curso sin
  laboratorio), la fila se rechaza. Se compara sin distinguir mayúsculas:
  "quim101" es el mismo curso que "QUIM101" (se conserva el código
  guardado). Un código repetido dentro del archivo también se rechaza.
- nombre: obligatorio (máx. 200).
- cedula_profesor: un solicitudes.Profesor que exista y esté activo.
- cantidad_estudiantes: entero >= 1.
- dias: obligatorio. Códigos lu, ma, mi, ju, vi, sa, do (o el nombre
  completo: lunes, miércoles…), separados por coma, punto y coma, barra o
  espacio. Sin distinguir mayúsculas ni tildes: "LU, Mi; viernes".
- hora_inicio / hora_fin: obligatorias, HH:MM en 24 horas (también H:MM y
  HH:MM:SS, que es como llega una celda de hora de Excel). hora_fin debe
  ser posterior a hora_inicio.
- seccion: nombre de una sección (Division) del laboratorio, sin distinguir
  mayúsculas ni tildes. Obligatoria si el laboratorio tiene secciones; vacía
  si no tiene (el curso ocupa todo el laboratorio).
- Cruces (ver solicitudes/services/horario_cursos.py): una fila que se cruza
  con un curso guardado del laboratorio o con una fila anterior del archivo
  es un error. Los cursos que el mismo archivo actualiza se comparan con su
  horario NUEVO, no con el guardado.
"""
import os
import re

from inventario.services.importador import (
    ImportacionError,
    ImportadorInventario,
    _entero,
    normalizar,
)
# Mismo parser de días y horas que el formulario manual de cursos (CursoForm).
from solicitudes.services.horario_cursos import leer_dias, leer_hora

# (campo, etiqueta, sinónimos ya normalizados). El orden importa: cada
# campo se asigna a una sola columna y la cédula tiene que reclamar
# "cedula profesor" antes de que otro campo la tome por coincidencia parcial.
CAMPOS = [
    ('cedula_profesor', 'Cédula del profesor', [
        'cedula profesor', 'cedula del profesor', 'cedula', 'documento profesor',
        'documento del profesor', 'documento', 'cc profesor', 'cc',
    ]),
    ('cantidad_estudiantes', 'Cantidad de estudiantes', [
        'cantidad estudiantes', 'cantidad de estudiantes', 'numero de estudiantes',
        'no estudiantes', 'estudiantes', 'cupo', 'cupos', 'cantidad',
    ]),
    ('hora_inicio', 'Hora de inicio', ['hora inicio', 'hora de inicio', 'inicio', 'desde', 'hora inicial']),
    ('hora_fin', 'Hora de fin', ['hora fin', 'hora de fin', 'fin', 'hasta', 'hora final', 'hora de finalizacion']),
    ('dias', 'Días', ['dias', 'dia', 'dias de la semana', 'dias semana']),
    ('seccion', 'Sección', ['seccion', 'division', 'salon']),
    ('codigo', 'Código', ['codigo', 'cod', 'codigo curso', 'codigo del curso']),
    ('nombre', 'Nombre', ['nombre', 'nombre curso', 'nombre del curso', 'curso', 'asignatura', 'materia']),
]
ETIQUETAS_CAMPO = {campo: etiqueta for campo, etiqueta, _ in CAMPOS}
# Sección no es obligatoria en el mapeo: en un laboratorio sin secciones la
# columna puede no venir (o venir vacía, y el lector la descarta). En uno con
# secciones, cada fila sin sección es un error.
CAMPOS_OBLIGATORIOS = ('codigo', 'nombre', 'cedula_profesor', 'cantidad_estudiantes',
                       'dias', 'hora_inicio', 'hora_fin')
COLUMNA_HORARIO = 'Horario'  # columna de los errores de cruce (días + horas + sección)

MAX_CODIGO = 50
MAX_NOMBRE = 200

# Tope de PositiveIntegerField (entero de 32 bits): no es una regla de
# negocio, solo evita que un valor absurdo falle al guardar.
MAX_CANTIDAD = 2147483647


def detectar_columnas(columnas):
    """{columna original: campo} para las columnas reconocidas. Primero
    coincidencias exactas con un sinónimo; después, columnas que contienen
    un sinónimo como palabra. Cada campo y cada columna se usan una vez."""
    normalizadas = {col: normalizar(col) for col in columnas}
    mapeo = {}
    for exacto in (True, False):
        for campo, _, sinonimos in CAMPOS:
            if campo in mapeo.values():
                continue
            for col in [c for c in columnas if c not in mapeo]:
                norm = normalizadas[col]
                if exacto:
                    ok = norm in sinonimos
                else:
                    ok = any(re.search(rf'\b{re.escape(s)}\b', norm) for s in sinonimos)
                if ok:
                    mapeo[col] = campo
                    break
    return mapeo


class ImportadorCursos(ImportadorInventario):
    """Lector de inventario (Excel/CSV) con las columnas y reglas de cursos.
    PDF no se acepta: un listado de cursos se exporta siempre a Excel o CSV."""

    EXTENSIONES = ('.xlsx', '.xlsm', '.csv')

    @classmethod
    def validar_archivo(cls, archivo):
        nombre = getattr(archivo, 'name', '') or ''
        extension = os.path.splitext(nombre)[1].lower()
        if extension != '.xls' and extension not in cls.EXTENSIONES:
            raise ImportacionError(
                f'Formato no soportado ("{extension or "sin extensión"}"). '
                'Usa Excel (.xlsx) o CSV (.csv).'
            )
        # .xls, vacío y tamaño máximo: mismas reglas que inventario.
        super().validar_archivo(archivo)

    def _buscar_encabezado(self, df):
        """Como en inventario, pero reconociendo las columnas de cursos: la
        fila (entre las primeras) con más columnas reconocidas; si ninguna,
        la primera con la mitad de las celdas llenas y en texto."""
        candidatas = range(min(self.FILAS_BUSQUEDA_ENCABEZADO, len(df)))
        mejor, mejor_puntaje = None, 0
        for i in candidatas:
            celdas = [c for c in df.iloc[i].tolist() if c is not None]
            puntaje = len(detectar_columnas(celdas))
            if puntaje > mejor_puntaje:
                mejor, mejor_puntaje = i, puntaje
        if mejor is not None:
            return mejor
        ancho = df.shape[1]
        for i in candidatas:
            celdas = [c for c in df.iloc[i].tolist() if c is not None]
            if len(celdas) >= max(2, ancho / 2) and not any(re.fullmatch(r'[\d.,-]+', c) for c in celdas):
                return i
        return 0

    def preview(self, n=ImportadorInventario.FILAS_PREVIEW):
        tabla = self.leer()
        mapeo = detectar_columnas(list(tabla.columns))
        faltantes = [ETIQUETAS_CAMPO[c] for c in CAMPOS_OBLIGATORIOS if c not in mapeo.values()]
        aviso = ('No se encontró una columna para: ' + ', '.join(faltantes)
                 + '. Asígnala en el paso Mapear columnas.')
        if faltantes and aviso not in self.advertencias:
            self.advertencias.append(aviso)
        filas = tabla.head(n).values.tolist()
        return {
            'archivo': self.nombre,
            'formato': self.extension.lstrip('.').upper(),
            'columnas': [
                {'nombre': col, 'campo': mapeo.get(col),
                 'etiqueta': ETIQUETAS_CAMPO[mapeo[col]] if col in mapeo else None}
                for col in tabla.columns
            ],
            'mapeo': mapeo,
            'filas_numeradas': list(zip(self._numeros_fila[:n], filas)),
            'total_filas': len(tabla),
            'advertencias': self.advertencias,
        }

    def datos_sesion(self, laboratorio_id):
        datos = super().datos_sesion(laboratorio_id)
        datos['mapeo'] = detectar_columnas(datos['columnas'])
        return datos

    @staticmethod
    def validar_mapeo(mapeo, columnas):
        """Lista de errores (vacía = OK) de un mapeo {columna: campo}."""
        errores = []
        usados = {}
        for columna, campo in mapeo.items():
            if columna not in columnas:
                errores.append(f'La columna "{columna}" no existe en el archivo.')
            elif campo not in ETIQUETAS_CAMPO:
                errores.append(f'Campo desconocido para la columna "{columna}".')
            elif campo in usados:
                errores.append(
                    f'El campo {ETIQUETAS_CAMPO[campo]} está asignado a dos columnas: '
                    f'"{usados[campo]}" y "{columna}".'
                )
            else:
                usados[campo] = columna
        for campo in CAMPOS_OBLIGATORIOS:
            if campo not in usados:
                errores.append(f'Asigna una columna al campo obligatorio {ETIQUETAS_CAMPO[campo]}.')
        return errores

    def validar(self, mapeo, laboratorio):
        """Simula la importación hacia `laboratorio`. No escribe nada."""
        return _ValidacionCursos(self, mapeo, laboratorio).ejecutar()

    def guardar(self, mapeo, laboratorio):
        """Valida de nuevo contra la BD actual y, si no hay ningún error,
        crea y actualiza los cursos en una sola transacción. Con errores no
        guarda nada (resultado.guardado = False)."""
        from django.db import transaction

        from solicitudes.models import Curso

        with transaction.atomic():
            resultado = self.validar(mapeo, laboratorio)
            if resultado.errores:
                return resultado
            # Los cursos que el archivo actualiza se comparan con su horario
            # NUEVO (ya validado arriba). Se vacía primero el horario guardado
            # para que Curso.clean() de un curso no choque con el horario
            # viejo de otro que todavía no se guardó (p. ej. dos cursos que
            # intercambian horario).
            ids_actualizados = [p['existente'].id for p in resultado.plan if p['existente']]
            Curso.objects.filter(id__in=ids_actualizados).update(dias=[], hora_inicio=None, hora_fin=None)
            for plan in resultado.plan:
                curso = plan['existente'] or Curso(codigo=plan['codigo'], laboratorio=laboratorio)
                curso.nombre = plan['nombre']
                curso.profesor = plan['profesor']
                curso.cantidad_estudiantes = plan['cantidad']
                curso.dias = plan['dias']
                curso.hora_inicio = plan['hora_inicio']
                curso.hora_fin = plan['hora_fin']
                curso.seccion = plan['seccion']
                curso.full_clean()
                curso.save()
            resultado.guardado = True
        return resultado


class ResultadoCursos:
    """Lo que hará (validar) o hizo (guardar) una importación de cursos.
    `plan` tiene objetos de modelo (uso interno de guardar()); resumen() es
    la versión serializable para la plantilla y la sesión."""

    def __init__(self, archivo, total_filas):
        self.archivo = archivo
        self.total_filas = total_filas
        self.plan = []      # una entrada por fila válida
        self.errores = []   # {'fila', 'columna', 'mensaje'}
        self.guardado = False

    def error(self, fila, campo, mensaje):
        """`campo`: un campo del archivo, o COLUMNA_HORARIO para los cruces."""
        columna = ETIQUETAS_CAMPO.get(campo, campo)
        self.errores.append({'fila': fila, 'columna': columna, 'mensaje': mensaje})

    def resumen(self):
        from solicitudes.services.horario_cursos import ordenar_dias

        def fila(plan):
            return {
                'fila': plan['fila'],
                'codigo': plan['existente'].codigo if plan['existente'] else plan['codigo'],
                'nombre': plan['nombre'],
                'profesor': f'{plan["profesor"].cedula} — {plan["profesor"].nombre_completo}',
                'cantidad': plan['cantidad'],
                'dias': ', '.join(ordenar_dias(plan['dias'])),
                'horario': plan['hora_inicio'].strftime('%H:%M') + '–' + plan['hora_fin'].strftime('%H:%M'),
                'seccion': plan['seccion'].nombre if plan['seccion'] else 'Todo el laboratorio',
            }
        return {
            'archivo': self.archivo,
            'total_filas': self.total_filas,
            'nuevos': [fila(p) for p in self.plan if p['existente'] is None],
            'actualizados': [fila(p) for p in self.plan if p['existente'] is not None],
            'errores': sorted(self.errores, key=lambda e: e['fila']),
            'filas_con_error': len({e['fila'] for e in self.errores}),
            'guardado': self.guardado,
        }


class _HorarioPlan:
    """Lo mínimo que horario_cursos.se_cruzan() necesita de una fila del
    archivo (mismos atributos que un Curso)."""

    def __init__(self, laboratorio, plan):
        self.pk = None
        self.laboratorio_id = laboratorio.id
        self.seccion_id = plan['seccion'].id if plan['seccion'] else None
        self.dias = plan['dias']
        self.hora_inicio = plan['hora_inicio']
        self.hora_fin = plan['hora_fin']


class _ValidacionCursos:

    def __init__(self, importador, mapeo, laboratorio):
        from solicitudes.models import Curso, Profesor

        self.tabla = importador.leer()
        self.numeros_fila = importador._numeros_fila
        self.mapeo = mapeo
        self.laboratorio = laboratorio
        self.resultado = ResultadoCursos(importador.nombre, len(self.tabla))

        cursos = list(Curso.objects.select_related('laboratorio', 'seccion'))
        self.cursos_exactos = {c.codigo: c for c in cursos}
        self.cursos_sin_mayusculas = {}
        for c in cursos:
            self.cursos_sin_mayusculas.setdefault(c.codigo.casefold(), []).append(c)
        self.cursos_del_laboratorio = [c for c in cursos if c.laboratorio_id == laboratorio.id]
        self.profesores = {p.cedula: p for p in Profesor.objects.all()}
        self.secciones = {normalizar(d.nombre): d for d in laboratorio.divisiones.all()}
        self.codigos_archivo = {}  # código casefold → fila donde apareció primero

    def ejecutar(self):
        columna_de = {campo: columna for columna, campo in self.mapeo.items()}
        for posicion, fila in enumerate(self.tabla.to_dict('records')):
            numero = self.numeros_fila[posicion] if posicion < len(self.numeros_fila) else posicion + 1
            valores = {campo: str(fila.get(col) or '').strip() for campo, col in columna_de.items()}
            self._fila(numero, valores)
        self._cruces()
        return self.resultado

    def _curso_existente(self, codigo):
        """El Curso con ese código (exacto; si no, sin distinguir
        mayúsculas, prefiriendo el del laboratorio destino)."""
        if codigo in self.cursos_exactos:
            return self.cursos_exactos[codigo]
        candidatos = self.cursos_sin_mayusculas.get(codigo.casefold(), [])
        for curso in candidatos:
            if curso.laboratorio_id == self.laboratorio.id:
                return curso
        return candidatos[0] if candidatos else None

    def _fila(self, numero, v):
        r = self.resultado
        errores_antes = len(r.errores)

        codigo = v.get('codigo', '')
        existente = None
        if not codigo:
            r.error(numero, 'codigo', 'El código es obligatorio.')
        elif len(codigo) > MAX_CODIGO:
            r.error(numero, 'codigo', f'El código es demasiado largo (máx. {MAX_CODIGO} caracteres).')
        elif codigo.casefold() in self.codigos_archivo:
            r.error(numero, 'codigo',
                    f'El código "{codigo}" está repetido en el archivo (fila {self.codigos_archivo[codigo.casefold()]}).')
        else:
            self.codigos_archivo[codigo.casefold()] = numero
            existente = self._curso_existente(codigo)
            if existente is not None and existente.laboratorio_id != self.laboratorio.id:
                if existente.laboratorio_id is None:
                    motivo = f'El código "{existente.codigo}" ya existe en un curso sin laboratorio asignado.'
                else:
                    motivo = (f'El código "{existente.codigo}" ya existe en otro laboratorio '
                              f'({existente.laboratorio.nombre}).')
                r.error(numero, 'codigo', motivo)

        nombre = v.get('nombre', '')
        if not nombre:
            r.error(numero, 'nombre', 'El nombre es obligatorio.')
        elif len(nombre) > MAX_NOMBRE:
            r.error(numero, 'nombre', f'El nombre es demasiado largo (máx. {MAX_NOMBRE} caracteres).')

        cedula = v.get('cedula_profesor', '')
        profesor = self.profesores.get(cedula) if cedula else None
        if not cedula:
            r.error(numero, 'cedula_profesor', 'La cédula del profesor es obligatoria.')
        elif profesor is None:
            r.error(numero, 'cedula_profesor', f'No hay un profesor habilitado con la cédula "{cedula}".')
        elif not profesor.activo:
            r.error(numero, 'cedula_profesor', f'El profesor con la cédula "{cedula}" no está activo.')

        texto_cantidad = v.get('cantidad_estudiantes', '')
        cantidad = _entero(texto_cantidad) if texto_cantidad else None
        if not texto_cantidad:
            r.error(numero, 'cantidad_estudiantes', 'La cantidad de estudiantes es obligatoria.')
        elif cantidad is None or not 1 <= cantidad <= MAX_CANTIDAD:
            r.error(numero, 'cantidad_estudiantes',
                    f'Cantidad inválida ("{texto_cantidad}"): debe ser un número entero mayor o igual a 1.')

        texto_dias = v.get('dias', '')
        dias = leer_dias(texto_dias) if texto_dias else None
        if not texto_dias:
            r.error(numero, 'dias', 'Los días son obligatorios (por ejemplo: lu, mi).')
        elif dias is None:
            r.error(numero, 'dias',
                    f'Días inválidos ("{texto_dias}"): usa lu, ma, mi, ju, vi, sa o do separados por coma.')

        hora_inicio = self._hora(numero, v, 'hora_inicio')
        hora_fin = self._hora(numero, v, 'hora_fin')
        if hora_inicio is not None and hora_fin is not None and hora_fin <= hora_inicio:
            r.error(numero, 'hora_fin',
                    f'La hora de fin ({hora_fin.strftime("%H:%M")}) debe ser posterior a la hora de inicio '
                    f'({hora_inicio.strftime("%H:%M")}).')

        seccion = self._seccion(numero, v.get('seccion', ''))

        if len(r.errores) > errores_antes:
            return
        r.plan.append({
            'fila': numero, 'codigo': codigo, 'nombre': nombre,
            'profesor': profesor, 'cantidad': cantidad, 'existente': existente,
            'dias': dias, 'hora_inicio': hora_inicio, 'hora_fin': hora_fin, 'seccion': seccion,
        })

    def _hora(self, numero, v, campo):
        texto = v.get(campo, '')
        if not texto:
            self.resultado.error(numero, campo, f'La {ETIQUETAS_CAMPO[campo].lower()} es obligatoria.')
            return None
        hora = leer_hora(texto)
        if hora is None:
            self.resultado.error(numero, campo, f'Hora inválida ("{texto}"): usa HH:MM en 24 horas, por ejemplo 14:30.')
        return hora

    def _seccion(self, numero, texto):
        """La Division de la fila; None si el laboratorio no tiene secciones
        (o si hay error, que ya queda registrado)."""
        r = self.resultado
        if not self.secciones:
            if texto:
                r.error(numero, 'seccion',
                        f'El laboratorio {self.laboratorio.nombre} no tiene secciones: deja la sección vacía '
                        f'(el curso ocupa todo el laboratorio).')
            return None
        if not texto:
            r.error(numero, 'seccion',
                    f'La sección es obligatoria: el laboratorio {self.laboratorio.nombre} tiene secciones '
                    f'({self._nombres_secciones()}).')
            return None
        seccion = self.secciones.get(normalizar(texto))
        if seccion is None:
            r.error(numero, 'seccion',
                    f'La sección "{texto}" no existe en {self.laboratorio.nombre} ({self._nombres_secciones()}).')
        return seccion

    def _nombres_secciones(self):
        return ', '.join(sorted(d.nombre for d in self.secciones.values()))

    def _cruces(self):
        """Cruces de cada fila válida con los cursos guardados del
        laboratorio (salvo los que el archivo actualiza: cuenta su horario
        nuevo) y con las filas válidas anteriores del archivo."""
        from solicitudes.services.horario_cursos import describir_horario, se_cruzan

        r = self.resultado
        actualizados = {p['existente'].id for p in r.plan if p['existente']}
        guardados = [c for c in self.cursos_del_laboratorio if c.id not in actualizados]
        aceptadas = []  # (plan, _HorarioPlan) de las filas sin cruce
        for plan in r.plan:
            horario = _HorarioPlan(self.laboratorio, plan)
            otro = next((c for c in guardados if se_cruzan(horario, c)), None)
            if otro is not None:
                r.error(plan['fila'], COLUMNA_HORARIO,
                        f'Se cruza con el curso {otro.codigo} ({describir_horario(otro)}).')
                continue
            previa = next((p for p, h in aceptadas if se_cruzan(horario, h)), None)
            if previa is not None:
                r.error(plan['fila'], COLUMNA_HORARIO,
                        f'Se cruza con la fila {previa["fila"]} ({previa["codigo"]}) del archivo.')
                continue
            aceptadas.append((plan, horario))
        r.plan = [plan for plan, _ in aceptadas]

