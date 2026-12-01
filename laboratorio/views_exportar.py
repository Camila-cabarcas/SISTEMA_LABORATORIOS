"""
views_exportar.py — laboratorio
Exportación a Excel de los insumos y de los cursos de un laboratorio (o de
todos). Mismo patrón que exportar_reservas_excel (reservas/views.py): POST,
el Workbook lo arma utils/excel_export.py y se devuelve como FileResponse.

Permisos (se validan aquí, en el servidor; el formulario solo ofrece
opciones):
- Administrador: cualquier laboratorio, o todos.
- Laboratorista y Monitor: solo los laboratorios que tienen asignados
  ("todos" = todos los suyos). Un laboratorio ajeno: 403.
- Cualquier otro rol: 403. Sin sesión: al login.

Campo `laboratorio` del POST: el id de un laboratorio o "todos" (vacío =
todos).
"""
import io
import logging
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from users.helpers import es_administrador, es_laboratorista, es_monitor, tiene_acceso_laboratorio

from .models import Laboratorio

logger = logging.getLogger(__name__)

TIPO_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def respuesta_excel(wb, nombre_base):
    """FileResponse del Workbook como '<nombre_base>_<AAAA-MM-DD>.xlsx'."""
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return FileResponse(
        buffer, as_attachment=True,
        filename=f'{nombre_base}_{date.today().isoformat()}.xlsx',
        content_type=TIPO_XLSX,
    )


def laboratorios_a_exportar(request):
    """(lista de Laboratorio, sufijo del nombre del archivo) según el POST,
    o PermissionDenied / Http404."""
    usuario = request.user
    if not (es_administrador(usuario) or es_laboratorista(usuario) or es_monitor(usuario)):
        raise PermissionDenied('No tienes permiso para exportar.')

    valor = (request.POST.get('laboratorio') or 'todos').strip()
    if valor == 'todos':
        if es_administrador(usuario):
            return list(Laboratorio.objects.order_by('nombre')), 'todos'
        relacion = 'laboratoristas' if es_laboratorista(usuario) else 'monitores'
        propios = list(Laboratorio.objects.filter(**{relacion: usuario}).order_by('nombre'))
        if not propios:
            raise PermissionDenied('No tienes ningún laboratorio asignado.')
        return propios, 'todos'

    if not valor.isdigit():
        raise Http404('Laboratorio no válido.')
    laboratorio = get_object_or_404(Laboratorio, id=int(valor))
    if not tiene_acceso_laboratorio(usuario, laboratorio):
        raise PermissionDenied('No tienes acceso a este laboratorio.')
    return [laboratorio], slugify(laboratorio.nombre) or f'laboratorio-{laboratorio.id}'


@login_required
@require_POST
def exportar_insumos_excel(request):
    """Una fila por insumo de cada laboratorio, con el conteo de sus ítems
    por estado SOLO en ese laboratorio (_insumos_del_laboratorio)."""
    from utils.excel_export import export_insumos_excel

    from .views import _insumos_del_laboratorio

    laboratorios, sufijo = laboratorios_a_exportar(request)
    wb = export_insumos_excel([(lab, _insumos_del_laboratorio(lab)) for lab in laboratorios])
    logger.info('exportar_insumos_excel | usuario=%s | laboratorios=%s',
                request.user.username, [lab.id for lab in laboratorios])
    return respuesta_excel(wb, f'insumos_{sufijo}')


@login_required
@require_POST
def exportar_cursos_excel(request):
    """Una fila por curso del laboratorio (o de todos los permitidos). El
    Administrador con "todos" también exporta los cursos sin laboratorio."""
    from solicitudes.models import Curso
    from utils.excel_export import export_cursos_excel

    laboratorios, sufijo = laboratorios_a_exportar(request)
    cursos = Curso.objects.select_related('profesor', 'seccion', 'laboratorio')
    if not (sufijo == 'todos' and es_administrador(request.user)):
        cursos = cursos.filter(laboratorio__in=laboratorios)
    cursos = cursos.order_by('laboratorio__nombre', 'codigo')

    wb = export_cursos_excel(cursos)
    logger.info('exportar_cursos_excel | usuario=%s | laboratorios=%s',
                request.user.username, [lab.id for lab in laboratorios])
    return respuesta_excel(wb, f'cursos_{sufijo}')
