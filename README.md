# panacea-produccion-backend

FastAPI port of `panacea-backend`'s costing/production domain (insumos,
productos, proveedores, cuenta corriente, planning/programacion), deployed
on Vercel against the same shared Postgres instance. See
`openspec/changes/produccion-costos-api/` for the full proposal/design/specs.

## Local setup

Requires Python 3.10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt   # includes requirements.txt + test tools
```

Copy `.env.example` to `.env` and fill in real values (never commit `.env`):

```bash
cp .env.example .env
```

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string (pooled endpoint, e.g. Neon `-pooler` host). Accepts `postgres://` or `postgresql://`; converted internally to the `asyncpg` driver URL. |
| `API_KEYS` | Comma-separated list of accepted `X-API-Key` values for mutating (POST/PUT/PATCH/DELETE) requests. |
| `CRON_SECRET` | Separate secret required (as `Authorization: Bearer <secret>`) on the scheduled cascade endpoint. |
| `CORS_ORIGINS` | Comma-separated list of allowed browser origins. No wildcard. |
| `SECRET_KEY` | Signing key for auth JWTs and OAuth `state` tokens. No insecure default — any `/auth/*` or `/profile/*` request fails with a 500 if unset. |
| `ACCESS_TOKEN_EXPIRE_DAYS` | How long an issued login JWT stays valid, in days. Defaults to `7`. |
| `BASE_URL` | Used to build the Google OAuth2 callback `redirect_uri` (`<BASE_URL>/auth/google/callback`). Defaults to `http://localhost:8000`. |
| `FRONTEND_URLS` | Comma-separated allow-list of frontend URLs OAuth is permitted to redirect back to after login. |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Google OAuth2 Client credentials — see "Authentication" below. |

`DATABASE_URL` is only required for routes that hit the database — the app
boots and `/health` works without it.

## Local Postgres (Docker)

Tests and local development that touch the database use a disposable local
Postgres container — **not** the shared production instance. This mirrors
the production schema closely enough to run real queries against it,
including the `costos_cuentacorrienteproveedorafect` trigger that maintains
`importe_pendiente`/`estado` (see `design.md`'s "Schema Introspection
Findings" for why that trigger matters).

Requires Docker + Docker Compose.

```bash
docker compose up -d          # starts Postgres on localhost:55432, applies
                               # docker/init-db/*.sql (schema + trigger) on
                               # first boot
docker compose down           # stop (add -v to also wipe the data volume)
```

To point the app itself at this local DB (as opposed to running tests,
which configure this automatically — see below):

```bash
export DATABASE_URL="postgres://panacea:panacea@localhost:55432/panacea_test"
```

`docker/init-db/*.sql` only covers the tables this service actually uses
(spread across numbered files as capabilities were added: cuenta corriente
+ trigger, productos/costeo + the `articulos_final` view stand-in,
remitos/clientes, analytics) — not the full production schema. Add to it as
new tables are implemented.

## Database migrations

Schema changes live as numbered, sequential SQL files in `migrations/`
(`0001_...sql`, `0002_...sql`, ...) — run `ls migrations/` for the current
list. Each file's own header comment documents what it does and the exact
command to run it; the pattern is the same for all of them:

```bash
# Dry run — wraps the file in a transaction and rolls it back, so nothing
# is actually written. Read the output before trusting it.
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "BEGIN;" -f migrations/0004_drop_orden_compra_numero.sql -c "ROLLBACK;"

# Apply for real — -1 wraps the whole file in one transaction so a failure
# partway through rolls back cleanly instead of leaving a half-applied migration.
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -1 -f migrations/0004_drop_orden_compra_numero.sql
```

`DATABASE_URL` here is a plain `psql`-compatible connection string (not the
`postgresql+asyncpg://` form the app uses internally) — for the local
Docker container that's `postgres://panacea:panacea@localhost:55432/panacea_test`;
for a real target, use that environment's pooled connection string. Run
migrations in numeric order — later files may assume earlier ones already
ran (e.g. `0004` alters a table `0003` creates).

Every migration is written to be idempotent (`CREATE TABLE IF NOT EXISTS`,
`ADD COLUMN IF NOT EXISTS`, `DROP COLUMN IF EXISTS`, etc.) — safe to re-run
if you're ever unsure whether one already applied to a given database.

`docker/init-db/*.sql` mirrors these migrations 1:1 for local Postgres
(one numbered init-db file per migration, same content, applied
automatically by `docker compose up -d` — but **only on first boot of a
fresh container/volume**; an already-running local container needs the
same manual `psql` commands above, exactly like any other target). See
"Local Postgres (Docker)" above.

Migrations only change schema (tables/columns/triggers). For migrating
*data* out of the legacy `costos_cuentacorrienteproveedor*` tables into the
new Compras/Tesorería model, see `scripts/README.md` instead.

## Run the server locally

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --port 8000
```

- Health check: `curl http://localhost:8000/health`
- Interactive docs: http://localhost:8000/docs
- Raw OpenAPI schema: http://localhost:8000/openapi.json
- Ported endpoints are mounted under `/costos` (e.g. `/costos/insumos`,
  `/costos/proveedores`, `/costos/compras`), matching
  `panacea-front`'s existing `<host>/costos/...` base path.

## Insumos: precio, presentación y stock

`/costos/insumos` keeps these numbers per insumo separate
(`separar-precio-insumo-del-stock`, migration `0035`):

| Field | Meaning |
|---|---|
| `precio` | Price of the purchase presentation (e.g. one 25,000 g bag), not of one unit |
| `presentacion_cantidad` | How many units of `unidad_medida` that presentation holds. Must be > 0. On `POST`, if omitted, `cantidad` is used when > 0 (older clients send the presentation as `cantidad`); on `PUT`, if omitted, it is kept |
| `precio_unitario` | Read-only: `precio / presentacion_cantidad`, or `null` without a presentation. Every cost calculation uses this |
| `cantidad` | Stock only. Edited by hand; no cost calculation reads it |

`precio` is **without IVA** (the net price on the purchase invoice).

### Price history and proposals (`historico-precios-insumos`, migration `0036`)

Every price an insumo has had is a row in `costos_insumo_precio`, with
`vigente_desde`, `origen` (`MANUAL` / `COMPRA`), `estado` (`PROPUESTO` /
`APROBADO` / `RECHAZADO`), the user when the request carried a valid
`Authorization: Bearer` token (optional: `/costos` does not require login), and
the purchase line it came from. Rows are never overwritten.

- The price in force on a date is the `APROBADO` row with the latest
  `vigente_desde` on or before it (ties: highest `id`). `costos_insumos.precio`
  and `presentacion_cantidad` are kept as a copy of the price in force today,
  so costing keeps reading the insumo.
- `POST` an insumo, or `PUT` a new `precio`/`presentacion_cantidad`, records an
  approved `MANUAL` row dated today. Changing only `cantidad` records nothing.
- A purchase (`POST /costos/compras`, `POST /costos/compras/{id}/detalle`) never
  changes a price. Each insumo line whose net price per unit (`importe_neto /
  cantidad`, without IVA, after discount) differs from the price in force on
  the purchase date creates a `PROPUESTO` row dated the purchase date. Only the
  newest pending proposal per insumo stays pending. Deleting the purchase
  deletes its pending proposals; resolved rows stay, unlinked.

| Endpoint | Purpose |
|---|---|
| `GET /costos/insumos/{id}/precios` | History, newest `vigente_desde` first, with purchase, proveedor and user |
| `GET /costos/insumos/precios-propuestos` | Pending proposals with current and proposed unit price and `variacion_pct` |
| `POST /costos/insumos/precios/{id}/aprobar` | Approve; optional body `{precio, presentacion_cantidad, vigente_desde}` to correct it. 409 if not pending, 400 without presentación or with a future date |
| `POST /costos/insumos/precios/{id}/rechazar` | Reject; the insumo's price does not change. 409 if not pending |

`GET /costos/insumos` adds `precio_propuesto_pendiente` per insumo.

## Mano de obra configurable (`mano-obra-configurable`, migration `0037`)

Labour cost no longer comes from constants in the code (`SUELDO_BRUTO`,
`ALICUOTA_ART`) or from the rate typed into each work centre. It is one hourly
cost for the whole plant, per month, computed from values edited in
**Configuración de costos → Mano de obra**:

```
costo_empresa_persona = sueldo_bruto_promedio × (1 + (pct_cargas + pct_sac + pct_vacaciones) / 100)
costo_hora            = costo_empresa_persona × personas con horas > 0 ÷ Σ horas productivas
```

- Tables: `costos_mano_obra_periodo` (one row per month, `periodo` = first day),
  `costos_personal` (direct staff; deactivate, never delete) and
  `costos_personal_horas` (hours per person per month).
- A month without a row copies the latest earlier month (flagged `copiado`); an
  active person without hours copies their latest earlier hours. With no data
  at all the defaults are contributions 28.82 % (`calcular_liquidacion` with
  ART 5 %), SAC 8.33 %, vacations 0 % and salary 0.
- Without salary or hours the month is **not configured**: labour costs 0 and
  every cost response lists `"Mano de obra sin configurar"` in its pending items.
- Classic engine: `tiempo_produccion` (hours per batch) × `costo_hora`. Process
  engine: operator minutes ÷ 60 × `costo_hora`.
- `GET /costos/centros-trabajo` returns `tarifa_hora` = the plant hourly cost of
  the current month; `tarifa_hora` sent on POST/PUT is ignored.
- API: `GET|PUT /costos/configuracion/mano-obra?periodo=YYYY-MM`,
  `POST /costos/configuracion/mano-obra/personal`,
  `PUT /costos/configuracion/mano-obra/personal/{id}`.

Load the current month right after deploying: until then labour costs 0.

## Costos de fábrica y depreciación (`cif-y-depreciacion`, migration `0038`)

Indirect manufacturing costs (CIF) and asset depreciation are loaded per month in
**Configuración de costos → Costos de fábrica** and **Bienes y depreciación**,
replacing `COSTO_FABRICA`, `COSTO_TOTAL_FABRICA`, `TOTAL_EMPLEADOS`,
`TOTAL_HORAS_FABRICA_MENSUAL` and the machine hourly rate:

```
depreciación del bien = (valor_compra - valor_residual) / vida_util_meses   (lineal)
tasa_cif_hora         = (Σ importes CIF del mes + depreciación del mes) ÷ horas normales
CIF del producto      = horas de mano de obra × tasa_cif_hora
```

- Tables: `costos_cif_item` (seeded with the usual items, deactivate instead of
  delete), `costos_cif_valor` (amount per item per month), `costos_bien`
  (assets, optionally linked to a machine) and `costos_parametros_periodo`
  (`horas_normales_mes`; phase 5 adds columns).
- An active item without an amount in a month uses its latest earlier amount,
  flagged `estimado`. Items linked to a purchase expense item show as
  `sugerido` the net (no IVA) sum of that month's purchase lines for it; a
  purchase never changes an amount by itself.
- Depreciation runs from the month of `fecha_alta` for `vida_util_meses` months,
  and not after the month of `fecha_baja`.
- Normal hours default to the month's productive labour hours.
- Classic engine: `tiempo_produccion × tasa`; `lotes_mensuales` = normal hours ÷
  `tiempo_produccion`; the monthly profit subtracts the month's CIF +
  depreciation. Process engine: operator minutes ÷ 60 × tasa (`costo_cif`
  replaces `costo_maquina`). `costo_unitario_maquina` is gone; responses carry
  `tasa_cif_hora` and `horas_mo_lote`.
- Machines: `tarifa_hora` is accepted but ignored (always 0); `MaquinaRead.bien_id`.
- Without amounts or hours the cost lists `"Costos de fábrica sin configurar"`.
- API: `GET|PUT /costos/configuracion/cif?periodo=YYYY-MM`
  (`horas_normales_mes: null` returns to the default), `POST|PUT
  /costos/configuracion/cif/items`, `GET|POST|PUT /costos/configuracion/bienes`.

## Cierre mensual de costos (`cierre-mensual-costos`, migration `0040`)

Any month can be costed with its own values, and closing a month freezes it.

- **Period context** (`app/services/costeo_contexto.py`): `para(session, periodo)`
  resolves the month's labour, CIF, depreciation and markups once, plus the
  insumo prices in force on the cut-off date (last day of the month, or today
  for the current month) from the approved price history, and the process
  version in force on that date. Without a period it is the current month, so
  today's figures do not change.
- **Closing** (`POST /costos/cierre/{YYYY-MM}/cerrar`) stores one row per enabled
  product in `costos_cierre_producto` (components, prices, markups, insumo
  detail, pending items and the full cost response in `resultado`). A future
  month is rejected (400); closing twice is a 409.
- A closed month is read from its snapshot (`cerrado: true`, same keys as the
  live calculation). `PUT` of labour, CIF and parameters for a closed month
  returns 409. Markup exceptions and assets are not monthly and stay editable.
- **Reopening** (`POST …/reabrir`) deletes the snapshot and records who and
  when (`veces_reabierto`).
- `GET /costos/cierre/{YYYY-MM}` (state) and `GET …/resumen` (factory cost per
  product against the previous month, split by component).
- `periodo=YYYY-MM` on `GET /costos/costos_materia_prima/{id}`,
  `GET /costos/precios-sugeridos` and `GET /costos/precio_productos` (where it
  also selects the plan month; `mes` alone keeps meaning that month of this year).
- **Limitation:** classic recipes (`costos_costos`) have no versions, so an open
  past month uses today's recipe. Close each month when it ends.

## Costo de fábrica y precios sugeridos (`costo-fabrica-y-precios-sugeridos`, migration `0039`)

Every product cost now adds up to a full factory cost and suggested prices,
replacing the fixed `÷ 0.70` / `÷ 0.60` of Precio Productos and Estimaciones:

```
costo_fabrica        = MP × (1 + % merma general) + empaque + MO + CIF      (per unit, no IVA)
precio_fabrica       = costo_fabrica × (1 + % fábrica)
precio_local         = precio_fabrica × (1 + % locales)                     (no IVA)
precio_local_iva     = precio_local × (1 + % IVA), rounded up to `redondeo_precio`
```

- `costos_insumos.categoria`: `MATERIA_PRIMA` (default) or `EMPAQUE`. Packaging
  is reported apart (`costo_unitario_empaque`) and takes no general shrinkage;
  `costo_unitario_mp` is raw materials only.
- Monthly parameters in `costos_parametros_periodo` (`pct_fabrica`,
  `pct_locales`, `pct_merma_general`, `pct_iva` default 21, `redondeo_precio`).
  Each field falls back to the latest earlier month that has it (`copiados`).
  Without `pct_fabrica`/`pct_locales` the cost lists `"Porcentajes sin configurar"`.
- `costos_porcentaje_override`: % fábrica / % locales per product category or
  per product; product > category > general.
- Process engine: `detalle_costo` lists every pure insumo, even inside a dough
  (`CostoArticulo.insumos`); the per-line detail moves to `detalle_procesos`. The
  labour and CIF of intermediate products count as labour and CIF.
- New response fields: `costo_unitario_empaque`, `costo_unitario_merma`,
  `costo_unitario_fabrica`, `precio_fabrica`, `precio_local_sugerido`,
  `precio_local_sugerido_iva`, `pct_fabrica`, `pct_locales`, `pct_iva`.
- API: `GET|PUT /costos/configuracion/parametros?periodo=YYYY-MM`,
  `PUT /costos/configuracion/parametros/overrides` (replaces the full list) and
  `GET /costos/precios-sugeridos` (VA/CP prices from `articulos_final`, which
  include IVA, compared with `precio_local_sugerido_iva`).

## Compras / Tesorería / Órdenes de Compra (redesign-cuenta-corriente-proveedor)

Normalized replacement for the old flat `costos_cuentacorrienteproveedor`
model — see
`openspec/changes/redesign-cuenta-corriente-proveedor/{proposal,design}.md`
for the full rationale. New endpoints, all under `/costos`:

| Endpoint | Purpose |
|---|---|
| `/compras` | Comprobante CRUD (`Compra` + `detalle`/`impuestos`/`adjuntos` sub-resources). Each `detalle` row is `tipo=INSUMO`, `ITEM_GASTO`, or `LIBRE` (free text). `GET` supports `fecha_desde`/`fecha_hasta`, `estado`, `proveedor_id`, and `con_saldo` (true → only comprobantes with `saldo_pendiente > 0`) filters. `POST /compras/{id}/adjuntos` and `GET /compras/{id}/adjuntos/{adjunto_id}` upload/download a receipt image, stored as `bytea` in Postgres (not external object storage) |
| `/items-gasto` | Catalog of reusable expense concepts (e.g. "Flete"), referenced from `Compra` `detalle` rows |
| `/pagos` | Payment CRUD, multi-`medio` splits, `/aplicaciones` against one or more compras. `POST /pagos/{id}/adjuntos` and `GET /pagos/{id}/adjuntos/{adjunto_id}` — same DB-stored attachment model as `Compra` |
| `/proveedores/{id}/cuenta-corriente` | Per-proveedor Debe/Haber ledger, balance always derived, never stored |
| `/cuenta-corriente/resumen` | Dashboard summary (facturas pendientes / gastos) for a date range |
| `/cuenta-corriente/saldos` | Outstanding balance per proveedor (`total_pendiente` + `proveedores: [{proveedor_id, proveedor_nombre, saldo}]`), derived from `Compra.saldo_pendiente`, proveedores with saldo 0 omitted |
| `/libro-iva-compras` | Derived VAT purchase ledger report by `periodo` |
| `/ordenes-compra` | Purchase order CRUD + reception tracking |

**`/ctacteprov*` has been retired.** Per this change's design (`design.md`
D6, sequenced cutover), the legacy routes stayed up until
`panacea-produccion` was confirmed deployed against the new endpoints
above; that confirmation has happened, so the legacy routes, their
service, and their schemas were removed from the write path (task 10.2 in
`tasks.md`). The legacy model (`app/models/cuenta_corriente.py`) remains,
read-only, for the backfill script below.

Attachments (`CompraAdjunto`/`PagoAdjunto`) store the file's bytes
directly in a Postgres `bytea` column, deferred so listing/reading a
`Compra`/`Pago` never pulls image bytes over the wire — only `GET
.../adjuntos/{adjunto_id}` does. No external object storage is involved.

The one-time backfill from the legacy `costos_cuentacorrienteproveedor*`
tables to the new schema is `scripts/migrate_ctacteprov_to_compras.py`
(dry-run by default; `--apply` to commit; `--skip-images` to skip
decoding/embedding the legacy `image`/`image2` blobs for a faster
schema/data-only run). Legacy tables are never dropped — they remain
as read-only historical archive. See `scripts/README.md` for step-by-step
usage and how to configure which database it targets.

## Remitos reportes / estado (merge-mayorista-remitos-api)

Ported from `panacea-mayorista-backend` — see
`openspec/changes/merge-mayorista-remitos-api/{proposal,design}.md`. New
endpoints, all under `/costos`:

| Endpoint | Purpose |
|---|---|
| `/remitos-reportes/pendientes-entrega` | All remitos ordered by `fecha_entrega` ascending. Despite the name, no estado/fecha filter is applied — matches mayorista's current behavior, not its stale docstring |
| `/remitos-reportes/pendientes-por-dia` | Same unfiltered set grouped by delivery day, with per-estado counts. Optional `fecha_desde`/`fecha_hasta` |
| `/remitos-reportes/productos-pendientes-por-dia` | Pending product quantities (`cantidad - entregado`) for remitos not yet invoiced (`fecha_facturacion IS NULL`), grouped by delivery day then by `Productos.responsable`. Optional `fecha_desde`/`fecha_hasta` |
| `PATCH /remitos/{id}/estado` | Advance a remito's estado one step (`PENDIENTE → EN_PREPARACION → PREPARADO → EN CAMINO → ENTREGADO`); rejects skipped/backward transitions with 422 |

**BREAKING**: `PUT`/`DELETE /remitos/{id}` now reject with 422 once a
remito's estado has advanced past `PENDIENTE` — use the new `PATCH
.../estado` endpoint for state changes instead. `GET /productos` now
defaults to `solo_habilitados=true` (excludes disabled productos); pass
`solo_habilitados=false` for the old behavior.

## CRM (crm-comercial-integrado)

New commercial CRM module — contacts, campaigns, visits, opportunities,
segmentation, dashboards/KPIs, and read-only integrations with this same
backend's client-sales data and the (external) Club de Socios system. See
`openspec/changes/crm-comercial-integrado/{proposal,design}.md` for the
full rationale. All new endpoints live under `/crm`, not `/costos` — this
is a separate domain, not part of the costing/production API. Every `/crm/*`
endpoint requires a valid JWT (`require_authenticated()`), but — per an
explicit follow-up decision — does **not** check the caller's role beyond
that; the four commercial roles added for this module (`gerencia`,
`marketing`, `supervisor_comercial`, `vendedor`, alongside the existing
`admin`/`user`) exist in the `user_role` enum but aren't currently enforced
on any CRM endpoint. The one exception is `dashboard_vendedor`, which still
keeps a `vendedor` from viewing another vendedor's dashboard by id — that's
a data-isolation check, not role gating.

| Endpoint | Purpose |
|---|---|
| `/crm/contactos` | `Contacto` CRUD (B2B/B2C), optional links to `Empresa`, `Rubro`/`Ciudad`/`Origen` catalogs, and `erp_cliente_id` (nullable FK to `clientes`) |
| `/crm/empresas`, `/crm/catalogos/{rubros,ciudades,origenes}`, `/crm/vendedores` | Supporting catalogs and vendor profiles (`Vendedor` optionally links to an existing `users` row via `user_id`, it isn't a separate identity) |
| `/crm/contactos/{id}/erp-cliente` (PUT), `/crm/contactos/autovincular-erp` (POST) | Manual and best-effort automatic (by matching email) linking of a `Contacto` to an ERP `clientes` row |
| `/crm/contactos/{id}/compras`, `/crm/contactos/{id}/productos-mas-consumidos` | Read-only purchase history and top products, sourced from `panacea_sales_v2` (client sales facts) — **not** `compras_compra`, which is this app's own supplier-purchasing ledger and unrelated to CRM |
| `/crm/campanas` | `Campaña` CRUD, contact association (`POST /{id}/contactos`, idempotent), conversion counts (`GET /{id}/conversion`) |
| `/crm/segmentos` | `Segmento` CRUD with a JSON `criterio` (AND-filter over Contacto attributes), membership recompute (`POST /recompute`, manual) and its cron twin `POST /internal/cron/crm-recompute-segmentos` |
| `/crm/visitas` | `Visita` CRUD, linking a `Contacto` and a `Vendedor` |
| `/crm/oportunidades` | `Oportunidad` pipeline over a fixed `Etapa_Venta` sequence (Lead → ... → Primera Compra → Cliente Activo); reaching "Primera Compra" requires the contact's `erp_cliente_id` to already have a sale in `panacea_sales_v2`. `Actividad` sub-resource per oportunidad |
| `/crm/contactos/{id}/club-socio` | Local cache of the (external, contract still TBD) Club de Socios membership state; refreshed by `POST /internal/cron/crm-refresh-club-socios`, never called synchronously from a user-facing read |
| `/crm/dashboards/{ejecutivo,vendedor/{id},marketing,contacto/{id}}` | KPI dashboards (conversion, CAC, CLV/ticket promedio, ventas por ciudad/segmento/vendedor, clientes inactivos, ROI de campaña). `vendedor/{id}` is self-scoped for the `vendedor` role |
| `/crm/dashboards/reportes/{ventas-por-segmento,clientes-inactivos}` | Same KPI data as CSV via `?formato=csv` |

All CRM write endpoints use the same DB and JWT auth as the rest of this
backend — no external object storage, no separate API-key scheme. The two
internal cron endpoints (`crm-recompute-segmentos`, `crm-refresh-club-socios`)
use `require_cron_secret`, same as the existing `monthly-cascade` job.

## Run the tests

Start the local Postgres container first (see above), then:

```bash
source .venv/bin/activate
pytest
```

Or a single file/test:

```bash
pytest tests/unit/test_health.py -v
```

Tests connect to `postgresql+asyncpg://panacea:panacea@localhost:55432/panacea_test`
by default; override with `TEST_DATABASE_URL` if your container uses
different settings. Each test truncates the relevant tables before it runs,
so tests are safe to re-run and don't need to be run in any particular
order — including after an interrupted/killed previous run.

## Deployment (Vercel)

`vercel.json` routes all requests through `api/index.py` (the ASGI
entrypoint) and registers the monthly cascade as a daily Vercel Cron job
(`0 23 * * *` UTC — the handler itself checks whether today is actually the
last day of the month before doing anything). Required env vars
(`DATABASE_URL`, `API_KEYS`, `CRON_SECRET`, `CORS_ORIGINS`) must be set in
the Vercel project settings — never committed to source.

Vercel automatically sends `Authorization: Bearer $CRON_SECRET` on cron
invocations once `CRON_SECRET` is set as a project env var — no extra
wiring needed for `/internal/cron/monthly-cascade`'s auth check.

## Authentication

Separate from the `X-API-Key` machine-to-machine check above, the service
has a `users` table (`app/models/user.py`) backing individual user login —
email/password or Google OAuth2 — and role-based authorization
(`admin`/`user`, default `user`). See
`openspec/changes/add-auth-oauth-and-custom/design.md` for the full
rationale.

- `POST /auth/register` — public self-service signup with email + password.
  Role is always `user`; there is no way to self-assign `admin`.
- `POST /auth/token` — local email/password login (OAuth2 password grant
  form: `username`, `password`), returns a bearer JWT.
- `GET /auth/google` / `GET /auth/google/callback` — Google OAuth2
  Authorization Code flow. The verified Google email must already match an
  existing `users` row (from `/auth/register` or manual provisioning) — an
  unmatched email is rejected with 404, no account is auto-created.
- `GET /profile/me` — returns the authenticated caller's `id`, `email`,
  `role`, `email_verified`. Requires `Authorization: Bearer <token>`.

**Promoting a user to `admin`** is a manual DB update in this change (no
management endpoint yet):

```sql
UPDATE users SET role = 'admin' WHERE email = 'someone@example.com';
```

The promoted user must log in again — the JWT bakes in the role at issuance
time, so an already-issued token keeps its old role until it's reissued or
expires (`ACCESS_TOKEN_EXPIRE_DAYS`).

**Setting up a Google OAuth Client** (for local dev or staging):

1. In [Google Cloud Console](https://console.cloud.google.com/) → APIs &
   Services → Credentials, create an OAuth Client ID of type
   "Web application".
2. Add `<BASE_URL>/auth/google/callback` as an authorized redirect URI
   (e.g. `http://localhost:8000/auth/google/callback` for local dev).
3. Set `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` in `.env` from the
   created client's credentials.
4. Register a `users` row for the Google account you'll test with (via
   `POST /auth/register`, or a direct `INSERT`) before attempting
   `GET /auth/google` — unmatched emails are rejected, not auto-created.

## `panacea-front` integration note (BREAKING for writes)

This service requires an `X-API-Key` header on every mutating request
(`POST`/`PUT`/`PATCH`/`DELETE`) — `panacea-front` currently sends no auth
header at all against the reference Django backend. This is the one
approved contract exception in this port (see `proposal.md`): paths and
payload shapes are otherwise unchanged, but **`panacea-front` needs a
config change to send `X-API-Key: <key>` on writes** before pointing at
this service for anything beyond read-only traffic. `GET` requests remain
open, matching current behavior.
