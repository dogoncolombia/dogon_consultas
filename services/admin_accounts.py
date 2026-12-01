import re

from postgrest.exceptions import APIError
from werkzeug.security import generate_password_hash


def can_manage_recharges(user) -> bool:
    return bool(
        user and user.get("email") == "dogoncolombia@gmail.com"
        and user.get("rol") == "admin" and user.get("activo")
        and user.get("estado_cuenta") == "activo"
    )


def create_admin_account(db, email: str, full_name: str, password: str) -> None:
    email = email.strip().lower()
    full_name = full_name.strip()
    password = password.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("Ingresa un correo válido.")
    if not full_name:
        raise ValueError("Ingresa el nombre del administrador.")
    if len(password) < 8:
        raise ValueError("La contraseña debe tener al menos 8 caracteres.")

    try:
        db.table("users").insert({
            "email": email,
            "full_name": full_name,
            "password_hash": generate_password_hash(password),
            "rol": "admin",
            "activo": True,
            "is_active": True,
            "estado_cuenta": "activo",
        }, returning="minimal").execute()
    except APIError as error:
        if error.code == "23505":
            raise ValueError("Ya existe una cuenta con ese correo.") from None
        raise
