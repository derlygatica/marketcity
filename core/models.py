import uuid
import os
import json
import urllib.request
import urllib.parse
from io import BytesIO
from datetime import datetime, timedelta
from PIL import Image, ImageOps

from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.core.files.base import ContentFile


# ==============================================================================
# UTILIDAD RT-04: Optimización y Conversión Automática a WebP (Máx 1000px)
# ==============================================================================
def compress_to_webp(image_field, max_width=1000, quality=82):
    if not image_field:
        return image_field

    if image_field.name.lower().endswith('.webp') and getattr(image_field, '_committed', True):
        return image_field

    try:
        img = Image.open(image_field)
        img = ImageOps.exif_transpose(img)

        if img.mode not in ('RGB', 'RGBA'):
            img = img.convert('RGBA' if 'A' in img.mode else 'RGB')

        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_height = int(float(img.height) * ratio)
            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

        output = BytesIO()
        img.save(output, format='WEBP', quality=quality, optimize=True)
        output.seek(0)

        base_name = os.path.splitext(os.path.basename(image_field.name))[0]
        new_name = f"{base_name}.webp"
        return ContentFile(output.read(), name=new_name)
    except Exception:
        return image_field


# ==============================================================================
# UTILIDAD RT-02: Geocodificación Abierta (Todo Chile, sin límite a Hualpén)
# ==============================================================================
def geocode_physical_address(address, commune=""):
    """
    Convierte una dirección física de cualquier comuna de Chile en coordenadas
    (latitud, longitud) usando Nominatim (OpenStreetMap).
    """
    if not address or not address.strip():
        return None, None

    clean_addr = address.strip()
    clean_commune = (commune or "").strip()

    queries = []
    if clean_commune:
        queries.append(f"{clean_addr}, {clean_commune}, Chile")
    queries.append(f"{clean_addr}, Chile")

    for q in queries:
        try:
            params = urllib.parse.urlencode({
                'q': q,
                'format': 'json',
                'limit': 1,
                'countrycodes': 'cl',
            })
            url = f"https://nominatim.openstreetmap.org/search?{params}"
            req = urllib.request.Request(
                url,
                headers={'User-Agent': 'MarketCityPWA/2.0 (Chile-LocalCommerce)'}
            )
            with urllib.request.urlopen(req, timeout=5) as response:
                data = json.loads(response.read().decode('utf-8'))
                if data and len(data) > 0:
                    lat = round(float(data[0]['lat']), 7)
                    lon = round(float(data[0]['lon']), 7)
                    return lat, lon
        except Exception:
            continue

    return None, None


# ==============================================================================
# 0. MANTENEDORES DINÁMICOS GLOBALES (SuperAdmin MarketCity)
# ==============================================================================
class BusinessCategory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField('Nombre del Rubro', max_length=80, unique=True)
    slug = models.SlugField('Identificador URL', max_length=80, unique=True)
    icon = models.CharField('Ícono / Emoji', max_length=20, blank=True, default='🏪')
    display_order = models.PositiveSmallIntegerField('Orden', default=0)
    is_active = models.BooleanField('Activo', default=True)

    class Meta:
        verbose_name = 'Rubro / Categoría de Comercio'
        verbose_name_plural = 'Rubros / Categorías de Comercio'
        ordering = ['display_order', 'name']

    def __str__(self):
        return f"{self.icon} {self.name}".strip()


class OperationType(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField('Nombre de Modalidad', max_length=80, unique=True)
    slug = models.SlugField('Identificador', max_length=80, unique=True)
    icon = models.CharField('Ícono / Emoji', max_length=20, blank=True, default='🏪')
    is_mobile = models.BooleanField(
        'Usa GPS Dinámico (Móvil)', default=False,
        help_text='Activar para carros de comida o feriantes que cambian de ubicación'
    )
    is_active = models.BooleanField('Activo', default=True)

    class Meta:
        verbose_name = 'Tipo de Operación'
        verbose_name_plural = 'Tipos de Operación'
        ordering = ['name']

    def __str__(self):
        return f"{self.icon} {self.name}".strip()


class MembershipPlan(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField('Nombre del Plan', max_length=80, unique=True)
    slug = models.SlugField('Identificador', max_length=80, unique=True)
    tier_level = models.PositiveSmallIntegerField('Nivel Jerárquico (0, 1, 2, 3...)', default=0)
    monthly_price = models.PositiveIntegerField('Precio Mensual (CLP)', default=0)
    description = models.TextField('Descripción Comercial', blank=True, null=True)

    default_catalog = models.BooleanField('Incluye Catálogo / Carta Digital', default=True)
    default_promos = models.BooleanField('Incluye Promociones y Lotes de Rescate', default=False)
    default_orders = models.BooleanField('Incluye Panel de Reservas / Pedidos', default=True)
    default_pos = models.BooleanField('Incluye Punto de Venta (POS)', default=False)
    default_inventory = models.BooleanField('Incluye Inventario Compuesto (BOM)', default=False)
    show_ads = models.BooleanField('Muestra Banners Publicitarios Vecinales', default=True)

    is_active = models.BooleanField('Activo', default=True)

    class Meta:
        verbose_name = 'Plan de Membresía'
        verbose_name_plural = 'Planes de Membresía'
        ordering = ['tier_level', 'name']

    def __str__(self):
        return f"Nivel {self.tier_level}: {self.name}"


# ==============================================================================
# 1. PERFIL DE USUARIO Y PERFILADO PROGRESIVO DE CLIENTE
# ==============================================================================
class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('cliente', 'Cliente / Comensal'),
        ('comerciante', 'Dueño de Local'),
        ('admin', 'Administrador MarketCity'),
    ]

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name='profile', verbose_name='Usuario Base'
    )
    rut = models.CharField('RUT', max_length=15, blank=True, null=True, help_text='Ej: 12.345.678-9')
    phone = models.CharField('Teléfono', max_length=20, blank=True, null=True)
    profile_picture = models.ImageField(
        'Foto de Perfil', upload_to='users/profiles/', blank=True, null=True,
        help_text='Medida recomendada: 500 × 500 px (1:1 cuadrada, optimizada a WebP).'
    )
    role = models.CharField('Rol en la Plataforma', max_length=20, choices=ROLE_CHOICES, default='cliente')

    class Meta:
        verbose_name = 'Perfil de Usuario'
        verbose_name_plural = 'Perfiles de Usuarios'

    def save(self, *args, **kwargs):
        if self.profile_picture and not getattr(self.profile_picture, '_committed', True):
            self.profile_picture = compress_to_webp(self.profile_picture, max_width=500)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Perfil de {self.user.username} ({self.get_role_display()})"


class CustomerProfile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='customer_profile', verbose_name='Cuenta de Usuario (Opcional)'
    )
    phone = models.CharField('Teléfono / WhatsApp', max_length=20, unique=True, db_index=True)
    name = models.CharField('Nombre del Cliente', max_length=120)
    rut = models.CharField('RUT (Opcional)', max_length=15, blank=True, null=True)
    email = models.EmailField('Correo Electrónico (Opcional)', blank=True, null=True)
    points_balance = models.PositiveIntegerField('Saldo de Puntos MarketCity', default=0)
    created_at = models.DateTimeField('Fecha de registro', auto_now_add=True)
    updated_at = models.DateTimeField('Última actividad', auto_now=True)

    class Meta:
        verbose_name = 'Perfil de Cliente (Progresivo)'
        verbose_name_plural = 'Perfiles de Clientes (Progresivo)'
        ordering = ['-updated_at']

    def __str__(self):
        return f"{self.name} ({self.phone})"


# ==============================================================================
# 2. ENTIDAD CENTRAL: COMERCIO / TENANT
# ==============================================================================
class Business(models.Model):
    OPERATION_MODE_CHOICES = [
        ('mobile_truck', '🚚 Carrito Móvil / Food Truck (GPS Dinámico o Punto Base)'),
        ('fixed_store', '🏪 Local Establecido / Dirección Fija'),
    ]

    CATEGORY_CHOICES = [
        ('food_truck', 'Food Truck / Carrito'),
        ('cafeteria', 'Cafetería / Salón de Té'),
        ('bakery', 'Panadería / Pastelería'),
        ('restaurant', 'Restaurante / Picada'),
        ('producer', 'Productor Local / Mercado Campesino'),
    ]

    STATUS_CHOICES = [
        ('open', '🟢 Abierto Ahora'),
        ('closed', '🔴 Cerrado'),
    ]

    MEMBERSHIP_TIER_CHOICES = [
        (0, 'Nivel 0: Gratis (Con Banners Vecinales)'),
        (1, 'Nivel 1: Fidelización Cerrada (Puntos Propios)'),
        (2, 'Nivel 2: Club Barrial y Horas Valle'),
        (3, 'Nivel 3: Círculo Rescate Circular + Nodo Solidario'),
    ]

    BADGE_CHOICES = [
        ('none', 'Sin insignia institucional'),
        ('indap', '🌱 Sello Manos Campesinas - INDAP'),
        ('hualpen', '🏅 Hecho en Hualpén (Fomento Productivo)'),
        ('sercotec', '🚀 Impulsado por Sercotec'),
        ('prodesal', '🌾 Productor Prodesal Verificado'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Usuario Dueño'
    )
    rut = models.CharField('RUT Empresa/Persona', max_length=15, blank=True, null=True, help_text='Ej: 76.123.456-K')
    legal_name = models.CharField('Razón Social', max_length=150, blank=True, null=True)

    name = models.CharField('Nombre del Local', max_length=150)
    slug = models.SlugField('URL Amigable (ej: cafe-central)', max_length=150, unique=True)

    # Relaciones Dinámicas (Mantenedores)
    business_category = models.ForeignKey(
        BusinessCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Rubro Dinámico'
    )
    operation_type = models.ForeignKey(
        OperationType, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Tipo de Operación Dinámico'
    )
    membership_plan = models.ForeignKey(
        MembershipPlan, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='businesses', verbose_name='Plan de Membresía (Capa 1)'
    )

    # Campos legacy (transición segura)
    operation_mode = models.CharField(
        'Modo de Operación (Legacy)', max_length=20, choices=OPERATION_MODE_CHOICES, default='fixed_store'
    )
    category = models.CharField(
        'Categoría / Rubro (Legacy)', max_length=50, choices=CATEGORY_CHOICES, default='food_truck'
    )
    membership_tier = models.PositiveSmallIntegerField(
        'Nivel de Membresía (Legacy)', choices=MEMBERSHIP_TIER_CHOICES, default=0
    )

    description = models.TextField('Descripción del Local', blank=True, null=True)
    search_tags = models.TextField(
        'Etiquetas de Búsqueda (Perfil Vitrina)', blank=True, null=True,
        help_text='Palabras clave separadas por coma. Ej: clavos, tornillos, herramientas, cemento'
    )

    # Multimedia optimizada a WebP con guía oficial de medidas (#4)
    logo = models.ImageField(
        'Logo del Local', upload_to='businesses/logos/', blank=True, null=True,
        help_text='Medida recomendada: 600 × 600 px (1:1 cuadrada, WebP).'
    )
    cover_photo = models.ImageField(
        'Foto de Fachada/Portada', upload_to='businesses/covers/', blank=True, null=True,
        help_text='Medida recomendada: 1000 × 560 px (16:9 horizontal, WebP).'
    )

    # Contacto, Teléfono, Web y Switches de Visibilidad
    phone_whatsapp = models.CharField('WhatsApp (Ej: 56912345678)', max_length=20, blank=True, null=True)
    show_whatsapp = models.BooleanField('Mostrar WhatsApp en Perfil', default=True)
    phone_call = models.CharField('Teléfono de Llamadas (Ej: +56412345678)', max_length=25, blank=True, null=True)
    show_phone = models.BooleanField('Mostrar Teléfono de Llamadas en Perfil', default=True)
    website = models.URLField('Sitio Web Principal', blank=True, null=True)
    show_website = models.BooleanField('Mostrar Sitio Web en Perfil', default=True)

    # Ubicación y Georreferenciación Abierta (Sin límite a Hualpén - #9)
    address = models.CharField('Dirección Física Fija', max_length=255, blank=True, null=True)
    commune = models.CharField('Comuna / Ciudad', max_length=100, blank=True, null=True)
    location_reference = models.CharField(
        'Ubicación referencial', max_length=150, blank=True, null=True,
        help_text='Ej: Frente a Plaza o esquina con calle principal'
    )
    latitude = models.DecimalField('Latitud', max_digits=10, decimal_places=8, blank=True, null=True)
    longitude = models.DecimalField('Longitud', max_digits=11, decimal_places=8, blank=True, null=True)
    last_gps_update = models.DateTimeField('Última actualización GPS/Dirección', blank=True, null=True)

    # Semáforo, Apertura Automática y Control de Turno Dinámico
    current_status = models.CharField('Estado Operativo Manual', max_length=10, choices=STATUS_CHOICES, default='closed')
    auto_open = models.BooleanField(
        'Apertura Automática por Horario', default=False,
        help_text='Ideal para locales fijos: abre automáticamente según el horario semanal sin tocar el botón'
    )
    auto_close = models.BooleanField(
        'Cierre Automático por Horario', default=True,
        help_text='Cierra automáticamente cuando se cumple la hora de cierre'
    )
    current_shift_ends_at = models.DateTimeField('Fin del Turno Manual Actual', blank=True, null=True)
    last_status_update = models.DateTimeField('Última actualización del semáforo', auto_now=True)

    # CAPA 2: EXCEPCIONES DEL SUPERADMIN
    override_catalog = models.BooleanField('Excepción SuperAdmin: Catálogo', null=True, blank=True)
    override_promos = models.BooleanField('Excepción SuperAdmin: Promos/Rescate', null=True, blank=True)
    override_orders = models.BooleanField('Excepción SuperAdmin: Pedidos/Reservas', null=True, blank=True)
    override_pos = models.BooleanField('Excepción SuperAdmin: POS', null=True, blank=True)
    override_inventory = models.BooleanField('Excepción SuperAdmin: Inventario BOM', null=True, blank=True)

    # CAPA 3: PREFERENCIAS DE VISIBILIDAD DEL LOCATARIO (Perfil Vitrina y Módulos)
    show_catalog = models.BooleanField('Mostrar Catálogo / Carta Pública', default=True)
    show_prices = models.BooleanField('Mostrar Precios Públicos', default=True)
    show_promos = models.BooleanField('Mostrar Promociones', default=True)
    show_orders = models.BooleanField('Mostrar Panel de Pedidos / Reservas', default=True)
    show_inventory = models.BooleanField('Usar Control de Inventario', default=False)

    # MODALIDADES DE ATENCIÓN, MESAS (#2) Y MEDIOS DE PAGO
    accepts_dine_in = models.BooleanField('Atención en Local (Mesas)', default=True)
    table_count = models.PositiveSmallIntegerField(
        'Cantidad de Mesas', default=0,
        help_text='Si es mayor a 0, el cliente verá botones numerados (1..N) para elegir su mesa.'
    )
    accepts_pickup = models.BooleanField('Retiro en Local (Pide Nombre)', default=True)
    accepts_delivery = models.BooleanField('Delivery Propio (Pide Dirección)', default=False)
    external_delivery_ubereats = models.URLField('Enlace Uber Eats (Legacy)', blank=True, null=True)
    external_delivery_pedidosya = models.URLField('Enlace PedidosYa (Legacy)', blank=True, null=True)

    accepts_cash = models.BooleanField('Acepta Efectivo', default=True)
    accepts_transfer = models.BooleanField('Acepta Transferencia (Reserva previa)', default=True)
    accepts_debit = models.BooleanField('Acepta Débito', default=False)
    accepts_credit = models.BooleanField('Acepta Crédito', default=False)

    # Ecosistema y Moderación
    institutional_badge = models.CharField(
        'Insignia Institucional (RF-10)', max_length=20, choices=BADGE_CHOICES, default='none'
    )
    is_approved = models.BooleanField('Aprobado por MarketCity', default=True)
    is_featured = models.BooleanField('Destacado en Directorio', default=False)
    is_active = models.BooleanField('Activo', default=True)
    created_at = models.DateTimeField('Fecha de creación', auto_now_add=True)

    class Meta:
        verbose_name = 'Comercio'
        verbose_name_plural = 'Comercios'

    def save(self, *args, **kwargs):
        if self.logo and not getattr(self.logo, '_committed', True):
            self.logo = compress_to_webp(self.logo, max_width=600)
        if self.cover_photo and not getattr(self.cover_photo, '_committed', True):
            self.cover_photo = compress_to_webp(self.cover_photo, max_width=1000)

        if self.current_status not in ('open', 'closed'):
            self.current_status = 'closed'

        address_changed = False
        coords_changed = False
        if self.pk:
            old = Business.objects.filter(pk=self.pk).values('address', 'commune', 'latitude', 'longitude').first()
            if old:
                if old['address'] != self.address or old['commune'] != self.commune:
                    address_changed = True
                if old['latitude'] != self.latitude or old['longitude'] != self.longitude:
                    coords_changed = True

        # Solo geocodificar automáticamente si faltan coordenadas o cambió dirección sin coordenadas nuevas explícitas
        if self.address and ((self.latitude is None or self.longitude is None) or (address_changed and not coords_changed)):
            lat, lon = geocode_physical_address(self.address, self.commune or '')
            if lat is not None and lon is not None:
                self.latitude = lat
                self.longitude = lon
                self.last_gps_update = timezone.now()

        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    # ==========================================================================
    # EVALUADOR DE MATRIZ DE PERMISOS DE 3 CAPAS Y MESAS
    # ==========================================================================
    def _eval_permission(self, plan_attr, override_attr, fallback_default=False):
        override = getattr(self, override_attr, None)
        if override is not None:
            return override
        if self.membership_plan:
            return getattr(self.membership_plan, plan_attr, fallback_default)
        return fallback_default

    @property
    def can_use_catalog(self):
        return self._eval_permission('default_catalog', 'override_catalog', fallback_default=True)

    @property
    def can_use_promos(self):
        return self._eval_permission('default_promos', 'override_promos', fallback_default=True)

    @property
    def can_use_orders(self):
        return self._eval_permission('default_orders', 'override_orders', fallback_default=True)

    @property
    def can_use_pos(self):
        return self._eval_permission('default_pos', 'override_pos', fallback_default=False)

    @property
    def can_use_inventory(self):
        return self._eval_permission('default_inventory', 'override_inventory', fallback_default=False)

    @property
    def has_active_catalog(self):
        return self.can_use_catalog and self.show_catalog

    @property
    def has_active_prices(self):
        return self.has_active_catalog and self.show_prices

    @property
    def has_active_promos(self):
        return self.can_use_promos and self.show_promos

    @property
    def has_active_orders_panel(self):
        """Módulo de gestión de reservas en /panel/ (3 capas)."""
        return self.can_use_orders and self.show_orders

    @property
    def table_numbers(self):
        return list(range(1, self.table_count + 1)) if self.table_count else []

    @property
    def shows_ads(self):
        if self.membership_plan:
            return self.membership_plan.show_ads
        return self.membership_tier == 0

    @property
    def is_mobile_operation(self):
        if self.operation_type:
            return self.operation_type.is_mobile
        return self.operation_mode == 'mobile_truck'

    @property
    def display_category_name(self):
        if self.business_category:
            return self.business_category.name
        return self.get_category_display()

    @property
    def suggested_closing_time(self):
        now = timezone.localtime()
        today_num = now.isoweekday()
        now_time = now.time()

        today_schedules = self.schedules.filter(
            day=today_num, is_closed=False, closing_time__isnull=False
        ).order_by('opening_time')

        if today_schedules.exists():
            for sched in today_schedules:
                if sched.closing_time > now_time:
                    return sched.closing_time.strftime('%H:%M')
            return today_schedules.last().closing_time.strftime('%H:%M')

        return (now + timedelta(hours=4)).strftime('%H:%M')

    # ==========================================================================
    # MOTOR DEL SEMÁFORO INTELIGENTE DE 4 ESTADOS
    # ==========================================================================
    @property
    def live_status(self):
        now = timezone.localtime()
        today_date = now.date()
        current_day = now.isoweekday()

        special_closure = self.special_closures.filter(date=today_date).first()
        if special_closure:
            return {
                'state': 'closed',
                'closes_at': None,
                'opens_at': None,
                'opens_next': self._get_next_opening(now),
                'closure_reason': special_closure.reason or 'Cerrado hoy por feriado / fecha especial',
            }

        if self.current_status == 'open' and self.current_shift_ends_at:
            local_end = timezone.localtime(self.current_shift_ends_at)
            if now < local_end:
                remaining_minutes = (local_end - now).total_seconds() / 60.0
                state = 'closing_soon' if remaining_minutes <= 40 else 'open'
                return {
                    'state': state,
                    'closes_at': local_end.time(),
                    'opens_at': None,
                    'opens_next': None,
                    'closure_reason': None,
                }
            else:
                if self.auto_close:
                    return self._evaluate_closed_or_opening_soon(now, today_date, current_day)

        today_schedules = self.schedules.filter(day=current_day, is_closed=False).order_by('opening_time')
        for sched in today_schedules:
            if sched.opening_time and sched.closing_time:
                open_dt = timezone.make_aware(datetime.combine(today_date, sched.opening_time))
                close_dt = timezone.make_aware(datetime.combine(today_date, sched.closing_time))
                if close_dt <= open_dt:
                    close_dt += timedelta(days=1)

                if open_dt <= now < close_dt and (self.current_status == 'open' or self.auto_open):
                    remaining_minutes = (close_dt - now).total_seconds() / 60.0
                    state = 'closing_soon' if remaining_minutes <= 40 else 'open'
                    return {
                        'state': state,
                        'closes_at': sched.closing_time,
                        'opens_at': None,
                        'opens_next': None,
                        'closure_reason': None,
                    }

        if self.current_status == 'open' and not self.auto_close:
            return {
                'state': 'open',
                'closes_at': None,
                'opens_at': None,
                'opens_next': None,
                'closure_reason': None,
            }

        return self._evaluate_closed_or_opening_soon(now, today_date, current_day)

    def _evaluate_closed_or_opening_soon(self, now, today_date, current_day):
        next_today = self.schedules.filter(
            day=current_day, is_closed=False, opening_time__gt=now.time()
        ).order_by('opening_time').first()

        if next_today and next_today.opening_time:
            next_open_dt = timezone.make_aware(datetime.combine(today_date, next_today.opening_time))
            minutes_until_open = (next_open_dt - now).total_seconds() / 60.0
            if 0 < minutes_until_open <= 30:
                return {
                    'state': 'opening_soon',
                    'closes_at': None,
                    'opens_at': next_today.opening_time,
                    'opens_next': f"hoy a las {next_today.opening_time.strftime('%H:%M')}",
                    'closure_reason': None,
                }

        return {
            'state': 'closed',
            'closes_at': None,
            'opens_at': None,
            'opens_next': self._get_next_opening(now),
            'closure_reason': None,
        }

    def _get_next_opening(self, now):
        day_names = {
            1: 'el lunes', 2: 'el martes', 3: 'el miércoles',
            4: 'el jueves', 5: 'el viernes', 6: 'el sábado', 7: 'el domingo'
        }
        today_date = now.date()
        current_day = now.isoweekday()
        current_time = now.time()

        closed_dates = set(
            self.special_closures.filter(
                date__gte=today_date,
                date__lte=today_date + timedelta(days=8)
            ).values_list('date', flat=True)
        )

        if today_date not in closed_dates:
            later_today = self.schedules.filter(
                day=current_day, is_closed=False, opening_time__gt=current_time
            ).order_by('opening_time').first()

            if later_today and later_today.opening_time:
                return f"hoy a las {later_today.opening_time.strftime('%H:%M')}"

        for offset in range(1, 8):
            target_date = today_date + timedelta(days=offset)
            if target_date in closed_dates:
                continue

            check_day = target_date.isoweekday()
            sched = self.schedules.filter(
                day=check_day, is_closed=False, opening_time__isnull=False
            ).order_by('opening_time').first()

            if sched and sched.opening_time:
                hora_str = sched.opening_time.strftime('%H:%M')
                if offset == 1:
                    return f"mañana a las {hora_str}"
                return f"{day_names[check_day]} a las {hora_str}"

        return None


# ==============================================================================
# 2B. ENLACES DINÁMICOS DEL COMERCIO (Redes Sociales y Apps de Delivery Ilimitados)
# ==============================================================================
class BusinessLink(models.Model):
    LINK_GROUP_CHOICES = [
        ('social', '🌐 Red Social / Web'),
        ('delivery', '🛵 App de Delivery'),
    ]

    PLATFORM_CHOICES = [
        ('instagram', '📸 Instagram'),
        ('facebook', '📘 Facebook'),
        ('tiktok', '🎵 TikTok'),
        ('youtube', '▶️ YouTube'),
        ('x_twitter', '𝕏 X / Twitter'),
        ('website', '🌐 Sitio Web'),
        ('other_social', '🔗 Otro Enlace'),
        ('ubereats', '🛵 Uber Eats'),
        ('pedidosya', '🛵 PedidosYa'),
        ('rappi', '🛵 Rappi'),
        ('didifood', '🛵 DiDi Food'),
        ('justo', '🛵 Justo / Tienda Online'),
        ('other_delivery', '📦 Otro Delivery'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='external_links', verbose_name='Comercio'
    )
    link_group = models.CharField('Tipo de Enlace', max_length=20, choices=LINK_GROUP_CHOICES, default='social')
    platform = models.CharField('Plataforma', max_length=30, choices=PLATFORM_CHOICES, default='instagram')
    label = models.CharField(
        'Etiqueta Personalizada (Opcional)', max_length=60, blank=True, null=True,
        help_text='Si se deja vacío, usa el nombre de la plataforma'
    )
    url = models.URLField('Enlace / URL')
    is_active = models.BooleanField('Visible en el Perfil', default=True)
    display_order = models.PositiveSmallIntegerField('Orden', default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Enlace de Red Social / Delivery'
        verbose_name_plural = 'Enlaces de Redes Sociales y Delivery'
        ordering = ['link_group', 'display_order', 'created_at']

    @property
    def display_title(self):
        return self.label.strip() if self.label and self.label.strip() else self.get_platform_display()

    def __str__(self):
        return f"{self.display_title} ({self.business.name})"


# ==============================================================================
# 3. HORARIOS HABITUALES, FERIADOS/EMERGENCIAS Y BITÁCORA OPERATIVA
# ==============================================================================
class BusinessSchedule(models.Model):
    DAYS_OF_WEEK = [
        (1, 'Lunes'), (2, 'Martes'), (3, 'Miércoles'),
        (4, 'Jueves'), (5, 'Viernes'), (6, 'Sábado'), (7, 'Domingo')
    ]
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='schedules', verbose_name='Comercio'
    )
    day = models.IntegerField('Día de la semana', choices=DAYS_OF_WEEK)
    opening_time = models.TimeField('Hora de Apertura', blank=True, null=True)
    closing_time = models.TimeField('Hora de Cierre', blank=True, null=True)
    is_closed = models.BooleanField('Cerrado todo el día', default=False)

    class Meta:
        verbose_name = 'Horario Habitual'
        verbose_name_plural = 'Horarios Habituales'
        ordering = ['day', 'opening_time']

    def __str__(self):
        return f"{self.get_day_display()} - {self.business.name}"


class SpecialClosure(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='special_closures', verbose_name='Comercio'
    )
    date = models.DateField('Fecha sin atención')
    reason = models.CharField(
        'Motivo (Ej: Feriado, Mantención, Emergencia)',
        max_length=120,
        default='Cerrado por feriado / fecha especial'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Cierre por Feriado o Emergencia'
        verbose_name_plural = 'Cierres por Feriados o Emergencias'
        ordering = ['date']
        unique_together = ('business', 'date')

    def __str__(self):
        return f"{self.date.strftime('%d/%m/%Y')} - {self.business.name} ({self.reason})"


class OperatingLog(models.Model):
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='operating_logs', verbose_name='Comercio'
    )
    opened_at = models.DateTimeField('Apertura Real', auto_now_add=True)
    closed_at = models.DateTimeField('Cierre Real', blank=True, null=True)
    scheduled_opening = models.TimeField('Apertura Programada', blank=True, null=True)
    scheduled_closing = models.TimeField('Cierre Programado', blank=True, null=True)

    class Meta:
        verbose_name = 'Registro de Operación'
        verbose_name_plural = 'Registros de Operación'

    def __str__(self):
        return f"Turno {self.business.name} - {self.opened_at.strftime('%d/%m/%Y %H:%M')}"


# ==============================================================================
# 4. CATEGORÍAS, CATÁLOGO DE PRODUCTOS E INVENTARIO COMPUESTO (BOM)
# ==============================================================================
class ProductCategory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='product_categories', verbose_name='Comercio'
    )
    name = models.CharField('Nombre de Categoría (ej: Completos, Cafetería)', max_length=60)
    display_order = models.PositiveSmallIntegerField('Orden de aparición', default=0)

    class Meta:
        verbose_name = 'Categoría de Producto'
        verbose_name_plural = 'Categorías de Productos'
        ordering = ['display_order', 'name']

    def __str__(self):
        return f"{self.name} ({self.business.name})"


class Product(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='products', verbose_name='Comercio'
    )
    category = models.ForeignKey(
        ProductCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='products', verbose_name='Categoría en la Carta'
    )
    name = models.CharField('Nombre del Plato/Producto', max_length=120)
    description = models.TextField('Descripción / Ingredientes', blank=True, null=True)
    price = models.PositiveIntegerField('Precio Normal (CLP)')
    image = models.ImageField(
        'Foto del Producto', upload_to='products/images/', blank=True, null=True,
        help_text='Medida recomendada: 800 × 800 px (1:1 cuadrada, optimizada a WebP).'
    )

    is_available = models.BooleanField('Disponible (En Stock)', default=True)
    is_star_item = models.BooleanField('⭐ Plato Estrella (Destacado)', default=False)
    created_at = models.DateTimeField('Fecha de creación', auto_now_add=True)

    class Meta:
        verbose_name = 'Producto'
        verbose_name_plural = 'Productos'
        ordering = ['-is_star_item', 'name']

    def save(self, *args, **kwargs):
        if self.image and not getattr(self.image, '_committed', True):
            self.image = compress_to_webp(self.image, max_width=1000)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} - {self.business.name}"


class ProductComponent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    parent_product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name='components',
        verbose_name='Producto Padre / Combo'
    )
    component_product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name='used_in_combos',
        verbose_name='Sub-producto / Insumo'
    )
    quantity = models.DecimalField('Cantidad', max_digits=8, decimal_places=2, default=1)
    unit = models.CharField('Unidad (ej: unid, gr, ml)', max_length=20, default='unid')

    class Meta:
        verbose_name = 'Componente de Producto (BOM)'
        verbose_name_plural = 'Componentes de Productos (BOM)'
        unique_together = ('parent_product', 'component_product')

    def __str__(self):
        return f"{self.parent_product.name} -> {self.quantity} {self.unit} de {self.component_product.name}"


# ==============================================================================
# 5. MOTOR DE ÓRDENES (Interceptación Silenciosa Pre-WhatsApp / Base POS)
# ==============================================================================
class Order(models.Model):
    DELIVERY_TYPE_CHOICES = [
        ('dine_in', '🍽️ Para servir en local'),
        ('pickup', '🛍️ Retiro en local'),
        ('delivery', '🛵 Delivery propio'),
    ]

    PAYMENT_METHOD_CHOICES = [
        ('cash', '💵 Efectivo'),
        ('transfer', '🏦 Transferencia (Reserva previa)'),
        ('debit', '💳 Tarjeta Débito'),
        ('credit', '💳 Tarjeta Crédito'),
    ]

    STATUS_CHOICES = [
        ('pending', '⏳ Pendiente / Solicitud de Reserva'),
        ('confirmed', '✅ Confirmado'),
        ('preparing', '👨‍🍳 En Preparación'),
        ('completed', '🎉 Completado'),
        ('cancelled', '❌ Cancelado'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order_code = models.CharField('Código de Orden', max_length=20, unique=True, blank=True, db_index=True)
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='orders', verbose_name='Comercio'
    )
    customer = models.ForeignKey(
        CustomerProfile, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='orders', verbose_name='Cliente'
    )

    customer_name = models.CharField('Nombre del Cliente', max_length=120)
    customer_phone = models.CharField('Teléfono / WhatsApp', max_length=20, blank=True, null=True)
    delivery_type = models.CharField('Modalidad de Atención', max_length=20, choices=DELIVERY_TYPE_CHOICES, default='pickup')
    table_number = models.CharField('N° de Mesa', max_length=20, blank=True, null=True)
    delivery_address = models.CharField('Dirección de Entrega', max_length=255, blank=True, null=True)
    delivery_reference = models.CharField('Referencia de Entrega', max_length=150, blank=True, null=True)

    payment_method = models.CharField('Medio de Pago', max_length=20, choices=PAYMENT_METHOD_CHOICES, default='cash')
    payment_amount = models.PositiveIntegerField('Monto con el que paga (Efectivo)', blank=True, null=True)
    total_amount = models.PositiveIntegerField('Total del Pedido (CLP)', default=0)

    notes = models.TextField('Notas del Cliente', blank=True, null=True)
    status = models.CharField('Estado de la Orden', max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True)
    created_at = models.DateTimeField('Fecha y Hora', auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField('Última Actualización', auto_now=True)

    class Meta:
        verbose_name = 'Orden / Pedido'
        verbose_name_plural = 'Órdenes / Pedidos'
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.order_code:
            short_hex = uuid.uuid4().hex[:5].upper()
            self.order_code = f"MC-{short_hex}"
        super().save(*args, **kwargs)

    @property
    def change_due(self):
        if self.payment_method == 'cash' and self.payment_amount and self.payment_amount >= self.total_amount:
            return self.payment_amount - self.total_amount
        return 0

    @property
    def clean_customer_phone(self):
        if not self.customer_phone:
            return ''
        return ''.join(ch for ch in self.customer_phone if ch.isdigit())

    def __str__(self):
        return f"{self.order_code} - {self.business.name} (${self.total_amount})"


class OrderItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(
        Order, on_delete=models.CASCADE, related_name='items', verbose_name='Orden'
    )
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='Producto'
    )
    product_name = models.CharField('Nombre del Producto (Snapshot)', max_length=120)
    quantity = models.PositiveSmallIntegerField('Cantidad', default=1)
    unit_price = models.PositiveIntegerField('Precio Unitario (CLP)')
    subtotal = models.PositiveIntegerField('Subtotal (CLP)', default=0)

    class Meta:
        verbose_name = 'Ítem de Orden'
        verbose_name_plural = 'Ítems de Orden'

    def save(self, *args, **kwargs):
        self.subtotal = self.quantity * self.unit_price
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.quantity}x {self.product_name} ({self.order.order_code})"


# ==============================================================================
# 6. MOTOR DE OFERTAS, COMBOS 2x1 (#10), VENCIMIENTO (#11) Y RESCATE
# ==============================================================================
class Promotion(models.Model):
    PROMO_TYPE_CHOICES = [
        ('daily_deal', '🔥 Oferta del Día'),
        ('combo_2x1', '🎉 2x1 / Combo Pack'),
        ('happy_hour', '☕ Hora Valle (15:30 - 19:00 hrs)'),
        ('rescue_pack', '♻️ Lote de Rescate Nocturno (Evita Merma)'),
        ('donation_pack', '🤝 Lote Donación Solidaria (Ley 21.210)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='promotions', verbose_name='Comercio'
    )
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, null=True, blank=True,
        related_name='promotions', verbose_name='Producto Principal Asociado (Opcional)'
    )
    promo_type = models.CharField('Tipo de Promoción', max_length=20, choices=PROMO_TYPE_CHOICES, default='daily_deal')
    title = models.CharField('Título de la Oferta', max_length=120, help_text='Ej: 2x1 Completos Italianos o Pack 4 Medialunas')
    description = models.TextField('Detalle breve', blank=True, null=True)

    original_price = models.PositiveIntegerField('Precio Original (CLP)', blank=True, null=True)
    discount_pct = models.PositiveSmallIntegerField('Porcentaje de Descuento (%)', default=20)
    promo_price = models.PositiveIntegerField('Precio Final Oferta (CLP)', blank=True, null=True)

    stock_limit = models.PositiveSmallIntegerField('Stock / Cupos Disponibles', blank=True, null=True, default=5)
    valid_from = models.DateTimeField('Válida Desde', default=timezone.now)
    valid_until = models.DateTimeField('Válida Hasta (Expiración Automática)')
    is_active = models.BooleanField('Activa Manualmente', default=True)
    created_at = models.DateTimeField('Fecha de creación', auto_now_add=True)

    class Meta:
        verbose_name = 'Promoción / Lote de Rescate'
        verbose_name_plural = 'Promociones y Lotes de Rescate'
        ordering = ['-valid_until']

    def save(self, *args, **kwargs):
        if self.product and not self.original_price:
            self.original_price = self.product.price

        if self.original_price is not None and self.original_price > 0:
            calculated = int(round(self.original_price * (1 - ((self.discount_pct or 0) / 100.0))))
            self.promo_price = max(0, calculated)
        elif self.promo_price is None:
            self.promo_price = 0

        super().save(*args, **kwargs)

    @property
    def is_expired(self):
        return timezone.now() > self.valid_until

    @property
    def is_currently_valid(self):
        now = timezone.now()
        has_stock = True if self.stock_limit is None else self.stock_limit > 0
        return self.is_active and has_stock and (self.valid_from <= now <= self.valid_until)

    @property
    def display_status(self):
        if self.is_expired:
            return 'vencida'
        if self.stock_limit is not None and self.stock_limit <= 0:
            return 'agotada'
        if not self.is_active:
            return 'pausada'
        return 'activa'

    def __str__(self):
        return f"{self.title} ({self.business.name}) - ${self.promo_price}"


class PromotionItem(models.Model):
    """Permite armar promociones multi-producto o 2x1 (ej. 2x Completo + 1x Bebida)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    promotion = models.ForeignKey(
        Promotion, on_delete=models.CASCADE, related_name='items', verbose_name='Promoción'
    )
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name='promotion_items', verbose_name='Producto'
    )
    quantity = models.PositiveSmallIntegerField('Cantidad', default=1)

    class Meta:
        verbose_name = 'Producto en Promoción'
        verbose_name_plural = 'Productos en Promoción'

    def __str__(self):
        return f"{self.quantity}x {self.product.name} ({self.promotion.title})"


# ==============================================================================
# 7. PUBLICIDAD CONTEXTUAL SEGMENTADA Y TELEMETRÍA SILENCIOSA
# ==============================================================================
class AdBanner(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    advertiser_name = models.CharField('Nombre del Anunciante / Local Vecino', max_length=100)
    title = models.CharField('Texto del Banner', max_length=140, help_text='Ej: ¿Postre? A 2 cuadras tienes 10% dto. en Pastelería San Martín')
    image = models.ImageField(
        'Imagen Banner Horizontal (Opcional)', upload_to='ads/banners/', blank=True, null=True,
        help_text='Medida recomendada: 800 × 250 px (horizontal panorámica, WebP).'
    )
    target_url = models.URLField('URL de Destino')
    target_commune = models.CharField('Comuna Objetivo (vacío = Global)', max_length=80, blank=True, null=True)

    target_categories = models.ManyToManyField(
        BusinessCategory, blank=True, related_name='targeted_ads',
        verbose_name='Mostrar solo en estos Rubros (vacío = todos)'
    )
    excluded_categories = models.ManyToManyField(
        BusinessCategory, blank=True, related_name='excluded_ads',
        verbose_name='Excluir en estos Rubros'
    )

    valid_until = models.DateTimeField('Vigente Hasta')
    is_active = models.BooleanField('Activo', default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Banner Publicitario (Nivel 0)'
        verbose_name_plural = 'Banners Publicitarios (Nivel 0)'

    def save(self, *args, **kwargs):
        if self.image and not getattr(self.image, '_committed', True):
            self.image = compress_to_webp(self.image, max_width=800)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Banner: {self.advertiser_name} ({self.target_commune or 'Global'})"


class AnalyticsEvent(models.Model):
    EVENT_TYPES = [
        ('qr_scan', '📱 Escaneo de QR en Mesa/Ventanilla (?src=qr)'),
        ('web_view', '🌐 Visita desde Directorio/Redes (?src=web)'),
        ('click_map', '🗺️ Clic en Cómo Llegar (Mapa/GPS)'),
        ('click_whatsapp', '💬 Clic en Pedido por WhatsApp'),
        ('promo_view', '⚡ Visualización de Oferta / Lote de Rescate'),
    ]

    id = models.BigAutoField(primary_key=True)
    business = models.ForeignKey(
        Business, on_delete=models.CASCADE, related_name='analytics_events', verbose_name='Comercio'
    )
    event_type = models.CharField('Tipo de Evento', max_length=30, choices=EVENT_TYPES, db_index=True)
    source = models.CharField('Origen (qr / web)', max_length=20, default='web')
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='Producto Relacionado'
    )
    created_at = models.DateTimeField('Fecha y Hora', auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = 'Evento de Analítica'
        verbose_name_plural = 'Eventos de Analítica (Telemetría)'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.get_event_type_display()} -> {self.business.name} ({self.created_at.strftime('%d/%m %H:%M')})"