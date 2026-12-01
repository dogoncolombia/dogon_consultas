from datetime import datetime, timedelta, timezone
from hmac import compare_digest
from io import BytesIO
import re
from urllib.parse import urlencode
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from flask import (
    Blueprint, Response, abort, current_app, flash, redirect, render_template,
    request, session, url_for,
)
from itsdangerous import BadData, URLSafeTimedSerializer
from PIL import Image, ImageOps
from postgrest.exceptions import APIError

from services.notifications import dogon_admin_whatsapp_number, send_free_report_admin_notice, send_free_report_receipt


TABLE = "free_report_requests"
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_STORED_PHOTO_BYTES = 2 * 1024 * 1024
FIELD_LIMITS = {"full_name": 120, "document_number": 20, "phone": 25, "email": 254}
RESULTS = {
    "reportada": "Tiene reportes",
    "sin_reportes": "Sin reportes",
    "identidad_no_verificada": "Identidad sin verificar",
}
RECEIPT_STATES = {
    "aceptado": "Aceptado por WhatsApp",
    "sin_configurar": "Sin confirmación automática",
    "fallido": "Rechazado por WhatsApp",
    "sin_confirmar": "Sin confirmación de envío",
}


def photo_as_jpeg(upload, side):
    if not upload or not upload.filename:
        raise ValueError(f"Adjunta la foto del {side} de la cédula.")
    data = upload.stream.read(MAX_PHOTO_BYTES + 1)
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError(f"La foto del {side} supera los 5 MB.")
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 30_000_000 or getattr(image, "is_animated", False):
                raise ValueError
            normalized = ImageOps.exif_transpose(image)
            normalized.thumbnail((2200, 2200))
            # Re-encode pixels so the original metadata and file content are discarded.
            rgb = normalized.convert("RGB")
            rgb.info.clear()
            output = BytesIO()
            rgb.save(output, format="JPEG", quality=88)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValueError(f"La foto del {side} debe ser una imagen JPG, PNG o WebP legible.") from None
    if output.tell() > MAX_STORED_PHOTO_BYTES:
        raise ValueError(f"La foto del {side} es demasiado grande. Adjunta una imagen más liviana.")
    return output.getvalue()


def create_free_reports_blueprint(get_db, get_user, admin_required):
    bp = Blueprint("free_reports", __name__)

    @bp.before_request
    def require_session_secret():
        if current_app.secret_key in (None, "", "dev-secret-change-me"):
            abort(503)

    @bp.after_request
    def protect_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
            "style-src 'self' https://cdn.jsdelivr.net; font-src 'self' https://cdn.jsdelivr.net; "
            "img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @bp.errorhandler(413)
    def oversized_request(_error):
        flash("Adjunta dos fotos de hasta 5 MB cada una.", "warning")
        return redirect(url_for(".request_form"), code=303)

    def manual_whatsapp_url(reference):
        phone = dogon_admin_whatsapp_number()
        if not phone:
            return None
        message = f"Hola, envié una solicitud gratuita en Dogon.\nFolio: {reference}"
        public_url = current_app.config["DOGON_PUBLIC_URL"].rstrip("/")
        if re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?", public_url):
            case_path = url_for(".review_case", case_id=reference)
            message += f"\nRevisar solicitud: {public_url}{case_path}"
        return f"https://wa.me/{phone}?{urlencode({'text': message})}"

    @bp.get("/reportados/gratis/comprobante")
    def request_receipt():
        browser_id = session.get("free_reports_browser")
        if not browser_id:
            flash("No encontramos un comprobante en este navegador.", "info")
            return redirect(url_for(".request_form"))

        folio = request.args.get("folio", type=UUID)
        if folio is None and "folio" in request.args:
            abort(404)
        try:
            query = get_db().table(TABLE).select("id").eq("browser_id", browser_id)
            if folio is not None:
                query = query.eq("id", str(folio))
            rows = query.order("created_at", desc=True).limit(1).execute().data or []
        except Exception:
            current_app.logger.warning("No se pudo cargar el comprobante de consulta gratuita.")
            abort(503)
        if not rows:
            if folio is not None:
                abort(404)
            flash("No encontramos un comprobante en este navegador.", "info")
            return redirect(url_for(".request_form"))

        reference = rows[0]["id"]
        return render_template(
            "free_report_lookup.html", receipt=reference,
            whatsapp_notice_url=manual_whatsapp_url(reference),
        )

    @bp.route("/reportados/gratis", methods=["GET", "POST"])
    def request_form():
        browser_id = session.get("free_reports_browser")
        if browser_id is None:
            browser_id = session["free_reports_browser"] = str(uuid4())
        signer = URLSafeTimedSerializer(current_app.secret_key, salt="free-report-request")
        if request.method == "GET":
            return render_template(
                "free_report_lookup.html", fields={},
                token=signer.dumps([browser_id, str(uuid4())]),
            )

        token = request.form.get("token", "")
        fields = {key: request.form.get(key, "").strip()[:limit + 1]
                  for key, limit in FIELD_LIMITS.items()}

        def form_error(message, status=400, *, reattach_photos=True):
            return render_template(
                "free_report_lookup.html", fields=fields, token=token,
                consent=request.form.get("consent") == "yes", error=message,
                reattach_photos=reattach_photos,
            ), status

        try:
            token_browser, reference = signer.loads(token, max_age=4 * 60 * 60)
            if not compare_digest(browser_id, token_browser):
                abort(400)
        except BadData:
            flash("Vuelve a abrir el formulario y adjunta las fotos para enviar la solicitud.", "warning")
            return redirect(url_for(".request_form"), code=303)

        name = fields["full_name"]
        document = fields["document_number"]
        phone = re.fullmatch(r"(?:\+?57)?(3[0-9]{9})", re.sub(r"[ .()-]", "", fields["phone"]))
        email = fields["email"]
        if not 2 <= len(name) <= 120 or not any(char.isalpha() for char in name) or not name.isprintable():
            return form_error("Ingresa tu nombre completo.")
        if not re.fullmatch(r"[0-9]{5,20}", document):
            return form_error("Ingresa el número de cédula con 5 a 20 dígitos.")
        if not phone or len(fields["phone"]) > 25:
            return form_error("Ingresa un número celular de Colombia válido para WhatsApp.")
        if len(email) > 254 or not re.fullmatch(r"[^@\s\x00]+@[^@\s\x00]+\.[^@\s\x00]+", email):
            return form_error("Ingresa un correo electrónico válido.")
        if request.form.get("consent") != "yes":
            return form_error("Acepta la autorización para enviar la solicitud.")

        try:
            front = photo_as_jpeg(request.files.get("front"), "frente")
            back = photo_as_jpeg(request.files.get("back"), "reverso")
        except ValueError as error:
            return form_error(str(error))
        if front == back:
            return form_error("Adjunta una foto diferente para cada cara de la cédula.")

        phone_number = f"57{phone.group(1)}"
        try:
            db = get_db()
            saved = db.rpc("submit_free_report_request", {
                "p_id": reference,
                "p_browser_id": browser_id,
                "p_full_name": name,
                "p_document_number": document,
                "p_phone": phone_number,
                "p_email": email,
                "p_photo_front": front.hex(),
                "p_photo_back": back.hex(),
            }).execute().data
        except APIError as error:
            if error.code in {"PGRST202", "PGRST205", "42P01", "42883"}:
                current_app.logger.error(
                    "Falta la migración de consultas gratuitas en Supabase. "
                    "Ejecuta migrar_consultas_gratuitas.sql en el proyecto de SUPABASE_URL."
                )
                return form_error("El servicio de solicitudes no está disponible en este momento.", 503)
            code = error.code if re.fullmatch(r"[A-Z0-9]{5,8}", error.code or "") else "desconocido"
            current_app.logger.warning("Supabase no pudo guardar la solicitud (código %s).", code)
            return form_error("No pudimos confirmar la solicitud. Intenta enviarla de nuevo.", 503)
        except Exception as error:
            current_app.logger.warning("No se pudo guardar la solicitud (%s).", type(error).__name__)
            return form_error("No pudimos confirmar la solicitud. Intenta enviarla de nuevo.", 503)
        if saved == "limited":
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
            try:
                existing = (
                    db.table(TABLE).select("id").eq("browser_id", browser_id)
                    .eq("document_number", document).eq("phone", phone_number)
                    .gte("created_at", since).order("created_at", desc=True).limit(1).execute().data
                )
            except Exception:
                current_app.logger.warning("No se pudo recuperar el comprobante de la consulta anterior.")
                existing = []
            if existing:
                return redirect(url_for(".request_receipt", folio=existing[0]["id"]), code=303)
            return form_error(
                "Se alcanzó el límite de envíos en 24 horas. Intenta más tarde.",
                429, reattach_photos=False,
            )
        if saved not in ("created", "duplicate"):
            return form_error("No pudimos confirmar la solicitud. Intenta enviarla de nuevo.", 503)

        if saved == "created":
            admin_notice_status = send_free_report_admin_notice(reference)
            if admin_notice_status == "sin_configurar":
                current_app.logger.info("El aviso administrativo de consultas gratuitas no está configurado.")
            receipt_status = send_free_report_receipt(phone_number, reference)
            try:
                (db.table(TABLE).update({"receipt_status": receipt_status}, returning="minimal")
                 .eq("id", reference).execute())
            except Exception:
                current_app.logger.warning("No se pudo guardar el estado del aviso de consulta.")
        return redirect(url_for(".request_receipt", folio=reference), code=303)

    def check_active_admin():
        try:
            user = get_user(session["user_id"])
        except Exception:
            abort(503)
        if not user or user.get("rol") != "admin" or not user.get("activo") or user.get("estado_cuenta") != "activo":
            abort(403)

    @bp.get("/admin/consultas-gratis")
    @admin_required
    def review_queue():
        check_active_admin()
        reviewed = request.args.get("estado") == "revisadas"
        folio = request.args.get("folio", "").strip()
        if folio:
            try:
                case_id = UUID(folio)
            except ValueError:
                flash("Ingresa el folio completo que aparece en la solicitud.", "warning")
            else:
                return redirect(url_for(".review_case", case_id=case_id))

        page = max(1, min(request.args.get("pagina", 1, type=int), 100_000))
        start = (page - 1) * 20
        try:
            query = get_db().table(TABLE).select("id,full_name,created_at,reviewed_at,result,receipt_status")
            if reviewed:
                query = query.not_.is_("reviewed_at", "null").order("reviewed_at", desc=True)
            else:
                query = query.is_("reviewed_at", "null").order("created_at")
            rows = query.order("id").range(start, start + 20).execute().data
        except Exception:
            current_app.logger.warning("No se pudo cargar la bandeja de consultas gratuitas.")
            abort(503)
        return render_template(
            "admin_free_report_requests.html", rows=rows[:20], reviewed=reviewed,
            page=page, has_next=len(rows) > 20, results=RESULTS, receipt_states=RECEIPT_STATES,
        )

    @bp.route("/admin/consultas-gratis/<uuid:case_id>", methods=["GET", "POST"])
    def review_case(case_id):
        if not session.get("user_id"):
            return redirect(url_for("login", solicitud_gratis=case_id))
        check_active_admin()
        reference = str(case_id)
        if request.method == "POST":
            token = session.get("free_reports_review_token", "")
            if not token or not compare_digest(token.encode(), request.form.get("token", "").encode()):
                abort(400)
            result = request.form.get("result")
            if result not in RESULTS:
                flash("Selecciona el resultado de la revisión.", "warning")
            else:
                try:
                    updated = (get_db().table(TABLE).update({
                        "result": result, "reviewed_at": datetime.now(timezone.utc).isoformat(),
                        "reviewed_by": session["user_id"], "photo_front": None, "photo_back": None,
                    }).eq("id", reference).is_("reviewed_at", "null").execute().data)
                except Exception:
                    current_app.logger.warning("No se pudo cerrar la consulta gratuita.")
                    abort(503)
                if updated:
                    flash("Revisión guardada.", "success")
                else:
                    flash("Esta solicitud ya fue revisada.", "info")
            return redirect(url_for(".review_case", case_id=case_id), code=303)

        try:
            rows = (get_db().table(TABLE).select(
                "id,full_name,document_number,phone,email,created_at,reviewed_at,result,receipt_status"
            ).eq("id", reference).limit(1).execute().data)
        except Exception:
            current_app.logger.warning("No se pudo cargar la solicitud de consulta gratuita.")
            abort(503)
        if not rows:
            abort(404)
        row = rows[0]
        message = urlencode({"text": f"Hola, te escribimos de Dogon sobre tu solicitud {reference}."})
        whatsapp_url = f"https://wa.me/{row['phone']}?{message}"
        if "free_reports_review_token" not in session:
            session["free_reports_review_token"] = uuid4().hex
        return render_template(
            "admin_free_report_request.html", row=row, whatsapp_url=whatsapp_url,
            token=session["free_reports_review_token"], results=RESULTS, receipt_states=RECEIPT_STATES,
        )

    @bp.get("/admin/consultas-gratis/<uuid:case_id>/foto/<side>")
    @admin_required
    def photo(case_id, side):
        check_active_admin()
        if side not in ("front", "back"):
            abort(404)
        field = f"photo_{side}"
        try:
            rows = (get_db().table(TABLE).select(field)
                    .eq("id", str(case_id)).limit(1).execute().data)
        except Exception:
            current_app.logger.warning("No se pudo cargar la foto de la solicitud.")
            abort(503)
        if not rows or not rows[0][field]:
            abort(404)
        return Response(bytes.fromhex(rows[0][field][2:]), mimetype="image/jpeg")

    @bp.app_template_filter("report_time")
    def report_time(value, hours=0):
        local = (datetime.fromisoformat(value) + timedelta(hours=hours)).astimezone(ZoneInfo("America/Bogota"))
        return local.strftime("%d/%m/%Y, %H:%M")

    @bp.app_template_test("report_overdue")
    def report_overdue(value):
        return datetime.fromisoformat(value) + timedelta(hours=24) <= datetime.now(timezone.utc)

    return bp
