# Dashboard Finanzas (MercadoLibre + TiendaNube) — Documento de contexto

> Dashboard financiero **standalone** para vendedores de MercadoLibre y TiendaNube.
> Derivado del ERP de Valsho, pero **solo el dashboard** (sin el sistema de gestión de stock).
> Pensado para que cualquier vendedor conecte SUS propias cuentas de ML/TN y vea sus números.

---

## 1. Qué es / para qué sirve
Una app web que muestra, por **mes** y por **producto**:
- **Facturación** (ventas de productos, separadas por canal ML/TN).
- **Ingreso neto** (facturación − impuestos − envío − comisiones − fees − anulaciones + ingreso por envío).
- **Utilidad neta** (ingreso neto − costo de venta − gastos).
- **Margen bruto %**, unidades, comisiones, envío, impuestos, anulaciones, gastos.

Con tarjetas configurables, selector de mes, detalle por producto y carga de gastos.

## 2. Alcance — qué incluye
- **Dashboard financiero** (la pantalla principal: tarjetas, selector de mes, detalle por producto, "Gastos del mes", "Personalizar").
- **Pantalla de Conexiones**: conectar la cuenta de **MercadoLibre** y **TiendaNube** (OAuth / tokens), ver el estado de cada conexión y disparar la sincronización.
- **Sync mensual** desde las APIs de ML/TN: trae ventas, comisiones, envío, impuestos y fees reales y arma la tabla `monthly_sales`.
- **Gastos del mes**: cargar / editar / borrar, con categorías.
- **Login** simple (un usuario/contraseña).

## 3. Qué NO incluye (diferencias con el ERP original de Valsho)
- **No** tiene sistema de gestión de stock: inventario, compras (PO/GRN), transferencias, conteos, movimientos, kardex.
- **No** tiene COGS por **FIFO** (eso dependía del stock). El **costo de venta** se obtiene de una de dos formas:
  - **% de costo por producto** (`cost_ratio`, ej. 0,45 = 45% del precio), o
  - **carga manual** del costo total del mes.
- **No** tiene sincronización en tiempo real desde el stock; el mes en curso se arma desde el sync de ML/TN.

## 4. Cómo funciona (pipeline de datos)
```
Conectás ML y TN (Conexiones)
        │
        ▼
Sync mensual ← APIs de MercadoLibre / TiendaNube
        │   (ventas, comisiones, envío, impuestos, anulaciones, fees TN reales)
        ▼
monthly_sales (una fila por producto × mes)
        │   + gastos (manual)  + costo de venta (cost_ratio o manual)
        ▼
Dashboard:
  ingreso_neto  = facturación + ingreso_envío − impuestos − envío − comisiones − tn_fees − anulaciones
  utilidad_neta = ingreso_neto − costo_venta − gastos
```

## 5. Conexiones (lo que configura cada usuario)
Cada usuario usa **sus propias** cuentas y credenciales (nada de Valsho):
- **MercadoLibre:** crear una aplicación en *developers.mercadolibre*, obtener `client_id` / `client_secret`,
  autorizar por OAuth → el sistema guarda el `access_token` + `seller_id` y sincroniza las ventas/facturación.
- **TiendaNube:** crear una app en TiendaNube, obtener credenciales, autorizar → `access_token` + `store_id`
  y sincronizar las ventas/fees.
La pantalla de Conexiones muestra el estado (conectado / desconectado), permite reconectar y disparar el sync.

## 6. Stack
- **Backend:** FastAPI + SQLAlchemy 2.x + PostgreSQL.
- **Frontend:** el dashboard (HTML/JS vanilla, un archivo) + la pantalla de Conexiones.
- **Deploy sugerido:** Railway (Postgres incluido) o cualquier host con Postgres.

## 7. Estructura propuesta del repo
```
dashboard-finanzas/
├─ app/
│  ├─ models/        (Product, Category, MonthlySales, Expense, Budget, Setting)
│  ├─ api/v1/        (sales · sync · expenses · auth · connections · auth_ml · auth_tn)
│  ├─ services/      (ml_sync · tn_sync · ml_client · tn_client)
│  ├─ config.py · database.py · main.py
├─ static/
│  ├─ index.html     (dashboard)
│  └─ connections.html  (o pestaña de conexiones)
├─ .env.example      (placeholders, SIN credenciales reales)
├─ requirements / pyproject
└─ README.md         (setup + cómo conectar ML/TN)
```

## 8. Seguridad (importante)
- **No se sube ningún token, contraseña ni credencial real.** El repo lleva un `.env.example` con
  placeholders; el `.env` real queda gitignoreado.
- Cada usuario carga **sus** credenciales desde la pantalla de Conexiones → se guardan en **su** base de datos.
- El repo será **público**, así que se revisa que no quede ningún dato sensible de Valsho.

## 9. Setup (resumen para el README)
1. Clonar el repo y crear `.env` a partir de `.env.example` (URL de Postgres, `SECRET_KEY`, usuario/clave admin).
2. Tener un Postgres corriendo; las tablas se crean solas al arrancar.
3. `uvicorn app.main:app` (o el deploy en Railway).
4. Entrar → login → **Conexiones** → conectar ML y TN → **Sincronizar** → ver el dashboard.

## 10. Pendientes / roadmap
- Pulir la pantalla de Conexiones (flujos OAuth de ML y TN de punta a punta).
- Definir bien el **costo de venta** (cost_ratio por producto vs carga mensual).
- Limpieza final de cualquier referencia a Valsho antes de publicar.
- Opcional: instrucciones de deploy "one-click" en Railway.

---

*Este documento describe el alcance del proyecto a extraer. Una vez aprobado, se arma el código
standalone, se verifica que no haya credenciales reales y se sube al repo público de GitHub.*
