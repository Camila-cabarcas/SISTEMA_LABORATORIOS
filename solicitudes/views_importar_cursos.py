"""
views_importar_cursos.py — solicitudes
Importación de cursos desde Excel/CSV (fase 4). Mismo flujo que la
importación de inventario (inventario/views.py), cada paso en su URL:

    Importar (subir + vista previa) → Mapear (columna → campo) →
    Validar (simulación + errores por fila) → Confirmar (guardar + reporte)
    y Cancelar (descarta el paso actual).

La tabla viaja en la sesión entre pasos, nunca en la BD.

Permisos: users.helpers.puede_importar_cursos (Administrador y
Laboratorista); Monitor, Estudiante y cualquier otro rol reciben 403. El
laboratorio destino se elige en el formulario y se comprueba en el servidor
en CADA paso (_puede_importar_en): el Administrador importa en cualquier
laboratorio activo; el Laboratorista, solo en los que tiene asignados. Si el
laboratorio de la sesión deja de estar permitido, 403 y se descarta.
"""
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views import View

from laboratorio.models import Laboratorio, es_laboratorista_del_laboratorio
from users.helpers import es_administrador, puede_importar_cursos

from .forms import ImportarCursosForm

logger = logging.getLogger(__name__)

SESION_IMPORTACION = 'importacion_cursos'
SESION_RESULTADO = 'importacion_cursos_resultado'
URL_IMPORTAR = '/solicitudes/cursos/importar/'
PASOS_IMPORTACION = [(1, 'Subir archivo'), (2, 'Mapear columnas'), (3, 'Validar'), (4, 'Guardar')]


# ── Permisos ──────────────────────────────────────────────────────────────────

def _laboratorios_importables(usuario):
    """Laboratorios activos donde `usuario` puede importar cursos."""
    labs = Laboratorio.objects.filter(activo=True).order_by('nombre')
    if es_administrador(usuario):
        return labs
    return labs.filter(laboratoristas=usuario)


def _puede_importar_en(usuario, laboratorio):
    """Administrador: cualquier laboratorio activo. Laboratorista: solo los
    suyos. Es la comprobación de servidor de cada paso."""
    if laboratorio is None or not laboratorio.activo or not puede_importar_cursos(usuario):
        return False
    return es_administrador(usuario) or es_laboratorista_del_laboratorio(usuario, laboratorio)


class _ImportarCursosBase(View):
    """Login obligatorio; con sesión, solo roles con puede_importar_cursos
    (si no, 403 — no la redirección de rol_requerido)."""

    @method_decorator(login_required)
    def dispatch(self, request, *args, **kwargs):
        if not puede_importar_cursos(request.user):
            raise PermissionDenied('No tienes permiso para importar cursos.')
        return super().dispatch(request, *args, **kwargs)

    def _contexto(self, paso, **extra):
        return {'paso': paso, 'pasos_importacion': PASOS_IMPORTACION, **extra}

    def _datos_importacion(self, request):
        """(datos de sesión, Laboratorio) de la importación en curso, o
        (None, None) si no hay ninguna o su laboratorio ya no está activo.
        Si el laboratorio existe pero el usuario no puede importar en él
        (p. ej. le quitaron la asignación o se alteró la sesión): 403."""
        datos = request.session.get(SESION_IMPORTACION)
        if not datos:
            messages.warning(request, 'Primero sube un archivo para importar.')
            return None, None
        laboratorio = Laboratorio.objects.filter(id=datos.get('laboratorio_id')).first()
        if laboratorio is None or not laboratorio.activo:
            request.session.pop(SESION_IMPORTACION, None)
            messages.error(request, 'El laboratorio elegido ya no es válido. Vuelve a subir el archivo.')
            return None, None
        if not _puede_importar_en(request.user, laboratorio):
            request.session.pop(SESION_IMPORTACION, None)
            raise PermissionDenied('No puedes importar cursos en este laboratorio.')
        return datos, laboratorio


# ── Pasos ─────────────────────────────────────────────────────────────────────

class ImportarCursosView(_ImportarCursosBase):
    """Paso 1: archivo + laboratorio y vista previa. No escribe en la BD."""

    template_name = 'solicitudes/importar_cursos/importar.html'

    def _render(self, request, form, preview=None, error=None):
        from .services.importador_cursos import ETIQUETAS_CAMPO

        return render(request, self.template_name, self._contexto(
            1, form=form, preview=preview, error=error, campos_sistema=ETIQUETAS_CAMPO,
        ))

    def get(self, request):
        """Con un archivo ya en la sesión (p. ej. al volver desde Mapear)
        muestra su vista previa, para seguir con él o descartarlo."""
        from .services.importador_cursos import ImportadorCursos

        labs = _laboratorios_importables(request.user)
        datos = request.session.get(SESION_IMPORTACION)
        laboratorio = None
        if datos:
            laboratorio = Laboratorio.objects.filter(id=datos.get('laboratorio_id')).first()
            if not _puede_importar_en(request.user, laboratorio):
                laboratorio = None
                request.session.pop(SESION_IMPORTACION, None)
        if laboratorio is None:
            return self._render(request, ImportarCursosForm(laboratorios=labs))

        preview = ImportadorCursos.desde_sesion(datos).preview()
        preview['laboratorio'] = laboratorio
        return self._render(
            request, ImportarCursosForm(initial={'laboratorio': laboratorio}, laboratorios=labs), preview=preview,
        )

    def post(self, request):
        from .services.importador_cursos import ImportacionError, ImportadorCursos

        # Comprobación de servidor antes del formulario: un laboratorio que
        # existe pero no es del usuario es un 403, no un error de formulario.
        lab_id = request.POST.get('laboratorio', '')
        if lab_id.isdigit():
            elegido = Laboratorio.objects.filter(id=int(lab_id)).first()
            if elegido is not None and elegido.activo and not _puede_importar_en(request.user, elegido):
                raise PermissionDenied('No puedes importar cursos en este laboratorio.')

        form = ImportarCursosForm(request.POST, request.FILES, laboratorios=_laboratorios_importables(request.user))
        if not form.is_valid():
            return self._render(request, form)

        laboratorio = form.cleaned_data['laboratorio']
        if not _puede_importar_en(request.user, laboratorio):
            raise PermissionDenied('No puedes importar cursos en este laboratorio.')

        importador = ImportadorCursos(form.cleaned_data['archivo'])
        try:
            preview = importador.preview()
        except ImportacionError as e:
            return self._render(request, form, error=str(e))
        except Exception:
            logger.exception('ImportarCursosView | error inesperado leyendo %s', importador.nombre)
            return self._render(
                request, form, error='No se pudo procesar el archivo. Verifica que sea un Excel o CSV válido.',
            )

        preview['laboratorio'] = laboratorio
        request.session[SESION_IMPORTACION] = importador.datos_sesion(laboratorio.id)
        request.session.pop(SESION_RESULTADO, None)
        return self._render(request, form, preview=preview)


class MapearCursosView(_ImportarCursosBase):
    """Paso 2: un desplegable por columna para asignarle un campo."""

    template_name = 'solicitudes/importar_cursos/mapear.html'

    def _render(self, request, datos, laboratorio, mapeo, errores=()):
        from .services.importador_cursos import CAMPOS_OBLIGATORIOS, ETIQUETAS_CAMPO, ImportadorCursos

        n = ImportadorCursos.FILAS_PREVIEW
        return render(request, self.template_name, self._contexto(
            2,
            datos=datos,
            laboratorio=laboratorio,
            columnas=[{'indice': i, 'nombre': col, 'campo': mapeo.get(col, '')}
                      for i, col in enumerate(datos['columnas'])],
            filas=list(zip(datos['numeros_fila'][:n], datos['filas'][:n])),
            total_filas=len(datos['filas']),
            campos_sistema=ETIQUETAS_CAMPO,
            obligatorios=[ETIQUETAS_CAMPO[c] for c in CAMPOS_OBLIGATORIOS],
            errores=errores,
        ))

    def get(self, request):
        datos, laboratorio = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)
        return self._render(request, datos, laboratorio, datos.get('mapeo', {}))

    def post(self, request):
        from .services.importador_cursos import ImportadorCursos

        datos, laboratorio = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)

        mapeo = {}
        for i, columna in enumerate(datos['columnas']):
            campo = request.POST.get(f'col_{i}', '').strip()
            if campo:
                mapeo[columna] = campo

        errores = ImportadorCursos.validar_mapeo(mapeo, datos['columnas'])
        if errores:
            return self._render(request, datos, laboratorio, mapeo, errores)

        datos['mapeo'] = mapeo
        datos['mapeo_confirmado'] = True
        request.session[SESION_IMPORTACION] = datos
        return redirect(f'{URL_IMPORTAR}validar/')


class ValidarCursosView(_ImportarCursosBase):
    """Paso 3: simula la importación y muestra cursos nuevos, cursos que se
    actualizan y la tabla de errores (fila, columna, motivo)."""

    template_name = 'solicitudes/importar_cursos/validar.html'

    def get(self, request):
        from .services.importador_cursos import ImportadorCursos

        datos, laboratorio = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)
        if not datos.get('mapeo_confirmado'):
            return redirect(f'{URL_IMPORTAR}mapear/')

        resultado = ImportadorCursos.desde_sesion(datos).validar(datos['mapeo'], laboratorio)
        return render(request, self.template_name, self._contexto(
            3, datos=datos, laboratorio=laboratorio, resumen=resultado.resumen(),
        ))


class ConfirmarCursosView(_ImportarCursosBase):
    """Paso 4: POST guarda (revalidando; todo o nada) y redirige a GET, que
    muestra el reporte — así recargar la página no reimporta."""

    template_name = 'solicitudes/importar_cursos/confirmar.html'

    def get(self, request):
        resumen = request.session.get(SESION_RESULTADO)
        if not resumen:
            return redirect(URL_IMPORTAR)
        return render(request, self.template_name, self._contexto(4, resumen=resumen))

    def post(self, request):
        from .services.importador_cursos import ImportadorCursos

        datos, laboratorio = self._datos_importacion(request)
        if datos is None:
            return redirect(URL_IMPORTAR)
        if not datos.get('mapeo_confirmado'):
            return redirect(f'{URL_IMPORTAR}mapear/')

        importador = ImportadorCursos.desde_sesion(datos)
        try:
            resultado = importador.guardar(datos['mapeo'], laboratorio)
        except Exception:
            logger.exception('ConfirmarCursosView | error guardando la importación de %s', importador.nombre)
            messages.error(request, 'No se pudo guardar la importación; no se guardó ningún curso. '
                                    'Revisa la validación e inténtalo de nuevo.')
            return redirect(f'{URL_IMPORTAR}validar/')

        if resultado.errores:
            n = len(resultado.errores)
            messages.error(request, f'No se guardó ningún curso: hay {n} error{"es" if n != 1 else ""}. '
                                    'Corrige el archivo y vuelve a subirlo.')
            return redirect(f'{URL_IMPORTAR}validar/')

        resumen = resultado.resumen()
        resumen['laboratorio'] = laboratorio.nombre
        request.session.pop(SESION_IMPORTACION, None)
        request.session[SESION_RESULTADO] = resumen
        logger.info(
            'Importación de cursos | usuario=%s | laboratorio=%s | archivo=%s | nuevos=%s | actualizados=%s',
            request.user.username, laboratorio.id, importador.nombre,
            len(resumen['nuevos']), len(resumen['actualizados']),
        )
        return redirect(f'{URL_IMPORTAR}confirmar/')


class CancelarImportacionCursosView(_ImportarCursosBase):
    """Cancela el paso actual (solo POST), como en inventario:
    - importar: descarta el archivo y el reporte anterior.
    - mapear: vuelve al mapeo detectado y a la vista previa.
    - validar: el mapeo deja de estar confirmado y vuelve a Mapear."""

    http_method_names = ['post']

    def post(self, request):
        from .services.importador_cursos import detectar_columnas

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
            datos['mapeo'] = detectar_columnas(datos['columnas'])
            destino = URL_IMPORTAR
        else:
            destino = f'{URL_IMPORTAR}mapear/'
        request.session[SESION_IMPORTACION] = datos
        return redirect(destino)
