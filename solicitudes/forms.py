"""
forms.py — solicitudes
Formularios EstudianteSolicitudForm, ProfesorSolicitudForm y CursoForm.
"""
from datetime import date
from django import forms
from django.core.exceptions import ValidationError
from .models import Profesor, SolicitudReserva, Curso, SolicitudInsumo
from inventario.models import Insumo
from laboratorio.models import Laboratorio
from users.fields import CorreoUdeaField

CARRERAS_INGENIERIA = [
    ('', '--- Selecciona una carrera ---'),
    ('Ingeniería de Sistemas', 'Ingeniería de Sistemas'),
    ('Ingeniería Civil', 'Ingeniería Civil'),
    ('Ingeniería Eléctrica', 'Ingeniería Eléctrica'),
    ('Ingeniería Mecánica', 'Ingeniería Mecánica'),
    ('Ingeniería Industrial', 'Ingeniería Industrial'),
    ('Ingeniería de Software', 'Ingeniería de Software'),
    ('Ingeniería Química', 'Ingeniería Química'),
    ('Ingeniería Electrónica', 'Ingeniería Electrónica'),
    ('Ingeniería Ambiental', 'Ingeniería Ambiental'),
    ('Ingeniería de Telecomunicaciones', 'Ingeniería de Telecomunicaciones'),
]


class _ModulosLibresDeCursosMixin:
    """Rechaza la solicitud si alguno de los módulos elegidos (modulos_ids)
    está ocupado por un curso en ese horario. Corre después de
    SolicitudReserva.clean() (_post_clean), con las horas ya normalizadas por
    el modelo; la regla vive en solicitudes/services/horario_cursos.py."""

    # Cuántos de los módulos enviados se asignan de verdad (el estudiante
    # solo usa el primero, ver CrearSolicitudReservaService.crear_desde_estudiante).
    max_modulos_elegidos = None

    def _post_clean(self):
        super()._post_clean()
        if self.errors or not self.instance.necesita_modulo:
            return
        texto = (self.cleaned_data or {}).get('modulos_ids') or ''
        ids = [int(x) for x in str(texto).split(',') if x.strip().isdigit()]
        if self.max_modulos_elegidos is not None:
            ids = ids[:self.max_modulos_elegidos]
        if ids:
            error = self.instance.error_bloqueo_por_curso(ids)
            if error:
                self.add_error(None, error)


class EstudianteSolicitudForm(_ModulosLibresDeCursosMixin, forms.ModelForm):
    max_modulos_elegidos = 1

    programa = forms.ChoiceField(
        choices=CARRERAS_INGENIERIA,
        widget=forms.Select(attrs={'class': 'form-select'})
    )

    email = CorreoUdeaField(
        label='Email Institucional',
        required=True,
        help_text='Debe ser @udea.edu.co',
        widget=forms.EmailInput(attrs={
            'class': 'form-control',
            'placeholder': 'tucorreo@udea.edu.co',
        })
    )

    insumos_ids = forms.CharField(
        widget=forms.HiddenInput(),
        required=False
    )
    insumos_cantidades = forms.CharField(
        widget=forms.HiddenInput(),
        required=False
    )
    # La plantilla ya lo envía; acá solo se valida contra los cursos (la
    # vista lo sigue pasando a crear_desde_estudiante).
    modulos_ids = forms.CharField(
        widget=forms.HiddenInput(),
        required=False
    )

    class Meta:
        model = SolicitudReserva
        fields = ['nombre', 'cedula', 'email', 'programa', 'laboratorio', 'fecha_reserva', 'hora_inicio', 'hora_fin', 'necesita_modulo', 'observaciones']
        widgets = {
            'nombre': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'Nombre completo'
                }
            ),
            'cedula': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'Número de identificación',
                    'type': 'number'
                }
            ),
            'laboratorio': forms.Select(attrs={'class': 'form-select'}),
            'fecha_reserva': forms.DateInput(
                attrs={
                    'class': 'form-control',
                    'type': 'date'
                }
            ),
            'hora_inicio': forms.TimeInput(
                attrs={
                    'class': 'form-control',
                    'type': 'time'
                }
            ),
            'hora_fin': forms.TimeInput(
                attrs={
                    'class': 'form-control',
                    'type': 'time'
                }
            ),
            'necesita_modulo': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'observaciones': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Observaciones (opcional)'
                }
            ),
        }

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.instance.tipo_solicitante = 'estudiante'
        if user and user.is_authenticated:
            self.instance.usuario = user

        self.fields['laboratorio'].queryset = Laboratorio.objects.filter(activo=True)
        self.fields['fecha_reserva'].widget.attrs['min'] = date.today().isoformat()

        # Cargar programas desde la base de datos
        from users.models import ProgramaAcademico
        self.fields['programa'].choices = (
            [('', '--- Selecciona un programa ---')] +
            [(p.nombre, p.nombre) for p in ProgramaAcademico.objects.filter(activo=True)]
        )

        # Hacer campos requeridos de forma segura
        campos_requeridos = ['nombre', 'cedula', 'programa', 'laboratorio', 'fecha_reserva', 'hora_inicio', 'hora_fin']
        for campo in campos_requeridos:
            if campo in self.fields:
                self.fields[campo].required = True

    def clean(self):
        cleaned_data = super().clean() or {}

        # Validar que cédula sea solo números
        cedula = cleaned_data.get('cedula', '')
        if cedula and not str(cedula).isdigit():
            raise ValidationError({'cedula': 'La cédula debe contener solo números.'})

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self.user and self.user.is_authenticated:
            instance.usuario = self.user
        instance.tipo_solicitante = 'estudiante'
        instance.clean()

        if commit:
            instance.save()
            self._guardar_insumos(instance)

        return instance

    def _guardar_insumos(self, instance):
        cleaned_data = self.cleaned_data or {}
        ids_str = cleaned_data.get('insumos_ids', '')
        cantidades_str = cleaned_data.get('insumos_cantidades', '')

        if not ids_str:
            return

        try:
            ids = [int(id_num) for id_num in str(ids_str).split(',') if id_num]
            cantidades = [int(cant) for cant in str(cantidades_str).split(',') if cant]

            SolicitudInsumo.objects.filter(solicitud=instance).delete()

            for insumo_id, cantidad in zip(ids, cantidades):
                try:
                    insumo = Insumo.objects.get(id=insumo_id)
                    SolicitudInsumo.objects.create(
                        solicitud=instance,
                        insumo=insumo,
                        cantidad=cantidad
                    )
                except Insumo.DoesNotExist:
                    pass
        except (ValueError, AttributeError):
            pass


class ProfesorSolicitudForm(_ModulosLibresDeCursosMixin, forms.ModelForm):
    # Opcional (a diferencia de EstudianteSolicitudForm): un profesor con
    # curso registrado queda vinculado a su cuenta Usuario y "Mis Reservas"
    # ya lo encuentra por usuario.email — pero si lo escribe acá, se guarda
    # en SolicitudReserva.email igual que en los demás flujos.
    email = CorreoUdeaField(
        label='Email Institucional',
        required=False,
        help_text='Debe ser @udea.edu.co',
        widget=forms.EmailInput(attrs={
            'class': 'form-control',
            'placeholder': 'tucorreo@udea.edu.co',
        })
    )

    insumos_ids = forms.CharField(
        widget=forms.HiddenInput(),
        required=False
    )
    insumos_cantidades = forms.CharField(
        widget=forms.HiddenInput(),
        required=False
    )
    modulos_ids = forms.CharField(
        widget=forms.HiddenInput(),
        required=False
    )

    class Meta:
        model = SolicitudReserva
        fields = ['nombre', 'cedula', 'email', 'curso', 'laboratorio', 'fecha_reserva', 'hora_inicio', 'hora_fin', 'necesita_modulo', 'observaciones']
        widgets = {
            'nombre': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'Nombre completo'
                }
            ),
            'cedula': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'Cédula',
                    'type': 'number'
                }
            ),
            'curso': forms.Select(attrs={'class': 'form-select'}),
            'laboratorio': forms.Select(attrs={'class': 'form-select'}),
            'fecha_reserva': forms.DateInput(
                attrs={
                    'class': 'form-control',
                    'type': 'date'
                }
            ),
            'hora_inicio': forms.TimeInput(
                attrs={
                    'class': 'form-control',
                    'type': 'time'
                }
            ),
            'hora_fin': forms.TimeInput(
                attrs={
                    'class': 'form-control',
                    'type': 'time'
                }
            ),
            'necesita_modulo': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'observaciones': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Observaciones (opcional)'
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.tipo_solicitante = 'profesor'

        self.fields['laboratorio'].queryset = Laboratorio.objects.filter(activo=True)
        self.fields['fecha_reserva'].widget.attrs['min'] = date.today().isoformat()

        campos_requeridos = ['nombre', 'cedula', 'curso', 'laboratorio', 'fecha_reserva', 'hora_inicio', 'hora_fin']
        for campo in campos_requeridos:
            if campo in self.fields:
                self.fields[campo].required = True

    def clean(self):
        cleaned_data = super().clean() or {}

        # Validar que cédula sea solo números
        cedula = cleaned_data.get('cedula', '')
        if cedula and not str(cedula).isdigit():
            raise ValidationError({'cedula': 'La cédula debe contener solo números.'})

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.tipo_solicitante = 'profesor'
        instance.clean()

        if commit:
            instance.save()
            self._guardar_insumos(instance)
            self._asignar_modulos(instance)

        return instance

    def _asignar_modulos(self, instance):
        """Usa los módulos elegidos manualmente en el mapa del formulario
        (modulos_ids) si el profesor seleccionó alguno; si no marcó
        necesita_modulo, no asigna nada; si lo marcó pero no eligió módulos
        específicos (JS deshabilitado, etc.), cae al reparto automático."""
        if not instance.necesita_modulo:
            return

        ids_str = (self.cleaned_data or {}).get('modulos_ids', '')
        if ids_str:
            from laboratorio.models import Modulo
            ids = [int(x) for x in ids_str.split(',') if x.strip().isdigit()]
            modulos = Modulo.objects.filter(
                id__in=ids,
                laboratorio=instance.laboratorio,
                disponible=True,
            )
            instance.modulos_asignados.set(modulos)
        else:
            instance.asignar_modulos_automaticamente()

    def _guardar_insumos(self, instance):
        cleaned_data = self.cleaned_data or {}
        ids_str = cleaned_data.get('insumos_ids', '')
        cantidades_str = cleaned_data.get('insumos_cantidades', '')

        if not ids_str:
            return

        try:
            ids = [int(id_num) for id_num in str(ids_str).split(',') if id_num]
            cantidades = [int(cant) for cant in str(cantidades_str).split(',') if cant]

            SolicitudInsumo.objects.filter(solicitud=instance).delete()

            for insumo_id, cantidad in zip(ids, cantidades):
                try:
                    insumo = Insumo.objects.get(id=insumo_id)
                    SolicitudInsumo.objects.create(
                        solicitud=instance,
                        insumo=insumo,
                        cantidad=cantidad
                    )
                except Insumo.DoesNotExist:
                    pass
        except (ValueError, AttributeError):
            pass


class _SeccionSelect(forms.Select):
    """Select de secciones con data-laboratorio en cada opción, para que la
    plantilla muestre solo las del laboratorio elegido (solo presentación:
    CursoForm.clean() valida la pertenencia en el servidor)."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        opcion = super().create_option(name, value, label, selected, index, subindex, attrs)
        instancia = getattr(value, 'instance', None)
        if instancia is not None:
            opcion['attrs']['data-laboratorio'] = instancia.laboratorio_id
        return opcion


class CursoForm(forms.ModelForm):
    """Curso con su Profesor (sin cuenta). Solo ofrece Profesores ACTIVOS;
    Curso.clean() también rechaza uno inactivo.

    Horario semanal y sección: mismos formatos que la importación (el parser
    es solicitudes/services/horario_cursos.leer_dias / leer_hora) y la misma
    regla de cruces (Curso.clean()). El horario es opcional pero va completo
    (días + hora de inicio + hora de fin) y necesita laboratorio. La sección
    es obligatoria si el laboratorio tiene secciones y va vacía si no tiene."""

    dias = forms.CharField(
        label='Días', required=False,
        help_text='Códigos lu, ma, mi, ju, vi, sa, do separados por coma (por ejemplo: lu, mi).',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'lu, mi'}),
    )
    hora_inicio = forms.CharField(
        label='Hora de inicio', required=False, help_text='HH:MM en 24 horas.',
        widget=forms.TextInput(attrs={'class': 'form-control', 'type': 'time'}),
    )
    hora_fin = forms.CharField(
        label='Hora de fin', required=False, help_text='HH:MM en 24 horas.',
        widget=forms.TextInput(attrs={'class': 'form-control', 'type': 'time'}),
    )
    seccion = forms.ModelChoiceField(
        label='Sección', required=False, queryset=None,
        empty_label='Sin sección (todo el laboratorio)',
        widget=_SeccionSelect(attrs={'class': 'form-select'}),
        error_messages={'invalid_choice': 'Elige una sección del laboratorio del curso.'},
    )

    class Meta:
        model = Curso
        fields = ['nombre', 'codigo', 'laboratorio', 'profesor', 'cantidad_estudiantes',
                  'dias', 'hora_inicio', 'hora_fin', 'seccion']
        widgets = {
            'nombre': forms.TextInput(
                attrs={'class': 'form-control', 'placeholder': 'Nombre del curso'}
            ),
            'codigo': forms.TextInput(
                attrs={'class': 'form-control', 'placeholder': 'Código único del curso'}
            ),
            'laboratorio': forms.Select(attrs={'class': 'form-select'}),
            'profesor': forms.Select(attrs={'class': 'form-select'}),
            'cantidad_estudiantes': forms.NumberInput(
                attrs={'class': 'form-control', 'min': '1'}
            ),
        }
        error_messages = {'profesor': {'invalid_choice': 'Selecciona un profesor activo.'}}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['laboratorio'].queryset = Laboratorio.objects.filter(activo=True).order_by('nombre')
        self.fields['laboratorio'].empty_label = 'Sin laboratorio asignado'
        self.fields['profesor'].queryset = Profesor.objects.filter(activo=True).order_by('apellido', 'nombre')
        self.fields['profesor'].empty_label = '-- Selecciona un profesor --'
        self.fields['profesor'].label_from_instance = lambda p: f'{p.nombre_completo} — {p.cedula}'

        from laboratorio.models import Division
        self.fields['seccion'].queryset = (Division.objects.select_related('laboratorio')
                                           .order_by('laboratorio__nombre', 'nombre'))
        self.fields['seccion'].label_from_instance = lambda d: f'{d.nombre} ({d.laboratorio.nombre})'

        # Al editar: el horario guardado aparece en el mismo formato que se
        # escribe ('lu, mi' y 'HH:MM'), así que guardar sin tocarlo lo conserva.
        if self.instance.pk and not self.is_bound:
            from solicitudes.services.horario_cursos import texto_dias
            self.initial['dias'] = texto_dias(self.instance.dias)
            for campo in ('hora_inicio', 'hora_fin'):
                valor = getattr(self.instance, campo)
                self.initial[campo] = valor.strftime('%H:%M') if valor else ''

    def clean_dias(self):
        from solicitudes.services.horario_cursos import FORMATO_DIAS, leer_dias

        texto = self.cleaned_data.get('dias', '').strip()
        if not texto:
            return []
        dias = leer_dias(texto)
        if dias is None:
            raise ValidationError(f'Días inválidos ("{texto}"): usa {FORMATO_DIAS}.')
        return dias

    def _clean_hora(self, campo):
        from solicitudes.services.horario_cursos import FORMATO_HORA, leer_hora

        texto = self.cleaned_data.get(campo, '').strip()
        if not texto:
            return None
        hora = leer_hora(texto)
        if hora is None:
            raise ValidationError(f'Hora inválida ("{texto}"): usa {FORMATO_HORA}.')
        return hora

    def clean_hora_inicio(self):
        return self._clean_hora('hora_inicio')

    def clean_hora_fin(self):
        return self._clean_hora('hora_fin')

    def clean(self):
        cleaned = super().clean()
        laboratorio = cleaned.get('laboratorio')
        seccion = cleaned.get('seccion')
        # Campos que ya fallaron (formato inválido) no se vuelven a reportar.
        dias = cleaned.get('dias') if 'dias' not in self.errors else None
        inicio = cleaned.get('hora_inicio')
        fin = cleaned.get('hora_fin')

        presentes = {'dias': bool(dias), 'hora_inicio': inicio is not None, 'hora_fin': fin is not None}
        fallidos = {c for c in presentes if c in self.errors}
        if any(presentes.values()) and not all(presentes.values()):
            faltan = {
                'dias': 'Indica los días del curso (por ejemplo: lu, mi).',
                'hora_inicio': 'Indica la hora de inicio.',
                'hora_fin': 'Indica la hora de fin.',
            }
            for campo, presente in presentes.items():
                if not presente and campo not in fallidos:
                    self.add_error(campo, faltan[campo] + ' El horario va completo: días, hora de inicio y hora de fin.')
        if inicio is not None and fin is not None and fin <= inicio:
            self.add_error('hora_fin', 'La hora de fin debe ser posterior a la hora de inicio.')
        if all(presentes.values()) and laboratorio is None and 'laboratorio' not in self.errors:
            self.add_error('laboratorio', 'Elige el laboratorio del curso para asignarle un horario.')

        if 'laboratorio' not in self.errors and 'seccion' not in self.errors:
            if laboratorio is None:
                if seccion is not None:
                    self.add_error('seccion', 'Un curso sin laboratorio no puede tener sección.')
            else:
                secciones = list(laboratorio.divisiones.order_by('nombre'))
                if not secciones and seccion is not None:
                    self.add_error('seccion', f'{laboratorio.nombre} no tiene secciones: deja la sección vacía '
                                              '(el curso ocupa todo el laboratorio).')
                elif secciones and seccion is None:
                    nombres = ', '.join(s.nombre for s in secciones)
                    self.add_error('seccion', f'La sección es obligatoria: {laboratorio.nombre} tiene secciones '
                                              f'({nombres}).')
                elif seccion is not None and seccion.laboratorio_id != laboratorio.id:
                    self.add_error('seccion', f'La sección "{seccion.nombre}" no es de {laboratorio.nombre}.')
        return cleaned

    def _post_clean(self):
        # Con errores de formulario no se valida el modelo: Curso.clean()
        # repetiría los mismos problemas (horario incompleto, sección) con
        # otro texto. Sin errores, Curso.clean() valida los cruces con la
        # misma regla que la importación.
        if self._errors:
            return
        super()._post_clean()


class ProfesorHabilitadoForm(forms.ModelForm):
    """Editar un Profesor habilitado (sin cuenta). La cédula no se edita: es
    la identidad del profesor en cursos y reservas. El correo es opcional y
    solo se valida su formato: los registros viejos con otro dominio se
    conservan (la regla @udea.edu.co es del formulario público de registro)."""

    programa = forms.ChoiceField(
        required=False, label='Programa académico',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )

    class Meta:
        model = Profesor
        fields = ['nombre', 'apellido', 'correo', 'programa']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control'}),
            'apellido': forms.TextInput(attrs={'class': 'form-control'}),
            'correo': forms.EmailInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from users.models import ProgramaAcademico

        opciones = [('', '-- Sin programa --')] + [
            (p.nombre, p.nombre) for p in ProgramaAcademico.objects.filter(activo=True)
        ]
        # Conserva el programa actual aunque ya no esté activo o no exista.
        actual = self.instance.programa if self.instance.pk else ''
        if actual and actual not in dict(opciones):
            opciones.append((actual, actual))
        self.fields['programa'].choices = opciones


class ImportarCursosForm(forms.Form):
    """Paso 1 de la importación de cursos: archivo + laboratorio destino.
    Mismo formulario que la importación de inventario, con las reglas de
    archivo de cursos (ImportadorCursos.validar_archivo). El queryset del
    laboratorio solo es la lista que se ofrece: la vista vuelve a comprobar
    en el servidor que el usuario pueda importar en el laboratorio elegido."""

    archivo = forms.FileField(
        label='Archivo',
        help_text='Excel (.xlsx) o CSV (.csv), máximo 5 MB. Columnas: codigo, nombre, '
                  'cedula_profesor, cantidad_estudiantes, dias, hora_inicio, hora_fin, seccion.',
        widget=forms.FileInput(attrs={'class': 'form-control', 'accept': '.xlsx,.xlsm,.csv'}),
    )
    laboratorio = forms.ModelChoiceField(
        label='Laboratorio',
        queryset=Laboratorio.objects.none(),
        empty_label='Selecciona un laboratorio…',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )

    def __init__(self, *args, laboratorios=None, **kwargs):
        """`laboratorios`: queryset de los laboratorios que se ofrecen."""
        super().__init__(*args, **kwargs)
        if laboratorios is not None:
            self.fields['laboratorio'].queryset = laboratorios

    def clean_archivo(self):
        from .services.importador_cursos import ImportacionError, ImportadorCursos

        archivo = self.cleaned_data['archivo']
        try:
            ImportadorCursos.validar_archivo(archivo)
        except ImportacionError as e:
            raise forms.ValidationError(str(e))
        return archivo


class ImportarProfesoresForm(forms.Form):
    """Paso 1 de la importación de profesores: solo el archivo (los
    profesores no dependen de un laboratorio). Mismas reglas de archivo que
    la importación de cursos."""

    archivo = forms.FileField(
        label='Archivo',
        help_text='Excel (.xlsx) o CSV (.csv), máximo 5 MB. Columnas: cedula, nombre, apellido, '
                  'correo, programa, activo.',
        widget=forms.FileInput(attrs={'class': 'form-control', 'accept': '.xlsx,.xlsm,.csv'}),
    )

    def clean_archivo(self):
        from .services.importador_profesores import ImportacionError, ImportadorProfesores

        archivo = self.cleaned_data['archivo']
        try:
            ImportadorProfesores.validar_archivo(archivo)
        except ImportacionError as e:
            raise forms.ValidationError(str(e))
        return archivo
