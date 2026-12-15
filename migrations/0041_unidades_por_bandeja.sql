-- Cuántas piezas entran en una bandeja, por etapa del proceso. Sin el dato, una
-- máquina que se mide en bandejas recibe las piezas como si cada una ocupara
-- una bandeja entera. Se aplica ANTES de desplegar el backend que la usa.
--
-- Idempotente. Uso previsto:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0041_unidades_por_bandeja.sql -c "ROLLBACK;"   -- dry run
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0041_unidades_por_bandeja.sql                          -- apply for real

ALTER TABLE procesos_proceso_operacion
    ADD COLUMN IF NOT EXISTS unidades_por_bandeja DOUBLE PRECISION CHECK (unidades_por_bandeja > 0);
