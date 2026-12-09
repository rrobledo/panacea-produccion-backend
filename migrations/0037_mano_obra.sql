-- mano-obra-configurable (tarea 1.1): mano de obra configurable por mes.
--
-- Reemplaza las constantes SUELDO_BRUTO y ALICUOTA_ART del costeo y la tarifa
-- cargada a mano en cada centro de trabajo por un costo por hora de la planta
-- calculado desde valores mensuales editables:
--
--   costo_empresa_persona = sueldo × (1 + (cargas + sac + vacaciones) / 100)
--   costo_hora            = costo_empresa_persona × personas ÷ Σ horas
--
-- Un mes sin fila toma los valores del último mes anterior que los tenga (lo
-- resuelve el backend; ver design.md D2 del change en `panacea-produccion`).
--
-- Idempotente. Uso previsto:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0037_mano_obra.sql -c "ROLLBACK;"   -- dry run
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0037_mano_obra.sql                          -- apply for real

CREATE TABLE IF NOT EXISTS costos_mano_obra_periodo (
    -- Primer día del mes.
    periodo               DATE PRIMARY KEY
        CONSTRAINT costos_mano_obra_periodo_primer_dia CHECK (periodo = date_trunc('month', periodo)::date),
    sueldo_bruto_promedio DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (sueldo_bruto_promedio >= 0),
    -- Porcentajes como porcentaje (28.82), no como fracción.
    pct_cargas            DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (pct_cargas >= 0),
    pct_sac               DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (pct_sac >= 0),
    pct_vacaciones        DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (pct_vacaciones >= 0),
    actualizado_en        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS costos_personal (
    id                SERIAL PRIMARY KEY,
    nombre            VARCHAR(100) NOT NULL,
    -- Sin uso por ahora: deja lugar a un costo por hora por centro.
    centro_trabajo_id INTEGER REFERENCES costos_centro_trabajo(id) ON DELETE SET NULL,
    activo            BOOLEAN NOT NULL DEFAULT true,
    creado_en         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS costos_personal_horas (
    personal_id INTEGER NOT NULL REFERENCES costos_personal(id) ON DELETE CASCADE,
    periodo     DATE NOT NULL
        CONSTRAINT costos_personal_horas_primer_dia CHECK (periodo = date_trunc('month', periodo)::date),
    horas       DOUBLE PRECISION NOT NULL CHECK (horas >= 0),
    PRIMARY KEY (personal_id, periodo)
);
