from base64 import b64encode
from hmac import compare_digest
import re
from time import time
from urllib.parse import quote, urlencode
from uuid import uuid4

from flask import Blueprint, current_app, redirect, render_template, request, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from services.attachments import read_document
from services.notifications import (
    PQRSF_RECIPIENT, pqrsf_email_configured, pqrsf_email_content, send_pqrsf_email,
)


pqrsf = Blueprint("pqrsf", __name__)
CATEGORIES = {
    "peticion": ("Petición", "Solicitar información o una gestión.", "chat-square-text"),
    "queja": ("Queja", "Informar una inconformidad con la atención.", "chat-square-exclamation"),
    "reclamo": ("Reclamo", "Pedir una solución por un problema con el servicio.", "exclamation-circle"),
    "sugerencia": ("Sugerencia", "Proponer una mejora.", "lightbulb"),
    "felicitacion": ("Felicitación", "Reconocer una buena experiencia.", "heart"),
}
FIELD_LIMITS = {"name": 120, "email": 254, "phone": 25, "subject": 120, "description": 4000, "category": 16}
MAX_FORM_AGE = 30 * 60


def read_attachment(upload):
    document = read_document(upload)
    if document is None:
        return None
    data, extension = document
    return {"name": f"soporte-pqrsf.{extension}", "content": b64encode(data).decode("ascii")}


def validate(fields, consent):
    errors = {}
    if fields["category"] not in CATEGORIES:
        errors["category"] = "Selecciona el tipo de solicitud."
    if not 2 <= len(fields["name"]) <= 120 or not fields["name"].isprintable():
        errors["name"] = "Ingresa un nombre o razón social de 2 a 120 caracteres."
    email = fields["email"]
    if len(email) > 254 or not re.fullmatch(r"[^\s@<>,;\x00]+@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9-]{2,63}", email, re.I):
        errors["email"] = "Ingresa un correo electrónico válido."
    phone = fields["phone"]
    if phone and (
        len(phone) > 25 or not re.fullmatch(r"\+?[0-9() .-]+", phone)
        or not 7 <= sum(char.isdigit() for char in phone) <= 15
    ):
        errors["phone"] = "Ingresa un teléfono válido con 7 a 15 dígitos."
    if not 3 <= len(fields["subject"]) <= 120 or not fields["subject"].isprintable():
        errors["subject"] = "Escribe un asunto de 3 a 120 caracteres."
    if not 10 <= len(fields["description"]) <= 4000 or "\x00" in fields["description"]:
        errors["description"] = "Describe tu solicitud en 10 a 4.000 caracteres."
    if not consent:
        errors["consent"] = "Autoriza el uso de tus datos para que podamos responderte."
    return errors


def render_email_draft(reference, category, fields):
    subject, body = pqrsf_email_content(reference, category, fields)
    query = urlencode({"subject": subject, "body": body.replace("\n", "\r\n")}, quote_via=quote)
    # Keep long or heavily encoded drafts available as text for mail clients with short URI limits.
    includes_body = len(query) <= 1800
    if not includes_body:
        query = urlencode({"subject": subject}, quote_via=quote)
    return render_template(
        "pqrsf.html", draft_body=body, draft_subject=subject,
        draft_url=f"mailto:{PQRSF_RECIPIENT}?{query}",
        draft_recipient=PQRSF_RECIPIENT, draft_includes_body=includes_body,
    )


@pqrsf.after_request
def protect_pqrsf(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' https://cdn.jsdelivr.net; font-src 'self' https://cdn.jsdelivr.net; "
        "connect-src 'self' https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css.map "
        "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js.map; "
        "img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    return response


@pqrsf.errorhandler(413)
def oversized_request(_error):
    return redirect(url_for(".form", adjunto="grande"), code=303)


@pqrsf.route("/pqrsf", methods=["GET", "POST"])
def form():
    signer = None
    browser_id = None
    if current_app.secret_key not in (None, "", "dev-secret-change-me"):
        signer = URLSafeTimedSerializer(current_app.secret_key, salt="pqrsf-v1")
        browser_id = session.get("pqrsf_browser")
        if browser_id is None:
            browser_id = session["pqrsf_browser"] = uuid4().hex

    email_configured = signer is not None and pqrsf_email_configured()

    def new_token():
        return signer.dumps([browser_id, str(uuid4())]) if signer else ""

    if request.method == "GET":
        receipt = session.pop("pqrsf_receipt", None) if signer else None
        message = None
        if request.args.get("adjunto") == "grande":
            message = "El adjunto debe pesar máximo 5 MB."
        elif not email_configured:
            message = "Puedes preparar tu solicitud y enviarla desde tu correo."
        return render_template(
            "pqrsf.html", categories=CATEGORIES, fields={}, errors={},
            token=new_token(), receipt=receipt, message=message,
            email_configured=email_configured, contact_email=PQRSF_RECIPIENT if not email_configured else None,
        )

    fields = {field: request.form.get(field, "").strip()[:limit + 1]
              for field, limit in FIELD_LIMITS.items()}
    consent = request.form.get("consent") == "yes"
    token = request.form.get("token", "")
    manual_delivery = not email_configured or request.form.get("delivery") == "manual"
    errors = {}
    upload = request.files.get("attachment")

    def show_error(message, status=400):
        return render_template(
            "pqrsf.html", categories=CATEGORIES, fields=fields, errors=errors,
            token=token, consent=consent, message=message, had_attachment=bool(upload),
            email_configured=email_configured, contact_email=PQRSF_RECIPIENT if status == 503 else None,
            manual_delivery=manual_delivery, offer_manual_delivery=status == 503 and email_configured,
        ), status

    if signer:
        try:
            token_browser, reference = signer.loads(token, max_age=MAX_FORM_AGE)
            if not compare_digest(browser_id, token_browser):
                raise BadData("Different browser")
        except BadData:
            token = new_token()
            return show_error("El formulario venció. Revisa tus datos y vuelve a enviarlo.")
    else:
        # Preparing text for the visitor's mail app has no delivery or session side effects.
        reference = str(uuid4())

    if request.form.get("website"):
        return show_error("No pudimos procesar el formulario.")

    now = time()
    sent = session.get("pqrsf_sent", {}) if signer else {}
    recent = {key: stamp for key, stamp in sent.items() if now - stamp < MAX_FORM_AGE}
    if reference in recent and not consent:
        errors = validate(fields, consent)
        return show_error("Revisa los campos señalados antes de continuar.")

    if reference not in recent:
        if not manual_delivery and sum(now - stamp < 600 for stamp in recent.values()) >= 3:
            return show_error("Has enviado varias solicitudes. Espera unos minutos e inténtalo de nuevo.", 429)
        errors = validate(fields, consent)
        if manual_delivery:
            if errors:
                return show_error("Revisa los campos señalados para preparar tu correo.")
            return render_email_draft(reference, CATEGORIES[fields["category"]][0], fields)
        try:
            attachment = read_attachment(upload)
        except ValueError as error:
            errors["attachment"] = str(error)
        if errors:
            return show_error("Revisa los campos señalados para enviar tu solicitud.")
        if not send_pqrsf_email(reference, CATEGORIES[fields["category"]][0], fields, attachment):
            return show_error("No pudimos confirmar el envío. Conservamos tus respuestas en el formulario para que puedas reintentar.", 503)
        recent[reference] = now
        session["pqrsf_sent"] = recent

    session["pqrsf_receipt"] = reference
    return redirect(url_for(".form"), code=303)
