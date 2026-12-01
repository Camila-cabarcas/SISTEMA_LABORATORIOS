"""
horario_cursos.py — solicitudes
Horario semanal de los cursos y lo que bloquea. Es la ÚNICA fuente de la
regla; la usan Curso.clean(), el importador de cursos, la API de
disponibilidad de módulos y la validación de reservas.

Reglas:
- Un curso tiene días de la semana (Curso.dias: 'lu'..'do'), hora de inicio
  y hora de fin; se repite todo el semestre (no hay fechas).
- Ocupa su sección (Curso.seccion, una Division) o, si no tiene sección,
  TODO el laboratorio.
- Dos cursos se cruzan si comparten espacio (mismo laboratorio y misma
  sección, o alguno de los dos ocupa todo el laboratorio), comparten al menos
  un día y sus horas se solapan. Terminar a las 10:00 y empezar a las 10:00
  no es cruce.
- Un curso bloquea, durante su horario, los módulos de su sección (o todos
  los del laboratorio). Los insumos no se bloquean.
- Un curso sin horario completo (cursos anteriores a esta regla) no bloquea
  nada ni se cruza con nada.
"""
import re
from datetime import datetime, time

DIAS_SEMANA = [
    ('lu', 'Lunes'), ('ma', 'Martes'), ('mi', 'Miércoles'), ('ju', 'Jueves'),
    ('vi', 'Viernes'), ('sa', 'Sábado'), ('do', 'Domingo'),
]
CODIGOS_DIA = [codigo for codigo, _ in DIAS_SEMANA]  # índice = date.weekday()
NOMBRE_DIA = dict(DIAS_SEMANA)


# ── Lectura de días y horas (importación y formulario manual) ─────────────────
# Un solo parser para los dos: los formatos aceptados son idénticos.

DIAS_POR_TEXTO = {
    'lu': 'lu', 'lunes': 'lu', 'ma': 'ma', 'martes': 'ma', 'mi': 'mi', 'miercoles': 'mi',
    'ju': 'ju', 'jueves': 'ju', 'vi': 'vi', 'viernes': 'vi', 'sa': 'sa', 'sabado': 'sa',
    'do': 'do', 'domingo': 'do',
}
FORMATO_DIAS = 'lu, ma, mi, ju, vi, sa o do separados por coma (por ejemplo: lu, mi)'
FORMATO_HORA = 'HH:MM en 24 horas (por ejemplo: 14:30)'


def leer_dias(texto):
    """'LU, Mi; viernes' → ['lu', 'mi', 'vi']. Acepta códigos o nombres
    completos, sin distinguir mayúsculas ni tildes, separados por coma, punto
    y coma, barra o espacio. None si algún día no se reconoce o no hay
    ninguno."""
    from inventario.services.importador import normalizar

    partes = normalizar(texto or '').split()  # normalizar cambia , ; / por espacios
    if not partes or any(p not in DIAS_POR_TEXTO for p in partes):
        return None
    return ordenar_dias(DIAS_POR_TEXTO[p] for p in partes)


def leer_hora(texto):
    """'08:00', '8:00' o '08:00:00' (celda de hora de Excel) → time(8, 0);
    None si no es una hora válida."""
    coincide = re.fullmatch(r'(\d{1,2}):(\d{2})(?::(\d{2}))?', (texto or '').strip())
    if not coincide:
        return None
    horas, minutos, segundos = int(coincide[1]), int(coincide[2]), int(coincide[3] or 0)
    if horas > 23 or minutos > 59 or segundos > 59:
        return None
    return time(horas, minutos)


def texto_dias(dias):
    """['lu', 'mi'] → 'lu, mi' (lo que leer_dias vuelve a leer igual)."""
    return ', '.join(ordenar_dias(dias))


def nombres_dias(dias):
    """['lu', 'mi'] → 'Lunes, Miércoles'."""
    return ', '.join(NOMBRE_DIA[c] for c in ordenar_dias(dias))


def dia_de(fecha):
    """'lu'..'do' de una fecha (o datetime)."""
    if isinstance(fecha, datetime):
        fecha = fecha.date()
    return CODIGOS_DIA[fecha.weekday()]


def ordenar_dias(dias):
    """Sin repetidos y en orden de la semana. Acepta cualquier iterable
    (también un generador: se consume una sola vez)."""
    presentes = set(dias or [])
    return [c for c in CODIGOS_DIA if c in presentes]


def tiene_horario(curso):
    return bool(curso.dias) and curso.hora_inicio is not None and curso.hora_fin is not None


def horas_se_solapan(inicio_a, fin_a, inicio_b, fin_b):
    return inicio_a < fin_b and inicio_b < fin_a


def comparten_espacio(curso_a, curso_b):
    """Mismo laboratorio y misma sección; un curso sin sección ocupa todo
    el laboratorio y comparte espacio con cualquier otro del laboratorio."""
    if curso_a.laboratorio_id is None or curso_a.laboratorio_id != curso_b.laboratorio_id:
        return False
    return curso_a.seccion_id is None or curso_b.seccion_id is None or curso_a.seccion_id == curso_b.seccion_id


def se_cruzan(curso_a, curso_b):
    return (
        tiene_horario(curso_a) and tiene_horario(curso_b)
        and comparten_espacio(curso_a, curso_b)
        and bool(set(curso_a.dias) & set(curso_b.dias))
        and horas_se_solapan(curso_a.hora_inicio, curso_a.hora_fin, curso_b.hora_inicio, curso_b.hora_fin)
    )


def cursos_que_cruzan(curso, excluir_ids=()):
    """Cursos guardados del laboratorio de `curso` que se cruzan con él
    (sin contarse a sí mismo ni a `excluir_ids`)."""
    from solicitudes.models import Curso

    if curso.laboratorio_id is None or not tiene_horario(curso):
        return []
    otros = (Curso.objects.filter(laboratorio_id=curso.laboratorio_id)
             .exclude(pk=curso.pk).exclude(pk__in=list(excluir_ids))
             .select_related('seccion').order_by('codigo'))
    return [otro for otro in otros if se_cruzan(curso, otro)]


def describir_horario(curso):
    """'lu, mi 08:00–10:00 · sección Salón A' (o '… · todo el laboratorio')."""
    if not tiene_horario(curso):
        return 'sin horario'
    dias = ', '.join(ordenar_dias(curso.dias))
    texto = f'{dias} {curso.hora_inicio:%H:%M}–{curso.hora_fin:%H:%M}'
    seccion = getattr(curso, 'seccion', None) if curso.seccion_id else None
    return f'{texto} · ' + (f'sección {seccion.nombre}' if seccion else 'todo el laboratorio')


# ── Bloqueo de módulos ────────────────────────────────────────────────────────

def cursos_en_horario(laboratorio, fecha, hora_inicio=None, hora_fin=None):
    """Cursos de `laboratorio` que se dictan el día de la semana de `fecha`
    y, si se dan las dos horas, se solapan con [hora_inicio, hora_fin). Sin
    horas: todos los de ese día (consulta de día completo)."""
    from solicitudes.models import Curso

    if laboratorio is None or fecha is None:
        return []
    dia = dia_de(fecha)
    cursos = (Curso.objects.filter(laboratorio=laboratorio, hora_inicio__isnull=False, hora_fin__isnull=False)
              .select_related('seccion').order_by('hora_inicio', 'codigo'))
    con_horas = hora_inicio is not None and hora_fin is not None
    return [
        c for c in cursos
        if dia in (c.dias or [])
        and (not con_horas or horas_se_solapan(c.hora_inicio, c.hora_fin, hora_inicio, hora_fin))
    ]


def modulos_bloqueados(laboratorio, fecha, hora_inicio=None, hora_fin=None):
    """{modulo_id: Curso} de los módulos que un curso ocupa en ese horario:
    los de su sección o, si el curso no tiene sección, todos los del
    laboratorio. Un módulo sin sección solo lo bloquea un curso sin sección."""
    cursos = cursos_en_horario(laboratorio, fecha, hora_inicio, hora_fin)
    if not cursos:
        return {}
    bloqueados = {}
    for modulo_id, division_id in laboratorio.modulos.values_list('id', 'division_id'):
        for curso in cursos:
            if curso.seccion_id is None or curso.seccion_id == division_id:
                bloqueados[modulo_id] = curso
                break
    return bloqueados


def error_bloqueo_por_curso(laboratorio, fecha, hora_inicio, hora_fin, modulo_ids=None):
    """Mensaje si una reserva que necesita módulos cae sobre un curso, o
    None. Con `modulo_ids`: alguno de esos módulos está bloqueado. Sin
    módulos elegidos: un curso ocupa todo el laboratorio en ese horario."""
    if laboratorio is None or fecha is None or hora_inicio is None or hora_fin is None:
        return None
    if modulo_ids:
        bloqueados = modulos_bloqueados(laboratorio, fecha, hora_inicio, hora_fin)
        curso = next((bloqueados[i] for i in modulo_ids if i in bloqueados), None)
    else:
        curso = next((c for c in cursos_en_horario(laboratorio, fecha, hora_inicio, hora_fin)
                      if c.seccion_id is None), None)
    if curso is None:
        return None
    return (f'En ese horario los módulos están reservados para el curso {curso.codigo} '
            f'({describir_horario(curso)}). Elige otro horario u otros módulos.')
