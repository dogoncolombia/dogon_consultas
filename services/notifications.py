import re

import httpx
from flask import current_app


PQRSF_RECIPIENT = "dogonpqrsf@gmail.com"


def pqrsf_email_configured():
    return bool(current_app.config["BREVO_API_KEY"] and current_app.config["PQRSF_SENDER_EMAIL"])


def pqrsf_email_content(reference, category, fields):
    subject = f"[Dogon PQRSF] {category} · {fields['subject']}"
    body = (
        f"Referencia: {reference}\n"
        f"Tipo: {category}\n"
        f"Nombre o razón social: {fields['name']}\n"
        f"Correo: {fields['email']}\n"
        f"Teléfono: {fields['phone'] or 'No indicado'}\n"
        f"Asunto: {fields['subject']}\n\n"
        f"Descripción\n{fields['description']}"
    )
    return subject, body


def send_pqrsf_email(reference, category, fields, attachment=None):
    api_key = current_app.config["BREVO_API_KEY"]
    sender = current_app.config["PQRSF_SENDER_EMAIL"]
    if not api_key or not sender:
        current_app.logger.warning("Faltan BREVO_API_KEY o PQRSF_SENDER_EMAIL para enviar PQRSF.")
        return False

    subject, body = pqrsf_email_content(reference, category, fields)
    message = {
        "sender": {"name": "Dogon PQRSF", "email": sender},
        "to": [{"email": PQRSF_RECIPIENT}],
        "replyTo": {"email": fields["email"]},
        "headers": {"idempotencyKey": reference},
        "subject": subject,
        "textContent": body,
    }
    if attachment:
        message["attachment"] = [attachment]

    try:
        response = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": api_key, "Accept": "application/json"},
            json=message,
            timeout=8.0,
        )
        data = response.json()
        if isinstance(data, dict):
            if response.status_code == 201 and data.get("messageId"):
                return True
            if response.status_code in (400, 409) and data.get("code") == "duplicate_parameter":
                return True
        current_app.logger.warning("Brevo no confirmó el envío de PQRSF (HTTP %s).", response.status_code)
    except (httpx.HTTPError, ValueError) as error:
        current_app.logger.warning("No se pudo confirmar el envío de PQRSF (%s).", type(error).__name__)
    return False


def send_free_report_receipt(phone: str, reference: str) -> str:
    return send_whatsapp_template(
        phone,
        current_app.config["WHATSAPP_FREE_REPORT_TEMPLATE"],
        {"type": "body", "parameters": [{"type": "text", "text": reference}]},
        "acuse de consulta gratuita",
    )


def dogon_admin_whatsapp_number() -> str | None:
    phone = re.sub(r"[^0-9]", "", current_app.config["DOGON_ADMIN_WHATSAPP"])
    return phone if re.fullmatch(r"[1-9][0-9]{7,14}", phone) else None


def send_free_report_admin_notice(reference: str) -> str:
    phone = dogon_admin_whatsapp_number()
    if not phone:
        return "sin_configurar"
    # The approved template supplies the fixed HTTPS URL. Meta appends this case ID.
    return send_whatsapp_template(
        phone,
        current_app.config["WHATSAPP_FREE_REPORT_ADMIN_TEMPLATE"],
        {
            "type": "button", "sub_type": "url", "index": "0",
            "parameters": [{"type": "text", "text": reference}],
        },
        "aviso administrativo de consulta gratuita",
    )


def send_whatsapp_template(phone: str, template: str, component: dict, notice: str) -> str:
    config = current_app.config
    token = config["WHATSAPP_ACCESS_TOKEN"]
    number_id = config["WHATSAPP_PHONE_NUMBER_ID"]
    version = config["WHATSAPP_GRAPH_VERSION"]
    if not token or not template or not re.fullmatch(r"[0-9]+", number_id):
        return "sin_configurar"
    if not re.fullmatch(r"v[0-9]+\.[0-9]+", version):
        return "sin_configurar"

    try:
        response = httpx.post(
            f"https://graph.facebook.com/{version}/{number_id}/messages",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "messaging_product": "whatsapp",
                "to": phone,
                "type": "template",
                "template": {
                    "name": template,
                    "language": {"code": config["WHATSAPP_TEMPLATE_LANGUAGE"]},
                    "components": [component],
                },
            },
            timeout=5.0,
        )
        if response.is_client_error:
            current_app.logger.warning("Meta rechazó el %s (HTTP %s).", notice, response.status_code)
            return "fallido"
        if response.is_success:
            body = response.json()
            if isinstance(body, dict) and body.get("messages"):
                return "aceptado"
    except (httpx.HTTPError, ValueError):
        pass

    current_app.logger.warning("No se pudo confirmar el %s con Meta.", notice)
    return "sin_confirmar"


def send_negative_report_notification(phone: str, message: str) -> dict:
    return {
        "enabled": False,
        "message": "Integración Twilio pendiente. Notificación simulada.",
        "phone": phone,
        "content": message,
    }
