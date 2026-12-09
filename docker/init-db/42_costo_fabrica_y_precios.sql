-- costo-fabrica-y-precios-sugeridos (tarea 1.1): costo de fábrica completo y
-- precios sugeridos.
--
--   costo_fabrica  = MP × (1 + merma general) + empaque + MO + CIF
--   precio_fabrica = costo_fabrica × (1 + % fábrica)
--   sugerido local = precio_fabrica × (1 + % locales)   (sin IVA; con IVA × (1 + % IVA))
--
-- Los porcentajes son por mes (columnas nullable: un mes sin valor toma el del
-- último mes anterior que lo tenga) y se pueden sobrescribir por categoría de
-- producto o por producto (gana el más específico). Reemplazan los divisores
-- fijos 0,70 y 0,60 de Precio Productos y Estimaciones.
--
-- Idempotente. Uso previsto:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0039_costo_fabrica_y_precios.sql -c "ROLLBACK;"   -- dry run
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0039_costo_fabrica_y_precios.sql                          -- apply for real

ALTER TABLE costos_insumos
    ADD COLUMN IF NOT EXISTS categoria VARCHAR(20) NOT NULL DEFAULT 'MATERIA_PRIMA';
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'costos_insumos_categoria') THEN
        ALTER TABLE costos_insumos
            ADD CONSTRAINT costos_insumos_categoria CHECK (categoria IN ('MATERIA_PRIMA', 'EMPAQUE'));
    END IF;
END $$;

-- Porcentajes como porcentaje (30 = 30 %), no como fracción.
ALTER TABLE costos_parametros_periodo
    ADD COLUMN IF NOT EXISTS pct_fabrica       DOUBLE PRECISION CHECK (pct_fabrica >= 0),
    ADD COLUMN IF NOT EXISTS pct_locales       DOUBLE PRECISION CHECK (pct_locales >= 0),
    ADD COLUMN IF NOT EXISTS pct_merma_general DOUBLE PRECISION CHECK (pct_merma_general >= 0),
    ADD COLUMN IF NOT EXISTS pct_iva           DOUBLE PRECISION CHECK (pct_iva >= 0),
    -- Paso al que se redondea hacia arriba el precio con IVA (10 → múltiplos de 10).
    ADD COLUMN IF NOT EXISTS redondeo_precio   DOUBLE PRECISION CHECK (redondeo_precio > 0);

CREATE TABLE IF NOT EXISTS costos_porcentaje_override (
    id          SERIAL PRIMARY KEY,
    categoria   VARCHAR(250) UNIQUE,
    producto_id INTEGER UNIQUE REFERENCES costos_productos(id) ON DELETE CASCADE,
    -- NULL = no sobrescribe ese porcentaje.
    pct_fabrica DOUBLE PRECISION CHECK (pct_fabrica >= 0),
    pct_locales DOUBLE PRECISION CHECK (pct_locales >= 0),
    CONSTRAINT costos_porcentaje_override_destino
        CHECK ((categoria IS NULL) <> (producto_id IS NULL))
);
