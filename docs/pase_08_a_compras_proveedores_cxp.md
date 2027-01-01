# PASE 08-A · Compras, proveedores y CxP

## Inventario de entrada y destino

Base local d06aac63040b093ae7253c03ad880377f9ebe374, rama codex/revision-nomina-07c. Ningún cambio rastreado pendiente al abrir codex/compras-proveedores-cxp. Los diez parches de 07-A/B/C son equivalentes en range-diff 947ca32~4..dd010df origin/main..d06aac6. El ajuste adicional 30949bb enlazó nomina.0006, 0007 y 0010 con conduces.0048. No se reescribe. Antes del PASE 09 verificar grafo, instalación y actualización histórica sobre la versión PostgreSQL del destino, sin simular migraciones.

Empresa E = obtener_empresa_usuario(request), resuelta por contexto de sesión/soporte vigente, nunca desde un parámetro. C = módulo Compras; V = permiso de lectura del modelo. Las rutas son relativas al prefijo de la aplicación y los nombres usan su namespace.

| Proceso y URL | Nombre Django | Vista / plantilla de partida | Modelo y servicio | Ámbito, permiso y destino |
|---|---|---|---|---|
| Compras / | compras:dashboard | views.dashboard / compras/dashboard | Proveedor, resumen | E, C + compras.view_proveedor; inicio operativo |
| Proveedores /proveedores/ y /<pk>/ | compras:lista, detalle | views.lista, detalle / compras/lista, detalle | compras.Proveedor, proveedores_empresa, obtener_documentos | E, C + view_proveedor. No confundir con el contable |
| Alta /proveedores/nuevo/ y /<pk>/editar/ | compras:crear, editar | views.editar / compras/form | ProveedorForm, crear_proveedor, actualizar_proveedor | E, C + add/change_proveedor |
| Órdenes y recepciones /p2p/ordenes/ y /p2p/recepciones/ | compras:p2p_recurso_lista, p2p_recurso_detalle | p2p_views.lista, detalle / compras/p2p/recurso_* | OrdenCompraEnterprise, RecepcionCompra | E, C; no representan CxP. Se mantienen procesos e INABIE |
| Facturas /p2p/facturas/ y /<pk>/ | compras:p2p_recurso_lista, p2p_recurso_detalle | p2p_views.lista, detalle / recurso_* | contabilidad.FacturaProveedor y detalles | E, C + V factura; enlazar la obligación por FK |
| Registro /p2p/operar/factura/ y validación /p2p/accion/factura/<pk>/validar/ | compras:p2p_wizard, p2p_accion | p2p_operational_views.wizard, accion / wizard | FacturaProveedorForm, crear_factura_proveedor, validar_e_integrar_factura → registrar_factura | E, C + add/change_facturaproveedor. Guardar no paga |
| Alias /p2p/cxp/, /p2p/proveedores/ y sus detalles | compras:p2p_recurso_lista, p2p_recurso_detalle | p2p_views.lista, detalle | CuentaPorPagarEnterprise, compras.Proveedor | E, C + V del modelo, mismo origen |
| Finanzas /enterprise/finanzas/cuentas-por-pagar/ y /<pk>/ | core:enterprise_cxp, enterprise_cxp_detail | enterprise_views.cxp_list, cxp_detail / core/enterprise/cxp_* | CuentaPorPagarEnterprise, MovimientoCxP, factura y proveedor | E + contabilidad.view_cuentaporpagarenterprise. Saldo contable vigente |
| Exportar /exportar/<fmt>/ | core:enterprise_cxp_export | enterprise_views.cxp_export / XLSX, PDF | misma consulta CxP | E + V CxP |
| /enterprise/finanzas/cuentas-por-pagar/<pk>/pagar/ y /pagos/registrar/ | core:enterprise_payment_create, enterprise_payment_create_general | enterprise_views.payment_create / payment_form | SolicitudPago, OrdenPago, crear_solicitud_pago → aprobar_solicitud_y_orden → pagar_orden → aplicar_pago | E + add_solicitudpago; Tesorería y Contabilidad mantienen sus reglas |
| /p2p/pagos/ y /<pk>/ | compras:p2p_recurso_lista, p2p_recurso_detalle | p2p_views.lista, detalle | OrdenPago, AplicacionPago, MovimientoTesoreria | E, C + V orden. No es movimiento bancario por sí sola |
| /p2p/finanzas/compensaciones/ | compras:p2p_settlements | settlements_views.lista / compras/p2p/settlements | CompensacionP2P, application.settlements | E, C y permiso de compensación. La propuesta no es extinción |
| /contabilidad/cuentas-por-pagar/ y reporte | contabilidad:cuentas_por_pagar, reporte_cuentas_por_pagar | contabilidad.views / histórico | CuentaPorPagar sin tenant inequívoco | Redirigir solo consulta; bloquear alta y pago ambiguos (403/409), sin interpretar PK |

### Dependencias no integradas

La referencia funcional y el árbol integrado no son iguales. Se compararon los contratos locales de ea9ec61, 40436f8 y codex/aplicaciones-umpi, sin fusionar ramas. El HEAD base no trae las tablas de 06-B, sus rutas ni el motor de cierre de 06-C. El expediente de provisión se limita a lo que el grafo instalado puede demostrar. No crear entidades sustitutivas ni aplicar dos veces una compensación. No hubo conexión a Alegra, DGII, Railway ni bases reales.

## Implementación y límites de lectura

- Las entradas por proveedor, recurso P2P, tablero financiero, menú y reporte CxP usan la misma cartera. `compras/cartera.py` acota por empresa efectiva, factura, proveedor y moneda consistentes; `consultas_08a` arma los contextos. No hay asociaciones por nombre, RNC, coincidencia de números ni PK históricos. Los respaldos documentales se solicitan al servicio de documentos: falta de permiso o confidencialidad no se resuelve publicando el fichero.
- `compras/operacion/` contiene las vistas de inicio, consulta, movimiento, documento y pago. Las rutas se conservan. Filtros GET permitidos, orden con desempate por PK, páginas de 25, Excel/PDF por resultado filtrado y totales separados por moneda. Los rangos de emisión no reconstruyen cortes históricos. La ficha muestra las cinco obligaciones recientes y el total del conjunto, no una suma del recorte. Una cuenta a cero no se elimina. Las consultas no completan huecos históricos.
- `compras:consultar_identificacion` usa la fuente local configurada. Se reutilizó el alcance de proveedor de 04 (identidad, servicio y componentes compartidos); no se añadió una integración remota. Se consulta, compara y aplica de forma explícita en el navegador antes de guardar. No se fusiona con clientes.
- La factura presenta la orden y la recepción; la validación existente genera la obligación una vez. Origen: FacturaProveedor.total, no el monto acumulado ajustado por ND. El auxiliar empresarial es la autoridad del saldo. Las notas tienen signo; pagos, compensaciones y otros se muestran como aplicaciones brutas; los reversos conservan su propio signo. Una diferencia genera alerta sin editar datos. No agregar importes de orden, compensación y su reflejo en el auxiliar como si fueran tres egresos.
- Pago en `operaciones_08a`: el servidor vuelve a validar titular, moneda, instrumento, documento y saldo bajo bloqueo. Conserva servicios P2P, Tesorería, cierre e idempotencia. La clave distingue reenvío de nuevas operaciones; un lote inválido revierte completo. El formulario no envía dinero fuera de SASTRE. Reversión por POST con motivo y orden comprobada, bloqueada ante conciliación. Flujo de retenciones separado; no se emite un certificado desde el formulario de egreso. El asistente por etapas inicia por POST con CSRF, no al visitar un enlace.
- La lectura de UMPI requiere cartera y `contabilidad.view_compensacionp2p`. Solo presenta líneas de la misma empresa, CxC, proveedor, factura, obligación y moneda; usa enlace a `compras:umpi_detalle` cuando está registrado. Sin esquema se indica indisponibilidad, no un cero ficticio. No hay POST UMPI nuevo. Se verifica cesión del destino de compensación tanto al proponer como al aplicar, tras bloquear CxC. No se concede ningún tratamiento al tercero ni se toca la liquidación de factoring. Una propuesta o aplicación revertida no es un pago.
- Compatibilidad: rutas de Contabilidad sin resolución determinista no admiten alta o pago; primero se verifica autorización. Alias compatibles vuelven al destino de consulta, no convierten un id de contabilidad en uno Enterprise. La búsqueda por empresa enviada por navegador no determina el ámbito.

### Muestras reproducibles

Caso | Resultado sobre datos sintéticos
---|---
CP-100 | Original DOP 10.000,00; pago 4.000,00; saldo 6.000,00 en ficha, listado, factura y cuenta. Segundo pago 6.000,00 → 0, permanece en saldadas. Repetir cada clave no añade egreso. Revertir dos veces el primero → 4.000,00 de saldo, se mantiene el segundo pago.
Cuatro CP | Cartera y proveedor: 6.000 + 1.425,50 + 36.000 + 7.150,25 = DOP 50.575,75; facturado DOP 54.575,75. Estados de factura y pago independientes. Pago de 6.000,01 sobre 6.000 rechazado conservando formulario.
Ajustes | 10.000 − NC 100 + ND 25 = 9.925. La ND no aumenta por segunda vez el documento. Incidente histórico: advertir, sin escribir.
Compensaciones del motor instalado | A 10.000 − 7.000; B 8.000 − 5.000. Cada saldo 3.000, total 6.000, aplicado 12.000, pagos 0. Propuesta 125 sin efecto. Reversión de la primera → 10.000 y 3.000. Cesión entre propuesta y aplicación: rechazar ambas vías sin alterar los saldos.
Lectura UMPI aislada | Dos definiciones de tablas tomadas del contrato 06-B, creadas únicamente en SQLite en memoria como fixture de lectura. Un movimiento real del servicio sintético de compensación por 750 y una propuesta de 125. Saldos 6.000 → 5.250; consulta de ambos lotes desde cuenta y proveedor. Se verificó lectura y no duplicación; **no** creación, aplicación/reversión ni enlace operativo del motor UMPI ausente. No equivale al escenario integral 06-B.
Concurrencia | Dos clientes simultáneos sobre 10.000: misma reserva de 4.000 → una aplicación; dos claves por 6.000 → un solo egreso. Se contrastan órdenes, aplicaciones, movimientos de tesorería, banco y deuda, no solo el código HTTP. Se ejecutan conexiones y transacciones separadas.

### Incidencias acotadas en PostgreSQL

1. SolicitudPago.estado: el flujo ya solicita PENDIENTE_APROBACION (20 caracteres). varchar(15) abortaba el pago. Se amplió a 24 mediante **una migración de esquema**, contabilidad.0018_solicitudpago_longitud_estado, dependiente de 0017. Sin nuevas reglas de estado ni migraciones de datos. No aplicarla aisladamente en el árbol que ya contiene otra 0018 de UMPI: son hojas distintas; revisar el grafo junto al responsable de integración.
2. La reversión de notas bloqueaba simultáneamente dos FK alternativas anulables. Se bloquean aplicación, nota de la empresa y cuenta en la transacción, sin alterar cálculos. En la aplicación de retención, el bloqueo exige una factura de la empresa para usar JOIN interno. Ambas correcciones se separan de la vista.
3. No se tocaron las tres dependencias históricas de nómina, NC/ND, factoring, cierres ni los documentos de venta. Se requiere revisar el motor real de UMPI, claves privadas y soportes completos, períodos y configuración representativa en el grafo integrado antes del pase 09.

### Evidencia local (no publicada)

Índice: `.codex_tmp/pase08a_local/evidencia/indice.html`. Capturas en Chrome de HTML renderizado por el cliente de pruebas de Django con sesión sintética, estilos locales y rutas identificadas. Se quitaron tokens, enlaces externos, scripts y envíos de las copias; no acreditan interacción JavaScript ni sustituyen los POST de las suites. Empresa Suministros del Norte · Demostración. Ventanas CSS 1280 × 864 y 390 × 844, no un dispositivo físico. En móvil se verificaron el formulario real de pago y las acciones del extremo derecho con desplazamiento dentro de la tabla. El saldo también está en la primera columna. El caso de error corresponde a un POST inválido; el vacío corresponde a una búsqueda sin coincidencias. La segunda muestra de UMPI es posterior al pago parcial.

### Seguridad documental y rutas directas

En la base la descarga genérica de Documento solo comprobaba login y empresa; ocultar el vínculo no bastaba. Para proveedor, factura de proveedor, CxP Enterprise y orden se valida también documento legible, permiso de origen y pertenencia de la relación, incluso en detalle y descarga directos. Los confidenciales no se enumeran en las fichas; en la consulta general se mantiene restringida su lectura al creador autorizado o al administrador global. La guarda de nómina se mantiene. Se utiliza el archivo existente con auditoría, no un enlace de almacenamiento ni un recibo sustitutivo. Este alcance no certifica todas las demás clases de Documentos.

### Registro de validación

Rama local `codex/compras-proveedores-cxp` · código y pruebas `456cfe8` sobre `d06aac63040b093ae7253c03ad880377f9ebe374`. El último commit de documentación no cambia la ejecución. No se usó un perfil Railway ni una base de clientes.

Comando de regresión en cada entorno: `python manage.py test compras contabilidad tesoreria documentos core.tests.test_enterprise_reorganization --verbosity 2 --noinput`. Etiquetas core limitadas al recorrido Enterprise. El ejecutor local usó la configuración aislada del proyecto, caché y correo locales. Los grupos se solapan cuando se repiten y **no se suman**.

- SQLite en memoria, esquema desde modelos: 384 descubiertas; 382 aprobadas, 0 fallidas, 0 errores y 2 omitidas expresamente por bloqueo real PostgreSQL. Distribución: Compras 280/282 + 2 omitidas; Contabilidad 61/61; Tesorería 21/21; Documentos 16/16; Core focal 4/4. El aviso de fecha de recepción sin hora consciente de zona proviene del fixture P2P, no acredita cambios en fechas efectivas. No se probó contra bancos ni se solicitó información fiscal a terceros.
- `python manage.py check` sin incidencias; `python manage.py makemigrations --check --dry-run` sin cambios de esquema adicionales. `git diff --check` se revisa contra la rama de origen y el índice.
- Lectura UMPI: fixture sintético adicional, fuera del recuento; las pruebas de compensaciones son del servicio efectivamente instalado. Reinicio de un proceso auxiliar, crawler global y regresión de todo el ERP no son pruebas de esta entrega.
- Hallazgos de iteraciones intermedias: etiqueta de Expedientes y RFQ ausente (corregida); dos bloqueos no válidos de PostgreSQL en notas y después retenciones, y límite de longitud de SolicitudPago descritos arriba. No sumar esas ejecuciones como casos finales. FileResponse no implementa __enter__; envolverlo además en closing produjo un doble cierre de conexión en PostgreSQL. La prueba final consume todo el iterador del cliente Django, verifica los bytes, response.closed y la misma huella financiera antes y después.

#### Índice de archivos de ejecución y pruebas

Rutas relativas a la base de trabajo, agrupadas por componente. El inventario git exacto se obtiene con `git diff --name-status codex/revision-nomina-07c..HEAD`.

- `compras/application/financial.py`
- `compras/application/proveedores.py`
- `compras/application/settlements.py`
- `compras/cartera.py`
- `compras/consultas_08a.py`
- `compras/domain/identity.py`
- `compras/forms.py`
- `compras/operaciones_08a.py`
- `compras/p2p_finance_views.py`
- `compras/p2p_operational_views.py`
- `compras/p2p_views.py`
- `compras/selectors.py`
- `compras/settlements_views.py`
- `compras/static/compras/cartera.css`
- `compras/static/compras/cartera.js`
- `compras/templates/compras/detalle.html`
- `compras/templates/compras/form.html`
- `compras/templates/compras/index_08a.html`
- `compras/templates/compras/operacion/base.html`
- `compras/templates/compras/operacion/campo.html`
- `compras/templates/compras/operacion/cuenta.html`
- `compras/templates/compras/operacion/factura.html`
- `compras/templates/compras/operacion/factura_form.html`
- `compras/templates/compras/operacion/fila.html`
- `compras/templates/compras/operacion/historia.html`
- `compras/templates/compras/operacion/inicio.html`
- `compras/templates/compras/operacion/lista.html`
- `compras/templates/compras/operacion/paginacion.html`
- `compras/templates/compras/operacion/pago.html`
- `compras/templates/compras/operacion/pagos.html`
- `compras/templates/compras/operacion/panel.html`
- `compras/templates/compras/operacion/proveedor_panel.html`
- `compras/templates/compras/operacion/registrar_pago.html`
- `compras/templates/compras/operacion/resumen.html`
- `compras/templates/compras/operacion/soportes.html`
- `compras/templates/compras/operacion/totales.html`
- `compras/test_cartera_08a.py`
- `compras/test_cartera_postgresql.py`
- `compras/urls.py`
- `compras/views.py`
- `contabilidad/enterprise_models.py`
- `contabilidad/migrations/0018_solicitudpago_longitud_estado.py`
- `contabilidad/views.py`
- `core/contact_identity.py`
- `core/enterprise_views.py`
- `core/static/contactos/forms.css`
- `core/static/contactos/identity_lookup.js`
- `documentos/views.py`
- `panaderia_saas/templates/base.html`
- `templates/core/enterprise/finance_dashboard.html`
- `templates/core/enterprise/payment_multiple.html`

### Cómo revisar la evidencia y repetir las comprobaciones

- Índice de 25 capturas seleccionadas (17 de escritorio y 8 paneles móviles; cada panel puede contener varias vistas de 390 px), fuera de git. Archivos en `.codex_tmp/pase08a_local/evidencia/`: `indice.html`, `rutas.json`, `SHA256SUMS.txt`, `regresion-focal-pg.txt`. Los nombres, rutas y escenarios están en el índice y el archivo de rutas. Se muestran también las acciones al final de las tablas. Para trazar el pago: obligación CP-100 → formulario real → orden parcial o rechazo del intento por encima del saldo.
- Los datos de esta evidencia provienen de una empresa y un proveedor ficticios. El HTML es una copia de lectura; para volver a emitir una respuesta interactiva usar los casos CarteraTest con las vistas del proyecto. No existe fixture de clientes reales. El saldo está disponible junto al número de obligación en pantallas estrechas y en la columna final, no se añade al importe dos veces.
- Los alias CxP y la ficha consumen el mismo importe que Tesorería registra en el auxiliar. Se ejercitaron cierre, reversión conciliada rechazada, pago inválido, acceso a soporte por ID, búsqueda sin resultados, dos empresas, varias páginas, obligaciones en distintas monedas e intentos de reenvío. Un GET o un export no llama a creación, transformación ni validación fiscal de documentos.
- PostgreSQL aislado de regresión focal, código `456cfe8`: 68/68 correctas; sin fallos, errores ni omisiones. Esquema desde modelos, no una segunda prueba de migración. Incluye 19 de cartera y 2 de bloqueo, 15 de P2P operativo, 4 de cierre, 12 de expedientes y 16 de documentos. La matriz de anticipos/notas y el recorrido de tres asistentes (incluye retenciones) pasaron. No se extrapola este resultado a una prueba global ni se suma a la regresión amplia.

### Regresión amplia y dictamen

- **Regresión definitiva: PostgreSQL 17.12 en 127.0.0.1**, árbol de ejecución y pruebas de `456cfe8` (los cambios posteriores son documentación). Descubrimiento único, 384 pruebas en 228,828 s, 384 correctas, 0 fallos, 0 errores, 0 omitidas. Base de prueba vacía, 160 migraciones reales con OK, incluida contabilidad.0018. El ejecutor local comprobó proveedor y puerto, ejecutó check y comprobó el estado de los modelos antes de la suite. El servidor temporal se detuvo al terminar.
- Compras 282/282, Contabilidad 61/61, Tesorería 21/21, Documentos 16/16 y Core Enterprise 4/4. Los 19 casos de recorrido y los dos de concurrencia son parte de las 282 de Compras. La regresión focal de 68 está contenida en la amplia definitiva. Esta última sustituye las ejecuciones intermedias de 383 (sin el último caso) y 384 (doble cierre en una prueba ya corregida). No sumar ejecuciones. Informe local por caso: `.codex_tmp/pase08a_local/evidencia/postgresql-cierre.txt`.
- Dictamen: implementación y rutas del esquema instalado, aptas en local. Validación de los escenarios canónicos, conforme en los entornos indicados. Vistas de escritorio y móvil, revisadas en evidencia sintética; no se certifica una prueba táctil física. Cierre funcional UMPI extremo a extremo e integración para despliegue: pendientes. Exigir instalación coordinada con 06-B/06-C, evitar ramas divergentes de migraciones, validar lotes y tercero con factoring, revisar accesos documentales privados en el entorno destino y repetir actualización representativa y crawler en 09.
- Todo el trabajo es local. No hay asientos de conveniencia, relleno de históricos, envío de pagos, uso de llaves reales, alteración de suscripciones ni integración con ambientes productivos. No se publican la galería ni los archivos temporales.

#### Alcance de reproducción

El control de empresas no se basa en los valores visibles de la tabla. Las pruebas envían un ID del otro tenant, manipulan relaciones y repiten POST de forma directa. El acceso documental usa la misma sesión y el mismo almacén de documentos, sin ampliar permisos de usuario o grupo. No se usaron montos compensados para aumentar el egreso. En la orden se ve el banco enmascarado y si el egreso fue conciliado; la fecha de registro de la aplicación no certifica la fecha en que un banco la procesó.

Para reproducir sobre una base desechable crearla vacía, sin credenciales ni almacenamiento de otro entorno y sin cargas iniciales reales. Ejecutar los checks, las migraciones y la regresión indicados en esa base de pruebas; para la verificación de bloqueos usar el backend PostgreSQL, no SQLite ni conexiones en memoria. Para reducir el conjunto utilizar:

```text
python manage.py test compras.test_cartera_08a compras.test_cartera_postgresql compras.tests_p2p_operational compras.tests_p2p_closure compras.tests.test_expedientes_rfq documentos --noinput --verbosity 2
```

El índice de evidencia fue revisado también a nivel de archivo: 25 rutas distintas de imagen, 25 archivos presentes y 25 coincidencias SHA-256. El manifiesto abarca los materiales visuales y los HTML; los informes de pruebas son posteriores y no son imágenes.
