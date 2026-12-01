"""
views.py — reservas
Vistas para listar, crear manualmente, aprobar, cancelar y gestionar reservas e insumos asociados.
"""
import logging
from urllib.parse import urlencode

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from users.decorators import rol_requerido
from .models import Reserva, ReservaInsumo, EstadoReserva
from .forms import ReservaForm, ReservaInsumoForm
from .services.editar_insumos_service import EditarInsumosReservaService
from .services.cancelar_reserva_service import CancelarReservaService
from .services.estado_prestamo_service import ObtenerEstadoPrestamoService
from solicitudes.services.mis_reservas_service import MisReservasService
from users.helpers import (
    es_monitor,
    filtrar_reservas_visibles,
    laboratorio_de_reserva,
    laboratorios_visibles,
    puede_aprobar_reservas,
    verificar_acceso_laboratorio,
    verificar_acceso_reserva,
)
from users.validators import validar_correo_institucional
from laboratorio.models import HorarioLaboratorio
from django.http import JsonResponse
from django.core.paginator import Paginator
from datetime import datetime, timedelta, date

logger = logging.getLogger(__name__)


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def lista_reservas(request):
    from django.utils import timezone
    from django.db.models import Q
    from laboratorio.models import Laboratorio

    try:
        labs_visibles = laboratorios_visibles(request.user)
    except PermissionDenied:
        return render(request, 'error_sin_laboratorio.html', status=403)

    ahora = timezone.now()
    estado_expirada = EstadoReserva.objects.filter(nombre='Expirada').first()
    estado_pendiente = EstadoReserva.objects.filter(nombre='Pendiente').first()

    # Auto-expiración en línea, espejo de reservas/management/commands/
    # expirar_reservas.py — solo toca "Pendiente" (ver el docstring de ese
    # comando sobre por qué "Aprobada" ya no se expira acá bajo
    # auto-aprobación). En el flujo normal de hoy esto es un no-op: nada
    # nuevo nace Pendiente.
    if estado_expirada and estado_pendiente:
        Reserva.objects.filter(
            estado=estado_pendiente,
            hora_limite_retiro__lt=ahora
        ).update(estado=estado_expirada)

    estado_filtro = request.GET.get('estado', '')
    nombre_cedula = request.GET.get('buscar', '').strip()
    tipo_filtro   = request.GET.get('tipo', '')
    fecha_inicio  = request.GET.get('fecha_inicio', '')
    fecha_fin     = request.GET.get('fecha_fin', '')
    reserva_libre = request.GET.get('reserva_libre', '')
    lab_filtro    = request.GET.get('lab', '')
    listas_prestamo = request.GET.get('listas_prestamo', '')

    # labs_visibles es None para Administrador (sin restricción, ve todo);
    # para Laboratorista o Monitor es la lista de sus laboratorios —
    # restringe tanto el queryset como el <select> de labs, así que ni
    # siquiera puede pedir por querystring (?lab=<otro id>) datos de un
    # laboratorio ajeno. El Monitor además solo ve reservas de estudiantes.
    laboratorios = Laboratorio.objects.all() if labs_visibles is None else labs_visibles

    reservas = filtrar_reservas_visibles(
        request.user, Reserva.objects.all().order_by('-fecha_reserva'),
    )

    if estado_filtro:
        reservas = reservas.filter(estado__nombre=estado_filtro)

    if nombre_cedula:
        reservas = reservas.filter(
            Q(solicitud__cedula__icontains=nombre_cedula) |
            Q(solicitud__nombre__icontains=nombre_cedula) |
            Q(codigo__icontains=nombre_cedula)
        ).distinct()

    if tipo_filtro:
        reservas = reservas.filter(
            solicitud__tipo_solicitante=tipo_filtro
        ).distinct()

    if fecha_inicio:
        reservas = reservas.filter(fecha_reserva__date__gte=fecha_inicio)

    if fecha_fin:
        reservas = reservas.filter(fecha_reserva__date__lte=fecha_fin)

    if reserva_libre == '1':
        reservas = reservas.filter(solicitud__reserva_libre=True)

    if lab_filtro:
        reservas = reservas.filter(
            solicitud__laboratorio__id=lab_filtro
        ).distinct()

    if listas_prestamo:
        reservas = reservas.filter(
            estado__nombre='Aprobada',
            prestamo__isnull=True,
            fecha_reserva__lte=ahora,
            hora_limite_retiro__gte=ahora,
        )

    paginator   = Paginator(reservas, 15)
    page_number = request.GET.get('page', 1)
    page_obj    = paginator.get_page(page_number)

    return render(request, 'reservas/lista.html', {
        'reservas':      page_obj,
        'page_obj':      page_obj,
        'now':           ahora,
        'estado_filtro': estado_filtro,
        'nombre_cedula': nombre_cedula,
        'tipo_filtro':   tipo_filtro,
        'fecha_inicio':  fecha_inicio,
        'fecha_fin':     fecha_fin,
        'reserva_libre': reserva_libre,
        'laboratorios':  laboratorios,
        'lab_filtro':    lab_filtro,
        'listas_prestamo': listas_prestamo,
    })


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def crear_reserva(request):
    from solicitudes.models import SolicitudReserva, Curso
    from laboratorio.models import Laboratorio

    from users.models import ProgramaAcademico

    # Laboratorista y Monitor solo crean reservas en sus laboratorios; el
    # Monitor, además, solo de estudiantes.
    try:
        labs_visibles = laboratorios_visibles(request.user)
    except PermissionDenied:
        return render(request, 'error_sin_laboratorio.html', status=403)
    laboratorios = Laboratorio.objects.all() if labs_visibles is None else labs_visibles
    solo_estudiantes = es_monitor(request.user)
    programas = ProgramaAcademico.objects.filter(activo=True)

    if request.method == 'POST':
        logger.info(f"crear_reserva | iniciando | usuario={request.user.email}")

        tipo          = request.POST.get('tipo_solicitante', 'estudiante')
        if solo_estudiantes:
            tipo = 'estudiante'
        nombre        = request.POST.get('nombre', '').strip()
        cedula        = request.POST.get('cedula', '').strip()
        programa      = request.POST.get('programa', '').strip()
        curso_id      = request.POST.get('curso', '')
        lab_id        = request.POST.get('laboratorio', '')
        fecha_str     = request.POST.get('fecha', '')
        hora_ini      = request.POST.get('hora_inicio', '')
        hora_fin      = request.POST.get('hora_fin', '')
        necesita      = request.POST.get('necesita_modulo') == 'on'
        observaciones = request.POST.get('observaciones', '')
        email         = request.POST.get('email', '').strip()

        profesor_invitado = tipo == 'profesor' and request.POST.get('profesor_invitado') == '1'

        errors = []

        if not nombre:    errors.append('El nombre es requerido.')
        if not cedula:    errors.append('La cédula es requerida.')
        if not lab_id:    errors.append('Selecciona un laboratorio.')
        if not fecha_str: errors.append('Selecciona una fecha.')
        if not hora_ini:  errors.append('Selecciona la hora de inicio.')
        if not hora_fin:  errors.append('Selecciona la hora de fin.')
        try:
            validar_correo_institucional(email)  # opcional: vacío no es error
        except ValidationError as e:
            errors.extend(e.messages)

        fecha_obj = hora_inicio_obj = hora_fin_obj = None

        if fecha_str:
            try:
                fecha_obj = datetime.strptime(fecha_str, '%Y-%m-%d').date()
            except ValueError:
                errors.append('Fecha inválida.')

        if hora_ini:
            try:
                hora_inicio_obj = datetime.strptime(hora_ini, '%H:%M').time()
            except ValueError:
                errors.append('Hora inicio inválida.')

        if hora_fin:
            try:
                hora_fin_obj = datetime.strptime(hora_fin, '%H:%M').time()
            except ValueError:
                errors.append('Hora fin inválida.')

        if tipo == 'profesor' and fecha_obj:
            if fecha_obj <= date.today():
                errors.append('El profesor debe reservar con al menos un día de anticipación.')

        if cedula:
            from vetos.services import consultar_bloqueo, mensaje_bloqueo
            veto = consultar_bloqueo(cedula=cedula)
            if veto is not None:
                errors.append(mensaje_bloqueo(veto))

        if not errors:
            laboratorio = Laboratorio.objects.filter(id=lab_id).first()
            if not laboratorio:
                errors.append('Laboratorio no válido.')
            elif labs_visibles is not None and laboratorio not in labs_visibles:
                errors.append('No tienes acceso a ese laboratorio.')

            curso = None
            usuario = None
            if tipo == 'profesor' and profesor_invitado:
                # Profesor invitado/externo: se usan nombre/cédula/email tal
                # cual los dio quien crea la reserva, sin buscarlo ni vincularlo a
                # ningún Usuario ni Curso registrado.
                pass
            else:
                curso = Curso.objects.filter(id=curso_id).first() if curso_id else None
                if tipo == 'profesor':
                    # Reserva de curso: solo un Profesor ACTIVO, buscado por
                    # cédula (fase 2: el profesor no tiene cuenta, así que la
                    # solicitud no se liga a ningún Usuario).
                    from solicitudes.models import validar_profesor_de_reserva
                    error_profesor = validar_profesor_de_reserva(cedula)
                    if error_profesor:
                        errors.append(error_profesor)

            # Horario de cursos: los módulos elegidos (o todo el laboratorio,
            # si no se eligió ninguno) no pueden estar ocupados por un curso.
            # Misma regla que los formularios públicos y crear_reserva().
            if fecha_obj and hora_inicio_obj and hora_fin_obj and necesita and laboratorio and not errors:
                from solicitudes.services.horario_cursos import error_bloqueo_por_curso
                ids_elegidos = [int(x) for x in request.POST.get('modulos_ids', '').split(',') if x.strip().isdigit()]
                error_curso = error_bloqueo_por_curso(laboratorio, fecha_obj, hora_inicio_obj, hora_fin_obj,
                                                      ids_elegidos or None)
                if error_curso:
                    errors.append(error_curso)

            if fecha_obj and hora_inicio_obj and not errors:
                fecha_dt = datetime.combine(fecha_obj, hora_inicio_obj)

                solicitud = SolicitudReserva(
                    tipo_solicitante=tipo,
                    nombre=nombre,
                    cedula=cedula,
                    email=email,
                    programa=programa,
                    curso=curso,
                    usuario=usuario,
                    reserva_libre=profesor_invitado,
                    laboratorio=laboratorio,
                    fecha_reserva=fecha_dt,
                    hora_inicio=hora_inicio_obj,
                    hora_fin=hora_fin_obj,
                    necesita_modulo=necesita,
                    observaciones=observaciones,
                )

                try:
                    from reservas.services.crear_reserva_service import CrearReservaService

                    solicitud.save()

                    modulos_ids_str = request.POST.get('modulos_ids', '')
                    modulos_ids = (
                        [int(x) for x in modulos_ids_str.split(',') if x.strip().isdigit()]
                        if modulos_ids_str else None
                    )

                    reserva = CrearReservaService().ejecutar(
                        solicitud_id=solicitud.id,
                        usuario=request.user,
                        modulos_ids=modulos_ids,
                    )

                    insumos_ids        = request.POST.get('insumos_ids', '')
                    insumos_cantidades = request.POST.get('insumos_cantidades', '')

                    if insumos_ids and reserva:
                        from inventario.models import Insumo
                        from reservas.models import ReservaInsumo
                        ids        = [x for x in insumos_ids.split(',') if x.strip()]
                        cantidades = [x for x in insumos_cantidades.split(',') if x.strip()]
                        for i, insumo_id in enumerate(ids):
                            try:
                                insumo   = Insumo.objects.get(id=insumo_id)
                                cantidad = int(cantidades[i]) if i < len(cantidades) else 1
                                ReservaInsumo.objects.create(
                                    reserva=reserva,
                                    insumo=insumo,
                                    cantidad=cantidad
                                )
                            except Exception:
                                pass

                    logger.info(f"crear_reserva | reserva_id={reserva.id} creada | usuario={request.user.email}")

                    return redirect('detalle_reserva', id=reserva.pk)
                except Exception as e:
                    logger.error(f"Error en crear_reserva | {str(e)} | usuario={request.user.email}")
                    errors.append(str(e))

        return render(request, 'reservas/crear.html', {
            'errors': errors,
            'laboratorios': laboratorios,
            'programas': programas,
            'post_data': request.POST,
            'solo_estudiantes': solo_estudiantes,
        })

    return render(request, 'reservas/crear.html', {
        'laboratorios': laboratorios,
        'programas': programas,
        'solo_estudiantes': solo_estudiantes,
    })


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def detalle_reserva(request, id):
    from django.utils import timezone

    reserva = get_object_or_404(Reserva, id=id)
    try:
        verificar_acceso_reserva(request.user, reserva)
    except PermissionDenied:
        return render(request, 'error_sin_acceso.html', status=403)

    insumos = ReservaInsumo.objects.filter(reserva=reserva)

    if request.method == 'POST':
        form = ReservaInsumoForm(request.POST)
        if form.is_valid():
            insumo = form.save(commit=False)
            insumo.reserva = reserva
            insumo.save()
            return redirect('detalle_reserva', id=reserva.pk)
    else:
        form = ReservaInsumoForm()

    ahora = timezone.now()
    puede_crear_prestamo = (
        reserva.estado.nombre == 'Aprobada' and
        not reserva.prestamo_set.exists() and
        reserva.fecha_reserva <= ahora <= reserva.hora_limite_retiro
    )
    puede_editar_insumos = EditarInsumosReservaService.puede_editar(reserva, request.user)

    # El email va en SolicitudReserva.email (todos los flujos de creación lo
    # guardan ahí). Reservas viejas creadas por el admin antes de eso lo
    # dejaban como primera línea de observaciones ("Email de contacto: ...")
    # — se sigue soportando ese formato heredado como respaldo.
    solicitante = reserva.solicitud.first()
    email_solicitante = solicitante.email if solicitante else ''
    observaciones_solicitante = solicitante.observaciones if solicitante else ''
    prefijo_email = 'Email de contacto: '
    if solicitante and observaciones_solicitante.startswith(prefijo_email):
        primera_linea, _, resto = observaciones_solicitante.partition('\n')
        if not email_solicitante:
            email_solicitante = primera_linea[len(prefijo_email):].strip()
        observaciones_solicitante = resto.strip()

    return render(request, 'reservas/detalle.html', {
        'reserva': reserva,
        'insumos': insumos,
        'form':    form,
        'now':     ahora,
        'fecha_vencida': ahora > reserva.fecha_devolucion if reserva.fecha_devolucion else False,
        'puede_crear_prestamo': puede_crear_prestamo,
        'puede_editar_insumos': puede_editar_insumos,
        'puede_aprobar_reservas': puede_aprobar_reservas(request.user),
        'email_solicitante': email_solicitante,
        'observaciones_solicitante': observaciones_solicitante,
    })


def detalle_reserva_propietario(request, id):
    """Vista de autoservicio (sin login — no hay cuentas de estudiante en
    este sistema, ver solicitudes.services.mis_reservas_service) para que
    quien hizo la reserva vea sus detalles, el estado de su préstamo (si
    existe) y pueda cancelarla. Requiere `cedula`+`email` por querystring;
    si no coinciden con la SolicitudReserva vinculada, 403 sin filtrar
    ningún dato de la reserva."""
    reserva = get_object_or_404(Reserva, id=id)
    solicitud = reserva.solicitud.first()

    cedula = request.GET.get('cedula', '')
    email = request.GET.get('email', '')

    if not MisReservasService.es_propietario(solicitud, cedula, email):
        return render(request, 'reservas/detalles_no_autorizado.html', status=403)

    insumos = ReservaInsumo.objects.filter(reserva=reserva).select_related('insumo')
    estado_prestamo = ObtenerEstadoPrestamoService.obtener(reserva)
    puede_editar_insumos = (
        bool(reserva.estado) and reserva.estado.nombre == 'Aprobada'
        and not reserva.prestamo_set.exists()
    )
    puede_cancelar = CancelarReservaService.puede_cancelar_propietario(reserva)

    # Email con el que se creó la reserva: para estudiante y reserva libre
    # es solicitud.email (obligatorio en esos formularios); para el flujo
    # normal de profesor, que no pide email propio, se cae a la cuenta
    # Usuario vinculada — misma preferencia que
    # MisReservasService._emails_validos.
    email_registrado = solicitud.email or (
        solicitud.usuario.email if solicitud and solicitud.usuario else ''
    )
    # estado_prestamo ya resolvió el Prestamo más reciente (o None); se
    # expone directo al template para la sección "¿Se realizó el préstamo?".
    prestamo = estado_prestamo['prestamo']

    return render(request, 'reservas/detalles.html', {
        'reserva': reserva,
        'solicitud': solicitud,
        'insumos': insumos,
        'estado_prestamo': estado_prestamo,
        'prestamo': prestamo,
        'email_registrado': email_registrado,
        'puede_editar_insumos': puede_editar_insumos,
        'puede_cancelar': puede_cancelar,
        'limite_cancelacion': CancelarReservaService.limite_cancelacion(reserva),
        'cedula': cedula,
        'email': email,
    })


def cancelar_reserva(request, id):
    """Autoservicio: quien hizo la reserva (identificado por cédula+email
    — ver MisReservasService) puede cancelarla mientras esté Aprobada, no
    tenga Prestamo asociado, y falten al menos CancelarReservaService.
    HORAS_LIMITE horas para fecha_reserva. Sin @rol_requerido a propósito:
    esta acción es del solicitante, no del laboratorista — ese cancela sin
    estas restricciones desde aprobar_reserva o cancelar_reserva_admin."""
    reserva = get_object_or_404(Reserva, id=id)
    solicitud = reserva.solicitud.first()

    cedula = request.POST.get('cedula') or request.GET.get('cedula', '')
    email = request.POST.get('email') or request.GET.get('email', '')

    if not MisReservasService.es_propietario(solicitud, cedula, email):
        return render(request, 'reservas/detalles_no_autorizado.html', status=403)

    errores = []
    if request.method == 'POST':
        try:
            CancelarReservaService.cancelar_propietario(reserva, cedula, email)
            url = reverse('detalle_reserva_propietario', args=[reserva.id])
            return redirect(f'{url}?{urlencode({"cedula": cedula, "email": email})}')
        except ValidationError as e:
            errores = e.messages

    return render(request, 'reservas/cancelar.html', {
        'reserva': reserva,
        'cedula': cedula,
        'email': email,
        'errores': errores,
    })


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def cancelar_reserva_admin(request, id):
    """Cancelación administrativa: sin las restricciones de
    cancelar_reserva (estado, préstamo, 2 horas de anticipación) — por eso
    exige un motivo, que queda en el log y en el email al solicitante."""
    reserva = get_object_or_404(Reserva, id=id)
    try:
        verificar_acceso_reserva(request.user, reserva)
    except PermissionDenied:
        return render(request, 'error_sin_acceso.html', status=403)

    errores = []
    if request.method == 'POST':
        motivo = request.POST.get('motivo', '')
        try:
            CancelarReservaService.cancelar_admin(reserva, request.user, motivo)
            return redirect('detalle_reserva', id=reserva.pk)
        except ValidationError as e:
            errores = e.messages

    return render(request, 'reservas/cancelar_admin.html', {
        'reserva': reserva,
        'errores': errores,
    })


@rol_requerido('Administrador', 'Laboratorista')
def aprobar_reserva(request, id):
    reserva = get_object_or_404(Reserva, id=id)
    try:
        verificar_acceso_laboratorio(request.user, laboratorio_de_reserva(reserva))
    except PermissionDenied:
        return render(request, 'error_sin_acceso.html', status=403)

    if request.method == 'POST':
        accion = request.POST.get('accion')

        if accion == 'cancelar':
            reserva.estado = EstadoReserva.objects.get(nombre='Cancelada')
            reserva.save()
        return redirect('detalle_reserva', id=reserva.pk)

    return render(request, 'reservas/aprobar.html', {'reserva': reserva})


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def exportar_reservas_excel(request):
    if request.method != 'POST':
        return redirect('lista_reservas')

    import io
    from datetime import date

    from django.http import FileResponse

    from utils.excel_export import export_reservas_excel

    reservas = Reserva.objects.select_related('estado').prefetch_related(
        'solicitud', 'solicitud__laboratorio', 'solicitud__modulos_asignados__division', 'solicitud__modulos_asignados__categoria'
    ).order_by('-fecha_reserva')
    try:
        reservas = filtrar_reservas_visibles(request.user, reservas)
    except PermissionDenied:
        return render(request, 'error_sin_laboratorio.html', status=403)

    estado_filtro = request.POST.get('estado', '')
    fecha_inicio  = request.POST.get('fecha_inicio', '')
    fecha_fin     = request.POST.get('fecha_fin', '')

    if estado_filtro:
        reservas = reservas.filter(estado__nombre=estado_filtro)
    if fecha_inicio:
        reservas = reservas.filter(fecha_reserva__date__gte=fecha_inicio)
    if fecha_fin:
        reservas = reservas.filter(fecha_reserva__date__lte=fecha_fin)

    logger.info(f"exportar_reservas_excel | usuario={request.user.email}")

    wb = export_reservas_excel(reservas)
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    return FileResponse(
        buffer,
        as_attachment=True,
        filename=f'reservas_{date.today().isoformat()}.xlsx',
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def reservas_para_prestamo(request):
    ahora = datetime.now()
    reservas = Reserva.objects.filter(
        estado__nombre='Aprobada',
        prestamo__isnull=True,
        hora_limite_retiro__gt=ahora,
        fecha_reserva__lte=ahora
    ).order_by('-fecha_creacion')
    try:
        reservas = filtrar_reservas_visibles(request.user, reservas)
    except PermissionDenied:
        return render(request, 'error_sin_laboratorio.html', status=403)

    return render(request, 'reservas/para_prestamo.html', {'reservas': reservas})


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def horarios_disponibles(request):
    slots = []
    hoy   = datetime.now()

    dias_semana = {
        'lunes': 0, 'martes': 1, 'miercoles': 2,
        'jueves': 3, 'viernes': 4, 'sabado': 5
    }

    horarios = HorarioLaboratorio.objects.all()

    for semana in range(4):
        for horario in horarios:
            dia_num = dias_semana.get(horario.dia)
            if dia_num is None:
                continue
            dias_hasta = (dia_num - hoy.weekday()) % 7
            fecha  = hoy + timedelta(days=dias_hasta + semana * 7)
            inicio = datetime.combine(fecha.date(), horario.hora_inicio)
            fin    = datetime.combine(fecha.date(), horario.hora_fin)

            slots.append({
                'title':     'Bloqueado' if horario.bloqueado else 'Disponible',
                'start':     inicio.strftime('%Y-%m-%dT%H:%M:%S'),
                'end':       fin.strftime('%Y-%m-%dT%H:%M:%S'),
                'color':     '#dc3545' if horario.bloqueado else '#28a745',
                'bloqueado': horario.bloqueado,
                'motivo':    horario.motivo_bloqueo if horario.bloqueado else ''
            })

    return JsonResponse(slots, safe=False)


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def eliminar_insumo_reserva(request, reserva_id, insumo_id):
    reserva = get_object_or_404(Reserva, id=reserva_id)
    try:
        verificar_acceso_reserva(request.user, reserva)
    except PermissionDenied:
        return render(request, 'error_sin_acceso.html', status=403)

    insumo  = get_object_or_404(ReservaInsumo, id=insumo_id, reserva=reserva)

    if request.method == 'POST':
        insumo.delete()
        if not ReservaInsumo.objects.filter(reserva=reserva).exists():
            reserva.estado = EstadoReserva.objects.get(nombre='Cancelada')
            reserva.save()
            return redirect('lista_reservas')
        return redirect('detalle_reserva', id=reserva_id)

    return render(request, 'reservas/confirmar_eliminar_insumo.html', {
        'reserva': reserva,
        'insumo':  insumo
    })


@rol_requerido('Administrador', 'Laboratorista', 'Monitor')
def editar_insumos_reserva(request, id):
    """Permite a un Laboratorista o Monitor (solo del laboratorio de esta
    reserva; el Monitor solo si es de un estudiante) o a un Administrador agregar/quitar/cambiar la cantidad de los insumos de
    una Reserva Aprobada mientras todavía no exista un Prestamo asociado —
    fecha/hora, laboratorio y módulos no se tocan acá. Ver
    EditarInsumosReservaService para las reglas de acceso y validación."""
    reserva = get_object_or_404(Reserva, id=id)
    laboratorio = EditarInsumosReservaService.verificar_acceso(reserva, request.user)

    insumos_actuales = ReservaInsumo.objects.filter(reserva=reserva).select_related('insumo')
    errores = []

    if request.method == 'POST':
        ids_str        = request.POST.get('insumos_ids', '')
        cantidades_str = request.POST.get('insumos_cantidades', '')
        ids            = [x for x in ids_str.split(',') if x.strip()]
        cantidades     = [x for x in cantidades_str.split(',') if x.strip()]

        items = []
        if len(ids) != len(cantidades):
            errores = ['Datos de insumos inválidos.']
        else:
            try:
                items = [
                    {'insumo_id': int(insumo_id), 'cantidad': int(cantidad)}
                    for insumo_id, cantidad in zip(ids, cantidades)
                ]
            except ValueError:
                errores = ['Datos de insumos inválidos.']

        if not errores:
            try:
                EditarInsumosReservaService.guardar(reserva, request.user, items)
                return redirect('detalle_reserva', id=reserva.pk)
            except ValidationError as e:
                errores = e.messages

    return render(request, 'reservas/editar_insumos.html', {
        'reserva':          reserva,
        'laboratorio':      laboratorio,
        'insumos_actuales': insumos_actuales,
        'errores':          errores,
    })