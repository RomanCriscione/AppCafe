# Estadísticas de Gota

Entrá a `/admin/` con una cuenta de superusuario y abrí **Estadísticas de Gota**. Desde `/admin/estadisticas/` podés aplicar **Desde** y **Hasta**. Por defecto se muestran el mes actual y los once anteriores. La sección **Descargar CSV** toma ese intervalo como punto de partida y permite elegir otro sin cambiar el panel.

Las fechas son inclusivas y usan el calendario de Buenos Aires. Las consultas de eventos usan la medianoche local del día siguiente como límite exclusivo. Si Hasta es hoy, las acciones con hora se cuentan hasta el instante de la consulta y el día todavía está incompleto. Las ventanas de 7, 30 y 90 días terminan en Hasta y pueden incluir días anteriores a Desde. El catálogo usa el estado actual.

## Indicadores y auditoría de fuentes

| Indicador | Fecha, fuente y alcance |
| --- | --- |
| Cuentas y altas | `CustomUser.date_joined`. El total acumula las cuentas conservadas dadas de alta hasta el corte. Las altas mensuales cuentan las que caen en el filtro. Incluye staff, dueños y cuentas desactivadas. La disponibilidad depende de las cuentas conservadas actualmente. |
| Actividad observada | Usuarios distintos con una acción persistida del conjunto definido abajo. Se cuentan una vez por ventana de 7, 30 y 90 días y una vez por mes dentro del rango seleccionado. Para esta métrica solo se admiten eventos desde el instante del alta. |
| Reseñas y huellas | `Review.created_at` y `CafeWhisper.created_at` de los registros conservados, incluidas huellas ocultas. Las ediciones, respuestas y cambios de moderación no aportan un historial de acciones con fechas. |
| Listas personales | `CafeRelationship.created_at` de cada vínculo usuario-cafetería conservado. Web y API pueden modificar o eliminar el vínculo. `updated_at` y `last_status_change_at` usan `auto_now`, se agregaron a filas existentes en la migración `0018` y ciertos cambios por `update_fields` los omiten. Quedan fuera de la medición histórica. `0017` reemplazó los favoritos legados sin trasladar sus filas a la tabla de listas. |
| Likes | `ReviewLike.created_at` de los likes conservados. El toggle web borra la fila al quitarlo. |
| Check-ins | `CafeCheckIn.created_at` de los intentos efectivamente guardados; `is_valid` distingue los que pasaron la validación de proximidad. Las solicitudes rechazadas antes de guardar quedan fuera. Un check-in válido es evidencia según la regla de proximidad del sistema. |
| Reclamos de visita, reportes y bloqueos | `RewardClaim.created_at`, `ReviewReport.created_at`, `CafeWhisperReport.created_at` y `UserBlock.created_at`. Se mide la presentación o el bloqueo. El trámite administrativo, sus resoluciones y sus textos quedan fuera. |
| Gotas | Cantidad de `UserPointTransaction` por `created_at` y suma de `points` con signo. Puede incluir ajustes manuales y transacciones que acompañan una acción ya medida. |
| Desbloqueos y elecciones | `UserRewardUnlock.unlocked_at` para cada desbloqueo conservado de bienvenida o por hito. `claimed_at` describe cuándo se registró la elección del beneficio. Los desbloqueos se generan automáticamente. |
| Cupones | `UserCoupon.obtained_at` para emisión y `used_at` para uso con fecha registrada. Los vencimientos usan `expires_at` si la emisión ya había ocurrido, el cupón sigue disponible o figura vencido y carece de uso fechado. Se incluyen vencidos por fecha todavía marcados disponibles. Las cancelaciones actuales se excluyen de ese conteo. Una eventual modificación posterior de estado o vencimiento puede cambiar un resultado histórico. |
| Cafeterías y beneficios | `Cafe.created_at` para altas. El catálogo actual agrupa todas las cafeterías por provincia y localidad validadas. Un beneficio activo tiene `CafeReward.is_active` y fechas de vigencia que incluyen el instante de consulta, con límites vacíos abiertos. Se cuenta cada cafetería una vez, sin aplicar stock, elegibilidad individual ni el interruptor general del programa. El historial de ubicaciones, stock y vigencia efectiva no se conserva. |
| Vistas agregadas | Suma de `CafeStat.views` por `date` y conteo de filas cafetería-día. Se registran desde el 28/12/2026 al abrir una ficha en la web o la app: una por persona, cafetería y día, sin contar robots, al dueño ni al equipo de Gota. Antes de esa fecha no había registro automático. Una suma de cero se distingue de un mes sin filas. Estas cifras carecen de identidad y son aproximadas. |

**Acciones que cuentan para actividad:** reseñas, huellas, altas de vínculos en listas, likes, intentos de check-in guardados, reclamos de visita, reportes de reseñas y huellas, bloqueos y elección de un beneficio. Los reclamos para administrar una cafetería y sus archivos de evidencia pertenecen al flujo de dueños y quedan fuera del indicador. Se excluyen altas de cuenta, `last_login`, lecturas, puntos, desbloqueos automáticos y el uso de un cupón, que registra la validación del local y no un acceso del titular a la app.

### Cohortes

La cohorte corresponde al mes de alta y solo incluye las altas del intervalo seleccionado. D0 es el día calendario local del registro. La activación mide alguna acción en D0–6. La retención mide alguna acción en D7–29, D30–59 y D60–89, en cada ventana por separado. Para cada ventana, el denominador es la cantidad de altas que pudieron completar todos esos días al corte, incluidas las cuentas que nunca se activaron. El numerador cuenta cuántas de esas altas tienen una acción en la ventana. Se ignora el día en curso para la maduración. Si el denominador es cero, la tasa queda vacía.

### Cobertura y métricas que el backend no permite reconstruir

- El panel muestra la primera fecha conservada por fuente hasta el corte y cuáles carecen de registros. Para períodos anteriores a esa primera fecha, o fuentes vacías, no hay evidencia. La primera fila conservada tampoco demuestra cuándo empezó a estar disponible la funcionalidad ni que la cobertura siguiente sea continua. Los datos eliminados o reemplazados, incluidas las filas eliminadas en cascada al borrar cuentas o cafeterías, pueden causar subregistro y modificar cohortes históricas.
- El móvil autentica por token de DRF. Login por contraseña, Google o Apple y registro emiten o reutilizan tokens sin llamar al login de sesión de Django. El timestamp de un token describe su emisión, puede reemplazarse y el token se elimina al cerrar sesión. `last_login` corresponde a logins de sesión que lo actualizan y conserva solo el último. La lista de cafeterías vistas recientemente que lee la web desde la sesión tampoco ofrece un historial fechado.
- La plantilla base pública carga Google Tag Manager. El repositorio no contiene sus datos ni confirma qué eventos guarda el contenedor externo. Esa fuente queda fuera de las métricas del backend.
- No hay aperturas de Flutter, un historial de sesiones o de logins móviles, ni trazabilidad de plataforma en las fuentes usadas. No se puede reconstruir el MAU real de la app, tiempo de sesión, usuarios únicos de vistas agregadas, bajas históricas ni todas las acciones revertidas. El backend tampoco conserva pagos, ingresos, costos o un monto de venta por canje que permita calcular rentabilidad. Los recuentos de canjes pueden combinarse con datos externos.

## Archivos CSV

| Archivo | Contenido |
| --- | --- |
| `gota-mensual.csv` | Serie con todos los indicadores de flujo, usuarios observados, Gotas netas y vistas. Incluye los límites efectivos del filtro para cada mes. |
| `gota-cohortes.csv` | Una fila por cohorte y ventana con altas, observados, elegibles y porcentaje. |
| `gota-usuarios.csv` | Seudónimo y fecha de alta de las cuentas registradas en el período. Los eventos del rango pueden pertenecer a cuentas que se dieron de alta antes de Desde. |
| `gota-eventos.csv` | Una fila por registro de acción, movimiento de Gotas, evento de beneficios o alta de cafetería. El detalle contiene la validez del check-in, puntos con signo o tipo de desbloqueo cuando corresponde. Un check-in válido figura una vez, como intento válido. El seudónimo del cupón permite vincular su emisión con el uso o vencimiento. |
| `gota-ubicaciones.csv` | Cantidades actuales de cafeterías y cafeterías con beneficios activos por provincia y localidad. |
| `gota-cafeterias.csv` | Seudónimo de la cafetería, provincia, localidad, alta y vigencia actual del beneficio. |

Los seudónimos se generan con HMAC-SHA256 a partir de la clave secreta de Django y un dominio distinto para usuarios, cafeterías, cupones y beneficios. Al rotar `SECRET_KEY` se pierde el enlace con los CSV de la clave anterior. El detalle puede seguir siendo sensible por la combinación de fecha y ubicación. Los CSV se sirven sin caché, en UTF-8 con BOM y con protección contra fórmulas en celdas de texto.

La provincia y la localidad solo se muestran con el nombre de un catálogo validado. Las ubicaciones que no coinciden en su provincia aparecen como **Desconocida**. Se admiten variantes de mayúsculas, tildes y espacios, y se agrupan bajo el nombre publicado. La aplicación usa una copia local de los campos de provincia y nombre de Georef, incluidos los barrios de CABA. La copia tiene 3.866 pares provincia-localidad y se generó desde `https://apis.datos.gob.ar/georef/api/localidades.csv` el 4 de diciembre de 2026. El SHA-256 de la descarga original es `7743fd6a6af96fce138696680afe297e71fc41f37f8d1986b3763913d0c86197`. Los datos originales de la cafetería se conservan. [Descargas de Georef](https://www.argentina.gob.ar/georef/descarga-de-la-base-completa)

### Límites operativos

| Operación | Límite |
| --- | --- |
| Panel | 12 meses calendario consecutivos como máximo, contando los meses parciales. Se muestran hasta 100 ubicaciones ordenadas por cantidad de cafeterías. |
| CSV históricos | Hasta 24 meses calendario por solicitud, sin límite de antigüedad del período. |
| Cada CSV | 50.000 filas de datos y 8 MiB de archivo en UTF-8, incluido el encabezado y el BOM. |

Para un CSV histórico que supera el tamaño o las filas máximas, el servidor responde **413** y pide reducir el período. Separá el histórico en intervalos de fechas sin superposición. El catálogo y las ubicaciones muestran un estado actual que no se filtra por fechas. Si exceden el tope, se informa esa limitación. Los rangos inválidos devuelven **400**.

Los CSV de detalle recorren las consultas por lotes. Usuarios y eventos comprueban primero un recuento acotado para evitar serializar una descarga que ya supera el máximo de filas. El archivo se valida antes de responder y usa un temporal en disco si supera 256 KiB en memoria. El módulo no entrega archivos parciales. Los resultados pueden variar si los datos cambian entre solicitudes.

## Validación local

Con las dependencias fijadas del repositorio y una base descartable, ejecutá lo siguiente en PowerShell.

```powershell
$env:DATABASE_URL = 'sqlite:///:memory:'
$env:SECRET_KEY = 'gota-local-validation-only'
python manage.py check
python manage.py makemigrations --dry-run --check
python manage.py test gota_stats
```

### Medición en PostgreSQL 18 local

Con 25.000 cuentas sintéticas y 300.000 check-ins repartidos en un año, sin carga concurrente, la versión final produjo estos resultados. Se completaron el panel y las seis descargas con datos admisibles dentro de una transacción de solo lectura.

| Solicitud | Resultado |
| --- | --- |
| Panel de 30 días | 3,10 s y 30,2 kB de HTML |
| Panel de 12 meses calendario | 3,82 s y 33,0 kB de HTML |
| Panel del año 1 al corte actual | HTTP 400 en 0,015 s. En la auditoría, el rango sin límite tardó 10,50 s y generó 7 MB de HTML. |
| CSV de eventos de 30 días | 1,20 s y 4,56 MB descargados |
| CSV de eventos de 12 meses | HTTP 413 en 0,013 s. En la auditoría, la descarga sin límite tardó 11,52 s y generó 57,4 MB. |

La consulta de actividad agrega los registros por fuente y usuario, y por mes cuando corresponde. Combina las fuentes con `UNION ALL` y deduplica por usuario durante la lectura. En el plan de 12 meses, PostgreSQL agrupó 296.728 check-ins en 178.422 filas antes de combinar fuentes, con 0,94 s de ejecución de SQL. Todavía se observaron escaneos secuenciales y uso de disco temporal. El panel válido de 12 meses tardó más en esta corrida que los 1,94 s de la auditoría, cuyo rango era de 365 días. Estas mediciones locales no establecen la latencia bajo carga en Render.

## Despliegue en el servicio existente de Render

1. Cuando haya autorización de despliegue, publicá solo los archivos del módulo, las dos plantillas, su documentación y el cambio de URL. Verificá el auto-deploy de la rama vinculada antes de subir cambios.
2. Usá el servicio web existente con sus comandos habituales y verificá que `SECRET_KEY` esté configurada como secreto de producción. Este módulo no introduce dependencias, variables obligatorias ni migraciones. El repositorio ya declara Gunicorn y un comando de migración en el `Procfile`. Revisá los comandos reales de Build y Pre-Deploy en Render para detectar migraciones ajenas al módulo, cuya ejecución requiere su propia autorización.
3. Si se opera manualmente, en **Deploys → Manual Deploy → Deploy a specific commit** seleccioná el SHA aprobado. Esa opción deshabilita el auto-deploy en Render. Cuando el despliegue esté activo, abrí `/admin/estadisticas/` como superusuario, aplicá un rango corto y descargá el CSV mensual. Confirmá con una cuenta staff sin privilegios de superusuario que el enlace esté oculto y la URL directa devuelva 403. [Guía de despliegues de Render](https://render.com/docs/deploys)
