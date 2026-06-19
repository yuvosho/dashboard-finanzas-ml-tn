# Dashboard Finanzas — MercadoLibre + TiendaNube

Dashboard financiero para vendedores de **MercadoLibre** y **TiendaNube**. Conectás tus cuentas y
ves, por **mes** y por **producto**: facturación, ingreso neto, utilidad, gastos, comisiones, envío,
impuestos y márgenes.

> Es la versión **solo dashboard** (sin sistema de gestión de stock). El detalle del alcance está en
> [`CONTEXTO.md`](CONTEXTO.md).

## Qué hace
- **Dashboard**: tarjetas configurables, selector de mes, detalle por producto, gráficos.
- **Conexiones (ML / TN)**: conectá tus cuentas por OAuth y dispará la sincronización.
- **Sync mensual** desde las APIs de ML/TN: ventas, comisiones, envío, impuestos y fees reales.
- **Gastos del mes**: cargar / editar / borrar, con categorías.
- **Costo de venta**: carga **manual** por mes (no hay COGS automático porque no incluye stock).

## Cómo se calcula
```
ingreso_neto  = facturación + ingreso_envío − impuestos − envío − comisiones − tn_fees − anulaciones
utilidad_neta = ingreso_neto − costo_venta − gastos
```

## Requisitos
- Python 3.12+
- PostgreSQL
- Una app propia en MercadoLibre y/o TiendaNube (para conectar por OAuth)

## Puesta en marcha (local)
```bash
# 1. Clonar y configurar
cp .env.example .env          # completá DATABASE_URL, SECRET_KEY, ADMIN_*, credenciales ML/TN
pip install -e .              # o pip install con las deps de pyproject.toml

# 2. Levantar (las tablas se crean solas al arrancar)
uvicorn app.main:app --reload --port 8000
```
Abrí http://localhost:8000 → login → menú ☰ → **Conexiones** → conectá ML/TN → **Sincronizar**.

## Conectar tus cuentas
1. **MercadoLibre**: creá una app en [developers.mercadolibre](https://developers.mercadolibre.com.ar),
   poné `ML_CLIENT_ID` / `ML_CLIENT_SECRET` / `ML_REDIRECT_URI` en el `.env`, y desde **Conexiones**
   tocá "Conectar MercadoLibre" (OAuth). El token queda guardado en la base.
2. **TiendaNube**: creá una app en [TiendaNube Partners](https://www.tiendanube.com/partners),
   completá `TN_CLIENT_ID` / `TN_CLIENT_SECRET`, y autorizá desde **Conexiones**.

## Deploy
Hay un `Dockerfile` listo. Funciona en cualquier host con PostgreSQL (ej. Railway): configurá las
variables de entorno del `.env.example` en el panel y deployá. La app sirve el dashboard en `/`.

## Stack
FastAPI · SQLAlchemy · PostgreSQL · APScheduler · frontend HTML/JS (sin build).

## Seguridad
- No subas tu `.env` (está en `.gitignore`). El repo trae solo `.env.example` con placeholders.
- Cada usuario conecta **sus propias** cuentas; los tokens se guardan en su base de datos.
