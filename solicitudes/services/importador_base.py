"""
importador_base.py — solicitudes
Base común de las importaciones con todo o nada (cursos y profesores).
Reutiliza el lector del importador de inventario (Excel/CSV, detección de
encabezados, limpieza de celdas, números de fila y paso por la sesión) y lo
parametriza con las columnas de cada importación:

    class ImportadorX(ImportadorConCampos):
        CAMPOS = [(campo, etiqueta, [sinónimos normalizados]), ...]
        CAMPOS_OBLIGATORIOS = (...)

El orden de CAMPOS importa: cada campo se asigna a una sola columna, en ese
orden, primero por coincidencia exacta con un sinónimo y después por
coincidencia de palabra. PDF no se acepta: estos listados se exportan
siempre a Excel o CSV.
"""
import os
import re

from inventario.services.importador import ImportacionError, ImportadorInventario, normalizar


def detectar_columnas(columnas, campos):
    """{columna original: campo} para las columnas reconocidas según
    `campos` ([(campo, etiqueta, sinónimos)]). Cada campo y cada columna se
    usan una vez."""
    normalizadas = {col: normalizar(col) for col in columnas}
    mapeo = {}
    for exacto in (True, False):
        for campo, _, sinonimos in campos:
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


class ImportadorConCampos(ImportadorInventario):

    EXTENSIONES = ('.xlsx', '.xlsm', '.csv')
    CAMPOS = []
    CAMPOS_OBLIGATORIOS = ()

    @classmethod
    def etiquetas(cls):
        return {campo: etiqueta for campo, etiqueta, _ in cls.CAMPOS}

    @classmethod
    def detectar_columnas(cls, columnas):
        return detectar_columnas(columnas, cls.CAMPOS)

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
        """Como en inventario, pero con las columnas de esta importación: la
        fila (entre las primeras) con más columnas reconocidas; si ninguna,
        la primera con la mitad de las celdas llenas y en texto."""
        candidatas = range(min(self.FILAS_BUSQUEDA_ENCABEZADO, len(df)))
        mejor, mejor_puntaje = None, 0
        for i in candidatas:
            celdas = [c for c in df.iloc[i].tolist() if c is not None]
            puntaje = len(self.detectar_columnas(celdas))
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
        etiquetas = self.etiquetas()
        tabla = self.leer()
        mapeo = self.detectar_columnas(list(tabla.columns))
        faltantes = [etiquetas[c] for c in self.CAMPOS_OBLIGATORIOS if c not in mapeo.values()]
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
                 'etiqueta': etiquetas[mapeo[col]] if col in mapeo else None}
                for col in tabla.columns
            ],
            'mapeo': mapeo,
            'filas_numeradas': list(zip(self._numeros_fila[:n], filas)),
            'total_filas': len(tabla),
            'advertencias': self.advertencias,
        }

    def datos_sesion(self, laboratorio_id=None):
        datos = super().datos_sesion(laboratorio_id)
        datos['mapeo'] = self.detectar_columnas(datos['columnas'])
        return datos

    @classmethod
    def validar_mapeo(cls, mapeo, columnas):
        """Lista de errores (vacía = OK) de un mapeo {columna: campo}."""
        etiquetas = cls.etiquetas()
        errores = []
        usados = {}
        for columna, campo in mapeo.items():
            if columna not in columnas:
                errores.append(f'La columna "{columna}" no existe en el archivo.')
            elif campo not in etiquetas:
                errores.append(f'Campo desconocido para la columna "{columna}".')
            elif campo in usados:
                errores.append(
                    f'El campo {etiquetas[campo]} está asignado a dos columnas: '
                    f'"{usados[campo]}" y "{columna}".'
                )
            else:
                usados[campo] = columna
        for campo in cls.CAMPOS_OBLIGATORIOS:
            if campo not in usados:
                errores.append(f'Asigna una columna al campo obligatorio {etiquetas[campo]}.')
        return errores

    def valores_por_fila(self, mapeo):
        """[(número de fila en el archivo, {campo: texto})] según `mapeo`."""
        tabla = self.leer()
        columna_de = {campo: columna for columna, campo in mapeo.items()}
        resultado = []
        for posicion, fila in enumerate(tabla.to_dict('records')):
            numero = self._numeros_fila[posicion] if posicion < len(self._numeros_fila) else posicion + 1
            resultado.append((numero, {campo: str(fila.get(col) or '').strip() for campo, col in columna_de.items()}))
        return resultado
