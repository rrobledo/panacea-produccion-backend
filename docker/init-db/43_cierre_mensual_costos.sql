-- cierre-mensual-costos (tarea 1.1): estado de cada mes y foto del costo de
-- cada producto al cerrarlo. Un mes sin fila en costos_cierre_periodo está
-- abierto. Al reabrir, la fila pasa a ABIERTO, conserva los datos del último
-- cierre y se borran las fotos.
--
-- Idempotente. Uso previsto:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0040_cierre_mensual_costos.sql -c "ROLLBACK;"   -- dry run
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0040_cierre_mensual_costos.sql                          -- apply for real

CREATE TABLE IF NOT EXISTS costos_cierre_periodo (
    periodo          DATE PRIMARY KEY,
    estado           VARCHAR(10) NOT NULL CHECK (estado IN ('ABIERTO', 'CERRADO')),
    cerrado_en       TIMESTAMPTZ,
    cerrado_por      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reabierto_en     TIMESTAMPTZ,
    reabierto_por    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    veces_reabierto  INTEGER NOT NULL DEFAULT 0,
    CHECK (EXTRACT(DAY FROM periodo) = 1)
);

CREATE TABLE IF NOT EXISTS costos_cierre_producto (
    periodo                    DATE NOT NULL REFERENCES costos_cierre_periodo(periodo) ON DELETE CASCADE,
    producto_id                INTEGER NOT NULL REFERENCES costos_productos(id) ON DELETE CASCADE,
    producto_nombre            VARCHAR(255) NOT NULL,
    categoria                  VARCHAR(100),
    -- Todo por unidad y sin IVA, salvo precio_local_sugerido_iva.
    mp                         DOUBLE PRECISION NOT NULL,
    empaque                    DOUBLE PRECISION NOT NULL,
    merma                      DOUBLE PRECISION NOT NULL,
    mo                         DOUBLE PRECISION NOT NULL,
    cif                        DOUBLE PRECISION NOT NULL,
    costo_fabrica              DOUBLE PRECISION NOT NULL,
    precio_fabrica             DOUBLE PRECISION NOT NULL,
    precio_local_sugerido      DOUBLE PRECISION NOT NULL,
    precio_local_sugerido_iva  DOUBLE PRECISION NOT NULL,
    pct_fabrica                DOUBLE PRECISION NOT NULL,
    pct_locales                DOUBLE PRECISION NOT NULL,
    costo_hora_mo              DOUBLE PRECISION NOT NULL,
    tasa_cif_hora              DOUBLE PRECISION NOT NULL,
    motor                      VARCHAR(10) NOT NULL CHECK (motor IN ('CLASICO', 'GRAFO')),
    -- La respuesta completa del costo del producto en ese mes, para que un mes
    -- cerrado devuelva las mismas claves que el cálculo en vivo.
    resultado                  JSONB NOT NULL,
    detalle_insumos            JSONB NOT NULL DEFAULT '[]'::jsonb,
    pendientes                 JSONB NOT NULL DEFAULT '[]'::jsonb,
    PRIMARY KEY (periodo, producto_id)
);
