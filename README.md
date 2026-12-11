# ConsultaPlus - Flask + Supabase

Aplicación web moderna para una plataforma de consultas con autenticación, saldo, historial de consumos y reportes negativos.

## Incluye
- Landing pública moderna
- Registro e inicio de sesión
- Dashboard privado
- Perfil básico
- Saldo y movimientos
- Recargas con revisión administrativa
- Módulo de consultas con descuento automático de saldo
- Módulo de reportes negativos
- Estructura escalable para integrar APIs después

## Estructura
```
consulta_app/
├── app.py
├── config.py
├── requirements.txt
├── schema.sql
├── .env.example
├── services/
│   ├── notifications.py
│   ├── payments.py
│   └── supabase_client.py
├── static/
│   ├── css/app.css
│   └── js/app.js
└── templates/
    ├── base.html
    ├── index.html
    ├── dashboard.html
    ├── profile.html
    ├── wallet.html
    ├── queries.html
    ├── negative_reports.html
    └── auth/
        ├── login.html
        └── register.html
```

## Instalación
Para reconstruir una base perdida, consulta primero
[RECONSTRUIR_BASE_DATOS.md](RECONSTRUIR_BASE_DATOS.md). El `schema.sql` actualizado
crea las tablas de Dogon, incluidas las solicitudes gratuitas, sin insertar datos demo. El backend
requiere `SUPABASE_KEY` con la clave `service_role`; una clave pública no tendrá
acceso a estas tablas. Los registros perdidos requieren un respaldo para recuperarse.

1. Crea un entorno virtual.
2. Instala dependencias:
   ```bash
   pip install -r requirements.txt
   ```
3. Configura `.env` siguiendo `RECONSTRUIR_BASE_DATOS.md` (URL, clave de servidor y secreto de sesión).
4. Ejecuta `schema.sql` en Supabase.
5. Inicia la aplicación:
   ```bash
   python app.py
   ```
6. Abre `http://127.0.0.1:5000`

## Flujo recomendado
- Registra un usuario
- Activa tu cuenta administradora siguiendo `RECONSTRUIR_BASE_DATOS.md`
- Confirma y aprueba una recarga real
- Ingresa al dashboard
- Ejecuta consultas por documento o nombre
- Registra reportes negativos

## Integraciones futuras
### Wompi
La ruta `/saldo/wompi-checkout` y `/webhooks/wompi` ya están preparadas como stub.

### Twilio
Las alertas de reportes negativos por Twilio siguen pendientes de integración.

## Consultas gratuitas

El acceso **Consultar gratis** de la portada recibe solicitudes sin cuenta ni saldo.
El administrador encuentra los casos en **Solicitudes gratuitas** (`/admin/consultas-gratis`).
El botón **Avisar por WhatsApp** prepara un mensaje con el folio para que el solicitante
lo envíe a Dogon. El administrador puede abrir la ficha por folio. La bandeja muestra
el vencimiento de 24 horas en horario de Colombia. Tras revisar ambas caras
de la cédula, el administrador registra el resultado y puede abrir WhatsApp para responder
manualmente. Al guardar la revisión, se retiran las imágenes del expediente.

La [configuración en Render](DESPLEGAR_RENDER.md#consultas-gratuitas-y-whatsapp)
incluye el envío manual y las opciones de notificación automática.

## Documentos legales y privacidad

El pie de página reúne los documentos del directorio `legal` registrados en la
app y los canales de atención. Los enlaces a los PDF abren la vista previa del navegador.
La página `/privacidad` conserva el acceso al manual y a los canales de atención
para titulares. Para publicar la política definitiva, incorpora el PDF aprobado
como `legal/politica-tratamiento-datos.pdf` y despliega la app. La página de privacidad
y su descarga darán prioridad a ese archivo.

## Mejoras sugeridas
- Migrar autenticación a Supabase Auth
- Agregar CSRF con Flask-WTF
- Crear RPC transaccional en Supabase para descontar saldo sin riesgo de concurrencia
- Añadir roles (admin, operador, supervisor)
- Registrar resultados completos de consultas en una tabla dedicada
