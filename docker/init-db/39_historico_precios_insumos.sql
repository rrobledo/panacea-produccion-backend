-- historico-precios-insumos (tarea 1.1): historial de precios de insumos.
--
-- Cada precio de un insumo es una fila con su fecha de vigencia; ninguna pisa
-- a la anterior. El precio vigente en una fecha es el último APROBADO con
-- vigente_desde <= esa fecha (empate: el de mayor id). costos_insumos.precio y
-- presentacion_cantidad quedan como copia del vigente hoy, que el backend
-- mantiene al aprobar (ver design.md D1-D2 del change).
--
-- Las compras ya no cambian precios: proponen una fila PROPUESTO que alguien
-- aprueba o rechaza (D5-D7).
--
-- Idempotente. Uso previsto:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0036_historico_precios_insumos.sql -c "ROLLBACK;"   -- dry run
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0036_historico_precios_insumos.sql                          -- apply for real

CREATE TABLE IF NOT EXISTS costos_insumo_precio (
    id                    SERIAL PRIMARY KEY,
    insumo_id             INTEGER NOT NULL REFERENCES costos_insumos(id) ON DELETE CASCADE,
    -- Precio de la presentación, sin IVA.
    precio                DOUBLE PRECISION NOT NULL,
    presentacion_cantidad DOUBLE PRECISION
        CONSTRAINT costos_insumo_precio_presentacion_positiva CHECK (presentacion_cantidad > 0),
    vigente_desde         DATE NOT NULL,
    origen                VARCHAR(20) NOT NULL
        CONSTRAINT costos_insumo_precio_origen CHECK (origen IN ('MANUAL', 'COMPRA')),
    estado                VARCHAR(20) NOT NULL
        CONSTRAINT costos_insumo_precio_estado CHECK (estado IN ('PROPUESTO', 'APROBADO', 'RECHAZADO')),
    compra_detalle_id     INTEGER REFERENCES compras_compra_detalle(id) ON DELETE SET NULL,
    usuario_id            INTEGER REFERENCES users(id) ON DELETE SET NULL,
    creado_en             TIMESTAMPTZ NOT NULL DEFAULT now(),
    resuelto_en           TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_costos_insumo_precio_vigencia
    ON costos_insumo_precio (insumo_id, estado, vigente_desde);

-- Precio actual de cada insumo como primera fila del historial.
INSERT INTO costos_insumo_precio (insumo_id, precio, presentacion_cantidad, vigente_desde, origen, estado, resuelto_en)
SELECT i.id, i.precio, i.presentacion_cantidad, date_trunc('month', current_date)::date, 'MANUAL', 'APROBADO', now()
  FROM costos_insumos i
 WHERE i.precio IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM costos_insumo_precio p WHERE p.insumo_id = i.id);
