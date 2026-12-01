"""
views_profesores_excel.py — solicitudes
Exportación a Excel e importación de Profesores habilitados. Solo el
Administrador: cualquier otro rol recibe 403 en todos los pasos; sin sesión,
al login. Las rutas viven bajo /usuarios/profesores/ (users/urls.py), junto a
la lista de Profesores habilitados.

La importación sigue el flujo de la de cursos (views_importar_cursos.py):

    Importar (subir + vista previa) → Mapear (columna → campo) →
    Validar (simulación + errores por fila) → Confirmar (guardar + reporte)
    y Cancelar (descarta el paso actual).

La tabla viaja en la sesión entre pasos, nunca en la BD. Todo o nada:
ver solicitudes/services/importador_profesores.py.
"""
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.http import require_POST

from users.helpers import es_administrador

from .forms import ImportarProfesoresForm

logger = logging.getLogger(__name__)

SESION_IMPORTACION = 'importacion_profesores'
SESION_RESULTADO = 'importacion_profesores_resultado'
URL_IMPORTAR = '/usuarios/profesores/importar/'
PASOS_IMPORTACION = [(1, 'Subir archivo'), (2, 'Mapear columnas'), (3, 'Validar'), (4, 'Guardar')]


def _solo_administrador(usuario):
    if not es_administrador(usuario):
        raise PermissionDenied('Solo el Administrador gestiona los profesores habilitados.')


# ── Exportación ───────────────────────────────────────────────────────────────

@login_required
@require_POST
def exportar_profesores_excel(request):
    """Todos los Profesores habilitados (activos e inactivos)."""
    from laboratorio.views_exportar import respuesta_excel
    from utils.excel_export import export_profesores_excel

    from .models import Profesor

    _solo_administrador(request.user)
    wb = export_profesores_excel(Profesor.objects.order_by('apellido', 'nombre', 'cedula'))
    logger.info('exportar_profesores_excel | usuario=%s', request.user.username)
    return respuesta_excel(wb, 'profesores')


# ── Importación ───────────────────────────────────────────────────────────────

class _ImportarProfesoresBase(View):

    @method_decorator(login_required)
    def dispatch(self, request, *args, **kwargs):
        _solo_administrador(request.user)
        return super().dispatch(request, *args, **kwargs)

    def _contexto(self, paso, **extra):
        return {'paso': paso, 'pasos_importacion': PASOS_IMPORTACION, **extra}

    def _datos_importacion(self, request):
        datos = request.session.get(SESION_IMPORTACION)
        if not datos:
            messages.warning(request, 'Primero sube un archivo para importar.')
        return datos


class ImportarProfesoresView(_ImportarProfesoresBase):
    """Paso 1: archivo y vista previa. No escribe en la BD."""

    template_name = 'profesores/importar/importar.html'

    def _render(self, request, form, preview=None, error=None):
        from .services.importador_profesores import ETIQUETAS_CAMPO

        return render(request, self.template_name, self._contexto(
            1, form=form, preview=preview, error=error, campos_sistema=ETIQUETAS_CAMPO,
        ))

    def get(self, request):
        from .services.importador_profesores import ImportadorProfesores

        datos = request.session.get(SESION_IMPORTACION)
        preview = ImportadorProfesores.desde_sesion(datos).preview() if datos else None
        return self._render(request, ImportarProfesoresForm(), preview=preview)

    def post(self, request):
        from .services.importador_profesores import ImportacionError, ImportadorProfesores

        form = ImportarProfesoresForm(request.POST, request.FILES)
        if not form.is_valid():
            return self._render(request, form)

        importador = ImportadorProfesores(form.cleaned_data['archivo'])
        try:
            preview = importador.preview()
        except ImportacionError as e:
            return self._render(request, form, error=str(e))
        except Exception:
            logger.exception('ImportarProfesoresView | error inesperado leyendo %s', importador.nombre)
            return self._render(
                request, form, error='No se pudo procesar el archivo. Verifica que sea un Excel o CSV válido.',
            )

        request.session[SESION_IMPORTACION] = importador.datos_sesion()
        request.session.pop(SESION_RESULTADO, None)
        return self._render(request, form, preview=preview)


class MapearProfesoresView(_ImportarProfesoresBase):
    """Paso 2: un desplegable por columna para asignarle un campo."""

    template_name = 'profesores/importar/mapear.html'

    def _render(self, request, datos, mapeo, errores=()):
        from .services.importador_profesores import CAMPOS_OBLIGATORIOS, ETIQUETAS_CAMPO, ImportadorProfesores

        n = ImportadorProfesores.FILAS_PREVIEW
        return render(request, self.template_name, self._contexto(
            2,
            datos=datos,
            columnas=[{'indice': i, 'nombre': col, 'campo': mapeo.get(col, '')}
                      for i, col in enumerate(datos['columnas'])],
            filas=list(zip(datos['numeros_fila'][:n], datos['filas'][:n])),
            total_filas=len(datos['filas']),
            campos_sistema=ETIQUETAS_CAMPO,
            obligatorios=[ETIQUETAS_CAMPO[c] for c in CAMPOS_OBLIGATORIOS],
            errores=errores,
        ))

    def get(self, request):
        datos = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)
        return self._render(request, datos, datos.get('mapeo', {}))

    def post(self, request):
        from .services.importador_profesores import ImportadorProfesores

        datos = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)

        mapeo = {}
        for i, columna in enumerate(datos['columnas']):
            campo = request.POST.get(f'col_{i}', '').strip()
            if campo:
                mapeo[columna] = campo

        errores = ImportadorProfesores.validar_mapeo(mapeo, datos['columnas'])
        if errores:
            return self._render(request, datos, mapeo, errores)

        datos['mapeo'] = mapeo
        datos['mapeo_confirmado'] = True
        request.session[SESION_IMPORTACION] = datos
        return redirect(f'{URL_IMPORTAR}validar/')


class ValidarProfesoresView(_ImportarProfesoresBase):
    """Paso 3: simula la importación y muestra profesores nuevos, los que
    se actualizan y la tabla de errores (fila, columna, motivo)."""

    template_name = 'profesores/importar/validar.html'

    def get(self, request):
        from .services.importador_profesores import ImportadorProfesores

        datos = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)
        if not datos.get('mapeo_confirmado'):
            return redirect(f'{URL_IMPORTAR}mapear/')

        resultado = ImportadorProfesores.desde_sesion(datos).validar(datos['mapeo'])
        return render(request, self.template_name, self._contexto(3, datos=datos, resumen=resultado.resumen()))


class ConfirmarProfesoresView(_ImportarProfesoresBase):
    """Paso 4: POST guarda (revalidando; todo o nada) y redirige a GET, que
    muestra el reporte — así recargar la página no reimporta."""

    template_name = 'profesores/importar/confirmar.html'

    def get(self, request):
        resumen = request.session.get(SESION_RESULTADO)
        if not resumen:
            return redirect(URL_IMPORTAR)
        return render(request, self.template_name, self._contexto(4, resumen=resumen))

    def post(self, request):
        from .services.importador_profesores import ImportadorProfesores

        datos = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)
        if not datos.get('mapeo_confirmado'):
            return redirect(f'{URL_IMPORTAR}mapear/')

        importador = ImportadorProfesores.desde_sesion(datos)
        try:
            resultado = importador.guardar(datos['mapeo'])
        except Exception:
            logger.exception('ConfirmarProfesoresView | error guardando la importación de %s', importador.nombre)
            messages.error(request, 'No se pudo guardar la importación; no se guardó ningún profesor. '
                                    'Revisa la validación e inténtalo de nuevo.')
            return redirect(f'{URL_IMPORTAR}validar/')

        if resultado.errores:
            n = len(resultado.errores)
            messages.error(request, f'No se guardó ningún profesor: hay {n} error{"es" if n != 1 else ""}. '
                                    'Corrige el archivo y vuelve a subirlo.')
            return redirect(f'{URL_IMPORTAR}validar/')

        resumen = resultado.resumen()
        request.session.pop(SESION_IMPORTACION, None)
        request.session[SESION_RESULTADO] = resumen
        logger.info('Importación de profesores | usuario=%s | archivo=%s | nuevos=%s | actualizados=%s',
                    request.user.username, importador.nombre, len(resumen['nuevos']), len(resumen['actualizados']))
        return redirect(f'{URL_IMPORTAR}confirmar/')


class CancelarImportacionProfesoresView(_ImportarProfesoresBase):
    """Cancela el paso actual (solo POST), como en la importación de cursos."""

    http_method_names = ['post']

    def post(self, request):
        from .services.importador_profesores import ImportadorProfesores

        paso = request.POST.get('paso', 'importar')
        if paso not in ('importar', 'mapear', 'validar'):
            return HttpResponseBadRequest('Paso desconocido.')

        datos = request.session.get(SESION_IMPORTACION)
        if paso == 'importar' or not datos:
            request.session.pop(SESION_IMPORTACION, None)
            request.session.pop(SESION_RESULTADO, None)
            if datos:
                messages.info(request, 'Archivo descartado. Puedes subir otro.')
            return redirect(URL_IMPORTAR)

        datos.pop('mapeo_confirmado', None)
        if paso == 'mapear':
            datos['mapeo'] = ImportadorProfesores.detectar_columnas(datos['columnas'])
            destino = URL_IMPORTAR
        else:
            destino = f'{URL_IMPORTAR}mapear/'
        request.session[SESION_IMPORTACION] = datos
        return redirect(destino)
