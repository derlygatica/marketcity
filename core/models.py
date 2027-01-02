import io
import os
import uuid
import random
import string
from datetime import datetime, timedelta

from PIL import Image, ImageOps
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import models, transaction
from django.db.models import F
from django.templatetags.static import static
from django.utils import timezone
from django.utils.text import slugify


DIAS_SEMANA_ES = {
    1: 'lunes',
    2: 'martes',
    3: 'miércoles',
    4: 'jueves',
    5: 'viernes',
    6: 'sábado',
    7: 'domingo',
}


def compress_to_webp(image_field, max_width=1000, quality=82):
    """
    Intercepta en memoria una imagen subida, corrige rotación EXIF,
    redimensiona proporcionalmente hasta max_width y convierte a WebP.
    """
    if not image_field:
        return None
    try:
        img = Image.open(image_field)
        img = ImageOps.exif_transpose(img)
        if img.mode in ('RGBA', 'LA', 'P'):
            img = img.convert('RGBA')
        else:
            img = img.convert('RGB')

        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_height = int(float(img.height) * ratio)
            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

        buffer = io.BytesIO()
        img.save(buffer, format='WEBP', quality=quality, method=6)
        buffer.seek(0)

        base_name = os.path.splitext(os.path.basename(image_field.name))[0]
        new_filename = f"{slugify(base_name) or 'img'}_{uuid.uuid4().hex[:8]}.webp"
        return ContentFile(buffer.read(), name=new_filename)
    except Exception:
        return None


# ==============================================================================
# 1. MANTENEDORES DINÁMICOS Y PERFILES DE USUARIO
# ==============================================================================

class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('comerciante', 'Locatario / Comerciante'),
        ('garzon', 'Garzón / Personal de Salón'),
        ('admin', 'Administrador MarketCity'),
        ('cliente', 'Cliente / Vecino'),
    ]
    IDENTITY_STATUS_CHOICES = [
        ('unverified', 'Sin verificar'),
        ('pending', 'En revisión'),
        ('approved', 'Identidad Aprobada'),
        ('rejected', 'Identidad Rechazada'),
    ]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    rut = models.CharField(max_length=20, blank=True, verbose_name='RUT Propietario / Usuario')
    phone = models.CharField(max_length=20, blank=True, verbose_name='Teléfono')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='comerciante')
    email_verified = models.BooleanField(default=False, verbose_name='Correo verificado')
    require_turn_token = models.BooleanField(default=True, verbose_name='Exigir token de turno por correo')
    identity_document = models.FileField(
        upload_to='user_identity_docs/',
        blank=True,
        null=True,
        verbose_name='Cédula de Identidad / Certificado',
    )
    identity_status = models.CharField(
        max_length=20,
        choices=IDENTITY_STATUS_CHOICES,
        default='unverified',
        verbose_name='Estado Verificación Identidad',
    )
    identity_notes = models.TextField(blank=True, default='', verbose_name='Observaciones de Identidad')
    identity_reviewed_at = models.DateTimeField(null=True, blank=True, verbose_name='Fecha revisión identidad')

    class Meta:
        verbose_name = 'Perfil de Usuario'
        verbose_name_plural = 'Perfiles de Usuario'

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


class TurnLoginToken(models.Model):
    """
    Token de inicio de sesión por correo electrónico con doble vía
    (código de 6 dígitos + enlace directo) válido durante el turno activo
    e invalidado inmediatamente al cerrar sesión.
    """
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='turn_login_tokens')
    staff = models.ForeignKey('BusinessStaff', on_delete=models.CASCADE, null=True, blank=True, related_name='turn_login_tokens')
    code = models.CharField(max_length=12, db_index=True)
    link_token = models.CharField(max_length=64, unique=True, db_index=True)
    session_key = models.CharField(max_length=64, blank=True, db_index=True)
    is_active = models.BooleanField(default=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Token de Sesión / Turno'
        verbose_name_plural = 'Tokens de Sesión / Turno'
        ordering = ['-created_at']

    def __str__(self):
        actor = self.staff.username if self.staff else (self.user.username if self.user else 'Sin usuario')
        return f"{actor} · {self.code} ({'Activo' if self.is_active and not self.revoked_at else 'Inactivo'})"

    def revoke(self):
        self.is_active = False
        self.revoked_at = timezone.now()
        self.save(update_fields=['is_active', 'revoked_at'])


class BusinessCategory(models.Model):
    name = models.CharField(max_length=80, unique=True, verbose_name='Nombre del Rubro')
    slug = models.SlugField(max_length=90, unique=True)
    icon = models.CharField(max_length=20, default='🏪', verbose_name='Ícono / Emoji')
    is_active = models.BooleanField(default=True, verbose_name='Activo')

    class Meta:
        verbose_name = 'Rubro / Categoría de Comercio'
        verbose_name_plural = 'Rubros / Categorías de Comercio'
        ordering = ['name']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1000, quality=82)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.icon} {self.name}"


class OperationType(models.Model):
    name = models.CharField(max_length=80, unique=True, verbose_name='Modalidad Operativa')
    code = models.SlugField(max_length=40, unique=True, help_text='Ej: fixed_store, mobile_truck')
    is_dynamic_gps = models.BooleanField(
        default=False,
        verbose_name='¿Usa GPS dinámico / En vivo?',
        help_text='Activar para Food Trucks, feriantes o puestos itinerantes.'
    )
    is_active = models.BooleanField(default=True, verbose_name='Activo')

    class Meta:
        verbose_name = 'Tipo de Operación'
        verbose_name_plural = 'Tipos de Operación'
        ordering = ['name']

    def __str__(self):
        return self.name


class MembershipPlan(models.Model):
    name = models.CharField(max_length=80, unique=True, verbose_name='Nombre del Plan')
    code = models.SlugField(max_length=40, unique=True, help_text='Ej: nivel_0_gratis, nivel_1_pro')
    tier_level = models.PositiveSmallIntegerField(default=0, verbose_name='Nivel Numérico (0-3)')
    can_use_catalog = models.BooleanField(default=True, verbose_name='Permite Catálogo / Carta')
    can_use_prices = models.BooleanField(default=True, verbose_name='Permite Precios Públicos')
    can_use_promos = models.BooleanField(default=True, verbose_name='Permite Promociones / Rescate')
    can_use_orders = models.BooleanField(default=True, verbose_name='Permite Pedidos Web / WhatsApp')
    allow_table_orders = models.BooleanField(default=False, verbose_name='Módulo Pedidos Local / Mesas')
    allow_waiter_panel = models.BooleanField(default=False, verbose_name='Módulo Garzones y Personal')
    allow_kitchen_module = models.BooleanField(default=True, verbose_name='Módulo Cocina (KDS)')
    allow_bar_module = models.BooleanField(default=True, verbose_name='Módulo Barra / Pase / Pantalla')
    allow_cashier_module = models.BooleanField(default=True, verbose_name='Módulo Caja / POS de Cobro')
    allow_loyalty_module = models.BooleanField(default=True, verbose_name='Módulo Fidelización')
    allow_stories_module = models.BooleanField(default=False, verbose_name='Módulo Historias / Estados')
    allow_digital_screens = models.BooleanField(default=True, verbose_name='Módulo Pantallas Digitales TV')
    max_free_screens = models.PositiveSmallIntegerField(default=1, verbose_name='Pantallas gratuitas incluidas')
    hide_ads = models.BooleanField(default=False, verbose_name='Oculta Publicidad Externa')
    max_products = models.PositiveIntegerField(default=50, verbose_name='Máximo de Productos')
    is_active = models.BooleanField(default=True, verbose_name='Activo')

    class Meta:
        verbose_name = 'Plan de Membresía'
        verbose_name_plural = 'Planes de Membresía'
        ordering = ['tier_level', 'name']

    def __str__(self):
        return f"{self.name} (Nivel {self.tier_level})"


class BusinessApplication(models.Model):
    """
    Pre-registro de nuevos locatarios y locales adicionales
    antes de darlos de alta definitiva en MarketCity.
    """
    STATUS_CHOICES = [
        ('pending_email', 'Pendiente Validación Correo'),
        ('pending_review', 'En Revisión por Administración'),
        ('needs_info', 'Documentación Solicitada'),
        ('appealed', 'Apelación / Reenvío en Revisión'),
        ('approved', 'Aprobado y Dado de Alta'),
        ('rejected', 'Rechazado'),
    ]
    ENTITY_TYPE_CHOICES = [
        ('business', 'Local Comercial / Empresa'),
        ('service_provider', 'Persona Natural / Prestador de Servicios'),
        ('advertiser', 'Anunciante / Publicidad'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entity_type = models.CharField(
        max_length=25, choices=ENTITY_TYPE_CHOICES, default='business', db_index=True,
        verbose_name='Tipo de Perfil / Entidad'
    )
    existing_owner = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='business_applications',
        verbose_name='Locatario existente (si agrega nuevo local)'
    )
    owner_full_name = models.CharField(max_length=140, blank=True, verbose_name='Nombre Completo Propietario')
    owner_rut = models.CharField(max_length=20, verbose_name='RUT Propietario')
    phone = models.CharField(max_length=25, verbose_name='Teléfono / WhatsApp')
    email = models.EmailField(verbose_name='Correo Electrónico')
    username = models.CharField(max_length=150, blank=True, verbose_name='Usuario Solicitado')
    password_hash = models.CharField(max_length=255, blank=True)

    business_name = models.CharField(max_length=140, verbose_name='Nombre del Comercio')
    business_rut = models.CharField(max_length=20, blank=True, verbose_name='RUT Empresa (opcional)')
    legal_name = models.CharField(max_length=160, blank=True, verbose_name='Razón Social (opcional)')
    contact_phone = models.CharField(max_length=25, blank=True, default='', verbose_name='Teléfono del Local')
    contact_email = models.EmailField(blank=True, default='', verbose_name='Correo del Local')
    whatsapp_orders_phone = models.CharField(max_length=25, blank=True, default='', verbose_name='WhatsApp Exclusivo Pedidos')
    category = models.ForeignKey(BusinessCategory, on_delete=models.SET_NULL, null=True, blank=True)
    operation_type = models.ForeignKey(OperationType, on_delete=models.SET_NULL, null=True, blank=True)
    region = models.CharField(max_length=80, blank=True, default='', verbose_name='Región')
    commune = models.CharField(max_length=80, blank=True, default='', verbose_name='Comuna')
    address = models.CharField(max_length=220, blank=True, verbose_name='Dirección Validada')
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    owner_identity_document = models.FileField(
        upload_to='applications/identity_docs/', blank=True, null=True,
        verbose_name='Cédula de Identidad / Certificado Propietario'
    )
    supporting_document = models.FileField(
        upload_to='applications/docs/', blank=True, null=True,
        verbose_name='Documento de Respaldo (Patente / Inicio Actividades / Foto)'
    )
    email_verification_code = models.CharField(max_length=12, blank=True)
    email_verification_token = models.CharField(max_length=64, blank=True)
    email_verified = models.BooleanField(default=False)
    is_public_profile = models.BooleanField(default=True, verbose_name='Publicar perfil en Explorador público')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending_review')
    admin_notes = models.TextField(blank=True, verbose_name='Notas / Documentos solicitados por SuperAdmin')
    appeal_message = models.TextField(blank=True, default='', verbose_name='Mensaje de Apelación / Reenvío')
    appealed_at = models.DateTimeField(null=True, blank=True, verbose_name='Fecha de Apelación')
    created_business = models.OneToOneField(
        'Business', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='source_application'
    )
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_applications'
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Pre-Registro / Postulación de Local'
        verbose_name_plural = 'Pre-Registros / Postulaciones de Locales'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.business_name} · {self.owner_rut} ({self.get_status_display()})"


# ==============================================================================
# 2. ENTIDAD CENTRAL: COMERCIO (MULTI-TENANT)
# ==============================================================================

class Business(models.Model):
    STATUS_CHOICES = [
        ('open', 'Abierto'),
        ('closed', 'Cerrado'),
    ]
    ENTITY_TYPE_CHOICES = [
        ('business', 'Local Comercial / Empresa'),
        ('service_provider', 'Persona Natural / Prestador de Servicios'),
        ('advertiser', 'Anunciante / Publicidad'),
    ]
    BADGE_CHOICES = [
        ('', 'Sin insignia institucional'),
        ('INDAP', 'Sello Manos Campesinas · INDAP'),
        ('HUALPEN', 'Emprendedor Verificado · Municipalidad de Hualpén'),
        ('SERCOTEC', 'Programa Impulsa · Sercotec'),
        ('PRODESAL', 'Productor Local · Prodesal'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entity_type = models.CharField(
        max_length=25, choices=ENTITY_TYPE_CHOICES, default='business', db_index=True,
        verbose_name='Tipo de Perfil / Entidad'
    )
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='businesses', verbose_name='Locatario')
    name = models.CharField(max_length=140, verbose_name='Nombre Comercial')
    slug = models.SlugField(max_length=160, unique=True)
    rut = models.CharField(max_length=20, blank=True, verbose_name='RUT Empresa')
    legal_name = models.CharField(max_length=160, blank=True, verbose_name='Razón Social')

    category = models.ForeignKey(
        BusinessCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Rubro'
    )
    operation_type = models.ForeignKey(
        OperationType, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Modalidad Operativa'
    )
    membership_plan = models.ForeignKey(
        MembershipPlan, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Plan de Membresía'
    )
    screen_plan = models.ForeignKey(
        'ScreenPlan', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Plan de Pantallas Digitales'
    )
    is_public_profile = models.BooleanField(
        default=True, db_index=True,
        verbose_name='Mostrar perfil en Explorador público'
    )
    institutional_badge = models.CharField(
        max_length=30, choices=BADGE_CHOICES, blank=True, default='',
        verbose_name='Insignia Institucional'
    )

    description = models.TextField(blank=True, verbose_name='Descripción breve')
    search_tags = models.TextField(
        blank=True,
        verbose_name='Etiquetas de búsqueda (separadas por coma)',
        help_text='Ej: clavos, tornillos, herramientas, cemento, ferretería'
    )

    logo = models.ImageField(upload_to='logos/', blank=True, null=True, verbose_name='Logo')
    cover_photo = models.ImageField(upload_to='covers/', blank=True, null=True, verbose_name='Portada')

    address = models.CharField(max_length=220, blank=True, verbose_name='Dirección')
    region = models.CharField(max_length=80, default='Biobío', verbose_name='Región')
    commune = models.CharField(max_length=80, default='Hualpén', verbose_name='Comuna')
    location_reference = models.CharField(max_length=220, blank=True, verbose_name='Referencia de ubicación')
    latitude = models.FloatField(null=True, blank=True, verbose_name='Latitud')
    longitude = models.FloatField(null=True, blank=True, verbose_name='Longitud')
    last_gps_update = models.DateTimeField(null=True, blank=True, verbose_name='Última actualización GPS')

    phone_whatsapp = models.CharField(max_length=25, blank=True, verbose_name='WhatsApp exclusivo pedidos (ej: 56912345678)')
    contact_phone = models.CharField(max_length=25, blank=True, default='', verbose_name='Teléfono de Contacto del Local')
    show_contact_phone = models.BooleanField(default=False, verbose_name='Mostrar teléfono en perfil público')
    contact_email = models.EmailField(blank=True, default='', verbose_name='Correo Electrónico del Local')
    show_contact_email = models.BooleanField(default=False, verbose_name='Mostrar correo en perfil público')
    website = models.URLField(blank=True, verbose_name='Sitio web o Instagram')

    current_status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='closed', verbose_name='Estado Manual')
    auto_open = models.BooleanField(default=True, verbose_name='Apertura automática según horario')
    auto_close = models.BooleanField(default=True, verbose_name='Cierre automático según horario')
    current_shift_ends_at = models.DateTimeField(null=True, blank=True, verbose_name='Cierre de turno activo')

    table_count = models.PositiveIntegerField(default=0, verbose_name='Cantidad de Mesas')
    table_qr_auto_register = models.BooleanField(
        default=True,
        verbose_name='Auto-identificar mesa al escanear QR (sin formulario)'
    )
    enable_kitchen_module = models.BooleanField(default=False, verbose_name='Módulo Cocina (KDS) activo')
    enable_bar_module = models.BooleanField(default=False, verbose_name='Módulo Barra / Pase activo')
    bar_mode = models.CharField(
        max_length=20,
        choices=[
            ('station', 'Estación de Bebidas / Barra'),
            ('expediter', 'Pase Intermedio / Entrega'),
            ('both', 'Estación + Pase Intermedio'),
        ],
        default='both',
        verbose_name='Modo de Barra',
    )
    enable_qr_table_orders = models.BooleanField(default=True, verbose_name='Módulo QR Autoservicio en Mesa activo')
    qr_expiration_minutes = models.PositiveSmallIntegerField(default=20, verbose_name='Expiración pedidos QR (minutos)')
    enable_cashier_module = models.BooleanField(default=False, verbose_name='Módulo Caja / POS de Cobro activo')
    allow_waiter_checkout = models.BooleanField(default=True, verbose_name='Permitir cobro directo a Garzones')
    pos_default_tip_pct = models.PositiveSmallIntegerField(default=10, verbose_name='Propina sugerida POS (%)')
    pos_allow_quick_sale = models.BooleanField(default=True, verbose_name='Caja POS: Permitir Venta Rápida')
    pos_allow_void_order = models.BooleanField(default=True, verbose_name='Caja POS: Permitir Anulación a Cajeros')
    kds_warning_minutes = models.PositiveSmallIntegerField(default=10, verbose_name='KDS: Alerta amarilla (min)')
    kds_danger_minutes = models.PositiveSmallIntegerField(default=20, verbose_name='KDS: Alerta roja (min)')
    kds_ready_limit = models.PositiveSmallIntegerField(default=12, verbose_name='KDS: Máximo tickets listos visibles')
    display_refresh_seconds = models.PositiveSmallIntegerField(default=8, verbose_name='Pantalla Pedidos: Refresco (seg)')
    display_show_customer_name = models.BooleanField(default=True, verbose_name='Pantalla Pedidos: Mostrar nombre/mesa')
    display_sound_enabled = models.BooleanField(default=True, verbose_name='Pantalla Pedidos: Alerta sonora')
    pos_terminal_token = models.CharField(max_length=48, blank=True, default='', verbose_name='Token Terminal Compartido POS')
    printer_paper_width = models.CharField(
        max_length=10,
        choices=[('80mm', '80mm (Térmica estándar)'), ('58mm', '58mm (Compacta)')],
        default='80mm',
        verbose_name='Ancho de papel impresora',
    )
    printer_auto_print_kitchen = models.BooleanField(default=False, verbose_name='Auto-imprimir comanda en Cocina')
    printer_auto_print_bar = models.BooleanField(default=False, verbose_name='Auto-imprimir comanda en Barra')
    printer_header_note = models.CharField(max_length=120, blank=True, default='', verbose_name='Nota cabecera comanda')
    enable_loyalty_module = models.BooleanField(default=True, verbose_name='Módulo Fidelización (Seguidores, Misiones y Cupones) activo')
    enable_stories_module = models.BooleanField(default=False, verbose_name='Módulo Historias / Estados activo (próximamente)')
    enable_digital_screens_module = models.BooleanField(default=False, verbose_name='Módulo Pantallas Digitales TV activo')
    extra_screen_slots = models.PositiveSmallIntegerField(default=0, verbose_name='Cupos de pantallas adicionales asignados')
    accepts_dine_in = models.BooleanField(default=True, verbose_name='Consumo en Local / Mesa')
    accepts_pickup = models.BooleanField(default=True, verbose_name='Retiro en Local / Ventanilla')
    accepts_delivery = models.BooleanField(default=False, verbose_name='Despacho a Domicilio Propio')
    uber_eats_url = models.URLField(blank=True, verbose_name='Enlace Uber Eats')
    pedidosya_url = models.URLField(blank=True, verbose_name='Enlace PedidosYa')

    accepts_cash = models.BooleanField(default=True, verbose_name='Local: Acepta Efectivo')
    accepts_transfer = models.BooleanField(default=True, verbose_name='Local: Acepta Transferencia')
    accepts_card = models.BooleanField(default=True, verbose_name='Local: Acepta Tarjeta / Redcompra')

    web_accepts_cash = models.BooleanField(default=False, verbose_name='Web: Acepta Efectivo')
    web_accepts_transfer = models.BooleanField(default=True, verbose_name='Web: Acepta Transferencia')
    web_accepts_card = models.BooleanField(default=False, verbose_name='Web: Acepta Tarjeta')
    web_payment_link_url = models.URLField(blank=True, default='', verbose_name='Web: Enlace de Pago Externo')
    web_payment_link_label = models.CharField(max_length=60, blank=True, default='Pagar en línea', verbose_name='Web: Texto Enlace de Pago')

    wa_accepts_cash = models.BooleanField(default=True, verbose_name='WhatsApp: Acepta Efectivo')
    wa_accepts_transfer = models.BooleanField(default=True, verbose_name='WhatsApp: Acepta Transferencia')
    wa_accepts_card = models.BooleanField(default=False, verbose_name='WhatsApp: Acepta Tarjeta')

    bank_details = models.TextField(blank=True, verbose_name='Datos de Transferencia (solo uso interno post-confirmación)')

    admin_show_catalog = models.BooleanField(null=True, blank=True, verbose_name='Override Admin: Catálogo')
    admin_show_prices = models.BooleanField(null=True, blank=True, verbose_name='Override Admin: Precios')
    admin_show_promos = models.BooleanField(null=True, blank=True, verbose_name='Override Admin: Promos')
    admin_show_orders = models.BooleanField(null=True, blank=True, verbose_name='Override Admin: Pedidos Web/WA')
    admin_show_table_orders = models.BooleanField(null=True, blank=True, verbose_name='Override Admin: Pedidos Local/Mesas')
    admin_show_waiter_panel = models.BooleanField(null=True, blank=True, verbose_name='Override Admin: Panel Garzones')
    admin_show_ads = models.BooleanField(null=True, blank=True, verbose_name='Override Admin: Publicidad')

    show_catalog = models.BooleanField(default=True, verbose_name='Locatario: Mostrar Catálogo')
    show_prices = models.BooleanField(default=True, verbose_name='Locatario: Mostrar Precios')
    show_promos = models.BooleanField(default=True, verbose_name='Locatario: Mostrar Promos')
    show_orders = models.BooleanField(default=True, verbose_name='Locatario: Activar Pedidos Web/WA')
    show_web_orders = models.BooleanField(default=True, verbose_name='Locatario: Activar Pedido Web (usuarios registrados)')
    show_whatsapp_orders = models.BooleanField(default=True, verbose_name='Locatario: Activar Pedido por WhatsApp')
    show_table_orders = models.BooleanField(default=False, verbose_name='Locatario: Activar Pedidos Local/Mesas')
    show_waiter_panel = models.BooleanField(default=False, verbose_name='Locatario: Activar Panel Garzones')
    require_staff_email_token = models.BooleanField(default=True, verbose_name='Locatario: Exigir código por correo al personal')

    is_approved = models.BooleanField(default=True, verbose_name='Aprobado por Market City App')
    is_featured = models.BooleanField(default=False, verbose_name='Destacado en Directorio')
    is_active = models.BooleanField(default=True, verbose_name='Comercio Activo')
    admin_notes = models.TextField(blank=True, default='', verbose_name='Último mensaje / Motivo de Administración')
    reviewed_at = models.DateTimeField(null=True, blank=True, verbose_name='Fecha última revisión admin')
    appeal_pending = models.BooleanField(default=False, verbose_name='Apelación pendiente de revisión')
    appeal_message = models.TextField(blank=True, default='', verbose_name='Mensaje de apelación del locatario')
    appealed_at = models.DateTimeField(null=True, blank=True, verbose_name='Fecha apelación')
    allow_appeal_upload = models.BooleanField(default=True, verbose_name='Permitir adjuntar documento en apelación')
    supporting_document = models.FileField(
        upload_to='business_docs/',
        blank=True,
        null=True,
        verbose_name='Documento de Respaldo / Inicio de Actividades',
    )
    supporting_document_uploaded_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Fecha adjunto documento de respaldo',
    )
    google_reviews_url = models.URLField(
        blank=True,
        default='',
        verbose_name='Enlace a Reseñas / Ficha Google',
    )
    google_place_id = models.CharField(
        max_length=120,
        blank=True,
        default='',
        verbose_name='Google Place ID (opcional)',
    )
    google_rating = models.DecimalField(
        max_digits=2,
        decimal_places=1,
        null=True,
        blank=True,
        verbose_name='Calificación Google (ej. 4.8)',
    )
    google_reviews_count = models.PositiveIntegerField(
        default=0,
        verbose_name='Cantidad de Reseñas Google',
    )
    google_reviews_synced_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Última sincronización Google',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Comercio'
        verbose_name_plural = 'Comercios'
        ordering = ['-is_featured', 'name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.is_approved:
            self.is_active = False
            if kwargs.get('update_fields') is not None:
                uf = set(kwargs['update_fields'])
                uf.add('is_active')
                kwargs['update_fields'] = list(uf)

        if not self.slug:
            base_slug = slugify(self.name) or 'comercio'
            slug = base_slug
            counter = 1
            while Business.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug

        if self.logo and hasattr(self.logo, 'file') and not str(self.logo.name).endswith('.webp'):
            compressed = compress_to_webp(self.logo, max_width=600, quality=85)
            if compressed:
                self.logo.save(compressed.name, compressed, save=False)

        if self.cover_photo and hasattr(self.cover_photo, 'file') and not str(self.cover_photo.name).endswith('.webp'):
            compressed = compress_to_webp(self.cover_photo, max_width=1000, quality=82)
            if compressed:
                self.cover_photo.save(compressed.name, compressed, save=False)

        super().save(*args, **kwargs)

    @property
    def logo_url_or_default(self):
        if self.logo:
            try:
                return self.logo.url
            except Exception:
                pass
        return static('img/default_logo.svg')

    @property
    def cover_url_or_default(self):
        if self.cover_photo:
            try:
                return self.cover_photo.url
            except Exception:
                pass
        return static('img/default_cover.svg')

    def _is_global_module_enabled(self, code, default_val=True):
        return SystemModuleVersion.is_enabled_for(code, business=self, default=default_val)

    def has_module(self, code, default_val=True):
        """Evalúa si un módulo (global o en piloto) está habilitado para este comercio."""
        return SystemModuleVersion.is_enabled_for(code, business=self, default=default_val)

    def _eval_capability(self, admin_override, plan_attr, default_val=True, global_code=None):
        if global_code and not self._is_global_module_enabled(global_code, default_val=True):
            return False
        if admin_override is not None:
            return bool(admin_override)
        if self.membership_plan:
            return bool(getattr(self.membership_plan, plan_attr, default_val))
        return default_val

    @property
    def can_use_catalog(self):
        return self._eval_capability(self.admin_show_catalog, 'can_use_catalog', True, 'mod_catalog')

    @property
    def can_use_prices(self):
        return self._eval_capability(self.admin_show_prices, 'can_use_prices', True, 'mod_prices')

    @property
    def can_use_promos(self):
        return self._eval_capability(self.admin_show_promos, 'can_use_promos', True, 'mod_promos')

    @property
    def can_use_orders(self):
        return self._eval_capability(self.admin_show_orders, 'can_use_orders', True, 'mod_orders')

    @property
    def can_use_table_orders(self):
        return self._eval_capability(self.admin_show_table_orders, 'allow_table_orders', False, 'mod_table_orders')

    @property
    def can_use_waiter_panel(self):
        return self._eval_capability(self.admin_show_waiter_panel, 'allow_waiter_panel', False, 'mod_waiter_panel')

    @property
    def can_use_kitchen(self):
        return self._eval_capability(None, 'allow_kitchen_module', True, 'mod_kitchen')

    @property
    def can_use_bar(self):
        return self._eval_capability(None, 'allow_bar_module', True, 'mod_bar')

    @property
    def can_use_cashier(self):
        return self._eval_capability(None, 'allow_cashier_module', True, 'mod_cashier')

    @property
    def can_use_loyalty(self):
        return self._eval_capability(None, 'allow_loyalty_module', True, 'mod_loyalty')

    @property
    def can_use_stories(self):
        return self._eval_capability(None, 'allow_stories_module', False, 'mod_stories')

    @property
    def can_use_digital_screens(self):
        return self._eval_capability(None, 'allow_digital_screens', True, 'mod_digital_screens')

    @property
    def is_digital_screens_enabled(self):
        return bool(self.enable_digital_screens_module and self.can_use_digital_screens)

    @property
    def max_allowed_screens(self):
        if self.screen_plan and self.screen_plan.is_active:
            base = self.screen_plan.free_screens_included
        elif self.membership_plan:
            base = getattr(self.membership_plan, 'max_free_screens', 1)
        else:
            base = 1
        return max(0, int(base) + int(self.extra_screen_slots or 0))

    @property
    def is_kitchen_enabled(self):
        return bool(self.enable_kitchen_module and self.can_use_kitchen)

    @property
    def is_bar_enabled(self):
        return bool(self.enable_bar_module and self.can_use_bar)

    @property
    def is_qr_table_orders_enabled(self):
        return bool(self.enable_qr_table_orders and self.can_use_table_orders and self._is_global_module_enabled('mod_qr_table_orders', default_val=True))

    @property
    def is_cashier_enabled(self):
        return bool(self.enable_cashier_module and self.can_use_cashier)

    @property
    def is_loyalty_enabled(self):
        return bool(self.enable_loyalty_module and self.can_use_loyalty)

    @property
    def is_stories_enabled(self):
        return bool(self.enable_stories_module and self.can_use_stories)

    @property
    def is_service_provider(self):
        return self.entity_type == 'service_provider'

    @property
    def is_advertiser(self):
        return self.entity_type == 'advertiser'

    @property
    def has_active_catalog(self):
        if self.is_advertiser:
            return False
        return self.can_use_catalog and self.show_catalog

    @property
    def has_visible_catalog(self):
        return self.has_active_catalog and self.products.filter(is_available=True).exists()

    @property
    def has_active_prices(self):
        return self.has_active_catalog and self.can_use_prices and self.show_prices

    @property
    def has_active_promos(self):
        return self.can_use_promos and self.show_promos

    @property
    def has_active_orders(self):
        if self.is_advertiser:
            return False
        return (
            self.has_active_prices
            and self.can_use_orders
            and self.show_orders
            and (self.show_web_orders or self.show_whatsapp_orders)
        )

    @property
    def has_active_web_orders(self):
        if self.is_advertiser:
            return False
        if not SystemModuleVersion.is_enabled_for('mod_web_orders', business=self, default=True):
            return False
        return self.has_active_prices and self.can_use_orders and self.show_orders and self.show_web_orders

    @property
    def has_active_whatsapp_orders(self):
        if self.is_advertiser:
            return False
        if not SystemModuleVersion.is_enabled_for('mod_whatsapp_orders', business=self, default=True):
            return False
        return (
            self.has_active_prices
            and self.can_use_orders
            and self.show_orders
            and self.show_whatsapp_orders
            and bool(self.phone_whatsapp)
        )

    @property
    def has_active_table_orders(self):
        if self.is_advertiser or self.is_service_provider:
            return False
        return self.has_active_catalog and self.can_use_table_orders and self.show_table_orders

    @property
    def has_active_waiter_panel(self):
        if self.is_advertiser or self.is_service_provider:
            return False
        return self.can_use_waiter_panel and self.show_waiter_panel

    @property
    def can_waiter_checkout(self):
        """Si Caja POS está apagada el garzón siempre cobra; si está activa depende de allow_waiter_checkout."""
        if not self.is_cashier_enabled:
            return True
        return bool(self.allow_waiter_checkout)

    @property
    def has_any_pos_module(self):
        return any([
            self.has_active_waiter_panel,
            self.is_kitchen_enabled,
            self.is_bar_enabled,
            self.is_cashier_enabled,
        ])

    @property
    def can_manage_pos_staff(self):
        if self.is_advertiser or self.is_service_provider:
            return False
        return any([
            self.can_use_waiter_panel,
            self.can_use_kitchen,
            self.can_use_bar,
            self.can_use_cashier,
        ])

    def ensure_pos_terminal_token(self, force=False):
        if force or not self.pos_terminal_token:
            self.pos_terminal_token = uuid.uuid4().hex[:24]
            self.save(update_fields=['pos_terminal_token'])
        return self.pos_terminal_token

    def get_allowed_payment_methods(self, channel='web'):
        allowed = []
        if channel == 'table':
            if self.accepts_cash:
                allowed.append('cash')
            if self.accepts_transfer:
                allowed.append('transfer')
            if self.accepts_card:
                allowed.append('card')
        elif channel == 'whatsapp':
            if self.wa_accepts_cash:
                allowed.append('cash')
            if self.wa_accepts_transfer:
                allowed.append('transfer')
            if self.wa_accepts_card:
                allowed.append('card')
        else:
            if self.web_accepts_cash:
                allowed.append('cash')
            if self.web_accepts_transfer:
                allowed.append('transfer')
            if self.web_accepts_card:
                allowed.append('card')
            if self.web_payment_link_url and SystemModuleVersion.is_enabled_for('mod_payment_links', business=self, default=True):
                allowed.append('payment_link')
        return allowed

    @property
    def should_show_ads(self):
        if not self._is_global_module_enabled('mod_ads', default_val=True):
            return False
        if self.admin_show_ads is not None:
            return bool(self.admin_show_ads)
        if self.membership_plan:
            return not bool(self.membership_plan.hide_ads)
        return True

    @property
    def is_dynamic_status(self):
        if self.operation_type and self.operation_type.is_dynamic_gps:
            return True
        if self.current_shift_ends_at:
            return True
        return False

    @property
    def live_status(self):
        if not self.is_approved or not self.is_active:
            return {
                'state': 'closed',
                'label': 'NO DISPONIBLE',
                'detail': 'Pendiente de aprobación' if not self.is_approved else 'Local pausado / inactivo',
                'closes_at': '',
                'opens_next': '',
                'is_open': False,
            }

        now_local = timezone.localtime(timezone.now())
        today_date = now_local.date()

        special_closed = self.special_closures.filter(
            date=today_date,
            is_closed_all_day=True
        ).exists()

        if self.current_status == 'open' and self.current_shift_ends_at:
            shift_end = timezone.localtime(self.current_shift_ends_at)
            if now_local < shift_end:
                mins_left = int((shift_end - now_local).total_seconds() // 60)
                if mins_left <= 40:
                    return {
                        'state': 'closing_soon',
                        'label': 'CIERRA PRONTO',
                        'detail': f'Cierra a las {shift_end.strftime("%H:%M")}',
                        'closes_at': shift_end.strftime('%H:%M'),
                        'opens_next': '',
                        'is_open': True,
                    }
                return {
                    'state': 'open',
                    'label': 'ABIERTO AHORA',
                    'detail': f'Hasta las {shift_end.strftime("%H:%M")}',
                    'closes_at': shift_end.strftime('%H:%M'),
                    'opens_next': '',
                    'is_open': True,
                }
            else:
                if self.auto_close:
                    self.current_status = 'closed'
                    self.current_shift_ends_at = None
                    Business.objects.filter(pk=self.pk).update(
                        current_status='closed',
                        current_shift_ends_at=None
                    )

        weekday = now_local.isoweekday()
        if not special_closed and self.auto_open:
            today_schedules = self.schedules.filter(day=weekday, is_closed=False).order_by('opening_time')
            for sch in today_schedules:
                start_dt = timezone.make_aware(
                    datetime.combine(today_date, sch.opening_time),
                    timezone.get_current_timezone()
                )
                end_date = today_date + timedelta(days=1) if sch.closing_time <= sch.opening_time else today_date
                end_dt = timezone.make_aware(
                    datetime.combine(end_date, sch.closing_time),
                    timezone.get_current_timezone()
                )

                if start_dt <= now_local < end_dt:
                    mins_left = int((end_dt - now_local).total_seconds() // 60)
                    if mins_left <= 40:
                        return {
                            'state': 'closing_soon',
                            'label': 'CIERRA PRONTO',
                            'detail': f'Cierra a las {end_dt.strftime("%H:%M")}',
                            'closes_at': end_dt.strftime('%H:%M'),
                            'opens_next': '',
                            'is_open': True,
                        }
                    return {
                        'state': 'open',
                        'label': 'ABIERTO AHORA',
                        'detail': f'Hasta las {end_dt.strftime("%H:%M")}',
                        'closes_at': end_dt.strftime('%H:%M'),
                        'opens_next': '',
                        'is_open': True,
                    }

                if now_local < start_dt:
                    mins_to_open = int((start_dt - now_local).total_seconds() // 60)
                    if mins_to_open <= 30:
                        return {
                            'state': 'opening_soon',
                            'label': 'ABRE PRONTO',
                            'detail': f'Abre hoy a las {start_dt.strftime("%H:%M")}',
                            'closes_at': '',
                            'opens_next': f'hoy a las {start_dt.strftime("%H:%M")}',
                            'is_open': False,
                        }

        if self.current_status == 'open' and not self.current_shift_ends_at and not self.auto_open:
            return {
                'state': 'open',
                'label': 'ABIERTO AHORA',
                'detail': 'Atención en curso',
                'closes_at': '',
                'opens_next': '',
                'is_open': True,
            }

        opens_next_str = ''
        for offset in range(0, 8):
            check_date = today_date + timedelta(days=offset)
            if self.special_closures.filter(date=check_date, is_closed_all_day=True).exists():
                continue
            check_weekday = check_date.isoweekday()
            day_schs = self.schedules.filter(day=check_weekday, is_closed=False).order_by('opening_time')
            for sch in day_schs:
                candidate_start = timezone.make_aware(
                    datetime.combine(check_date, sch.opening_time),
                    timezone.get_current_timezone()
                )
                if candidate_start > now_local:
                    if offset == 0:
                        opens_next_str = f"hoy a las {sch.opening_time.strftime('%H:%M')}"
                    elif offset == 1:
                        opens_next_str = f"mañana a las {sch.opening_time.strftime('%H:%M')}"
                    else:
                        opens_next_str = f"el {DIAS_SEMANA_ES[check_weekday]} a las {sch.opening_time.strftime('%H:%M')}"
                    break
            if opens_next_str:
                break

        detail_msg = f"Abre {opens_next_str}" if opens_next_str else "Sin horario próximo programado"
        return {
            'state': 'closed',
            'label': 'CERRADO',
            'detail': detail_msg,
            'closes_at': '',
            'opens_next': opens_next_str,
            'is_open': False,
        }


class BusinessStaff(models.Model):
    """Personal / Garzones asignados exclusivamente a un comercio específico."""
    STAFF_ROLE_CHOICES = [
        ('waiter', 'Garzón / Toma de Pedidos'),
        ('supervisor', 'Encargado de Salón'),
        ('kitchen', 'Cocina / Preparación'),
        ('bar', 'Barra / Pase de Entrega'),
        ('cashier', 'Caja / Cobro'),
    ]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='staff_members', verbose_name='Comercio')
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='business_staff_roles', verbose_name='Usuario (legacy)')
    username = models.CharField(max_length=80, default='', verbose_name='Usuario de Acceso')
    password_hash = models.CharField(max_length=255, blank=True, default='', verbose_name='Hash de Contraseña')
    first_name = models.CharField(max_length=120, blank=True, default='', verbose_name='Nombre')
    email = models.EmailField(blank=True, default='', verbose_name='Correo para Token de Turno')
    staff_role = models.CharField(max_length=20, choices=STAFF_ROLE_CHOICES, default='waiter', verbose_name='Rol Principal')
    extra_roles = models.CharField(max_length=120, blank=True, default='', verbose_name='Roles adicionales')
    require_email_token = models.BooleanField(default=True, verbose_name='Exigir token por correo al iniciar turno')
    is_active = models.BooleanField(default=True, verbose_name='Activo')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Personal / Garzón del Local'
        verbose_name_plural = 'Personal / Garzones del Local'
        unique_together = ('business', 'username')
        ordering = ['business__name', 'username']

    @property
    def roles_list(self):
        codes = [self.staff_role] if self.staff_role else []
        for r in (self.extra_roles or '').split(','):
            r = r.strip()
            if r and r not in codes:
                codes.append(r)
        return codes

    @property
    def roles_labels_display(self):
        labels_map = dict(self.STAFF_ROLE_CHOICES)
        return ' + '.join(labels_map.get(r, r) for r in self.roles_list) or self.get_staff_role_display()

    def __str__(self):
        label = self.username or (self.user.username if self.user else 'Sin usuario')
        return f"{label} · {self.get_staff_role_display()} ({self.business.name})"


# ==============================================================================
# 3. HORARIOS, CIERRES ESPECIALES, BITÁCORA Y ENLACES
# ==============================================================================

class BusinessSchedule(models.Model):
    DAY_CHOICES = [
        (1, 'Lunes'),
        (2, 'Martes'),
        (3, 'Miércoles'),
        (4, 'Jueves'),
        (5, 'Viernes'),
        (6, 'Sábado'),
        (7, 'Domingo'),
    ]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='schedules')
    day = models.PositiveSmallIntegerField(choices=DAY_CHOICES)
    opening_time = models.TimeField()
    closing_time = models.TimeField()
    is_closed = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Horario Semanal'
        verbose_name_plural = 'Horarios Semanales'
        ordering = ['day', 'opening_time']

    def __str__(self):
        if self.is_closed:
            return f"{self.business.name} - {self.get_day_display()}: Cerrado"
        return f"{self.business.name} - {self.get_day_display()}: {self.opening_time.strftime('%H:%M')} a {self.closing_time.strftime('%H:%M')}"


class SpecialClosure(models.Model):
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='special_closures')
    date = models.DateField(verbose_name='Fecha')
    reason = models.CharField(max_length=140, blank=True, verbose_name='Motivo (ej. Feriado, Mantención)')
    is_closed_all_day = models.BooleanField(default=True, verbose_name='Cerrado todo el día')

    class Meta:
        verbose_name = 'Cierre Especial / Feriado'
        verbose_name_plural = 'Cierres Especiales / Feriados'
        ordering = ['date']

    def __str__(self):
        return f"{self.business.name} · {self.date} ({self.reason or 'Cerrado'})"


class OperatingLog(models.Model):
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='operating_logs')
    opened_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=160, blank=True)

    class Meta:
        verbose_name = 'Bitácora de Operación'
        verbose_name_plural = 'Bitácoras de Operación'
        ordering = ['-opened_at']

    def __str__(self):
        return f"{self.business.name} · Apertura {timezone.localtime(self.opened_at).strftime('%d/%m %H:%M')}"


class BusinessLink(models.Model):
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='links')
    label = models.CharField(max_length=60)
    url = models.URLField()
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = 'Enlace Externo'
        verbose_name_plural = 'Enlaces Externos'
        ordering = ['order', 'id']

    def __str__(self):
        return f"{self.business.name} - {self.label}"


# ==============================================================================
# 4. CATÁLOGO DE PRODUCTOS Y PROMOCIONES
# ==============================================================================

class ProductCategory(models.Model):
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='product_categories')
    parent = models.ForeignKey(
        'self', on_delete=models.CASCADE, null=True, blank=True,
        related_name='subcategories', verbose_name='Categoría Padre (opcional)'
    )
    name = models.CharField(max_length=80)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = 'Categoría de Carta'
        verbose_name_plural = 'Categorías de Carta'
        ordering = ['order', 'name']

    def __str__(self):
        if self.parent:
            return f"{self.business.name} · {self.parent.name} > {self.name}"
        return f"{self.business.name} · {self.name}"


class Product(models.Model):
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='products')
    category = models.ForeignKey(
        ProductCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='products'
    )
    name = models.CharField(max_length=140, verbose_name='Nombre del Producto')
    description = models.TextField(blank=True, verbose_name='Descripción / Ingredientes')
    base_price = models.PositiveIntegerField(default=0, verbose_name='Precio Base (CLP)')
    image = models.ImageField(upload_to='products/', blank=True, null=True, verbose_name='Fotografía')
    is_available = models.BooleanField(default=True, verbose_name='Disponible en Stock')
    is_star_item = models.BooleanField(default=False, verbose_name='Producto Estrella')
    prep_station = models.CharField(
        max_length=15,
        choices=[('kitchen', 'Cocina'), ('bar', 'Barra')],
        default='kitchen',
        verbose_name='Estación de Preparación',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Producto'
        verbose_name_plural = 'Productos'
        ordering = ['-is_star_item', 'name']

    def __str__(self):
        return f"{self.name} (${self.base_price})"

    def save(self, *args, **kwargs):
        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1000, quality=82)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)
        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1000, quality=82)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)

        super().save(*args, **kwargs)

    @property
    def image_url_or_default(self):
        if self.image:
            try:
                return self.image.url
            except Exception:
                pass
        return static('img/default_product.svg')

    @property
    def active_promo(self):
        now = timezone.now()
        return self.promotions.filter(
            is_active=True,
            valid_from__lte=now,
            valid_until__gte=now
        ).order_by('promo_price').first()


class ProductComponent(models.Model):
    parent_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='components')
    component_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='used_in_combos')
    quantity = models.DecimalField(max_digits=8, decimal_places=2, default=1)

    class Meta:
        verbose_name = 'Componente de Producto (BOM)'
        verbose_name_plural = 'Componentes de Productos (BOM)'

    def __str__(self):
        return f"{self.parent_product.name} <- {self.quantity}x {self.component_product.name}"


def round_half_up_int(numerator, denominator):
    """Redondeo entero sin decimales: fracción >= 0.5 sube, < 0.5 baja."""
    if not denominator:
        return 0
    quotient, remainder = divmod(int(numerator), int(denominator))
    if remainder * 2 >= int(denominator):
        return quotient + 1
    return quotient


class Promotion(models.Model):
    PROMO_TYPE_CHOICES = [
        ('daily_deal', 'Oferta del Día'),
        ('happy_hour', 'Hora Valle'),
        ('rescue_pack', 'Lote de Rescate / Cierre'),
        ('combo_2x1', 'Combo / 2x1 Multi-Producto'),
    ]
    CHANNEL_CHOICES = [
        ('all', 'Todas (Local y Web)'),
        ('local_only', 'Exclusiva en Local'),
        ('web_only', 'Solo Web'),
        ('marketcity_only', 'Exclusiva MarketCity'),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='promotions')
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='promotions'
    )
    title = models.CharField(max_length=140, verbose_name='Título de la Oferta')
    description = models.TextField(blank=True, verbose_name='Detalle de la Promoción')
    promo_type = models.CharField(max_length=25, choices=PROMO_TYPE_CHOICES, default='daily_deal')
    channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES, default='all', verbose_name='Canal de Validez')
    original_price = models.PositiveIntegerField(default=0, verbose_name='Precio Normal (CLP)')
    discount_pct = models.PositiveSmallIntegerField(default=0, verbose_name='Porcentaje Descuento (%)')
    promo_price = models.PositiveIntegerField(default=0, verbose_name='Precio Oferta Final (CLP)')
    stock_limit = models.PositiveIntegerField(null=True, blank=True, verbose_name='Cupos disponibles (opcional)')
    valid_from = models.DateTimeField(default=timezone.now, verbose_name='Válida desde')
    valid_until = models.DateTimeField(verbose_name='Válida hasta')
    is_active = models.BooleanField(default=True, verbose_name='Activa')
    is_sponsored = models.BooleanField(default=False, verbose_name='Oferta Patrocinada (Pagada)')
    sponsored_until = models.DateTimeField(null=True, blank=True, verbose_name='Patrocinio válido hasta (opcional)')
    priority_weight = models.PositiveSmallIntegerField(default=0, verbose_name='Prioridad extra (mayor = más arriba)')
    image = models.ImageField(upload_to='promotions/', blank=True, null=True, verbose_name='Imagen de la Oferta / Rescate')

    class Meta:
        verbose_name = 'Promoción / Lote de Rescate'
        verbose_name_plural = 'Promociones / Lotes de Rescate'
        ordering = ['valid_until']

    def __str__(self):
        return f"{self.title} ({self.business.name})"

    def save(self, *args, **kwargs):
        if self.product and self.original_price == 0:
            self.original_price = self.product.base_price

        if self.original_price > 0:
            if self.discount_pct > 0 and self.promo_price == 0:
                pct = min(int(self.discount_pct), 100)
                self.promo_price = max(0, round_half_up_int(self.original_price * (100 - pct), 100))
            elif self.promo_price > 0 and self.discount_pct == 0 and self.promo_price < self.original_price:
                saved = self.original_price - self.promo_price
                self.discount_pct = min(100, max(0, round_half_up_int(saved * 100, self.original_price)))

        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1000, quality=82)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)

        super().save(*args, **kwargs)

    @property
    def is_expired(self):
        return timezone.now() > self.valid_until

    @property
    def is_sponsored_active(self):
        if not self.is_sponsored:
            return False
        if self.sponsored_until and timezone.now() > self.sponsored_until:
            return False
        return True

    @property
    def latest_ad(self):
        return self.ad_banners.order_by('-id').first()

    @property
    def is_currently_valid(self):
        now = timezone.now()
        if not self.is_active:
            return False
        if self.stock_limit is not None and self.stock_limit <= 0:
            return False
        return self.valid_from <= now <= self.valid_until

    @property
    def image_url(self):
        if self.image:
            try:
                return self.image.url
            except Exception:
                pass
        if self.product and self.product.image:
            try:
                return self.product.image.url
            except Exception:
                pass
        for item in self.items.select_related('product').all():
            if item.product and item.product.image:
                try:
                    return item.product.image.url
                except Exception:
                    pass
        if self.business and self.business.cover_photo:
            try:
                return self.business.cover_photo.url
            except Exception:
                pass
        return ''


class PromotionItem(models.Model):
    promotion = models.ForeignKey(Promotion, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='promotion_items')
    quantity = models.PositiveSmallIntegerField(default=1)

    class Meta:
        verbose_name = 'Ítem de Promoción'
        verbose_name_plural = 'Ítems de Promoción'

    def __str__(self):
        return f"{self.quantity}x {self.product.name} en {self.promotion.title}"


# ==============================================================================
# 5. PEDIDOS, CLIENTES, PUBLICIDAD SEGMENTADA Y TELEMETRÍA
# ==============================================================================

class CustomerProfile(models.Model):
    phone = models.CharField(max_length=25, unique=True)
    name = models.CharField(max_length=120, blank=True)
    rut = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Perfil de Cliente'
        verbose_name_plural = 'Perfiles de Clientes'

    def __str__(self):
        return f"{self.name or 'Cliente'} ({self.phone})"


def generate_order_code():
    chars = string.ascii_uppercase + string.digits
    return 'MC-' + ''.join(random.choices(chars, k=5))


class Order(models.Model):
    DELIVERY_CHOICES = [
        ('dine_in', 'Consumo en Local / Mesa'),
        ('pickup', 'Retiro en Local / Ventanilla'),
        ('delivery', 'Despacho a Domicilio'),
    ]
    PAYMENT_CHOICES = [
        ('', 'Por definir al cierre'),
        ('cash', 'Efectivo'),
        ('transfer', 'Transferencia Bancaria'),
        ('card', 'Tarjeta / Redcompra'),
        ('payment_link', 'Enlace de Pago Externo (Web)'),
    ]
    STATUS_CHOICES = [
        ('awaiting_waiter', 'Solicitado QR · Por Validar'),
        ('qr_expired', 'QR Vencido'),
        ('pending', 'Pendiente'),
        ('preparing', 'En Preparación'),
        ('ready', 'Listo'),
        ('cancelled', 'Cancelado'),
    ]
    CHANNEL_CHOICES = [
        ('web', 'Pedido Web (Cliente Registrado)'),
        ('whatsapp', 'Pedido por WhatsApp'),
        ('table', 'Mesa / Local'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    short_code = models.CharField(max_length=12, default=generate_order_code, unique=True)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='orders')
    order_channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES, default='web', verbose_name='Canal de Origen')
    customer_user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='web_orders', verbose_name='Usuario Cliente'
    )
    whatsapp_confirmed = models.BooleanField(default=False, verbose_name='Confirmado por WhatsApp / Pago Validado')
    waiter = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='waiter_orders', verbose_name='Garzón Responsable'
    )
    waiter_staff = models.ForeignKey(
        BusinessStaff, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='staff_orders', verbose_name='Personal / Garzón (Aislado)'
    )
    initial_waiter_staff = models.ForeignKey(
        BusinessStaff, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='initiated_orders', verbose_name='Garzón que inició la mesa'
    )
    handover_notes = models.TextField(blank=True, default='', verbose_name='Historial de relevo de garzón')
    customer = models.ForeignKey(CustomerProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')

    customer_name = models.CharField(max_length=120, blank=True)
    customer_phone = models.CharField(max_length=25, blank=True)
    delivery_type = models.CharField(max_length=20, choices=DELIVERY_CHOICES, default='pickup')
    table_number = models.CharField(max_length=20, blank=True)
    delivery_address = models.CharField(max_length=220, blank=True)

    payment_method = models.CharField(max_length=20, choices=PAYMENT_CHOICES, blank=True, default='')
    payment_reference = models.CharField(max_length=80, blank=True, default='', verbose_name='Código Voucher / Transferencia')
    payment_amount = models.PositiveIntegerField(default=0, verbose_name='Con cuánto paga (Efectivo)')
    change_due = models.PositiveIntegerField(default=0, verbose_name='Vuelto calculado')
    tip_amount = models.PositiveIntegerField(default=0, verbose_name='Propina (10% opcional)')
    discount_amount = models.PositiveIntegerField(default=0, verbose_name='Descuento Cupón (CLP)')
    applied_coupon_code = models.CharField(max_length=32, blank=True, default='', verbose_name='Código Cupón Aplicado')
    total_amount = models.PositiveIntegerField(default=0, verbose_name='Total Pedido (CLP)')
    is_paid = models.BooleanField(default=False, verbose_name='¿Pagado?')
    cashier_staff = models.ForeignKey(
        BusinessStaff, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='cashier_orders', verbose_name='Cajero que registró el cobro'
    )
    void_reason = models.CharField(max_length=180, blank=True, default='', verbose_name='Motivo de anulación')
    table_closed = models.BooleanField(default=False, verbose_name='¿Mesa cerrada / liberada?')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    preparing_started_at = models.DateTimeField(null=True, blank=True, verbose_name='Inicio preparación')
    delivered_at = models.DateTimeField(null=True, blank=True, verbose_name='Hora entrega / cierre')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Pedido / Reserva'
        verbose_name_plural = 'Pedidos / Reservas'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.short_code} · {self.business.name} (${self.total_amount})"

    def recalculate_totals(self):
        subtotal_items = sum(item.subtotal for item in self.items.all())
        self.total_amount = subtotal_items + (self.tip_amount or 0)
        if self.payment_method == 'cash' and self.payment_amount >= self.total_amount:
            self.change_due = self.payment_amount - self.total_amount
        else:
            self.change_due = 0
        self.save(update_fields=['total_amount', 'change_due'])


class KitchenTicket(models.Model):
    """Comanda independiente por envío o anexo hacia Cocina o Barra."""
    STATION_CHOICES = [
        ('kitchen', 'Cocina'),
        ('bar', 'Barra'),
    ]
    STATUS_CHOICES = [
        ('pending', 'Nuevo'),
        ('preparing', 'En Preparación'),
        ('ready', 'Listo en Estación'),
        ('bar_pending', 'En Pase / Barra'),
        ('bar_ready', 'Listo para Retirar'),
        ('delivered', 'Entregado en Mesa'),
        ('cancelled', 'Cancelado'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='kitchen_tickets')
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='kitchen_tickets')
    ticket_number = models.PositiveSmallIntegerField(default=1, verbose_name='N° de Ticket en la Mesa')
    station = models.CharField(max_length=15, choices=STATION_CHOICES, default='kitchen', verbose_name='Estación')
    is_addon = models.BooleanField(default=False, verbose_name='¿Es Anexo / Adicional?')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='Estado')
    notes = models.TextField(blank=True, default='', verbose_name='Notas de la Comanda')
    created_by_staff = models.ForeignKey(
        BusinessStaff, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_tickets', verbose_name='Enviado por'
    )
    handled_by_staff = models.ForeignKey(
        BusinessStaff, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='handled_tickets', verbose_name='Atendido por'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    preparing_started_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Ticket de Cocina / Barra'
        verbose_name_plural = 'Tickets de Cocina / Barra'
        ordering = ['created_at']

    def __str__(self):
        prefix = 'ANEXO ' if self.is_addon else ''
        return f"{prefix}#{self.ticket_number} · {self.order.short_code} ({self.get_station_display()})"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    kitchen_ticket = models.ForeignKey(
        KitchenTicket, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='items', verbose_name='Ticket de Cocina / Barra'
    )
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    promotion = models.ForeignKey(Promotion, on_delete=models.SET_NULL, null=True, blank=True)
    product_name = models.CharField(max_length=140)
    description = models.TextField(blank=True)
    unit_price = models.PositiveIntegerField(default=0)
    quantity = models.PositiveSmallIntegerField(default=1)
    is_delivered = models.BooleanField(default=False, verbose_name='Entregado en mesa')
    delivered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Ítem de Pedido'
        verbose_name_plural = 'Ítems de Pedido'

    @property
    def subtotal(self):
        return self.unit_price * self.quantity

    def __str__(self):
        return f"{self.quantity}x {self.product_name}"


def generate_coupon_code():
    return 'CUP-' + uuid.uuid4().hex[:6].upper()


class BusinessFollower(models.Model):
    """Seguidor registrado de un comercio (1 usuario = 1 seguidor real)."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='followed_businesses')
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='followers')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Seguidor de Comercio'
        verbose_name_plural = 'Seguidores de Comercios'
        unique_together = ('user', 'business')
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.user.username} sigue a {self.business.name}"


class BusinessMission(models.Model):
    """Misión de fidelización creada por un comercio para premiar compras recurrentes."""
    CONDITION_TYPE_CHOICES = [
        ('any_order', 'Compras sobre monto mínimo'),
        ('category', 'Unidades de una Categoría'),
        ('product', 'Unidades de un Producto específico'),
    ]
    REWARD_TYPE_CHOICES = [
        ('fixed', 'Descuento Fijo ($)'),
        ('percent', 'Porcentaje de Descuento (%)'),
        ('free_product', 'Producto Gratis (Regalo)'),
    ]
    REDEEM_CHANNEL_CHOICES = [
        ('both', 'Pedido Web y Presencial en Local'),
        ('web', 'Solo Pedido Web'),
        ('local', 'Solo Presencial en Local (Caja / Garzón)'),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='missions')
    title = models.CharField(max_length=120, verbose_name='Título de la Misión')
    description = models.CharField(max_length=220, blank=True, default='', verbose_name='Descripción')
    condition_type = models.CharField(max_length=20, choices=CONDITION_TYPE_CHOICES, default='any_order')
    target_category = models.ForeignKey(
        ProductCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='mission_targets', verbose_name='Categoría objetivo'
    )
    target_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='mission_targets', verbose_name='Producto objetivo'
    )
    target_purchases = models.PositiveSmallIntegerField(default=3, verbose_name='Cantidad meta (compras o unidades)')
    min_amount_per_purchase = models.PositiveIntegerField(default=0, verbose_name='Monto mínimo por compra (CLP)')
    reward_type = models.CharField(max_length=15, choices=REWARD_TYPE_CHOICES, default='fixed')
    reward_value = models.PositiveIntegerField(default=2000, verbose_name='Valor del Premio ($ o %)')
    reward_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='mission_rewards', verbose_name='Producto de regalo'
    )
    required_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='mission_redeem_reqs', verbose_name='Requisito al canjear: Producto'
    )
    required_category = models.ForeignKey(
        ProductCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='mission_redeem_cat_reqs', verbose_name='Requisito al canjear: Categoría'
    )
    min_redeem_amount = models.PositiveIntegerField(default=0, verbose_name='Monto mínimo al canjear (CLP)')
    redeem_channel = models.CharField(max_length=15, choices=REDEEM_CHANNEL_CHOICES, default='both', verbose_name='Dónde se canjea')
    valid_days = models.PositiveSmallIntegerField(default=30, verbose_name='Vigencia del cupón (días)')
    starts_at = models.DateTimeField(null=True, blank=True, verbose_name='Inicio de vigencia (opcional)')
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name='Expiración de la misión (opcional)')
    max_completions_per_user = models.PositiveSmallIntegerField(
        default=0, verbose_name='Límite por cliente (0 = repetible)'
    )
    non_stackable = models.BooleanField(
        default=False, verbose_name='No acumulable con ofertas / promociones'
    )
    is_active = models.BooleanField(default=True, verbose_name='Activa')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Misión de Fidelización'
        verbose_name_plural = 'Misiones de Fidelización'
        ordering = ['-created_at']

    def is_currently_valid(self, now=None):
        now = now or timezone.now()
        if not self.is_active:
            return False
        if self.starts_at and now < self.starts_at:
            return False
        if self.expires_at and now >= self.expires_at:
            return False
        return True

    @property
    def is_expired(self):
        return bool(self.expires_at and timezone.now() >= self.expires_at)

    def __str__(self):
        return f"{self.business.name} · {self.title}"


class CustomerMissionProgress(models.Model):
    """Progreso de un usuario registrado en una misión específica."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='mission_progress')
    mission = models.ForeignKey(BusinessMission, on_delete=models.CASCADE, related_name='progress_entries')
    current_count = models.PositiveSmallIntegerField(default=0)
    completed_count = models.PositiveSmallIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Progreso de Misión'
        verbose_name_plural = 'Progresos de Misiones'
        unique_together = ('user', 'mission')


class CustomerCoupon(models.Model):
    """Cupón único emitido a un usuario por completar una misión."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=20, default=generate_coupon_code, unique=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='coupons')
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='issued_coupons')
    mission = models.ForeignKey(BusinessMission, on_delete=models.SET_NULL, null=True, blank=True)
    title = models.CharField(max_length=140)
    discount_type = models.CharField(max_length=15, choices=BusinessMission.REWARD_TYPE_CHOICES, default='fixed')
    discount_value = models.PositiveIntegerField(default=0)
    reward_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='coupon_rewards', verbose_name='Producto de regalo'
    )
    required_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='coupon_reqs', verbose_name='Producto requerido al canjear'
    )
    required_category = models.ForeignKey(
        ProductCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='coupon_cat_reqs', verbose_name='Categoría requerida al canjear'
    )
    min_redeem_amount = models.PositiveIntegerField(default=0)
    redeem_channel = models.CharField(max_length=15, choices=BusinessMission.REDEEM_CHANNEL_CHOICES, default='both')
    non_stackable = models.BooleanField(default=False, verbose_name='No acumulable con ofertas / promociones')
    expires_at = models.DateTimeField(null=True, blank=True)
    is_used = models.BooleanField(default=False)
    used_at = models.DateTimeField(null=True, blank=True)
    used_order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name='coupons_used')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Cupón de Cliente'
        verbose_name_plural = 'Cupones de Clientes'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.code} · {self.user.username} ({self.business.name})"


class AdFormat(models.Model):
    ASPECT_CHOICES = [
        ('1:1', 'Cuadrado (1:1)'),
        ('4:3', 'Horizontal (4:3)'),
        ('16:9', 'Panorámico (16:9)'),
        ('text', 'Solo Texto / Botón'),
    ]
    code = models.SlugField(max_length=40, unique=True, verbose_name='Código interno')
    name = models.CharField(max_length=100, verbose_name='Nombre del Formato')
    description = models.CharField(max_length=200, blank=True, verbose_name='Descripción / Ubicación')
    aspect_ratio = models.CharField(max_length=10, choices=ASPECT_CHOICES, default='1:1', verbose_name='Proporción')
    recommended_width = models.PositiveIntegerField(default=400, verbose_name='Ancho recomendado (px)')
    recommended_height = models.PositiveIntegerField(default=400, verbose_name='Alto recomendado (px)')
    cpc_clp = models.PositiveIntegerField(null=True, blank=True, verbose_name='Costo por clic específico (opcional)')
    cpv_clp = models.PositiveIntegerField(null=True, blank=True, verbose_name='Costo por vista específico (opcional)')
    is_active = models.BooleanField(default=True, verbose_name='Habilitado')
    order = models.PositiveSmallIntegerField(default=10, verbose_name='Orden')

    class Meta:
        verbose_name = 'Formato de Anuncio'
        verbose_name_plural = 'Formatos de Anuncios'
        ordering = ['order', 'name']

    def __str__(self):
        return f"{self.name} ({self.aspect_ratio})"

    @classmethod
    def ensure_defaults(cls):
        defaults = [
            ('directory_bottom', 'Directorio Inferior', 'Banner rotativo inferior en Explorador y Mi Cuenta', '1:1', 400, 400, 1),
            ('flash_deals', 'Ofertas Flash / Vitrina', 'Tarjeta visual 4:3 en Ofertas Flash y Vitrina', '4:3', 800, 600, 2),
            ('profile_bar', 'Barra en Perfil / Ficha', 'Banner en perfil público de comercios', '1:1', 400, 400, 3),
            ('menu_banner', 'Banner en Carta Digital', 'Banner inferior dentro de cartas digitales', '1:1', 400, 400, 4),
            ('feed_card', 'Tarjeta Destacada en Vitrina', 'Tarjeta visual amplia 4:3 en vitrina', '4:3', 800, 600, 5),
            ('dual_fixed', 'Barra Fija Dual (50% / 50%)', 'Franja fija inferior solo texto y botón', 'text', 0, 0, 6),
        ]
        for code, name, desc, aspect, w, h, order in defaults:
            cls.objects.get_or_create(
                code=code,
                defaults={
                    'name': name,
                    'description': desc,
                    'aspect_ratio': aspect,
                    'recommended_width': w,
                    'recommended_height': h,
                    'order': order,
                    'is_active': True,
                },
            )


class AdBanner(models.Model):
    SLOT_CHOICES = [
        ('any', 'General / Cualquier espacio'),
        ('directory_bottom', 'Directorio Inferior (1:1 · 400×400 px)'),
        ('profile_bar', 'Barra en Perfil / Directorio (1:1 · 400×400 px)'),
        ('menu_banner', 'Banner en Carta Digital (1:1 · 400×400 px)'),
        ('flash_deals', 'Vista Ofertas Flash Superior (1:1 · 400×400 px)'),
        ('dual_fixed', 'Barra Fija Dual (50% / 50% Solo Texto)'),
        ('feed_card', 'Tarjeta Destacada en Vitrina (4:3 · 800×600 px)'),
    ]
    APPROVAL_STATUS_CHOICES = [
        ('draft', 'Borrador'),
        ('pending_review', 'En Revisión'),
        ('approved', 'Aprobado'),
        ('rejected', 'Rechazado'),
    ]
    CTA_TYPE_CHOICES = [
        ('url', 'Enlace Web Externo'),
        ('product', 'Ir a Producto / Carta'),
        ('business', 'Ir a Ficha del Local'),
        ('whatsapp', 'Abrir WhatsApp'),
        ('contact_form', 'Formulario de Contacto'),
    ]
    REACH_SCOPE_CHOICES = [
        ('km', 'Radio en Kilómetros'),
        ('commune', 'Ciudad / Comuna'),
        ('region', 'Región'),
        ('country', 'Todo el País'),
    ]

    owner = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ad_banners', verbose_name='Anunciante (Usuario/Locatario)'
    )
    business = models.ForeignKey(
        Business, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ad_banners', verbose_name='Local Asociado (opcional)'
    )
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ad_banners', verbose_name='Producto Destacado (opcional)'
    )
    promotion = models.ForeignKey(
        Promotion, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ad_banners', verbose_name='Promoción / Rescate vinculado (opcional)'
    )
    title = models.CharField(max_length=120, verbose_name='Título del Anuncio')
    subtitle = models.CharField(max_length=200, blank=True, verbose_name='Bajada / Texto corto')
    image = models.ImageField(upload_to='ads/', blank=True, null=True, verbose_name='Banner Gráfico')
    target_url = models.URLField(verbose_name='Enlace de destino')
    cta_type = models.CharField(max_length=20, choices=CTA_TYPE_CHOICES, default='url', verbose_name='Tipo de Botón de Acción')
    cta_text = models.CharField(max_length=40, default='Conocer más', verbose_name='Texto del Botón')
    slot = models.CharField(max_length=30, choices=SLOT_CHOICES, default='any', verbose_name='Espacio en Interfaz')
    keywords = models.CharField(max_length=255, blank=True, verbose_name='Palabras clave (separadas por coma)')
    reach_scope = models.CharField(max_length=20, choices=REACH_SCOPE_CHOICES, default='country', verbose_name='Alcance Territorial')
    reach_radius_km = models.PositiveSmallIntegerField(default=10, verbose_name='Radio en kilómetros')
    center_lat = models.FloatField(null=True, blank=True, verbose_name='Latitud centro')
    center_lng = models.FloatField(null=True, blank=True, verbose_name='Longitud centro')
    is_dual_split = models.BooleanField(default=False, verbose_name='Formato Dual 50% / 50% Horizontal')
    is_national = models.BooleanField(default=False, verbose_name='Alcance Nacional / Venta Online')
    target_region = models.CharField(max_length=80, blank=True, verbose_name='Región Objetivo (opcional)')
    target_commune = models.CharField(max_length=80, blank=True, verbose_name='Comuna Objetivo (vacío = todas)')
    target_categories = models.ManyToManyField(
        BusinessCategory, blank=True, related_name='targeted_ads',
        verbose_name='Mostrar solo en estos rubros (vacío = todos)'
    )
    excluded_categories = models.ManyToManyField(
        BusinessCategory, blank=True, related_name='excluded_ads',
        verbose_name='Excluir de estos rubros'
    )
    approval_status = models.CharField(
        max_length=20, choices=APPROVAL_STATUS_CHOICES, default='approved',
        verbose_name='Estado de Revisión'
    )
    rejection_reason = models.CharField(max_length=240, blank=True, verbose_name='Motivo de rechazo')
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_ads'
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    is_cpc_enabled = models.BooleanField(default=False, verbose_name='Usa presupuesto CPC')
    budget_clp = models.PositiveIntegerField(default=0, verbose_name='Presupuesto asignado (CLP)')
    spent_clp = models.PositiveIntegerField(default=0, verbose_name='Saldo consumido (CLP)')
    cpc_clp = models.PositiveIntegerField(default=50, verbose_name='Costo por clic (CLP)')
    cpv_clp = models.PositiveIntegerField(default=0, verbose_name='Costo por visualización (CLP)')
    ad_format = models.ForeignKey(
        AdFormat, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='banners', verbose_name='Formato configurado'
    )
    max_clicks = models.PositiveIntegerField(null=True, blank=True, verbose_name='Límite de clics (opcional)')
    max_views = models.PositiveIntegerField(null=True, blank=True, verbose_name='Límite de vistas (opcional)')
    clicks_count = models.PositiveIntegerField(default=0, verbose_name='Clics registrados')
    views_count = models.PositiveIntegerField(default=0, verbose_name='Vistas registradas')
    valid_until = models.DateTimeField(verbose_name='Vigente hasta')
    is_active = models.BooleanField(default=True, verbose_name='Activo')

    class Meta:
        verbose_name = 'Banner Publicitario'
        verbose_name_plural = 'Banners Publicitarios'
        ordering = ['-valid_until', '-id']

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.target_url and not (self.target_url.startswith('http://') or self.target_url.startswith('https://')):
            raise ValidationError({'target_url': 'El enlace debe comenzar con http:// o https://'})

    @property
    def remaining_budget_clp(self):
        return max(0, int(self.budget_clp or 0) - int(self.spent_clp or 0))

    @property
    def estimated_remaining_clicks(self):
        by_budget = self.remaining_budget_clp // max(1, int(self.cpc_clp or 50))
        if self.max_clicks is not None:
            by_limit = max(0, int(self.max_clicks) - int(self.clicks_count or 0))
            return min(by_budget, by_limit)
        return by_budget

    @property
    def has_available_budget(self):
        if self.max_views is not None and self.views_count >= self.max_views:
            return False
        if self.max_clicks is not None and self.clicks_count >= self.max_clicks:
            return False
        if not self.is_cpc_enabled:
            return True
        return self.remaining_budget_clp >= int(self.cpc_clp or 0)

    def record_safe_click(self, user=None, session_key='', ip_hash=''):
        """Registra un clic con protección anti-fraude y descuento atómico de saldo CPC."""
        now_ts = timezone.now()
        with transaction.atomic():
            ad = AdBanner.objects.select_for_update().get(pk=self.pk)
            if not ad.is_active or ad.approval_status != 'approved' or ad.valid_until < now_ts:
                return {'charged': False, 'reason': 'inactive'}
            if user and getattr(user, 'is_authenticated', False) and ad.owner_id == user.id:
                return {'charged': False, 'reason': 'owner_click'}

            cutoff = now_ts - timedelta(minutes=30)
            dup_q = AdClickEvent.objects.filter(ad_banner=ad, created_at__gte=cutoff)
            is_duplicate = False
            if session_key:
                is_duplicate = dup_q.filter(session_key=session_key).exists()
            elif ip_hash:
                is_duplicate = dup_q.filter(ip_hash=ip_hash).exists()
            if is_duplicate:
                return {'charged': False, 'reason': 'duplicate'}

            charged_amount = 0
            if ad.is_cpc_enabled:
                cost = max(1, int(ad.cpc_clp or 50))
                if ad.remaining_budget_clp < cost or (ad.max_clicks is not None and ad.clicks_count >= ad.max_clicks):
                    ad.is_active = False
                    ad.save(update_fields=['is_active'])
                    return {'charged': False, 'reason': 'budget_exhausted'}
                ad.spent_clp = F('spent_clp') + cost
                charged_amount = cost

            ad.clicks_count = F('clicks_count') + 1
            ad.save(update_fields=['clicks_count', 'spent_clp'] if charged_amount else ['clicks_count'])
            ad.refresh_from_db(fields=['clicks_count', 'spent_clp', 'budget_clp', 'cpc_clp', 'max_clicks', 'is_active', 'is_cpc_enabled'])

            AdClickEvent.objects.create(
                ad_banner=ad,
                user=user if (user and getattr(user, 'is_authenticated', False)) else None,
                session_key=(session_key or '')[:64],
                ip_hash=(ip_hash or '')[:64],
                charged_clp=charged_amount,
            )

            if ad.is_cpc_enabled and ad.owner_id:
                wallet = AdWallet.get_or_create_for(ad.owner)
                AdWalletTransaction.objects.create(
                    wallet=wallet,
                    tx_type='cpc_charge',
                    amount_clp=-charged_amount,
                    balance_after_clp=wallet.balance_clp,
                    ad_banner=ad,
                    note=f'Clic CPC en anuncio #{ad.pk} ({ad.title[:40]})',
                )
                if ad.remaining_budget_clp < int(ad.cpc_clp or 1) or (ad.max_clicks is not None and ad.clicks_count >= ad.max_clicks):
                    ad.is_active = False
                    ad.save(update_fields=['is_active'])
                    if ad.promotion_id:
                        Promotion.objects.filter(pk=ad.promotion_id).update(is_sponsored=False)

            return {'charged': bool(charged_amount), 'charged_clp': charged_amount}

    def save(self, *args, **kwargs):
        if self.reach_scope == 'country':
            self.is_national = True
        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1000, quality=82)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)
        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1000, quality=82)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)

        super().save(*args, **kwargs)


class AdWallet(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='ad_wallet')
    balance_clp = models.PositiveIntegerField(default=0, verbose_name='Saldo disponible (CLP)')
    total_recharged_clp = models.PositiveIntegerField(default=0, verbose_name='Total recargado (CLP)')
    total_spent_clp = models.PositiveIntegerField(default=0, verbose_name='Total invertido (CLP)')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Billetera Publicitaria'
        verbose_name_plural = 'Billeteras Publicitarias'

    def __str__(self):
        return f"Billetera @{self.user.username} (${self.balance_clp} CLP)"

    @classmethod
    def get_or_create_for(cls, user):
        wallet, _ = cls.objects.get_or_create(user=user)
        return wallet

    @classmethod
    def credit_recharge(cls, recharge_req, reviewer):
        with transaction.atomic():
            req = AdRechargeRequest.objects.select_for_update().get(pk=recharge_req.pk)
            if req.status != 'pending':
                return False
            wallet, _ = cls.objects.select_for_update().get_or_create(user=req.user)
            wallet.balance_clp = F('balance_clp') + req.amount_clp
            wallet.total_recharged_clp = F('total_recharged_clp') + req.amount_clp
            wallet.save(update_fields=['balance_clp', 'total_recharged_clp', 'updated_at'])
            wallet.refresh_from_db()

            req.status = 'approved'
            req.reviewed_by = reviewer
            req.reviewed_at = timezone.now()
            req.save(update_fields=['status', 'reviewed_by', 'reviewed_at'])

            AdWalletTransaction.objects.create(
                wallet=wallet,
                tx_type='recharge',
                amount_clp=req.amount_clp,
                balance_after_clp=wallet.balance_clp,
                note=f'Recarga aprobada #{req.pk} (Comp: {req.transfer_code})',
                created_by=reviewer,
            )
            return True


class AdRechargeRequest(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pendiente de Validación'),
        ('approved', 'Aprobada'),
        ('rejected', 'Rechazada'),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='ad_recharges')
    amount_clp = models.PositiveIntegerField(verbose_name='Monto transferido (CLP)')
    transfer_code = models.CharField(max_length=120, verbose_name='Código / N° de transferencia')
    receipt_image = models.ImageField(upload_to='ads/receipts/', blank=True, null=True, verbose_name='Comprobante')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    admin_notes = models.CharField(max_length=240, blank=True, verbose_name='Observación de revisión')
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_ad_recharges'
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Solicitud de Recarga Ads'
        verbose_name_plural = 'Solicitudes de Recarga Ads'
        ordering = ['-created_at']

    def __str__(self):
        return f"Recarga #{self.pk} @{self.user.username} (${self.amount_clp} CLP)"


class AdWalletTransaction(models.Model):
    TX_TYPE_CHOICES = [
        ('recharge', 'Recarga Aprobada'),
        ('reserve', 'Asignación a Anuncio'),
        ('refund', 'Devolución de Saldo'),
        ('cpc_charge', 'Consumo por Clic (CPC)'),
    ]
    wallet = models.ForeignKey(AdWallet, on_delete=models.CASCADE, related_name='transactions')
    tx_type = models.CharField(max_length=20, choices=TX_TYPE_CHOICES)
    amount_clp = models.IntegerField(verbose_name='Monto movimiento (CLP)')
    balance_after_clp = models.PositiveIntegerField(verbose_name='Saldo billetera tras movimiento')
    ad_banner = models.ForeignKey(AdBanner, on_delete=models.SET_NULL, null=True, blank=True, related_name='wallet_transactions')
    note = models.CharField(max_length=240, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Movimiento de Billetera Ads'
        verbose_name_plural = 'Movimientos de Billetera Ads'
        ordering = ['-created_at']


class AdClickEvent(models.Model):
    ad_banner = models.ForeignKey(AdBanner, on_delete=models.CASCADE, related_name='click_events')
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    session_key = models.CharField(max_length=64, blank=True, db_index=True)
    ip_hash = models.CharField(max_length=64, blank=True, db_index=True)
    charged_clp = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = 'Evento de Clic Ads'
        verbose_name_plural = 'Eventos de Clic Ads'
        ordering = ['-created_at']


class AnalyticsEvent(models.Model):
    EVENT_CHOICES = [
        ('web_view', 'Visita Web'),
        ('qr_scan', 'Escaneo Código QR'),
        ('click_whatsapp', 'Clic WhatsApp'),
        ('click_map', 'Clic Cómo Llegar'),
        ('order_created', 'Pedido / Reserva Generada'),
    ]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='analytics_events')
    event_type = models.CharField(max_length=25, choices=EVENT_CHOICES)
    source = models.CharField(max_length=30, default='web')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Evento de Telemetría'
        verbose_name_plural = 'Eventos de Telemetría'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.business.name} · {self.get_event_type_display()} ({self.source})"


# ==============================================================================
# 6. CONTROL DE MÓDULOS Y VERSIONES EN ADMINISTRACIÓN
# ==============================================================================

class SystemModuleVersion(models.Model):
    STAGE_CHOICES = [
        ('development', 'En Desarrollo'),
        ('production', 'En Producción'),
        ('consolidated', 'Consolidado'),
        ('planned', 'Futuro / Planificado'),
    ]

    code = models.SlugField(max_length=50, unique=True, verbose_name='Código Interno')
    name = models.CharField(max_length=120, verbose_name='Nombre del Módulo')
    active_version = models.CharField(max_length=25, default='v3.5', verbose_name='Versión Activa')
    stage = models.CharField(max_length=20, choices=STAGE_CHOICES, default='production', verbose_name='Estado del Ciclo')
    is_enabled_globally = models.BooleanField(default=True, verbose_name='Habilitado Globalmente')
    pilot_businesses = models.ManyToManyField(
        Business,
        blank=True,
        related_name='pilot_modules',
        verbose_name='Comercios Piloto (Modo Prueba)'
    )
    notes = models.TextField(blank=True, verbose_name='Notas de Versión / Alcance')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Control de Módulo y Versión'
        verbose_name_plural = 'Control de Módulos y Versiones'
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.active_version} · {self.get_stage_display()})"

    @classmethod
    def is_enabled_for(cls, code, business=None, default=True):
        try:
            mod = cls.objects.filter(code=code).first()
            if mod is None:
                return default
            if mod.is_enabled_globally:
                return True
            if business is not None and mod.pilot_businesses.filter(pk=business.pk).exists():
                return True
            return False
        except Exception:
            return default


# ==============================================================================
# 7. IDENTIDAD GLOBAL DE LA PLATAFORMA (LOGO, NOMBRE Y FOOTER)
# ==============================================================================

class PlatformSettings(models.Model):
    site_name = models.CharField(max_length=100, default='MarketCity', verbose_name='Nombre de la Plataforma')
    site_tagline = models.CharField(
        max_length=160,
        default='Directorio Hiperlocal en Vivo',
        verbose_name='Subtítulo / Bajada'
    )
    logo = models.ImageField(upload_to='platform/', blank=True, null=True, verbose_name='Logo de la Plataforma')
    favicon = models.FileField(upload_to='platform/', blank=True, null=True, verbose_name='Favicon de la Plataforma')
    footer_description = models.TextField(
        blank=True,
        default='Conectamos comercios locales, cartas digitales y ofertas en tiempo real con vecinos de tu comuna.',
        verbose_name='Descripción en Footer'
    )
    support_email = models.EmailField(blank=True, default='contacto@marketcityapp.cl', verbose_name='Correo de Contacto')
    support_whatsapp = models.CharField(max_length=25, blank=True, verbose_name='WhatsApp de Soporte (ej: 569...)')
    instagram_url = models.URLField(blank=True, verbose_name='URL Instagram')
    facebook_url = models.URLField(blank=True, verbose_name='URL Facebook')
    copyright_text = models.CharField(
        max_length=160,
        blank=True,
        default='© 2026 MarketCity · Todos los derechos reservados.',
        verbose_name='Texto de Copyright'
    )
    google_oauth_client_id = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='Google OAuth Client ID'
    )
    google_oauth_client_secret = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='Google OAuth Client Secret'
    )
    google_places_api_key = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='Google Places API Key (opcional para reseñas)'
    )
    default_ad_cpc_clp = models.PositiveIntegerField(
        default=50,
        verbose_name='Costo base por clic en anuncios (CLP)'
    )
    default_ad_cpv_clp = models.PositiveIntegerField(
        default=0,
        verbose_name='Costo base por visualización en anuncios (CLP)'
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Configuración de Plataforma'
        verbose_name_plural = 'Configuración de Plataforma'

    def __str__(self):
        return self.site_name

    def save(self, *args, **kwargs):
        if self.logo and hasattr(self.logo, 'file') and not str(self.logo.name).endswith('.webp'):
            compressed = compress_to_webp(self.logo, max_width=500, quality=88)
            if compressed:
                self.logo.save(compressed.name, compressed, save=False)
        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1000, quality=82)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)

        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls):
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create()
        return obj

    @property
    def logo_url(self):
        if self.logo:
            try:
                return self.logo.url
            except Exception:
                pass
        return ''

    @property
    def favicon_url(self):
        if self.favicon:
            try:
                return self.favicon.url
            except Exception:
                pass
        return self.logo_url


class TerritoryCommune(models.Model):
    region = models.CharField(max_length=120, db_index=True, verbose_name='Región')
    commune = models.CharField(max_length=120, db_index=True, verbose_name='Comuna / Ciudad')
    is_active = models.BooleanField(default=True, verbose_name='Habilitada')
    order = models.PositiveIntegerField(default=0, verbose_name='Orden Región')

    class Meta:
        verbose_name = 'Territorio (Región / Comuna)'
        verbose_name_plural = 'Territorios (Regiones y Comunas)'
        unique_together = ('region', 'commune')
        ordering = ['order', 'region', 'commune']

    def __str__(self):
        return f"{self.commune} ({self.region})"


# ==============================================================================
# 9. MÓDULO PANTALLAS DIGITALES / CARTELERÍA TV (WEB Y ANDROID TV)
# ==============================================================================

class ScreenPlan(models.Model):
    """Planes configurables para el módulo de Pantallas Digitales."""
    name = models.CharField(max_length=80, unique=True, verbose_name='Nombre del Plan de Pantallas')
    code = models.SlugField(max_length=40, unique=True, verbose_name='Código')
    free_screens_included = models.PositiveSmallIntegerField(default=1, verbose_name='Pantallas incluidas (base/gratis)')
    extra_screen_price_clp = models.PositiveIntegerField(default=9990, verbose_name='Valor mensual pantalla adicional (CLP)')
    allow_video = models.BooleanField(default=True, verbose_name='Permite videos MP4 cortos')
    max_video_mb = models.PositiveSmallIntegerField(default=20, verbose_name='Peso máx. video (MB)')
    description = models.CharField(max_length=200, blank=True, default='', verbose_name='Descripción corta')
    is_active = models.BooleanField(default=True, verbose_name='Activo')
    order = models.PositiveIntegerField(default=0, verbose_name='Orden')

    class Meta:
        verbose_name = 'Plan de Pantallas Digitales'
        verbose_name_plural = 'Planes de Pantallas Digitales'
        ordering = ['order', 'free_screens_included', 'name']

    def __str__(self):
        return f"{self.name} ({self.free_screens_included} pantalla(s) base)"


class DigitalScreen(models.Model):
    """Pantalla digital individual vinculable a un Android TV o Reproductor Web."""
    ORIENTATION_CHOICES = [
        ('landscape', 'Horizontal (16:9 TV)'),
        ('portrait', 'Vertical (9:16 Tótem)'),
    ]
    APPROVAL_CHOICES = [
        ('approved', 'Aprobada'),
        ('pending', 'Pendiente Aprobación'),
        ('rejected', 'Rechazada'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='digital_screens', verbose_name='Comercio')
    name = models.CharField(max_length=100, verbose_name='Nombre de la Pantalla')
    location_label = models.CharField(max_length=120, blank=True, default='', verbose_name='Ubicación (ej: Caja, Salón)')
    orientation = models.CharField(max_length=15, choices=ORIENTATION_CHOICES, default='landscape', verbose_name='Orientación')
    is_free_slot = models.BooleanField(default=False, verbose_name='Asignada como cupo gratuito')
    approval_status = models.CharField(max_length=15, choices=APPROVAL_CHOICES, default='approved', verbose_name='Estado Aprobación')

    # Vinculación exclusiva por dispositivo + token de solo lectura
    bound_device_id = models.CharField(max_length=120, blank=True, default='', db_index=True, verbose_name='ID Dispositivo Vinculado')
    bound_device_name = models.CharField(max_length=120, blank=True, default='', verbose_name='Nombre Dispositivo / TV')
    bound_at = models.DateTimeField(null=True, blank=True, verbose_name='Fecha de Vinculación')
    screen_token = models.CharField(max_length=64, blank=True, default='', db_index=True, verbose_name='Token Exclusivo Pantalla')
    fcm_token = models.CharField(max_length=255, blank=True, default='', verbose_name='Token Push FCM (Android TV)')

    # Control de versiones y estado de sincronización
    content_version = models.PositiveIntegerField(default=1, verbose_name='Versión de Contenido')
    last_synced_version = models.PositiveIntegerField(default=0, verbose_name='Última Versión Sincronizada en TV')
    last_heartbeat_at = models.DateTimeField(null=True, blank=True, verbose_name='Última Conexión / Sync')
    last_push_requested_at = models.DateTimeField(null=True, blank=True, verbose_name='Último Push Enviado')
    is_active = models.BooleanField(default=True, verbose_name='Activa')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Pantalla Digital'
        verbose_name_plural = 'Pantallas Digitales'
        ordering = ['created_at']

    def __str__(self):
        return f"{self.name} · {self.business.name}"

    def bump_version(self):
        self.content_version = (self.content_version or 1) + 1
        self.save(update_fields=['content_version', 'updated_at'])

    def issue_screen_token(self):
        self.screen_token = f"mcscr_{uuid.uuid4().hex}{uuid.uuid4().hex[:16]}"
        return self.screen_token

    def unbind_device(self):
        self.bound_device_id = ''
        self.bound_device_name = ''
        self.bound_at = None
        self.screen_token = ''
        self.fcm_token = ''
        self.save(update_fields=['bound_device_id', 'bound_device_name', 'bound_at', 'screen_token', 'fcm_token'])

    @property
    def is_bound(self):
        return bool(self.bound_device_id and self.screen_token)

    @property
    def is_online_recent(self):
        if not self.last_heartbeat_at:
            return False
        return (timezone.now() - self.last_heartbeat_at) <= timedelta(hours=25)

    @property
    def is_up_to_date(self):
        return self.last_synced_version >= self.content_version and self.last_synced_version > 0


class ScreenPlaylistItem(models.Model):
    """Diapositiva / elemento dentro de una Pantalla Digital."""
    ITEM_TYPE_CHOICES = [
        ('image', 'Imagen / Afiche Promocional'),
        ('video', 'Video Corto (MP4)'),
        ('product', 'Producto del Catálogo'),
        ('promo', 'Oferta / Promoción Activa'),
        ('notice', 'Aviso / Texto Destacado'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    screen = models.ForeignKey(DigitalScreen, on_delete=models.CASCADE, related_name='playlist_items', verbose_name='Pantalla')
    item_type = models.CharField(max_length=15, choices=ITEM_TYPE_CHOICES, default='image', verbose_name='Tipo de Contenido')
    title = models.CharField(max_length=140, blank=True, default='', verbose_name='Título')
    subtitle = models.CharField(max_length=240, blank=True, default='', verbose_name='Subtítulo / Precio / Mensaje')
    image = models.ImageField(upload_to='screens/media/', blank=True, null=True, verbose_name='Imagen')
    video_file = models.FileField(upload_to='screens/videos/', blank=True, null=True, verbose_name='Video MP4')
    linked_product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='Producto vinculado')
    linked_promo = models.ForeignKey(Promotion, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='Promoción vinculada')
    duration_seconds = models.PositiveSmallIntegerField(default=8, verbose_name='Duración (seg)')
    order = models.PositiveIntegerField(default=0, verbose_name='Orden')
    is_active = models.BooleanField(default=True, verbose_name='Activo')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Elemento de Pantalla'
        verbose_name_plural = 'Elementos de Pantalla'
        ordering = ['order', 'created_at']

    def __str__(self):
        return f"{self.get_item_type_display()} · {self.title or self.screen.name}"

    def save(self, *args, **kwargs):
        if self.image and hasattr(self.image, 'file') and not str(self.image.name).endswith('.webp'):
            compressed = compress_to_webp(self.image, max_width=1920, quality=85)
            if compressed:
                self.image.save(compressed.name, compressed, save=False)
        super().save(*args, **kwargs)


class ScreenPairingSession(models.Model):
    """Sesión temporal de emparejamiento por QR desde TV hacia celular del Administrador."""
    STATUS_CHOICES = [
        ('pending', 'Esperando Escaneo QR'),
        ('paired', 'Vinculada'),
        ('expired', 'Expirada'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device_id = models.CharField(max_length=120, db_index=True)
    device_name = models.CharField(max_length=120, blank=True, default='Android TV')
    pairing_token = models.CharField(max_length=64, unique=True, db_index=True)
    pairing_code = models.CharField(max_length=10, db_index=True)
    linked_screen = models.ForeignKey(DigitalScreen, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='pending')
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Sesión de Emparejamiento QR'
        verbose_name_plural = 'Sesiones de Emparejamiento QR'
        ordering = ['-created_at']


class ScreenQuotaRequest(models.Model):
    """Solicitud de pantallas adicionales por parte de un local para aprobación de SuperAdmin."""
    STATUS_CHOICES = [
        ('pending', 'Pendiente'),
        ('approved', 'Aprobada'),
        ('rejected', 'Rechazada'),
    ]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='screen_quota_requests')
    requested_extra_screens = models.PositiveSmallIntegerField(default=1, verbose_name='Pantallas adicionales solicitadas')
    notes = models.CharField(max_length=240, blank=True, default='', verbose_name='Notas / Motivo')
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='pending')
    reviewed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Solicitud de Cupo de Pantallas'
        verbose_name_plural = 'Solicitudes de Cupos de Pantallas'
        ordering = ['-created_at']