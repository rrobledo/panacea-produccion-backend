-- separar-precio-insumo-del-stock (tarea 1.1): presentación del insumo.
--
-- `precio` es el precio de una presentación de compra (una bolsa de 25.000 g,
-- una caja de 12 unidades). Hasta ahora el costeo la deducía de `cantidad`,
-- que desde 0023 también es el stock y fue modificada por ajustes y consumos:
-- cada movimiento cambió el costo unitario del insumo. La presentación pasa a
-- tener su propia columna y el precio unitario se deriva como
-- precio / presentacion_cantidad (ver design.md D1-D3 del change).
--
-- La presentación de los insumos existentes sale del primer AJUSTE 'Apertura'
-- de stock_movimientos, que 0023 (y el alta de insumos después) guardó con la
-- cantidad original, antes de que el stock la alterara. Sin apertura se usa la
-- cantidad actual; si tampoco es > 0, queda NULL y el costeo lo marca pendiente.
--
-- Idempotente: seguro de re-ejecutar (solo completa los que siguen en NULL).
-- Termina con dos listados para revisar a mano. Uso previsto:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0035_presentacion_insumos.sql -c "ROLLBACK;"   -- dry run
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0035_presentacion_insumos.sql                          -- apply for real

ALTER TABLE costos_insumos
    ADD COLUMN IF NOT EXISTS presentacion_cantidad DOUBLE PRECISION
    CONSTRAINT costos_insumos_presentacion_positiva CHECK (presentacion_cantidad > 0);

UPDATE costos_insumos i
   SET presentacion_cantidad = COALESCE(
           (SELECT m.cantidad
              FROM stock_movimientos m
             WHERE m.insumo_id = i.id
               AND m.tipo = 'AJUSTE'
               AND m.referencia = 'Apertura'
               AND m.cantidad > 0
             ORDER BY m.fecha, m.id
             LIMIT 1),
           CASE WHEN i.cantidad > 0 THEN i.cantidad END
       )
 WHERE i.presentacion_cantidad IS NULL;

-- Revisión 1: insumos que quedaron sin presentación (costean en cero).
SELECT i.id, i.nombre, i.unidad_medida, i.cantidad, i.precio
  FROM costos_insumos i
 WHERE i.presentacion_cantidad IS NULL
 ORDER BY i.nombre;

-- Revisión 2: insumos cuya presentación difiere del stock actual: son los que
-- ajustes y consumos habían alterado, y los que más cambian de costo.
SELECT i.id, i.nombre, i.unidad_medida, i.presentacion_cantidad, i.cantidad AS stock, i.precio
  FROM costos_insumos i
 WHERE i.presentacion_cantidad IS NOT NULL
   AND i.presentacion_cantidad <> i.cantidad
 ORDER BY i.nombre;
