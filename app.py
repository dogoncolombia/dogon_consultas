from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import wraps
from hmac import compare_digest
from io import BytesIO
from pathlib import Path
import unicodedata
import uuid
import os
import re
from urllib.parse import quote_plus
import click
from dotenv import load_dotenv
from postgrest.exceptions import APIError
from supabase import create_client, Client
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from flask import jsonify, request

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
from services.admin_accounts import can_manage_recharges, create_admin_account
from services.attachments import read_document
from services.free_report_requests import create_free_reports_blueprint
from services.notifications import PQRSF_RECIPIENT
from services.payments import create_wompi_checkout, process_wompi_webhook
from services.pqrsf import pqrsf
from services.supabase_client import get_supabase

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")  # o SUPABASE_SERVICE_ROLE_KEY si la tienes

if not SUPABASE_URL or not SUPABASE_KEY:
    raise ValueError("Faltan SUPABASE_URL o SUPABASE_KEY en el .env")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

QUERY_FILTER_MESSAGES = {
    "identifier": "Ingresa la cédula completa o el número de teléfono.",
    "name_only": "Por seguridad y exactitud, se debe ingresar mínimo la cédula.",
    "document": "Ingresa la cédula completa, usando solo números.",
    "phone": "Ingresa un número de teléfono válido.",
}


def report_phone_key(phone: str) -> str:
    digits = re.sub(r"[^0-9]", "", phone)
    if len(digits) == 12 and digits.startswith("57"):
        return digits[2:]
    if len(digits) == 14 and digits.startswith("0057"):
        return digits[4:]
    return digits


def report_name_key(name: str) -> str:
    normalized = unicodedata.normalize("NFD", name.casefold())
    without_accents = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(without_accents.split())


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    legal_documents = Path(app.root_path) / "legal"
    app.config["PRIVACY_POLICY_PDF"] = legal_documents / "politica-tratamiento-datos.pdf"
    app.config["PROVISIONAL_PRIVACY_PDF"] = legal_documents / "manual-interno-tratamiento-datos-v1.0.pdf"
    public_legal_documents = {
        "manual-tratamiento-datos": {
            "title": "Manual de tratamiento de datos personales",
            "filename": "manual-interno-tratamiento-datos-v1.0.pdf",
        },
        "guia-consumidor": {
            "title": "Guía para el consumidor",
            "filename": "guia-consumidor-dogon.pdf",
        },
        "manual-comerciante": {
            "title": "Manual del comerciante reportante",
            "filename": "manual-comerciante-reportante-dogon.pdf",
        },
        "procedimiento-pqr": {
            "title": "Procedimiento de atención de PQR",
            "filename": "procedimiento-pqr-dogon.pdf",
        },
    }
    app.register_blueprint(pqrsf)

    @app.cli.command("crear-admin")
    @click.option("--correo", prompt="Correo del administrador")
    @click.option("--nombre", default="Administrador Dogon", show_default=True)
    def create_admin_command(correo, nombre):
        """Crear una cuenta administradora activa en la base de Dogon."""
        password = click.prompt("Contraseña", hide_input=True, confirmation_prompt=True)
        try:
            create_admin_account(get_supabase(), correo, nombre, password)
        except ValueError as error:
            raise click.ClickException(str(error)) from None
        except Exception:
            raise click.ClickException("No se pudo confirmar la creación en Supabase.") from None
        click.echo("Cuenta administradora creada.")

    @app.template_filter("money")
    def money_format(value):
        try:
            return "{:,.2f}".format(float(value or 0))
        except Exception:
            return "0.00"

    def now_iso() -> str:
        return datetime.utcnow().isoformat()

    def to_decimal(value, default="0") -> Decimal:
        try:
            return Decimal(str(value if value is not None else default))
        except (InvalidOperation, TypeError, ValueError):
            return Decimal(default)

    def get_user_by_id(user_id: str):
        sb = get_supabase()
        resp = (
            sb.table("users")
            .select("*")
            .eq("id", user_id)
            .limit(1)
            .execute()
        )
        return resp.data[0] if resp.data else None

    def get_user_by_email(email: str):
        sb = get_supabase()
        resp = (
            sb.table("users")
            .select("*")
            .eq("email", email.lower().strip())
            .limit(1)
            .execute()
        )
        return resp.data[0] if resp.data else None

    def login_required(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if not session.get("user_id"):
                flash("Debes iniciar sesión para continuar.", "warning")
                return redirect(url_for("login"))
            return view_func(*args, **kwargs)
        return wrapped

    def record_transaction(
        user_id: str,
        kind: str,
        amount: Decimal,
        description: str,
        reference: str | None = None
    ):
        sb = get_supabase()
        sb.table("balance_transactions").insert({
            "user_id": user_id,
            "transaction_type": kind,
            "amount": float(amount),
            "description": description,
            "reference": reference,
            "created_at": now_iso(),
        }).execute()

    def update_user_balance(user_id: str, new_balance: Decimal):
        sb = get_supabase()

        valor_entero = int(new_balance)

        sb.table("users").update({
            "balance": valor_entero,
            "saldo": valor_entero,
            "updated_at": now_iso(),
        }).eq("id", user_id).execute()

    @app.route("/api/reportes-mapa")
    def reportes_mapa():
        if not session.get("user_id"):
            response = jsonify({
                "locked": True,
                "message": "Debes iniciar sesión o registrarte para ver los datos."
            })
            response.status_code = 401
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            return response

        sb = get_supabase()

        limite_panel = request.args.get("limit", 8)

        try:
            limite_panel = int(limite_panel)
        except:
            limite_panel = 8

        if limite_panel <= 0:
            limite_panel = 8

        if limite_panel > 30:
            limite_panel = 30

        # ==========================
        # RANGO DEL DÍA ACTUAL COLOMBIA
        # ==========================
        zona_colombia = ZoneInfo("America/Bogota")
        ahora_colombia = datetime.now(zona_colombia)

        inicio_dia_colombia = ahora_colombia.replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0
        )

        fin_dia_colombia = inicio_dia_colombia + timedelta(days=1)

        inicio_utc = inicio_dia_colombia.astimezone(timezone.utc)
        fin_utc = fin_dia_colombia.astimezone(timezone.utc)

        inicio_utc_str = inicio_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        fin_utc_str = fin_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        # ==========================
        # 1) TODOS LOS REPORTADOS ACTIVOS
        # Para el mapa y total general
        # ==========================
        resp_todos = sb.table("negative_reports") \
            .select("id, city, department, lat, lng, status, created_at") \
            .eq("status", "activo") \
            .execute()

        todos_rows = resp_todos.data or []

        # ==========================
        # 2) SOLO REPORTES DE HOY
        # Para la tabla derecha de recientes
        # ==========================
        resp_hoy = sb.table("negative_reports") \
            .select("id, city, department, lat, lng, status, created_at") \
            .eq("status", "activo") \
            .gte("created_at", inicio_utc_str) \
            .lt("created_at", fin_utc_str) \
            .order("created_at", desc=True) \
            .execute()

        hoy_rows = resp_hoy.data or []

        def parse_fecha(fecha):
            if not fecha:
                return None

            try:
                return datetime.fromisoformat(str(fecha).replace("Z", "+00:00"))
            except:
                return None

        def limpiar_fila(r):
            city = (r.get("city") or "").strip()
            department = (r.get("department") or "").strip()
            lat = r.get("lat")
            lng = r.get("lng")

            if not city or not department or lat is None or lng is None:
                return None

            try:
                lat_float = float(lat)
                lng_float = float(lng)
            except:
                return None

            return {
                "id": r.get("id"),
                "city": city,
                "department": department,
                "lat": lat_float,
                "lng": lng_float,
                "created_at": r.get("created_at")
            }

        todos_limpios = []
        hoy_limpios = []

        for r in todos_rows:
            fila = limpiar_fila(r)

            if fila:
                todos_limpios.append(fila)

        for r in hoy_rows:
            fila = limpiar_fila(r)

            if fila:
                hoy_limpios.append(fila)

        # ==========================
        # AGRUPAR TODOS POR CIUDAD
        # Esto alimenta el mapa
        # ==========================
        conteo_ciudades = {}
        conteo_departamentos = {}

        for r in todos_limpios:
            city = r["city"]
            department = r["department"]
            lat = r["lat"]
            lng = r["lng"]
            created_at = r["created_at"]

            key_ciudad = f"{department}||{city}"

            if key_ciudad not in conteo_ciudades:
                conteo_ciudades[key_ciudad] = {
                    "city": city,
                    "department": department,
                    "lat": lat,
                    "lng": lng,
                    "total": 0,
                    "abiertos": 0,
                    "reincidentes": 0,
                    "nivel": "Bajo",
                    "ultimo_reporte": created_at
                }

            conteo_ciudades[key_ciudad]["total"] += 1
            conteo_ciudades[key_ciudad]["abiertos"] += 1

            fecha_actual = parse_fecha(created_at)
            fecha_guardada = parse_fecha(conteo_ciudades[key_ciudad].get("ultimo_reporte"))

            if fecha_actual and (not fecha_guardada or fecha_actual > fecha_guardada):
                conteo_ciudades[key_ciudad]["ultimo_reporte"] = created_at

            if department not in conteo_departamentos:
                conteo_departamentos[department] = {
                    "department": department,
                    "total": 0,
                    "cities": [],
                    "ultimos": []
                }

            conteo_departamentos[department]["total"] += 1

        ciudades = list(conteo_ciudades.values())

        for item in ciudades:
            item["reincidentes"] = max(0, item["total"] - 1)

            if item["total"] >= 7:
                item["nivel"] = "Alto"
            elif item["total"] >= 4:
                item["nivel"] = "Medio"
            else:
                item["nivel"] = "Bajo"

        for ciudad in ciudades:
            dept = ciudad["department"]

            if dept in conteo_departamentos:
                conteo_departamentos[dept]["cities"].append(ciudad)

        # ==========================
        # ÚLTIMOS REPORTES DE HOY
        # Esto alimenta solo la tabla derecha
        # ==========================
        ultimos_hoy = []

        for r in hoy_limpios:
            item = {
                "id": r.get("id"),
                "city": r["city"],
                "department": r["department"],
                "lat": r["lat"],
                "lng": r["lng"],
                "total": 1,
                "abiertos": 1,
                "reincidentes": 0,
                "nivel": "Bajo",
                "ultimo_reporte": r.get("created_at")
            }

            ultimos_hoy.append(item)

            dept = r["department"]

            if dept in conteo_departamentos:
                conteo_departamentos[dept]["ultimos"].append(item)

        ultimos_hoy = sorted(
            ultimos_hoy,
            key=lambda x: parse_fecha(x.get("ultimo_reporte")) or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True
        )[:limite_panel]

        departamentos = list(conteo_departamentos.values())

        departamentos = sorted(
            departamentos,
            key=lambda x: x["total"],
            reverse=True
        )

        for dept in departamentos:
            dept["cities"] = sorted(
                dept["cities"],
                key=lambda x: x["total"],
                reverse=True
            )

            dept["ultimos"] = sorted(
                dept["ultimos"],
                key=lambda x: parse_fecha(x.get("ultimo_reporte")) or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True
            )[:limite_panel]

        response = jsonify({
            "fecha_colombia": inicio_dia_colombia.date().isoformat(),

            # Total general del país
            "total_reportados_pais": len(todos_rows),
            "total_mapeados_pais": len(todos_limpios),
            "total_ciudades_pais": len(ciudades),
            "total_departamentos_pais": len(departamentos),

            # Solo hoy
            "total_reportes_hoy": len(hoy_rows),
            "total_mapeados_hoy": len(hoy_limpios),

            # Mapa
            "departamentos": departamentos,
            "ciudades": ciudades,

            # Tabla derecha
            "ultimos": ultimos_hoy
        })

        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"

        return response
        
    def search_person_records(term: str):
        cleaned = str(term or "").strip()
        if not cleaned:
            return []

        # CASO DEMO QUEMADO
        if cleaned == "1004":
            return [{
                "id": "demo-1004",
                "document_number": "1004",
                "full_name": "Juan Sebastián Cárdenas López",
                "city": "Pereira",
                "phone": "3158742210",
                "email": "juan.cardenas.demo@gmail.com"
            }]

        sb = get_supabase()

        if cleaned.isdigit():
            resp = (
                sb.table("people_records")
                .select("*")
                .eq("document_number", cleaned)
                .limit(20)
                .execute()
            )
            return resp.data or []

        resp = (
            sb.table("people_records")
            .select("*")
            .ilike("full_name", f"%{cleaned}%")
            .limit(20)
            .execute()
        )
        return resp.data or []

    def get_negative_reports(document_number: str):
        doc = str(document_number or "").strip()

        # CASO DEMO QUEMADO
        if doc == "1004":
            return [
                {
                    "reason": "No recibió pedido contra entrega",
                    "details": "El cliente confirmó el pedido por WhatsApp, se despachó el producto y al llegar el mensajero al punto de entrega el cliente rechazó la recepción sin justificación.",
                    "city": "Pereira",
                    "phone": "3158742210",
                    "status": "activo",
                    "created_at": "2026-03-20T10:30:00"
                },
                {
                    "reason": "Pérdida logística por devolución",
                    "details": "Se generó devolución del pedido, costo de transporte y afectación operativa al comercio por entrega fallida.",
                    "city": "Pereira",
                    "phone": "3158742210",
                    "status": "activo",
                    "created_at": "2026-03-22T15:45:00"
                }
            ]

        sb = get_supabase()
        resp = (
            sb.table("negative_reports")
            .select(
                "id, target_document, target_name, phone, address, department, "
                "city, lat, lng, reason, details, status, created_by, created_at"
            )
            .eq("target_document", doc)
            .eq("status", "activo")
            .order("created_at", desc=True)
            .execute()
        )
        return resp.data or []

    @app.context_processor
    def inject_globals():
        current_user = get_user_by_id(session.get("user_id")) if session.get("user_id") else None
        wallet_balance = get_wallet_balance(current_user) if current_user else Decimal("0")

        return {
            "app_name": app.config["APP_NAME"],
            "current_user": current_user,
            "recharge_manager": can_manage_recharges(current_user),
            "query_cost": app.config["QUERY_COST"],
            "wallet_balance": wallet_balance,
            "legal_documents": public_legal_documents,
            "pqrsf_email": PQRSF_RECIPIENT,
            "footer_year": datetime.now(ZoneInfo("America/Bogota")).year,
        }

    def current_privacy_document() -> tuple[Path | None, bool]:
        approved = app.config["PRIVACY_POLICY_PDF"]
        if approved.is_file():
            return approved, False

        provisional = app.config["PROVISIONAL_PRIVACY_PDF"]
        if provisional.is_file():
            return provisional, True

        return None, False

    @app.get("/privacidad")
    def privacy_policy():
        policy_file, provisional = current_privacy_document()
        return render_template(
            "privacy.html",
            policy_available=policy_file is not None,
            provisional=provisional,
        )

    def send_legal_pdf(path: Path, download_name: str | None = None):
        response = send_from_directory(
            path.parent,
            path.name,
            mimetype="application/pdf",
            as_attachment=request.args.get("vista") != "1",
            download_name=download_name or path.name,
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/privacidad/documento")
    def privacy_policy_document():
        policy_file, provisional = current_privacy_document()
        if policy_file is None:
            abort(404)

        return send_legal_pdf(policy_file, None if provisional else "politica-tratamiento-datos-dogon.pdf")

    @app.get("/documentos/<slug>")
    def legal_document(slug):
        document = public_legal_documents.get(slug)
        if document is None:
            abort(404)

        return send_legal_pdf(legal_documents / document["filename"])

    @app.get("/ayuda")
    def help_center():
        return render_template("help.html")

    @app.route("/")
    def index():
        features = [
            "Registro e inicio de sesión seguros",
            "Consultas con descuento automático de saldo",
            "Reportes negativos ligados al documento consultado",
            "Historial de movimientos y consumos",
            "Base lista para integrar Wompi y Twilio",
        ]
        public_report_count = None
        if not session.get("user_id"):
            try:
                public_report_count = (
                    get_supabase().table("negative_reports")
                    .select("id", count="exact", head=True)
                    .eq("status", "activo")
                    .execute()
                ).count
            except Exception:
                app.logger.exception("Error al cargar el resumen público de reportes")

        return render_template(
            "index.html",
            features=features,
            public_report_count=public_report_count,
        )

    def normalize_whatsapp(number: str) -> str:
        return "".join(ch for ch in str(number) if ch.isdigit())


    def get_user_by_email(email):
        res = supabase.table("users").select("*").eq("email", email).limit(1).execute()
        return res.data[0] if res.data else None


    def get_user_by_id(user_id):
        res = supabase.table("users").select("*").eq("id", user_id).limit(1).execute()
        return res.data[0] if res.data else None


    def get_user_by_pending_token(token):
        res = supabase.table("users").select("*").eq("pending_token", token).limit(1).execute()
        return res.data[0] if res.data else None


    def get_recarga_by_id(recarga_id):
        res = supabase.table("recargas").select("*").eq("id", recarga_id).limit(1).execute()
        return res.data[0] if res.data else None


    def get_pending_recharge_for_user(user_id):
        res = (
            supabase.table("recargas")
            .select("*")
            .eq("user_id", user_id)
            .eq("estado", "pendiente")
            .order("id", desc=True)
            .limit(1)
            .execute()
        )
        return res.data[0] if res.data else None


    def build_whatsapp_url(user, amount=8000):
        admin_number = normalize_whatsapp(app.config["DOGON_ADMIN_WHATSAPP"])

        mensaje = (
            "Hola, deseo confirmar mi depósito para activar mi cuenta en Dogon.%0A%0A"
            f"Nombre: {user.get('full_name', '')}%0A"
            f"Correo: {user.get('email', '')}%0A"
            f"Teléfono: {user.get('phone', '') or 'No registrado'}%0A"
            f"Usuario ID: {user.get('id', '')}%0A"
            f"Valor consignado: ${amount:,.0f}%0A%0A"
            "Indicame los datos para recargar y adjuntaré el comprobante."
        )
        return f"https://wa.me/{admin_number}?text={mensaje}"


    def admin_required(view_func):
        @wraps(view_func)
        def wrapper(*args, **kwargs):
            if not session.get("user_id"):
                flash("Debes iniciar sesión.", "warning")
                return redirect(url_for("login"))

            if session.get("rol") != "admin":
                flash("No tienes permisos para acceder a esta sección.", "danger")
                return redirect(url_for("index"))

            return view_func(*args, **kwargs)
        return wrapper

    def recharge_admin_required(view_func):
        @wraps(view_func)
        def wrapper(*args, **kwargs):
            if app.secret_key in (None, "", "dev-secret-change-me"):
                abort(503)
            user_id = session.get("user_id")
            if not user_id:
                return redirect(url_for("login"))
            if not can_manage_recharges(get_user_by_id(user_id)):
                abort(403)
            response = make_response(view_func(*args, **kwargs))
            response.headers["Cache-Control"] = "no-store"
            return response
        return wrapper


    # =========================================================
    # REGISTRO
    # =========================================================
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            phone = request.form.get("phone", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "").strip()
            confirm_password = request.form.get("confirm_password", "").strip()

            if request.form.get("accept_recharge_info") != "yes":
                flash("Confirma que entiendes la activación y los costos antes de crear tu cuenta.", "warning")
                return render_template("auth/register.html"), 400

            if not full_name or not email or not password or not confirm_password:
                flash("Completa todos los campos obligatorios.", "warning")
                return render_template("auth/register.html")

            if password != confirm_password:
                flash("Las contraseñas no coinciden.", "warning")
                return render_template("auth/register.html")

            existing_user = get_user_by_email(email)
            if existing_user:
                flash("Este correo ya se encuentra registrado.", "warning")
                return render_template("auth/register.html")

            pending_token = str(uuid.uuid4())

            user_payload = {
                "full_name": full_name,
                "phone": phone,
                "email": email,
                "password_hash": generate_password_hash(password),
                "rol": "usuario",
                "activo": False,
                "estado_cuenta": "pendiente_pago",
                "saldo": 0,
                "pending_token": pending_token
            }

            try:
                user_insert = supabase.table("users").insert(user_payload).execute()

                if not user_insert.data:
                    flash("No fue posible crear el usuario.", "danger")
                    return render_template("auth/register.html")

                user = user_insert.data[0]

                recharge_payload = {
                    "user_id": user["id"],
                    "valor": 8000,
                    "tipo": "recarga_inicial",
                    "estado": "pendiente",
                    "observacion": "Recarga inicial pendiente por confirmar"
                }

                recharge_insert = supabase.table("recargas").insert(recharge_payload).execute()

                if not recharge_insert.data:
                    supabase.table("users").delete().eq("id", user["id"]).execute()
                    flash("No fue posible iniciar el proceso de recarga.", "danger")
                    return render_template("auth/register.html")

                flash("Usuario creado correctamente. Ahora confirma tu depósito.", "success")
                return redirect(url_for("registro_pendiente_pago", token=pending_token))

            except Exception as e:
                flash(f"Ocurrió un error al registrar: {str(e)}", "danger")
                return render_template("auth/register.html")

        return render_template("auth/register.html")


    # =========================================================
    # PANTALLA PENDIENTE DE PAGO
    # =========================================================
    @app.route("/registro/pendiente/<token>")
    def registro_pendiente_pago(token):
        user = get_user_by_pending_token(token)

        if not user:
            flash("No encontramos el proceso de registro.", "warning")
            return redirect(url_for("register"))

        recarga = get_pending_recharge_for_user(user["id"])
        whatsapp_url = build_whatsapp_url(user, amount=8000)

        return render_template(
            "registro_pendiente_pago.html",
            user=user,
            recarga=recarga,
            whatsapp_url=whatsapp_url
        )


    # =========================================================
    # LOGIN
    # =========================================================
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "").strip()

            user = get_user_by_email(email)

            if not user or not user.get("password_hash") or not check_password_hash(user["password_hash"], password):
                flash("Credenciales inválidas.", "danger")
                return render_template("auth/login.html")

            if not user.get("activo") or user.get("estado_cuenta") != "activo":
                flash("Tu cuenta aún está pendiente por confirmación de pago.", "warning")
                return redirect(url_for("registro_pendiente_pago", token=user["pending_token"]))

            session["user_id"] = user["id"]
            session["user_name"] = user.get("full_name")
            session["rol"] = user.get("rol", "usuario")

            flash("Bienvenido a Dogon.", "success")
            if user.get("rol") == "admin":
                case_id = request.args.get("solicitud_gratis", type=uuid.UUID)
                if case_id is not None:
                    return redirect(url_for("free_reports.review_case", case_id=case_id))
            return redirect(url_for("index"))

        return render_template("auth/login.html")

    # =========================================================
    # ADMIN - VER RECARGAS PENDIENTES + HISTORIAL DE APROBACIONES
    # =========================================================
    @app.route("/admin/recargas/pendientes")
    @recharge_admin_required
    def admin_recargas_pendientes():
        # Recargas pendientes
        recargas_pendientes_res = (
            supabase.table("recargas")
            .select("*")
            .eq("estado", "pendiente")
            .order("created_at", desc=False)
            .execute()
        )

        recargas_pendientes = recargas_pendientes_res.data or []

        # Historial de aprobaciones
        recargas_aprobadas_res = (
            supabase.table("recargas")
            .select("*")
            .eq("estado", "aprobado")
            .order("approved_at", desc=True)
            .execute()
        )

        recargas_aprobadas = recargas_aprobadas_res.data or []

        # Recolectar ids de usuarios y admins para mapear nombres
        user_ids = set()
        admin_ids = set()

        for item in recargas_pendientes:
            if item.get("user_id"):
                user_ids.add(item["user_id"])

        for item in recargas_aprobadas:
            if item.get("user_id"):
                user_ids.add(item["user_id"])
            if item.get("approved_by"):
                admin_ids.add(item["approved_by"])

        ids_a_buscar = list(user_ids.union(admin_ids))

        users_map = {}
        if ids_a_buscar:
            users_res = (
                supabase.table("users")
                .select("id, full_name, email, phone, saldo, activo, estado_cuenta")
                .in_("id", ids_a_buscar)
                .execute()
            )
            users_map = {u["id"]: u for u in (users_res.data or [])}

        # Armar pendientes
        items = []
        for recarga in recargas_pendientes:
            items.append({
                **recarga,
                "user": users_map.get(recarga["user_id"])
            })

        # Armar historial
        historial_aprobaciones = []
        for recarga in recargas_aprobadas:
            historial_aprobaciones.append({
                **recarga,
                "user": users_map.get(recarga["user_id"]),
                "approved_by_user": users_map.get(recarga.get("approved_by"))
            })

        if "recharge_review_token" not in session:
            session["recharge_review_token"] = uuid.uuid4().hex
        return render_template(
            "admin_recargas_pendientes.html",
            items=items,
            historial_aprobaciones=historial_aprobaciones,
            review_token=session["recharge_review_token"],
        )


    def resolve_recharge(recarga_id, decision):
        token = session.get("recharge_review_token")
        submitted = request.form.get("token", "")
        if not token or not compare_digest(token.encode(), submitted.encode()):
            abort(400)

        try:
            result = get_supabase().rpc("resolver_recarga_dogon", {
                "p_recarga_id": recarga_id,
                "p_admin_id": session["user_id"],
                "p_decision": decision,
            }).execute().data
        except APIError as error:
            if error.code in {"PGRST202", "42883"}:
                flash("La aprobación requiere instalar migrar_aprobacion_recargas.sql en Supabase.", "warning")
            else:
                app.logger.warning("Supabase no pudo procesar la recarga (%s).", error.code)
                flash("No se pudo confirmar la operación. Revisa el estado de la recarga.", "danger")
        except Exception:
            app.logger.warning("No se pudo confirmar la operación de recarga con Supabase.")
            flash("No se pudo confirmar la operación. Revisa el estado de la recarga.", "danger")
        else:
            if result == "sin_permiso":
                abort(403)
            messages = {
                "aprobada": ("Recarga aprobada. El saldo fue abonado.", "success"),
                "rechazada": ("Recarga rechazada.", "warning"),
                "no_encontrada": ("Recarga no encontrada.", "warning"),
                "ya_procesada": ("Esta recarga ya fue procesada.", "info"),
                "valor_invalido": ("La recarga tiene un valor inválido.", "warning"),
            }
            flash(*messages.get(result, ("No fue posible procesar la recarga.", "danger")))
        return redirect(url_for("admin_recargas_pendientes"), code=303)

    @app.route("/admin/recargas/<int:recarga_id>/aprobar", methods=["POST"])
    @recharge_admin_required
    def aprobar_recarga(recarga_id):
        return resolve_recharge(recarga_id, "aprobar")

    @app.route("/admin/recargas/<int:recarga_id>/rechazar", methods=["POST"])
    @recharge_admin_required
    def rechazar_recarga(recarga_id):
        return resolve_recharge(recarga_id, "rechazar")

    @app.route("/logout")
    def logout():
        session.clear()
        flash("Sesión cerrada correctamente.", "info")
        return redirect(url_for("index"))

    def get_wallet_balance(user):
        if not user:
            return Decimal("0")

        saldo_val = user.get("saldo")
        balance_val = user.get("balance")

        if saldo_val not in (None, ""):
            return to_decimal(saldo_val)

        if balance_val not in (None, ""):
            return to_decimal(balance_val)

        return Decimal("0")

    @app.route("/dashboard")
    @login_required
    def dashboard():
        user = get_user_by_id(session["user_id"])
        sb = get_supabase()

        tx_resp = (
            sb.table("balance_transactions")
            .select("*")
            .eq("user_id", user["id"])
            .order("created_at", desc=True)
            .limit(5)
            .execute()
        )
        query_resp = (
            sb.table("query_history")
            .select("*")
            .eq("user_id", user["id"])
            .order("created_at", desc=True)
            .limit(5)
            .execute()
        )
        report_resp = (
            sb.table("negative_reports")
            .select("id")
            .eq("created_by", user["id"])
            .order("created_at", desc=True)
            .limit(5)
            .execute()
        )

        stats = {
            "balance": get_wallet_balance(user),
            "recent_transactions": tx_resp.data or [],
            "recent_queries": query_resp.data or [],
            "recent_reports": report_resp.data or [],
        }

        return render_template("dashboard.html", stats=stats)

    @app.route("/perfil", methods=["GET", "POST"])
    @login_required
    def profile():
        user = get_user_by_id(session["user_id"])
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            phone = request.form.get("phone", "").strip()
            new_password = request.form.get("new_password", "").strip()

            payload = {
                "full_name": full_name,
                "phone": phone,
                "updated_at": now_iso(),
            }

            if new_password:
                if len(new_password) < 8:
                    flash("La nueva contraseña debe tener al menos 8 caracteres.", "danger")
                    return render_template("profile.html", user=user)
                payload["password_hash"] = generate_password_hash(new_password)

            get_supabase().table("users").update(payload).eq("id", user["id"]).execute()
            flash("Perfil actualizado.", "success")
            return redirect(url_for("profile"))

        return render_template("profile.html", user=user)

    
    # =========================================================
    # WALLET / SALDO
    # =========================================================
    @app.route("/wallet")
    @login_required
    def wallet():
        user = get_user_by_id(session["user_id"])
        sb = get_supabase()

        tx_resp = (
            sb.table("balance_transactions")
            .select("*")
            .eq("user_id", user["id"])
            .order("created_at", desc=True)
            .execute()
        )

        pending_resp = (
            sb.table("recargas")
            .select("*")
            .eq("user_id", user["id"])
            .eq("estado", "pendiente")
            .order("created_at", desc=True)
            .execute()
        )

        transactions = tx_resp.data or []
        pending_recharges = pending_resp.data or []

        return render_template(
            "wallet.html",
            user=user,
            wallet_balance=get_wallet_balance(user),
            transactions=transactions,
            pending_recharges=pending_recharges
        )


    # =========================================================
    # USUARIO - SOLICITAR RECARGA DE SALDO
    # =========================================================
    @app.route("/wallet/solicitar-recarga", methods=["POST"])
    @login_required
    def solicitar_recarga_wallet():
        user = get_user_by_id(session["user_id"])
        sb = get_supabase()

        amount_raw = request.form.get("amount", "").strip().replace(",", "")

        try:
            amount = int(float(amount_raw))
        except Exception:
            flash("Ingresa un valor válido para la recarga.", "warning")
            return redirect(url_for("wallet"))

        if amount < 5000:
            flash("La recarga mínima es de $5.000.", "warning")
            return redirect(url_for("wallet"))

        try:
            # Si ya tiene una pendiente, reutilizamos esa vista
            pending_resp = (
                sb.table("recargas")
                .select("*")
                .eq("user_id", user["id"])
                .eq("estado", "pendiente")
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )

            if pending_resp.data:
                recarga_pendiente = pending_resp.data[0]
                flash("Ya tienes una solicitud de recarga pendiente por confirmar.", "warning")
                return redirect(url_for("wallet_recarga_pendiente", recarga_id=recarga_pendiente["id"]))

            payload = {
                "user_id": user["id"],
                "valor": amount,
                "tipo": "recarga_manual_whatsapp",
                "estado": "pendiente",
                "observacion": f"Solicitud de recarga por WhatsApp por valor de {amount}"
            }

            insert_resp = sb.table("recargas").insert(payload).execute()

            if not insert_resp.data:
                flash("No fue posible crear la solicitud de recarga.", "danger")
                return redirect(url_for("wallet"))

            recarga = insert_resp.data[0]

            flash("Solicitud de recarga creada correctamente. Ahora confirma por WhatsApp.", "success")
            return redirect(url_for("wallet_recarga_pendiente", recarga_id=recarga["id"]))

        except Exception as e:
            flash(f"No fue posible crear la solicitud: {str(e)}", "danger")
            return redirect(url_for("wallet"))


    # =========================================================
    # USUARIO - VISTA DE RECARGA PENDIENTE
    # =========================================================
    @app.route("/wallet/recarga/<int:recarga_id>/pendiente")
    @login_required
    def wallet_recarga_pendiente(recarga_id):
        user = get_user_by_id(session["user_id"])
        recarga = get_recarga_by_id(recarga_id)

        if not recarga or recarga["user_id"] != user["id"]:
            flash("Solicitud no encontrada.", "warning")
            return redirect(url_for("wallet"))

        admin_phone = normalize_whatsapp(app.config["DOGON_ADMIN_WHATSAPP"])

        mensaje = (
            f"Hola, quiero confirmar una recarga de saldo.%0A"
            f"Usuario: {user.get('full_name', '')}%0A"
            f"Correo: {user.get('email', '')}%0A"
            f"Valor: ${int(recarga.get('valor') or 0):,}%0A"
            f"Solicitud ID: {recarga.get('id')}"
        )

        whatsapp_url = f"https://wa.me/{admin_phone}?text={mensaje}"

        return render_template(
            "wallet_recarga_pendiente.html",
            user=user,
            recarga=recarga,
            whatsapp_url=whatsapp_url
        )

    @app.route("/saldo/wompi-checkout", methods=["POST"])
    @login_required
    def wompi_checkout():
        amount = to_decimal(request.form.get("amount", "0"))
        checkout = create_wompi_checkout(session["user_id"], float(amount))
        flash(checkout["message"], "info")
        return redirect(url_for("wallet"))

    @app.route("/webhooks/wompi", methods=["POST"])
    def wompi_webhook():
        result = process_wompi_webhook(request.get_json(silent=True) or {})
        return jsonify(result)

    app.register_blueprint(create_free_reports_blueprint(
        lambda: get_supabase(), get_user_by_id, admin_required,
    ))

    @app.route("/consultas", methods=["GET", "POST"])
    @login_required
    def queries():
        user = get_user_by_id(session["user_id"])
        results = []
        search_term = ""
        search_filters = {
            "document": "",
            "phone": "",
            "full_name": "",
        }
        attached_reports = {}
        query_cost = Decimal(str(app.config["QUERY_COST"]))

        if request.method == "POST":
            search_filters = {
                "document": str(request.form.get("document", "")).strip(),
                "phone": str(request.form.get("phone", "")).strip(),
                "full_name": str(request.form.get("full_name", "") or request.form.get("term", "")).strip(),
            }
            active_filters = {key: value for key, value in search_filters.items() if value}
            search_term = " | ".join(active_filters.values())

            document = search_filters["document"]
            phone = search_filters["phone"]
            name = search_filters["full_name"]
            phone_key = report_phone_key(phone)
            filter_error = None
            if not document and not phone:
                filter_error = "name_only" if name else "identifier"
            elif document and not re.fullmatch(r"[0-9]+", document):
                filter_error = "document"
            elif phone and (not phone_key or not re.fullmatch(r"\+?[0-9(). -]+", phone)):
                filter_error = "phone"

            if filter_error:
                return render_template(
                    "queries.html",
                    results=results,
                    search_term=search_term,
                    search_filters=search_filters,
                    attached_reports=attached_reports,
                    query_cost=query_cost,
                    filter_messages=QUERY_FILTER_MESSAGES,
                    filter_error=filter_error,
                )

            current_balance = get_wallet_balance(user)

            if current_balance < query_cost:
                flash("No tienes saldo suficiente para realizar la consulta.", "warning")
                return redirect(url_for("wallet"))

            supabase = get_supabase()

            reports_query = supabase.table("negative_reports") \
                .select("id, target_document, target_name, phone, address, city, reason, details, status, created_at") \
                .eq("status", "activo")

            if document:
                reports_query = reports_query.eq("target_document", document)

            if phone_key:
                # Match candidates with separators or country codes, then compare the whole number.
                phone_pattern = "%" + "%".join(phone_key) + "%"
                reports_query = reports_query.ilike("phone", phone_pattern)

            name_key = report_name_key(name)
            reports_query = reports_query.order("created_at", desc=True).order("id")
            reports_found = []
            page_size = 1000
            start = 0
            while True:
                rows = reports_query.range(start, start + page_size - 1).execute().data or []
                for row in rows:
                    if phone_key and phone_key != report_phone_key(row.get("phone") or ""):
                        continue
                    if name_key and name_key not in report_name_key(row.get("target_name") or ""):
                        continue
                    reports_found.append(row)
                if len(rows) < page_size:
                    break
                start += page_size

            # 💸 Descontar saldo por la consulta
            new_balance = current_balance - query_cost
            update_user_balance(user["id"], new_balance)

            record_transaction(
                user["id"],
                "consulta",
                -query_cost,
                f"Descuento por consulta de reportes negativos: {search_term}"
            )

            grouped = {}

            for report in reports_found:
                document_number = (report.get("target_document") or "").strip()
                report_name = (report.get("target_name") or "").strip()
                report_phone = (report.get("phone") or "").strip()
                key = document_number.lower() or f"{report_name.lower()}|{report_phone}"

                if not key:
                    continue

                if key not in grouped:
                    grouped[key] = {
                        "lookup_key": key,
                        "full_name": report_name or "No registrado",
                        "document_number": document_number or "No registrado",
                        "city": report.get("city") or "Sin ciudad",
                        "phone": report.get("phone") or "Sin teléfono",
                        "email": "No registrado",
                        "address": report.get("address") or "Sin dirección",
                    }

                    attached_reports[key] = []

                attached_reports[key].append(report)

            results = list(grouped.values())

            supabase.table("query_history").insert({
                "user_id": user["id"],
                "search_term": search_term or "Consulta con filtros",
                "cost": float(query_cost),
                "result_count": len(results),
                "created_at": now_iso(),
            }).execute()

            if results:
                flash("Consulta realizada correctamente.", "success")
            else:
                flash("El usuario no se encuentra reportado en nuestra BD.", "info")

            # refrescar user para que si en esta misma vista lo usas, ya venga actualizado
            user = get_user_by_id(session["user_id"])

        return render_template(
            "queries.html",
            results=results,
            search_term=search_term,
            search_filters=search_filters,
            attached_reports=attached_reports,
            query_cost=query_cost,
            filter_messages=QUERY_FILTER_MESSAGES,
        )
    @app.route("/negative-reports", methods=["GET", "POST"])
    def negative_reports():

        if "user_id" not in session:
            return redirect(url_for("login"))

        error = None
        document_error = None
        guide_error = None
        form_data = {
            "target_name": "",
            "target_document": "",
            "phone": "",
            "address": "",
            "department": "",
            "city": "",
            "reason": "",
            "details": "",
            "lat": "",
            "lng": ""
        }

        if request.method == "POST":
            target_name = (request.form.get("target_name") or "").strip()
            target_document = (request.form.get("target_document") or "").strip()
            phone = (request.form.get("phone") or "").strip()
            address = (request.form.get("address") or "").strip()
            department = (request.form.get("department") or "").strip()
            city = (request.form.get("city") or "").strip()
            reason = (request.form.get("reason") or "").strip()
            details = (request.form.get("details") or "").strip()
            lat_raw = (request.form.get("lat") or "").strip()
            lng_raw = (request.form.get("lng") or "").strip()

            lat = None
            lng = None

            try:
                if lat_raw and lat_raw not in ["undefined", "null"]:
                    lat = float(lat_raw)
                if lng_raw and lng_raw not in ["undefined", "null"]:
                    lng = float(lng_raw)
            except ValueError:
                lat = None
                lng = None

            form_data = {
                "target_name": target_name,
                "target_document": target_document,
                "phone": phone,
                "address": address,
                "department": department,
                "city": city,
                "reason": reason,
                "details": details,
                "lat": lat_raw,
                "lng": lng_raw
            }

            if not target_name or not phone or not address or not department or not city or not reason:
                error = "Todos los campos obligatorios deben estar completos."
            elif target_document and not re.fullmatch(r"[0-9]+", target_document):
                document_error = QUERY_FILTER_MESSAGES["document"]
            else:
                payload = {
                    "target_document": target_document or None,
                    "target_name": target_name,
                    "phone": phone,
                    "address": address,
                    "department": department,
                    "city": city,
                    "reason": reason,
                    "details": details,
                    "lat": lat,
                    "lng": lng,
                    "status": "activo",
                    "created_by": session["user_id"]
                }

                try:
                    guide = read_document(request.files.get("adjuntar_guia"))
                except ValueError as invalid_guide:
                    guide_error = str(invalid_guide)
                else:
                    if guide:
                        data, extension = guide
                        payload["guide_file"] = "\\x" + data.hex()
                        payload["guide_extension"] = extension
                    try:
                        supabase.table("negative_reports").insert(payload, returning="minimal").execute()
                    except APIError as db_error:
                        if guide and db_error.code in {"42703", "PGRST204"}:
                            guide_error = "La base de datos aún no está habilitada para guardar guías."
                        else:
                            error = "No fue posible guardar el reporte. Inténtalo de nuevo."
                            app.logger.warning("No se pudo guardar el reporte (%s).", db_error.code)
                    else:
                        flash("Reporte registrado correctamente.", "success")
                        return redirect(url_for("negative_reports"), code=303)

        columns = "id, target_name, phone, address, department, city, reason, details, status, created_by, created_at"
        guides_available = True
        try:
            reports_resp = (supabase.table("negative_reports").select(columns + ", guide_extension")
                            .order("created_at", desc=True).execute())
        except APIError as db_error:
            if db_error.code not in {"42703", "PGRST204"}:
                raise
            guides_available = False
            reports_resp = (supabase.table("negative_reports").select(columns)
                            .order("created_at", desc=True).execute())

        return render_template(
            "negative_reports.html",
            reports=reports_resp.data or [],
            error=error,
            document_error=document_error,
            guide_error=guide_error,
            guides_available=guides_available,
            form_data=form_data
        )

    @app.get("/negative-reports/<uuid:report_id>/guia")
    @login_required
    def download_report_guide(report_id):
        user = get_user_by_id(session["user_id"])
        if not user or not user.get("activo") or user.get("estado_cuenta") != "activo":
            abort(403)

        query = (supabase.table("negative_reports").select("guide_file, guide_extension")
                 .eq("id", str(report_id)))
        if user.get("rol") != "admin":
            query = query.eq("created_by", user["id"])
        try:
            rows = query.limit(1).execute().data or []
        except APIError as db_error:
            if db_error.code in {"42703", "PGRST204"}:
                abort(404)
            raise
        if not rows or not rows[0].get("guide_file"):
            abort(404)

        extension = rows[0]["guide_extension"]
        guide_types = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
        response = send_file(
            BytesIO(bytes.fromhex(rows[0]["guide_file"][2:])),
            mimetype=guide_types[extension],
            as_attachment=True,
            download_name=f"guia-reporte.{extension}",
            conditional=False,
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/health")
    def health():
        return jsonify({"ok": True, "app": app.config["APP_NAME"]})

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
