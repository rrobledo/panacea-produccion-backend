-- cif-y-depreciacion (tarea 1.1): costos indirectos de fábrica y depreciación.
--
-- Reemplaza COSTO_FABRICA, COSTO_TOTAL_FABRICA y la tarifa por hora de las
-- máquinas por valores mensuales editables:
--
--   tasa_cif_hora = (Σ importes CIF del mes + depreciación del mes) ÷ horas normales
--
-- y cada producto absorbe sus horas de mano de obra × tasa. Un ítem activo sin
-- importe en un mes toma el último conocido (estimado); la depreciación es
-- lineal desde el mes de alta durante la vida útil. Ver design.md del change
-- en `panacea-produccion`.
--
-- Idempotente. Uso previsto:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0038_cif_y_depreciacion.sql -c "ROLLBACK;"   -- dry run
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0038_cif_y_depreciacion.sql                          -- apply for real

CREATE TABLE IF NOT EXISTS costos_cif_item (
    id            SERIAL PRIMARY KEY,
    nombre        VARCHAR(100) NOT NULL,
    categoria     VARCHAR(30) NOT NULL DEFAULT 'OTROS'
        CONSTRAINT costos_cif_item_categoria CHECK (categoria IN (
            'INMUEBLE', 'SERVICIOS', 'MANTENIMIENTO', 'LIMPIEZA',
            'PERSONAL_INDIRECTO', 'HABILITACIONES', 'OTROS'
        )),
    -- Ítem de gasto de compras: de ahí sale la sugerencia del importe.
    item_gasto_id INTEGER REFERENCES compras_item_gasto(id) ON DELETE SET NULL,
    activo        BOOLEAN NOT NULL DEFAULT true,
    orden         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS costos_cif_valor (
    cif_item_id    INTEGER NOT NULL REFERENCES costos_cif_item(id) ON DELETE CASCADE,
    periodo        DATE NOT NULL
        CONSTRAINT costos_cif_valor_primer_dia CHECK (periodo = date_trunc('month', periodo)::date),
    importe        DOUBLE PRECISION NOT NULL CHECK (importe >= 0),
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (cif_item_id, periodo)
);

CREATE TABLE IF NOT EXISTS costos_bien (
    id              SERIAL PRIMARY KEY,
    nombre          VARCHAR(100) NOT NULL,
    maquina_id      INTEGER UNIQUE REFERENCES maquinaria_maquina(id) ON DELETE SET NULL,
    valor_compra    DOUBLE PRECISION NOT NULL CHECK (valor_compra >= 0),
    valor_residual  DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (valor_residual >= 0),
    vida_util_meses INTEGER NOT NULL CHECK (vida_util_meses > 0),
    fecha_alta      DATE NOT NULL,
    fecha_baja      DATE,
    CONSTRAINT costos_bien_residual CHECK (valor_residual <= valor_compra),
    CONSTRAINT costos_bien_baja CHECK (fecha_baja IS NULL OR fecha_baja >= fecha_alta)
);

-- Parámetros de costos por mes. La fase 5 (costo-fabrica-y-precios-sugeridos)
-- le agrega columnas.
CREATE TABLE IF NOT EXISTS costos_parametros_periodo (
    periodo            DATE PRIMARY KEY
        CONSTRAINT costos_parametros_periodo_primer_dia CHECK (periodo = date_trunc('month', periodo)::date),
    -- NULL = las horas productivas de la mano de obra del mes.
    horas_normales_mes DOUBLE PRECISION CHECK (horas_normales_mes > 0)
);

-- Ítems sugeridos por la propuesta, sin importes. Solo si la tabla está vacía,
-- para no duplicarlos al correr la migración otra vez.
INSERT INTO costos_cif_item (nombre, categoria, orden)
SELECT v.nombre, v.categoria, v.orden
  FROM (VALUES
        ('Alquiler', 'INMUEBLE', 10),
        ('Expensas', 'INMUEBLE', 20),
        ('Energía eléctrica', 'SERVICIOS', 30),
        ('Gas', 'SERVICIOS', 40),
        ('Agua', 'SERVICIOS', 50),
        ('Internet y teléfono', 'SERVICIOS', 60),
        ('Mantenimiento de máquinas', 'MANTENIMIENTO', 70),
        ('Limpieza', 'LIMPIEZA', 80),
        ('Control de plagas', 'HABILITACIONES', 90),
        ('Tasas municipales', 'HABILITACIONES', 100)
       ) AS v(nombre, categoria, orden)
 WHERE NOT EXISTS (SELECT 1 FROM costos_cif_item);
