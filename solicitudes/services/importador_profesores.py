"""
importador_profesores.py — solicitudes
Importación de Profesores habilitados (solicitudes.Profesor, sin cuenta)
desde Excel (.xlsx) o CSV. Mismo flujo y mismo lector que la importación de
cursos (importador_base.ImportadorConCampos): subir, mapear, validar
(simulación + tabla de errores por fila) y guardar con todo o nada.

Columnas: cedula, nombre, apellido, correo, programa, activo.

Reglas por fila:
- cedula: obligatoria, solo dígitos (máx. 20; así la piden los demás
  formularios del sistema), única dentro del archivo. Si ya existe un
  Profesor con esa cédula, se ACTUALIZAN sus datos; si no, se crea.
- nombre y apellido: obligatorios (máx. 100). Profesor.apellido es
  obligatorio en el modelo.
- correo: obligatorio y @udea.edu.co (users.validators.validar_correo_institucional).
- programa: opcional, texto libre (máx. 200).
- activo: opcional; sí/no (también si, s, x, 1, true, activo / n, 0, false,
  inactivo). Vacío: un profesor nuevo queda activo y uno existente conserva
  su estado (vacío no reactiva a uno que se desactivó a propósito).

Nunca borra profesores ni cursos: solo crea y actualiza. Con un solo error
no se guarda ninguna fila; al guardar se valida de nuevo contra la BD.
"""
import re

from inventario.services.importador import ImportacionError, normalizar  # noqa: F401 (la usan vistas y formularios)
from solicitudes.services.importador_base import ImportadorConCampos

CAMPOS = [
    ('cedula', 'Cédula', ['cedula', 'documento', 'numero de documento', 'identificacion', 'cc',
                          'cedula profesor', 'cedula del profesor']),
    ('apellido', 'Apellido', ['apellido', 'apellidos']),
    ('nombre', 'Nombre', ['nombre', 'nombres']),
    ('correo', 'Correo', ['correo', 'email', 'e mail', 'correo electronico', 'correo institucional']),
    ('programa', 'Programa', ['programa', 'programa academico', 'dependencia']),
    ('activo', 'Activo', ['activo', 'habilitado', 'estado']),
]
ETIQUETAS_CAMPO = {campo: etiqueta for campo, etiqueta, _ in CAMPOS}
CAMPOS_OBLIGATORIOS = ('cedula', 'nombre', 'apellido', 'correo')

MAX_CEDULA = 20
MAX_NOMBRE = 100
MAX_PROGRAMA = 200

VALORES_ACTIVO = {
    'si': True, 's': True, 'x': True, '1': True, 'true': True, 'activo': True,
    'no': False, 'n': False, '0': False, 'false': False, 'inactivo': False,
}


def leer_activo(texto):
    """'Sí' → True, 'no' → False, '' → None (sin valor); 'tal vez' → ValueError."""
    if not texto:
        return None
    valor = VALORES_ACTIVO.get(normalizar(texto))
    if valor is None:
        raise ValueError(texto)
    return valor


class ImportadorProfesores(ImportadorConCampos):

    CAMPOS = CAMPOS
    CAMPOS_OBLIGATORIOS = CAMPOS_OBLIGATORIOS

    def validar(self, mapeo):
        """Simula la importación. No escribe nada."""
        return _ValidacionProfesores(self, mapeo).ejecutar()

    def guardar(self, mapeo):
        """Valida de nuevo contra la BD actual y, si no hay ningún error,
        crea y actualiza los profesores en una transacción. Con errores no
        guarda nada (resultado.guardado = False)."""
        from django.db import transaction

        from solicitudes.models import Profesor

        with transaction.atomic():
            resultado = self.validar(mapeo)
            if resultado.errores:
                return resultado
            for plan in resultado.plan:
                profesor = plan['existente'] or Profesor(cedula=plan['cedula'])
                profesor.nombre = plan['nombre']
                profesor.apellido = plan['apellido']
                profesor.correo = plan['correo']
                profesor.programa = plan['programa']
                profesor.activo = plan['activo']
                profesor.full_clean()
                profesor.save()
            resultado.guardado = True
        return resultado


class ResultadoProfesores:
    """Lo que hará (validar) o hizo (guardar) una importación de profesores.
    resumen() es la versión serializable (plantilla y sesión)."""

    def __init__(self, archivo, total_filas):
        self.archivo = archivo
        self.total_filas = total_filas
        self.plan = []      # una entrada por fila válida
        self.errores = []   # {'fila', 'columna', 'mensaje'}
        self.guardado = False

    def error(self, fila, campo, mensaje):
        self.errores.append({'fila': fila, 'columna': ETIQUETAS_CAMPO[campo], 'mensaje': mensaje})

    def resumen(self):
        def fila(plan):
            return {
                'fila': plan['fila'], 'cedula': plan['cedula'], 'nombre': plan['nombre'],
                'apellido': plan['apellido'], 'correo': plan['correo'], 'programa': plan['programa'],
                'activo': plan['activo'],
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


class _ValidacionProfesores:

    def __init__(self, importador, mapeo):
        from solicitudes.models import Profesor

        self.importador = importador
        self.mapeo = mapeo
        self.resultado = ResultadoProfesores(importador.nombre, len(importador.leer()))
        self.profesores = {p.cedula: p for p in Profesor.objects.all()}
        self.cedulas_archivo = {}  # cédula → fila donde apareció primero

    def ejecutar(self):
        for numero, valores in self.importador.valores_por_fila(self.mapeo):
            self._fila(numero, valores)
        return self.resultado

    def _fila(self, numero, v):
        from django.core.exceptions import ValidationError

        from users.validators import validar_correo_institucional

        r = self.resultado
        errores_antes = len(r.errores)

        cedula = v.get('cedula', '')
        existente = None
        if not cedula:
            r.error(numero, 'cedula', 'La cédula es obligatoria.')
        elif not re.fullmatch(r'\d+', cedula):
            r.error(numero, 'cedula', f'Cédula inválida ("{cedula}"): debe tener solo números.')
        elif len(cedula) > MAX_CEDULA:
            r.error(numero, 'cedula', f'La cédula es demasiado larga (máx. {MAX_CEDULA} dígitos).')
        elif cedula in self.cedulas_archivo:
            r.error(numero, 'cedula',
                    f'La cédula "{cedula}" está repetida en el archivo (fila {self.cedulas_archivo[cedula]}).')
        else:
            self.cedulas_archivo[cedula] = numero
            existente = self.profesores.get(cedula)

        for campo, etiqueta in (('nombre', 'El nombre'), ('apellido', 'El apellido')):
            valor = v.get(campo, '')
            if not valor:
                r.error(numero, campo, f'{etiqueta} es obligatorio.')
            elif len(valor) > MAX_NOMBRE:
                r.error(numero, campo, f'{etiqueta} es demasiado largo (máx. {MAX_NOMBRE} caracteres).')

        correo = v.get('correo', '').lower()
        if not correo:
            r.error(numero, 'correo', 'El correo es obligatorio.')
        else:
            try:
                validar_correo_institucional(correo)
            except ValidationError as e:
                r.error(numero, 'correo', f'Correo inválido ("{v["correo"]}"): {" ".join(e.messages)}')

        programa = v.get('programa', '')
        if len(programa) > MAX_PROGRAMA:
            r.error(numero, 'programa', f'El programa es demasiado largo (máx. {MAX_PROGRAMA} caracteres).')

        try:
            activo = leer_activo(v.get('activo', ''))
        except ValueError:
            activo = None
            r.error(numero, 'activo', f'Valor inválido ("{v["activo"]}"): usa sí o no.')
        if activo is None:
            activo = existente.activo if existente is not None else True

        if len(r.errores) > errores_antes:
            return
        r.plan.append({
            'fila': numero, 'cedula': cedula, 'nombre': v['nombre'], 'apellido': v['apellido'],
            'correo': correo, 'programa': programa, 'activo': activo, 'existente': existente,
        })
