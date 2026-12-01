import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")
    SUPABASE_URL = os.getenv("SUPABASE_URL", "")
    SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
    APP_NAME = os.getenv("APP_NAME", "Dogon")
    QUERY_COST = float(os.getenv("QUERY_COST", "400"))
    RECHARGE_MIN_AMOUNT = float(os.getenv("RECHARGE_MIN_AMOUNT", "5000"))
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() in {"true", "1", "yes"}
    MAX_CONTENT_LENGTH = 11 * 1024 * 1024
    DOGON_ADMIN_WHATSAPP = os.getenv("DOGON_ADMIN_WHATSAPP", "573145855142")
    DOGON_PUBLIC_URL = os.getenv("DOGON_PUBLIC_URL", "").strip() or os.getenv("RENDER_EXTERNAL_URL", "").strip()
    WHATSAPP_ACCESS_TOKEN = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
    WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    WHATSAPP_GRAPH_VERSION = os.getenv("WHATSAPP_GRAPH_VERSION", "v27.0")
    WHATSAPP_FREE_REPORT_TEMPLATE = os.getenv("WHATSAPP_FREE_REPORT_TEMPLATE", "")
    WHATSAPP_FREE_REPORT_ADMIN_TEMPLATE = os.getenv("WHATSAPP_FREE_REPORT_ADMIN_TEMPLATE", "")
    WHATSAPP_TEMPLATE_LANGUAGE = os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "es")
    BREVO_API_KEY = os.getenv("BREVO_API_KEY", "").strip()
    PQRSF_SENDER_EMAIL = os.getenv("PQRSF_SENDER_EMAIL", "").strip()
