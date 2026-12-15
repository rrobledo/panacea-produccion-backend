"""Costeo por capas sobre el grafo de procesos.

Ver openspec/changes/masa-procesos-y-maquinaria/{specs/reportes-costos/spec.md,
design.md D7 y D14} en el repo `panacea-produccion`.

El costo se arma en dos capas. La primera pertenece a la masa y se comparte;
la segunda pertenece a cada rama y no se comparte. Esa separación es la que
hace que dos productos de la misma masa no terminen costando lo mismo:

    costo_kg_masa = (Σ(cantidad × precio) + minutos de amasado × costo_hora_planta)
                    ÷ cantidad buena del lote

    costo_rama    = masa_consumida × costo_kg_masa
                  + minutos_operario × (costo_hora_planta + tasa_cif_hora)

Los `minutos_directos` de una salida (el formado) son por el lote completo del
proceso destinado a ese producto, y los paga sólo esa salida.

La máquina no tiene tarifa propia: su costo entra por su depreciación, que es
parte del CIF (cif-y-depreciacion).

    costo_unitario = costo_rama ÷ salida_buena_de_la_rama
"""

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.insumos import Insumos
from app.models.maquinaria import ProcesoOperacion
from app.models.procesos import ROLES_SALIDA, Proceso, ProcesoLinea
from app.models.productos import Productos
from app.services import cif_service, costeo_contexto, maquinaria_service
from app.services.costeo_contexto import ContextoCosteo
from app.services.mano_obra_service import PENDIENTE_SIN_CONFIGURAR

PROFUNDIDAD_MAXIMA = 10


@dataclass
class CostoArticulo:
    articulo_id: int
    nombre: str
    unidad_base: str
    costo_insumos: float = 0.0
    costo_mano_obra: float = 0.0
    # Costos indirectos de fábrica absorbidos por los minutos de operario.
    costo_cif: float = 0.0
    # Minutos de mano de obra del proceso propio (sin los de semielaborados,
    # que entran ya costeados).
    minutos_mano_obra: float = 0.0
    cantidad_buena: float = 0.0
    detalle: list[dict] = field(default_factory=list)
    pendientes: list[str] = field(default_factory=list)
    # Desglose de `costo_insumos` hasta los insumos puros, aunque estén varios
    # procesos atrás (costo-fabrica-y-precios-sugeridos D4). Importes del
    # proceso completo, como `costo_insumos`:
    #   costo_insumos = Σ insumos + mano_obra_anidada + cif_anidado
    # donde los dos últimos son la mano de obra y el CIF de los semielaborados.
    insumos: dict[int, dict] = field(default_factory=dict)
    mano_obra_anidada: float = 0.0
    cif_anidado: float = 0.0
    naturaleza: str = ""
    # Lo que consume el proceso, en el orden de sus líneas, para armar el árbol
    # de costo (detalle-costo-capas-producto-final D1). Importes y cantidades
    # por lote del proceso, antes del reparto conjunto:
    #   {"tipo": "INSUMO", "id", "nombre", "categoria", "cantidad", "unidad", "importe"}
    #   {"tipo": "SEMIELABORADO", "cantidad", "unidad", "costo": CostoArticulo}
    componentes: list[dict] = field(default_factory=list)
    # Parte del proceso que le toca a este artículo cuando sale con
    # coproductos; 1 si es la única salida.
    proporcion_conjunta: float = 1.0

    def _sumar_insumo(self, insumo_id: int, nombre: str, categoria: str, importe: float, cantidad: float) -> None:
        fila = self.insumos.setdefault(
            insumo_id, {"nombre": nombre, "categoria": categoria, "importe": 0.0, "cantidad": 0.0}
        )
        fila["importe"] += importe
        fila["cantidad"] += cantidad

    @property
    def costo_total(self) -> float:
        return self.costo_insumos + self.costo_mano_obra + self.costo_cif

    @property
    def costo_unitario(self) -> float:
        return self.costo_total / self.cantidad_buena if self.cantidad_buena else 0.0


async def _minutos_operario(
    session: AsyncSession, proceso: Proceso, cantidad: float, unidades: float | None
) -> float:
    """Minutos de operario del proceso: las etapas con `requiere_operario`.

    Una etapa que ocupa máquina sin operario —la fermentación— suma tiempo de
    máquina y cero de mano de obra. Sin esa distinción el costo de mano de obra
    se infla y la capacidad del día se subestima, las dos cosas a la vez.
    """
    total = 0.0
    kilos = maquinaria_service.kilos_de_lote(proceso, cantidad)
    for operacion in await maquinaria_service.operaciones_de_proceso(session, proceso.id):
        if not operacion.requiere_operario:
            continue
        maquina = await maquinaria_service.resolver_maquina(
            session, operacion.maquina_tipo, operacion.capacidad_minima
        )
        _bachas, minutos = maquinaria_service.minutos_de_operacion(
            operacion, maquina, cantidad, unidades, kilos
        )
        total += minutos
    return total


async def costo_de_articulo(
    session: AsyncSession,
    articulo_id: int,
    _profundidad: int = 0,
    contexto: ContextoCosteo | None = None,
) -> CostoArticulo:
    """Costo por unidad de un artículo producido, recorriendo el grafo hacia atrás.

    La mano de obra se valúa con el costo por hora de la planta del mes
    (mano-obra-configurable), resuelto una vez en la llamada raíz y propagado
    en la recursión. `contexto` fija el mes (cierre-mensual-costos D2): sin
    él, el mes en curso.
    """
    if contexto is None:
        contexto = await costeo_contexto.para(session)
    mano_obra, cif = contexto.mano_obra, contexto.cif
    producto = (
        await session.execute(select(Productos).where(Productos.id == articulo_id))
    ).scalars().first()
    if producto is None:
        return CostoArticulo(articulo_id=articulo_id, nombre="", unidad_base="", pendientes=["No existe"])

    costo = CostoArticulo(
        articulo_id=producto.id, nombre=producto.nombre, unidad_base=producto.unidad_base,
        naturaleza=producto.naturaleza or "",
    )
    if _profundidad > PROFUNDIDAD_MAXIMA:
        costo.pendientes.append("El grafo encadena más procesos de los que el cálculo recorre")
        return costo

    fila = (
        await session.execute(
            select(Proceso, ProcesoLinea)
            .join(ProcesoLinea, ProcesoLinea.proceso_id == Proceso.id)
            .where(
                ProcesoLinea.producto_id == articulo_id,
                ProcesoLinea.rol.in_(ROLES_SALIDA),
                # La versión vigente en la fecha de corte (D4); hoy, la abierta.
                Proceso.vigente_desde <= contexto.fecha_corte,
                (Proceso.vigente_hasta.is_(None)) | (Proceso.vigente_hasta > contexto.fecha_corte),
            )
            .order_by(Proceso.vigente_desde.desc())
        )
    ).first()
    if fila is None:
        costo.pendientes.append(f"'{producto.nombre}' no es salida de ningún proceso vigente")
        return costo
    proceso, salida = fila

    costo_hora = mano_obra.costo_hora
    if _profundidad == 0 and not mano_obra.configurado:
        costo.pendientes.append(PENDIENTE_SIN_CONFIGURAR)
    if _profundidad == 0 and not cif.configurado:
        costo.pendientes.append(cif_service.PENDIENTE_SIN_CONFIGURAR)

    insumo_ids = [linea.insumo_id for linea in proceso.lineas if linea.rol == "ENTRADA" and linea.insumo_id]
    # Precio por unidad de medida (precio / presentación), nunca el de la
    # presentación ni el stock: separar-precio-insumo-del-stock. None = sin
    # presentación, se costea en 0 y queda pendiente.
    precios = {}
    if insumo_ids:
        precios = {
            i.id: (i.nombre, contexto.precios.precio_unitario(i), i.categoria or "MATERIA_PRIMA")
            for i in (
                await session.execute(select(Insumos).where(Insumos.id.in_(insumo_ids)))
            ).scalars().all()
        }

    for linea in proceso.lineas:
        if linea.rol != "ENTRADA":
            continue
        if linea.insumo_id:
            nombre, precio, categoria = precios.get(linea.insumo_id, ("", None, "MATERIA_PRIMA"))
            if precio is None:
                costo.pendientes.append(f"'{nombre}' no tiene presentación: se costea en 0")
                precio = 0.0
            importe = linea.cantidad * precio
            costo.costo_insumos += importe
            costo._sumar_insumo(linea.insumo_id, nombre, categoria, importe, linea.cantidad)
            costo.detalle.append(
                {"tipo": "INSUMO", "nombre": nombre, "cantidad": linea.cantidad, "importe": round(importe, 2)}
            )
            costo.componentes.append({
                "tipo": "INSUMO", "id": linea.insumo_id, "nombre": nombre, "categoria": categoria,
                "cantidad": linea.cantidad, "unidad": linea.unidad, "importe": importe,
            })
        elif linea.producto_id:
            # Un semielaborado: su costo entra ya calculado, no se aplana a
            # insumos. Es lo que hace que cambiar el precio de la harina
            # recostee solo todo lo que consume esa masa.
            interno = await costo_de_articulo(session, linea.producto_id, _profundidad + 1, contexto)
            importe = interno.costo_unitario * linea.cantidad
            costo.costo_insumos += importe
            costo.pendientes.extend(interno.pendientes)
            # Lo que el semielaborado trae adentro, en la proporción consumida.
            factor = linea.cantidad / interno.cantidad_buena if interno.cantidad_buena else 0.0
            for insumo_id, fila in interno.insumos.items():
                costo._sumar_insumo(
                    insumo_id, fila["nombre"], fila["categoria"], fila["importe"] * factor, fila["cantidad"] * factor
                )
            costo.mano_obra_anidada += (interno.costo_mano_obra + interno.mano_obra_anidada) * factor
            costo.cif_anidado += (interno.costo_cif + interno.cif_anidado) * factor
            costo.detalle.append(
                {
                    "tipo": "SEMIELABORADO", "nombre": interno.nombre,
                    "cantidad": linea.cantidad, "importe": round(importe, 2),
                }
            )
            costo.componentes.append(
                {"tipo": "SEMIELABORADO", "cantidad": linea.cantidad, "unidad": linea.unidad, "costo": interno}
            )
        costo.minutos_mano_obra += linea.minutos_directos or 0

    salidas = [linea for linea in proceso.lineas if linea.rol in ROLES_SALIDA]
    coproductos = [linea for linea in salidas if linea.rol == "COPRODUCTO"]
    # Con coproductos las etapas son de todo el lote: cuentan las piezas de
    # todas las salidas, y el reparto de abajo le deja a cada una su parte.
    costo.minutos_mano_obra += await _minutos_operario(
        session, proceso, proceso.lote_referencia, _unidades_de(salidas if coproductos else [salida], proceso)
    )
    costo.costo_mano_obra = costo.minutos_mano_obra / 60 * costo_hora
    costo.costo_cif = costo.minutos_mano_obra / 60 * cif.tasa_hora

    # ── Reparto del costo conjunto (design.md D7) ──────────────────────────
    # El residuo sin valor no recibe costo: su peso se absorbe entre las salidas
    # buenas. Si no, el postre se vería más barato de lo que es.
    if coproductos:
        peso_util = sum(_peso_de_salida(linea) for linea in salidas)
        peso_propio = _peso_de_salida(salida)
        proporcion = peso_propio / peso_util if peso_util else 0
        costo.proporcion_conjunta = proporcion
        costo.costo_insumos *= proporcion
        costo.costo_mano_obra *= proporcion
        costo.costo_cif *= proporcion
        costo.minutos_mano_obra *= proporcion
        costo.mano_obra_anidada *= proporcion
        costo.cif_anidado *= proporcion
        for fila in costo.insumos.values():
            fila["importe"] *= proporcion
            fila["cantidad"] *= proporcion

    # El formado de esta salida es sólo suyo: va después del reparto conjunto.
    minutos_propios = salida.minutos_directos or 0
    costo.minutos_mano_obra += minutos_propios
    costo.costo_mano_obra += minutos_propios / 60 * costo_hora
    costo.costo_cif += minutos_propios / 60 * cif.tasa_hora

    costo.cantidad_buena = _cantidad_buena(salida, producto, proceso)
    if not costo.cantidad_buena:
        costo.pendientes.append(
            f"No se puede saber cuánto rinde '{producto.nombre}': falta el gramaje o la cantidad de la salida"
        )
    return costo


def _en_kilos(linea: ProcesoLinea) -> bool:
    return (linea.unidad or "").strip().upper() == "KG"


def _piezas_del_lote(salida: ProcesoLinea, proceso: Proceso) -> float | None:
    """Piezas que rinde el lote entero destinado a esta salida, por su gramaje.

    None si no se puede deducir: sin gramaje, con un lote que no está en kilos,
    o en un coproducto, que se lleva sólo la parte del lote que declara.
    """
    if not salida.gramaje_g or salida.rol == "COPRODUCTO" or proceso.lote_unidad != "KG":
        return None
    merma = 1 - (salida.merma_pct or 0) / 100
    return proceso.lote_referencia * merma / (salida.gramaje_g / 1000)


def _unidades_de(salidas: list[ProcesoLinea], proceso: Proceso) -> float | None:
    """Piezas que salen del lote, o None si alguna salida no se puede contar."""
    total = 0.0
    for salida in salidas:
        piezas = _piezas_del_lote(salida, proceso)
        if piezas is None:
            if not salida.cantidad:
                return None
            if not _en_kilos(salida):
                piezas = salida.cantidad
            elif salida.gramaje_g:
                piezas = salida.cantidad / (salida.gramaje_g / 1000)
            else:
                return None
        total += piezas
    return total


def _peso_de_salida(linea: ProcesoLinea) -> float:
    """Peso de una salida, para repartir el costo conjunto por peso."""
    if linea.gramaje_g and linea.cantidad and not _en_kilos(linea):
        return linea.cantidad * linea.gramaje_g / 1000
    return linea.cantidad or 0


def _cantidad_buena(salida: ProcesoLinea, producto: Productos, proceso: Proceso) -> float:
    """Cuánto sale efectivamente de la rama, en la unidad base del artículo."""
    rendimiento = (salida.rendimiento_pct or 100) / 100
    merma = 1 - (salida.merma_pct or 0) / 100
    if producto.unidad_base == "UN":
        # El gramaje manda sobre la cantidad, igual que en la explosión: una
        # cantidad en kilos dejaría el costo por kilo y no por unidad.
        piezas = _piezas_del_lote(salida, proceso)
        if piezas is not None:
            return piezas
        if salida.cantidad and _en_kilos(salida):
            if not salida.gramaje_g:
                return 0.0
            return salida.cantidad * merma / (salida.gramaje_g / 1000)
    if salida.cantidad:
        return salida.cantidad * rendimiento * merma
    if salida.gramaje_g:
        # La salida no declara cantidad: se deduce del lote y el gramaje.
        bollos = proceso.lote_referencia * merma / (salida.gramaje_g / 1000)
        if producto.unidad_base == "UN":
            return bollos
        return bollos * salida.gramaje_g / 1000 * rendimiento
    return 0.0


async def costo_de_todos(session: AsyncSession) -> list[CostoArticulo]:
    productos = (
        await session.execute(
            select(Productos).where(
                Productos.naturaleza.in_(("SEMIELABORADO", "TERMINADO")),
                Productos.habilitado.is_(True),
            ).order_by(Productos.nombre)
        )
    ).scalars().all()
    contexto = await costeo_contexto.para(session)
    return [await costo_de_articulo(session, p.id, contexto=contexto) for p in productos]
