"""
excel_export.py — utils
Construye archivos Excel (openpyxl) con formato profesional para reservas,
préstamos, inspecciones, insumos, cursos y profesores. Cada función arma un Workbook en memoria a partir
de un queryset/iterable ya filtrado; no sabe nada de HTTP ni escribe en
disco — las vistas (reservas/views.py, prestamos/views.py,
laboratorio/views_exportar.py, solicitudes/views_profesores_excel.py) lo
envuelven en un FileResponse.
"""
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

ENCABEZADO_FILL = PatternFill(start_color='1F4E78', end_color='1F4E78', fill_type='solid')
ENCABEZADO_FONT = Font(color='FFFFFF', bold=True)
FILA_ALTERNA_FILL = PatternFill(start_color='F2F2F2', end_color='F2F2F2', fill_type='solid')

_side = Side(style='thin', color='D9D9D9')
BORDE_SUTIL = Border(left=_side, right=_side, top=_side, bottom=_side)


def _construir_hoja(wb, titulo_hoja, columnas, filas, pie=True):
    """Aplica el mismo formato (encabezado azul, filas alternadas, bordes
    sutiles, ancho automático y pie con timestamp) a cualquier hoja.

    pie=False omite el pie "Generado el ...": en los archivos que se pueden
    volver a importar (cursos, profesores) el importador lo leería como una
    fila de datos."""
    ws = wb.active
    ws.title = titulo_hoja

    ws.append(columnas)
    for celda in ws[1]:
        celda.fill = ENCABEZADO_FILL
        celda.font = ENCABEZADO_FONT
        celda.alignment = Alignment(horizontal='center', vertical='center')
        celda.border = BORDE_SUTIL

    for i, fila in enumerate(filas, start=2):
        ws.append(fila)
        relleno = FILA_ALTERNA_FILL if i % 2 == 0 else None
        for celda in ws[i]:
            celda.border = BORDE_SUTIL
            if relleno:
                celda.fill = relleno

    for col_idx, columna in enumerate(columnas, start=1):
        letra = get_column_letter(col_idx)
        largo_max = len(str(columna))
        for fila in filas:
            valor = fila[col_idx - 1]
            largo_max = max(largo_max, len(str(valor)) if valor is not None else 0)
        ws.column_dimensions[letra].width = min(largo_max + 4, 50)

    ws.freeze_panes = 'A2'

    if not pie:
        return ws

    fila_footer = ws.max_row + 2
    footer = ws.cell(
        row=fila_footer, column=1,
        value=f'Generado el {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}'
    )
    footer.font = Font(italic=True, size=9, color='808080')

    return ws


def _nombre_solicitante(reserva):
    solicitud = next(iter(reserva.solicitud.all()), None)
    if solicitud:
        return solicitud, solicitud.nombre or '—'
    if reserva.usuario:
        return None, str(reserva.usuario)
    return None, '—'


def export_reservas_excel(reservas):
    """Columnas: ID, Solicitante, Laboratorio, Fecha, Estado, Módulos."""
    wb = Workbook()
    columnas = ['ID', 'Solicitante', 'Laboratorio', 'Fecha', 'Estado', 'Módulos']

    filas = []
    for reserva in reservas:
        solicitud, solicitante = _nombre_solicitante(reserva)
        if solicitud:
            laboratorio = solicitud.laboratorio.nombre if solicitud.laboratorio else '—'
            modulos = ', '.join(m.descripcion_completa for m in solicitud.modulos_asignados.all()) or '—'
        else:
            laboratorio = '—'
            modulos = '—'

        filas.append([
            reserva.id,
            solicitante,
            laboratorio,
            reserva.fecha_reserva.strftime('%Y-%m-%d %H:%M') if reserva.fecha_reserva else '—',
            reserva.estado.nombre if reserva.estado else '—',
            modulos,
        ])

    _construir_hoja(wb, 'Reservas', columnas, filas)
    return wb


def export_prestamos_excel(prestamos):
    """Columnas: ID, Reserva, Estado, Items (cantidad), Fecha Creación, Fecha Devolución."""
    wb = Workbook()
    columnas = ['ID', 'Reserva', 'Estado', 'Items (cantidad)', 'Fecha Creación', 'Fecha Devolución']

    filas = []
    for prestamo in prestamos:
        filas.append([
            prestamo.id,
            prestamo.reserva.codigo or f'#{prestamo.reserva_id}',
            prestamo.estado.nombre if prestamo.estado else '—',
            len(prestamo.prestamoitem_set.all()),
            prestamo.fecha_entrega.strftime('%Y-%m-%d %H:%M') if prestamo.fecha_entrega else '—',
            prestamo.fecha_devolucion.strftime('%Y-%m-%d %H:%M') if prestamo.fecha_devolucion else '—',
        ])

    _construir_hoja(wb, 'Préstamos', columnas, filas)
    return wb


def export_inspecciones_excel(inspecciones):
    """Columnas: ID Préstamo, Ítem, Estado Inspección."""
    wb = Workbook()
    columnas = ['ID Préstamo', 'Ítem', 'Estado Inspección']

    filas = []
    for insp in inspecciones:
        filas.append([
            insp.prestamo_id,
            insp.prestamo_item.item_inventario.codigo,
            insp.get_estado_inspeccion_display(),
        ])

    _construir_hoja(wb, 'Inspecciones', columnas, filas)
    return wb


def export_insumos_excel(insumos_por_laboratorio):
    """Una fila por insumo y laboratorio. `insumos_por_laboratorio`:
    [(Laboratorio, queryset de laboratorio.views._insumos_del_laboratorio)],
    cuyos conteos por estado ya cuentan SOLO los ítems de ese laboratorio
    (un insumo sin ítems allí sale con ceros)."""
    wb = Workbook()
    columnas = ['Laboratorio', 'Insumo', 'Marca', 'Descripción', 'Tipo', 'Total',
                'Disponible', 'Prestado', 'Dañado', 'Mantenimiento', 'Perdido']

    filas = []
    for laboratorio, insumos in insumos_por_laboratorio:
        for insumo in insumos:
            filas.append([
                laboratorio.nombre,
                insumo.nombre,
                insumo.marca or '',
                insumo.descripcion or '',
                insumo.get_tipo_display(),
                insumo.stock_total,
                insumo.stock_disponible,
                insumo.stock_prestado,
                insumo.stock_danado,
                insumo.stock_mantenimiento,
                insumo.stock_perdido,
            ])

    _construir_hoja(wb, 'Insumos', columnas, filas)
    return wb


# Encabezados con los mismos nombres que reconoce la importación de cursos
# (solicitudes/services/importador_cursos.py): el archivo exportado se puede
# volver a importar tal cual (Profesor y Laboratorio se ignoran al importar).
COLUMNAS_CURSOS = ['Código', 'Nombre', 'Cédula profesor', 'Profesor', 'Cantidad de estudiantes',
                   'Días', 'Hora de inicio', 'Hora de fin', 'Sección', 'Laboratorio']


def export_cursos_excel(cursos):
    """Una fila por curso. Días como 'lu, mi' y horas HH:MM (mismo formato
    que la importación); Sección vacía = el curso ocupa todo el laboratorio."""
    from solicitudes.services.horario_cursos import texto_dias

    wb = Workbook()
    filas = []
    for curso in cursos:
        filas.append([
            curso.codigo,
            curso.nombre,
            curso.profesor.cedula,
            curso.profesor.nombre_completo,
            curso.cantidad_estudiantes,
            texto_dias(curso.dias),
            curso.hora_inicio.strftime('%H:%M') if curso.hora_inicio else '',
            curso.hora_fin.strftime('%H:%M') if curso.hora_fin else '',
            curso.seccion.nombre if curso.seccion_id else '',
            curso.laboratorio.nombre if curso.laboratorio_id else '',
        ])

    _construir_hoja(wb, 'Cursos', COLUMNAS_CURSOS, filas, pie=False)
    return wb


# Mismos nombres que reconoce la importación de profesores.
COLUMNAS_PROFESORES = ['Cédula', 'Nombre', 'Apellido', 'Correo', 'Programa', 'Activo']


def export_profesores_excel(profesores):
    """Una fila por Profesor habilitado. Activo como Sí/No (lo que la
    importación de profesores vuelve a leer)."""
    wb = Workbook()
    filas = [
        [p.cedula, p.nombre, p.apellido, p.correo or '', p.programa or '', 'Sí' if p.activo else 'No']
        for p in profesores
    ]
    _construir_hoja(wb, 'Profesores', COLUMNAS_PROFESORES, filas, pie=False)
    return wb
