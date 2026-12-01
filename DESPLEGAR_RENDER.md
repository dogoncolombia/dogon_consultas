# Dogon en Render para pruebas

La aplicación es Flask: en Render se crea como **Web Service**, con Python.
La pantalla **Static Site** no ejecuta `app.py`.

## Aprobación de recargas

Ejecuta [migrar_aprobacion_recargas.sql](migrar_aprobacion_recargas.sql) en el
SQL Editor de la base Supabase antes de aprobar recargas con esta versión.
Una base nueva ya incluye la función en `schema.sql`.

La cuenta activa de administración `dogoncolombia@gmail.com` abre
**Pendientes → Recargas** o **Saldo → Gestionar recargas**. Al aprobar, la base
guarda el abono, el estado y el movimiento en una sola transacción.

## Guías de reportes negativos

Para habilitar la carga de guías en una base existente, ejecuta la
[migración de guías](migrar_guias_reportes.sql) en **Supabase > SQL Editor**
del proyecto indicado por `SUPABASE_URL`. En una base nueva, el
[esquema completo](schema.sql) ya incluye las guías.

## Consultas gratuitas y WhatsApp

En una base existente, ejecuta la [migración de consultas gratuitas](migrar_consultas_gratuitas.sql)
en **Supabase > SQL Editor**, en el mismo proyecto indicado por `SUPABASE_URL`.
La migración se puede ejecutar de nuevo y solo configura la tabla y la función de consultas gratuitas.
Para una base nueva, ejecuta el [esquema completo](schema.sql).
El formulario y la bandeja requieren un `SECRET_KEY` propio y HTTPS en producción.

### Aviso manual por WhatsApp

Al guardar una solicitud, **Avisar por WhatsApp** abre el chat de Dogon con el
mensaje preparado. La persona pulsa **Enviar** en WhatsApp. El botón usa
`DOGON_ADMIN_WHATSAPP` y funciona sin credenciales ni plantillas de Meta.
[Enlaces con mensajes prellenados de WhatsApp](https://faq.whatsapp.com/5913398998672934/)

El mensaje incluye el folio. En Render, también incluye el enlace privado a la
ficha usando `RENDER_EXTERNAL_URL`. Si Dogon usa un dominio propio, establece
`DOGON_PUBLIC_URL` con su URL HTTPS. En local puedes pegar el folio en
**Solicitudes gratuitas → Abrir por folio**. [Variables de Render](https://render.com/docs/environment-variables#all-runtimes)

### Aviso automático opcional

En WhatsApp Manager, solicita la aprobación de una plantilla de utilidad en
español para avisar al administrador. Usa el siguiente texto en el cuerpo.

> Tienes una solicitud gratuita pendiente por confirmar. Ingresa a este enlace para validar los datos.

Agrega como primer botón **Revisar solicitud** una URL dinámica con el dominio
HTTPS real de Dogon y la ruta `/admin/consultas-gratis/{{1}}`. Usa un UUID de
ejemplo al presentar la plantilla. Dogon envía el folio de cada solicitud como
sufijo del botón. Tras iniciar sesión como administrador, el enlace abre la ficha
correspondiente. [Plantillas interactivas de Meta](https://www.postman.com/meta/whatsapp-business-platform/request/lwtlz1k/send-message-template-interactive)

Para mantener la confirmación opcional al solicitante, usa una plantilla de
utilidad independiente con un parámetro de texto posicional en el cuerpo.

> Dogon recibió tu solicitud con folio {{1}}. La verificación manual puede tardar hasta 24 horas. Te contactaremos por este medio al terminar.

Agrega estas variables en **Render > Environment** antes de desplegar:

| Variable | Valor |
| --- | --- |
| `WHATSAPP_ACCESS_TOKEN` | Token del servidor con permiso `whatsapp_business_messaging`. |
| `WHATSAPP_PHONE_NUMBER_ID` | ID del número remitente de Dogon en Meta, según WhatsApp Manager. |
| `DOGON_ADMIN_WHATSAPP` | Número administrativo que Dogon usa para confirmar pagos, con indicativo internacional. Reutiliza el valor configurado. |
| `WHATSAPP_FREE_REPORT_ADMIN_TEMPLATE` | Nombre exacto de la plantilla aprobada con el botón de revisión. |
| `WHATSAPP_FREE_REPORT_TEMPLATE` | Nombre de la plantilla aprobada para confirmar la recepción al solicitante, si se usa. |
| `WHATSAPP_TEMPLATE_LANGUAGE` | Código exacto de idioma de las plantillas. El valor predeterminado es `es`. |
| `WHATSAPP_GRAPH_VERSION` | Versión de Graph admitida por la aplicación de Meta. El valor predeterminado es `v27.0`. |

La bandeja muestra el estado de la confirmación al solicitante. Si el aviso
administrativo falla, la ficha queda disponible en **Solicitudes gratuitas**
y el error se registra en el servidor. El aviso al administrador contiene
el enlace a la ficha. La cédula, las fotos y el resultado se gestionan en el
panel privado. El administrador comunica el resultado manualmente.

Para verificar la entrega, registra una solicitud con datos y fotos ficticios
y comprueba que el botón de WhatsApp abra su ficha. El backend admite
una solicitud por número y hasta tres por navegador en cada período de 24 horas.

## Correo de PQRSF

Sin credenciales de Brevo, **Preparar correo** deja listo el destinatario, el
asunto y el mensaje para enviarlos a **dogonpqrsf@gmail.com** desde el correo
de la persona. El soporte se adjunta en su aplicación de correo. El formulario
muestra **Correo preparado** hasta que la persona envía el mensaje por su cuenta.
La preparación manual también está disponible si falta configurar `SECRET_KEY`.

### Envío automático con Brevo

El formulario público `/pqrsf` envía un correo a **dogonpqrsf@gmail.com** desde el
servidor mediante la API HTTPS de Brevo cuando está configurada. El correo del solicitante queda como
dirección de respuesta. Configura estas variables en **Render > Environment** y
despliega la versión actualizada.

| Variable | Valor |
| --- | --- |
| `BREVO_API_KEY` | Clave de la API de Brevo habilitada para correo transaccional. |
| `PQRSF_SENDER_EMAIL` | Dirección de envío registrada y verificada en Brevo. |

Usa un `SECRET_KEY` propio en el servicio. En local, usa las mismas variables
en `.env` y reinicia Flask para cargarlas. El destinatario Gmail y el remitente
verificado cumplen funciones distintas. El formulario confirma el envío cuando Brevo lo acepta. Para comprobar
la entrega, envía una solicitud ficticia desde la página y revisa la bandeja de
Dogon o el registro transaccional de Brevo.

## 1. Preparar el repositorio

Sube el proyecto a un repositorio privado de GitHub y conéctalo a Render.
Incluye `app.py`, `config.py`, `services/`, `templates/`, `static/`,
`requirements.txt`, `.python-version` y `.gitignore`.
También puedes incluir `render.yaml` y la documentación.

No subas `.env`. Las credenciales se introducen en Render > Environment.
`.env.example` contiene únicamente marcadores de ejemplo.

## 2. Crear el servicio

En Render selecciona **New > Web Service**, conecta GitHub y elige el repositorio.

| Campo | Valor |
| --- | --- |
| Name | `dogon-pruebas` |
| Language | Python 3 |
| Branch | La rama que contiene estos cambios |
| Root Directory | Vacío, si `app.py` está en la raíz del repositorio |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `gunicorn --bind 0.0.0.0:$PORT --workers 1 app:app` |
| Instance Type | Free |
| Health Check Path | `/health` |
| Auto-Deploy | Off, para controlar las actualizaciones durante las pruebas |

`.python-version` selecciona la versión 3.11 más reciente disponible en Render.
No hace falta configurar `PYTHON_VERSION` por separado.

## 3. Variables de entorno

| Variable | Valor |
| --- | --- |
| `SUPABASE_URL` | URL del proyecto Supabase elegido para pruebas |
| `SUPABASE_KEY` | Clave `service_role` de ese mismo proyecto, solo en el servidor |
| `SECRET_KEY` | Secreto aleatorio estable; usa Generate en Render si está disponible |
| `SESSION_COOKIE_SECURE` | `true` |
| `FLASK_DEBUG` | `0` |

Para generar un secreto en tu equipo: `python -c "import secrets; print(secrets.token_hex(32))"`.
Pega el resultado directamente en Render, sin publicarlo en GitHub.

Puedes conservar `APP_NAME`, `QUERY_COST`, `RECHARGE_MIN_AMOUNT` y
`DOGON_ADMIN_WHATSAPP` de tu configuración actual si los necesitas.

## 4. Datos de prueba

Un servicio Free no convierte las operaciones de la aplicación en simulaciones.
Las altas, los reportes y las recargas aprobadas escriben en el Supabase configurado.
Usa un proyecto Supabase de pruebas separado y ejecuta allí `schema.sql` una vez.
Sigue `RECONSTRUIR_BASE_DATOS.md` para crear una cuenta y asignarle administración.
El proyecto nuevo no recupera los datos de tu base actual.

No uses `tests/preview_ui.py` para este despliegue: es una herramienta local con
datos ficticios y acceso de sesión simplificado para revisar el diseño.
El arranque en Render es `app:app`, sin el depurador de Flask.

Antes de abrir el servicio a usuarios reales, deben revisarse los permisos
de administración y los flujos de pago. Esta configuración prepara el alojamiento
de pruebas; no declara la aplicación lista para producción.

## 5. Desplegar y verificar

Pulsa **Deploy Web Service**. Al terminar, comprueba `/health` en la URL
`https://NOMBRE.onrender.com` y después prueba registro, acceso y consulta
usando únicamente datos de prueba.

El plan Free puede suspender el servicio tras 15 minutos sin tráfico; el primer
acceso después puede tardar aproximadamente un minuto.

## Alternativa con Blueprint

Con el repositorio ya conectado, **New > Blueprint** puede importar `render.yaml`.
Render genera `SECRET_KEY` y pide los valores de Supabase.
No incluyas claves reales dentro de `render.yaml`.

Fuentes: [Flask en Render](https://render.com/docs/deploy-flask),
[Python](https://render.com/docs/python-version),
[plan Free](https://render.com/docs/free),
[Blueprints](https://render.com/docs/blueprint-spec).
