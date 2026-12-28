import re
import secrets
from datetime import timedelta
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone


EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_CLEAN_REGEX = re.compile(r"[^\d+]")


def normalize_rut(raw_rut: str) -> str:
    """
    Limpia y normaliza un RUT chileno al formato '12345678-K' (sin puntos, con guion
    y dígito verificador en mayúscula).
    """
    if not raw_rut:
        return ""
    cleaned = re.sub(r"[^0-9kK]", "", str(raw_rut)).upper()
    if len(cleaned) < 2:
        return cleaned
    body, dv = cleaned[:-1], cleaned[-1]
    return f"{body}-{dv}"


def format_rut(raw_rut: str) -> str:
    """
    Formatea un RUT chileno en formato visible estándar '12.345.678-K'.
    """
    normalized = normalize_rut(raw_rut)
    if "-" not in normalized:
        return normalized
    body, dv = normalized.split("-", 1)
    if not body.isdigit():
        return normalized
    reversed_digits = body[::-1]
    grouped = ".".join(reversed_digits[i : i + 3] for i in range(0, len(reversed_digits), 3))[::-1]
    return f"{grouped}-{dv}"


def calculate_rut_dv(rut_body: str) -> str:
    """
    Calcula el dígito verificador de un RUT chileno (cuerpo numérico) usando módulo 11.
    """
    digits = re.sub(r"\D", "", str(rut_body or ""))
    if not digits:
        raise ValueError("El cuerpo del RUT no contiene dígitos numéricos.")
    reversed_digits = [int(ch) for ch in reversed(digits)]
    factors = [2, 3, 4, 5, 6, 7]
    total = 0
    for idx, num in enumerate(reversed_digits):
        total += num * factors[idx % len(factors)]
    remainder = 11 - (total % 11)
    if remainder == 11:
        return "0"
    if remainder == 10:
        return "K"
    return str(remainder)


def is_valid_rut(raw_rut: str) -> bool:
    """
    Valida sintáctica y matemáticamente un RUT chileno (módulo 11).
    """
    normalized = normalize_rut(raw_rut)
    if "-" not in normalized:
        return False
    body, dv = normalized.split("-", 1)
    if not body.isdigit() or len(body) < 7 or len(body) > 9:
        return False
    if dv not in {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "K"}:
        return False
    return calculate_rut_dv(body) == dv


def validate_chilean_rut(raw_rut: str) -> str:
    """
    Validador reutilizable para formularios, modelos y vistas de Market City App.
    Retorna el RUT normalizado ('12345678-K') o lanza ValidationError.
    """
    normalized = normalize_rut(raw_rut)
    if not is_valid_rut(normalized):
        raise ValidationError("Ingrese un RUT chileno válido (ejemplo: 12.345.678-5).")
    return normalized


def normalize_email(raw_email: str) -> str:
    """
    Normaliza el correo electrónico en minúsculas y sin espacios extremos.
    """
    return (raw_email or "").strip().lower()


def validate_valid_email(raw_email: str) -> str:
    """
    Valida formato de correo electrónico y retorna el correo normalizado.
    """
    normalized = normalize_email(raw_email)
    if not normalized or not EMAIL_REGEX.match(normalized):
        raise ValidationError("Ingrese un correo electrónico válido.")
    try:
        validate_email(normalized)
    except ValidationError as exc:
        raise ValidationError("Ingrese un correo electrónico válido.") from exc
    return normalized


def normalize_phone(raw_phone: str) -> str:
    """
    Normaliza un número de teléfono conservando dígitos y '+' inicial si corresponde.
    """
    text = (raw_phone or "").strip()
    cleaned = PHONE_CLEAN_REGEX.sub("", text)
    if cleaned.startswith("++"):
        cleaned = "+" + cleaned.lstrip("+")
    return cleaned


def normalize_chile_phone(raw_phone: str) -> str:
    """
    Normaliza un número telefónico chileno al formato '569XXXXXXXX' (11 dígitos).
    Acepta '+56 9 1234 5678', '56912345678', '912345678' o '0912345678'.
    """
    digits = re.sub(r"\D", "", str(raw_phone or ""))
    if not digits:
        return ""
    if digits.startswith("09") and len(digits) == 10:
        digits = "56" + digits[1:]
    elif digits.startswith("9") and len(digits) == 9:
        digits = "56" + digits
    elif digits.startswith("5609") and len(digits) == 12:
        digits = "56" + digits[3:]
    return digits


def validate_chile_phone(raw_phone: str) -> str:
    """
    Valida formato de teléfono chileno (11 dígitos comenzando con '56').
    Retorna '569XXXXXXXX' o lanza ValidationError.
    """
    normalized = normalize_chile_phone(raw_phone)
    if not re.match(r"^56\d{9}$", normalized):
        raise ValidationError("Ingrese un teléfono chileno válido (ej: +56 9 1234 5678).")
    return normalized


def validate_phone_number(raw_phone: str) -> str:
    """
    Valida que el teléfono tenga una longitud razonable (8 a 15 dígitos, compatible con
    móviles/fijos de Chile como +569XXXXXXXX, 9XXXXXXXX o fijos locales).
    """
    normalized = normalize_phone(raw_phone)
    digits_only = re.sub(r"\D", "", normalized)
    if len(digits_only) < 8 or len(digits_only) > 15:
        raise ValidationError("Ingrese un número de teléfono válido (entre 8 y 15 dígitos).")
    return normalized


def validate_unique_username(username: str, exclude_user_id=None) -> str:
    """
    Verifica que el nombre de usuario no esté vacío y no exista ya en User.
    """
    clean_username = (username or "").strip()
    if not clean_username:
        raise ValidationError("Debe ingresar un nombre de usuario.")
    if len(clean_username) < 3 or len(clean_username) > 150:
        raise ValidationError("El nombre de usuario debe tener entre 3 y 150 caracteres.")
    qs = User.objects.filter(username__iexact=clean_username)
    if exclude_user_id is not None:
        qs = qs.exclude(pk=exclude_user_id)
    if qs.exists():
        raise ValidationError("Ese nombre de usuario ya existe. Elija otro.")
    return clean_username


def validate_unique_email(raw_email: str, exclude_user_id=None, extra_querysets=None) -> str:
    """
    Valida el formato del correo y verifica que no esté ya registrado en User
    ni en modelos adicionales indicados (por ejemplo, pre-registros pendientes).
    """
    normalized = validate_valid_email(raw_email)
    user_qs = User.objects.filter(email__iexact=normalized)
    if exclude_user_id is not None:
        user_qs = user_qs.exclude(pk=exclude_user_id)
    if user_qs.exists():
        raise ValidationError("Este correo electrónico ya se encuentra registrado en Market City App.")

    for qs in extra_querysets or []:
        if qs.filter(email__iexact=normalized).exists():
            raise ValidationError("Este correo electrónico ya tiene un registro o solicitud en curso.")

    return normalized


def is_email_verification_required(admin_config=None) -> bool:
    """
    Determina si la validación obligatoria por correo electrónico está activa.
    Solo puede desactivarse desde la configuración administrada por SuperAdmin
    (por ejemplo, en casos excepcionales de prueba o Marcha Blanca).
    """
    if admin_config is not None and hasattr(admin_config, "require_email_verification"):
        return bool(admin_config.require_email_verification)
    return True


def generate_turn_login_credentials(ttl_hours: int = 16):
    """
    Genera un código de 6 dígitos y un token de enlace directo asociados al mismo
    acceso de turno, con fecha de expiración.
    """
    code = f"{secrets.randbelow(1_000_000):06d}"
    link_token = secrets.token_urlsafe(24)
    expires_at = timezone.now() + timedelta(hours=max(1, int(ttl_hours)))
    return {
        "code": code,
        "link_token": link_token,
        "expires_at": expires_at,
    }


def is_turn_token_valid(
    token_obj,
    submitted_code: str = "",
    submitted_link_token: str = "",
    max_attempts: int = 5,
    require_verification: bool = True,
) -> bool:
    """
    Verifica si un registro de token de turno está activo, no revocado, no expirado,
    no ha superado intentos y coincide por código o por enlace directo.
    Si el administrador desactivó excepcionalmente la validación por correo
    (require_verification=False), permite el paso sin bloquear por token pendiente.
    """
    if not require_verification:
        return True
    if token_obj is None:
        return False
    if getattr(token_obj, "revoked_at", None) is not None:
        return False
    if not getattr(token_obj, "is_active", False):
        return False
    expires_at = getattr(token_obj, "expires_at", None)
    if expires_at is not None and timezone.now() >= expires_at:
        return False
    attempts = getattr(token_obj, "failed_attempts", 0) or 0
    if attempts >= max_attempts:
        return False

    clean_code = (submitted_code or "").strip()
    clean_link = (submitted_link_token or "").strip()

    if clean_link:
        return secrets.compare_digest(clean_link, getattr(token_obj, "link_token", "") or "")
    if clean_code:
        return secrets.compare_digest(clean_code, getattr(token_obj, "code", "") or "")
    return False