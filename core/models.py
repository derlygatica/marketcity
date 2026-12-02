import io
import json
import re
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


# ==============================================================================
# UTILIDADES DE IMÁGENES (WEBP) Y GEOCODIFICACIÓN CHILE
# ==============================================================================
def compress_to_webp(image_field, max_width=1000, quality=82):
    """Comprime y convierte una imagen subida a WebP si Pillow está disponible."""
    if not image_field or not HAS_PIL:
        return image_field
    try:
        image_field.seek(0)
        img = Image.open(image_field)
        if img.mode in ('RGBA', 'LA', 'P'):
            img = img.convert('RGBA')
        else:
            img = img.convert('RGB')

        if max_width and img.width > max_width:
            ratio = max_width / float(img.width)
            new_height = int(img.height * ratio)
            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

        buffer = io.BytesIO()
        img.save(buffer, format='WEBP', quality=quality, method=4)
        buffer.seek(0)

        base_name = (image_field.name or 'imagen').rsplit('/', 1)[-1].rsplit('.', 1)[0]
        return ContentFile(buffer.read(), name=f"{base_name}.webp")
    except Exception:
        return image_field


def geocode_physical_address(address, commune=""):
    """
    Convierte una dirección física de Chile en coordenadas (latitud, longitud)
    usando Nominatim con respaldo por calle si el número exacto no está mapeado.
    """
    if not address or not address.strip():
        return None, None

    clean_addr = address.strip()
    clean_commune = (commune or "").strip()
    street_only = re.sub(
        r'\s+(?:(?:n°|nro\.?|#)\s*)?\d+[a-zA-Z]?$',
        '',
        clean_addr,
        flags=re.IGNORECASE,
    ).strip()

    queries = []
    if clean_commune:
        queries.append(f"{clean_addr}, {clean_commune}, Chile")
        if street_only and street_only != clean_addr:
            queries.append(f"{street_only}, {clean_commune}, Chile")
    queries.append(f"{clean_addr}, Chile")
    if street_only and street_only != clean_addr:
        queries.append(f"{street_only}, Chile")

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
                headers={'User-Agent': 'MarketCityPWA/2.0 (Chile-LocalCommerce)'},
            )
            with urllib.request.urlopen(req, timeout=5) as response:
                data = json.loads(response.read().decode('utf-8'))
                if data:
                    lat = round(float(data[0]['lat']), 7)
                    lon = round(float(data[0]['lon']), 7)
                    return lat, lon
        except Exception:
            continue

    return None, None


# ==============================================================================
# 1. PERFIL DE USUARIO Y CLIENTE
# ==============================================================================
class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('cliente', 'Cliente / Comensal'),
        ('comerciante', 'Dueño de Local'),
        ('admin', 'Administrador MarketCity'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    rut = models.CharField('RUT', max_length=15, blank=True, null=True)
    phone = models.CharField('Teléfono', max_length=20, blank=True, null=True)
    profile_picture = models.ImageField('Foto de Perfil', upload_to='users/profiles/', blank=True, null=True)
    role = models.CharField('Rol en la Plataforma', max_length=20, choices=ROLE_CHOICES, default='cliente')

    class Meta:
        verbose_name = 'Perfil de Usuario'
        verbose_name_plural = 'Perfiles de Usuarios'

    def save(self, *args, **kwargs):
        if self.profile_picture and not getattr(self.profile_picture, '_committed', True):
            self.profile_picture = compress_to_webp(self.profile_picture, max_width=500)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


class CustomerProfile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField('Nombre', max_length=120)
    phone = models.CharField('Teléfono / WhatsApp', max_length=25, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Perfil de Cliente'
        verbose_name_plural = 'Perfiles de Clientes'

    def __str__(self):
        return f"{self.name} ({self.phone})"


# ==============================================================================
# 2. CATÁLOGOS DE RUBROS, MODALIDADES Y PLANES
# ==============================================================================
class BusinessCategory(models.Model):
    slug = models.SlugField(max_length=60, unique=True)
    name = models.CharField('Nombre del Rubro', max_length=80)
    icon = models.CharField('Ícono / Emoji', max_length=12, default='🏪')
    is_active = models.BooleanField('Activo', default=True)
    display_order = models.PositiveSmallIntegerField('Orden', default=0)

    class Meta:
        verbose_name = 'Rubro / Categoría de Comercio'
        verbose_name_plural = 'Rubros / Categorías de Comercio'
        ordering = ['display_order', 'name']

    def __str__(self):
        return f"{self.icon} {self.name}"


class OperationType(models.Model):
    slug = models.SlugField(max_length=60, unique=True)
    name = models.CharField('Modalidad de Operación', max_length=80)
    is_mobile = models.BooleanField('¿Es Móvil / Itinerante?', default=False)
    is_active = models.BooleanField('Activo', default=True)

    class Meta:
        verbose_name = 'Modalidad de Operación'
        verbose_name_plural = 'Modalidades de Operación'
        ordering = ['name']

    def __str__(self):
        return self.name


class MembershipPlan(models.Model):
    name = models.CharField('Nombre del Plan', max_length=80)
    tier_level = models.PositiveSmallIntegerField('Nivel de Plan', default=0)
    show_ads = models.BooleanField('Mostrar Publicidad de Terceros', default=True)
    allow_catalog = models.BooleanField('Permitir Catálogo / Carta', default=True)
    allow_prices = models.BooleanField('Permitir Precios', default=True)
    allow_promos = models.BooleanField('Permitir Promociones', default=True)
    allow_orders = models.BooleanField('Permitir Módulo Pedidos / Reservas', default=True)
    is_active = models.BooleanField('Activo', default=True)

    class Meta:
        verbose_name = 'Plan de Membresía'
        verbose_name_plural = 'Planes de Membresía'
        ordering = ['tier_level', 'name']

    def __str__(self):
        return f"{self.name} (Nivel {self.tier_level})"


# ==============================================================================
# 3. ENTIDAD CENTRAL: COMERCIO / TENANT
# ==============================================================================
class Business(models.Model):
    OPERATION_MODE_CHOICES = [
        ('fixed_store', '🏪 Local Establecido / Dirección Fija'),
        ('mobile_truck', '🚚 Carrito Móvil / Food Truck'),
    ]
    STATUS_CHOICES = [
        ('open', '🟢 Abierto'),
        ('closed', '🔴 Cerrado'),
    ]
    BADGE_CHOICES = [
        ('none', 'Sin insignia institucional'),
        ('hecho_en_hualpen', '🏅 Hecho en Hualpén'),
        ('indap', '🌱 INDAP / Agricultura Familiar'),
        ('prodesal', '🌾 PRODESAL'),
        ('sercotec', '🚀 Centro de Negocios Sercotec'),
        ('emprendimiento_local', '🤝 Emprendimiento Local Verificado'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='businesses')

    name = models.CharField('Nombre Comercial', max_length=150)
    slug = models.SlugField(max_length=150, unique=True)
    business_category = models.ForeignKey(
        BusinessCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='businesses'
    )
    category = models.CharField('Categoría (Texto/Respaldo)', max_length=60, blank=True, default='')
    operation_type = models.ForeignKey(
        OperationType, on_delete=models.SET_NULL, null=True, blank=True, related_name='businesses'
    )
    operation_mode = models.CharField(
        'Modo de Operación', max_length=20, choices=OPERATION_MODE_CHOICES, default='fixed_store'
    )
    membership_plan = models.ForeignKey(
        MembershipPlan, on_delete=models.SET_NULL, null=True, blank=True, related_name='businesses'
    )
    membership_tier = models.PositiveSmallIntegerField('Nivel de Plan (Legado)', default=0)

    description = models.TextField('Descripción', blank=True, null=True)
    search_tags = models.TextField('Etiquetas de Búsqueda', blank=True, null=True)
    institutional_badge = models.CharField(
        'Insignia Institucional', max_length=30, choices=BADGE_CHOICES, default='none'
    )

    logo = models.ImageField('Logo', upload_to='businesses/logos/', blank=True, null=True)
    cover_photo = models.ImageField('Portada', upload_to='businesses/covers/', blank=True, null=True)

    phone_whatsapp = models.CharField('WhatsApp (569...)', max_length=25, blank=True, null=True)
    show_whatsapp = models.BooleanField('Mostrar WhatsApp', default=True)
    phone_call = models.CharField('Teléfono de Llamadas', max_length=25, blank=True, null=True)
    show_phone = models.BooleanField('Mostrar Teléfono', default=True)
    website = models.URLField('Sitio Web', blank=True, null=True)
    show_website = models.BooleanField('Mostrar Sitio Web', default=True)

    address = models.CharField('Dirección Física', max_length=220, blank=True, null=True)
    commune = models.CharField('Comuna', max_length=100, blank=True, null=True)
    location_reference = models.CharField('Referencia de Ubicación', max_length=200, blank=True, null=True)
    latitude = models.DecimalField('Latitud', max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField('Longitud', max_digits=11, decimal_places=7, null=True, blank=True)
    last_gps_update = models.DateTimeField('Última Actualización GPS', null=True, blank=True)

    current_status = models.CharField('Estado Actual', max_length=15, choices=STATUS_CHOICES, default='closed')
    current_shift_ends_at = models.DateTimeField('Fin del Turno Actual', null=True, blank=True)
    auto_open = models.BooleanField('Apertura Automática por Horario', default=False)
    auto_close = models.BooleanField('Cierre Automático por Horario', default=True)

    # Capa 3: Visibilidad y overrides administrativos
    show_catalog = models.BooleanField('Mostrar Catálogo / Carta', default=True)
    show_prices = models.BooleanField('Mostrar Precios y Pedidos', default=True)
    show_promos = models.BooleanField('Mostrar Promociones', default=True)
    show_orders = models.BooleanField('Mostrar Pestaña Pedidos / Reservas', default=True)

    admin_show_catalog = models.BooleanField('Admin: Habilitar Catálogo', default=True)
    admin_show_prices = models.BooleanField('Admin: Habilitar Precios', default=True)
    admin_show_promos = models.BooleanField('Admin: Habilitar Promociones', default=True)
    admin_show_orders = models.BooleanField('Admin: Habilitar Pedidos', default=True)
    admin_show_ads = models.BooleanField('Admin: Habilitar Anuncios', default=True)

    # Modalidades de atención y mesas
    accepts_dine_in = models.BooleanField('Acepta Servir en Local', default=True)
    table_count = models.PositiveSmallIntegerField('Cantidad de Mesas', default=0)
    accepts_pickup = models.BooleanField('Acepta Retiro en Local', default=True)
    accepts_delivery = models.BooleanField('Acepta Delivery Propio', default=False)

    # Medios de pago
    accepts_cash = models.BooleanField('Acepta Efectivo', default=True)
    accepts_transfer = models.BooleanField('Acepta Transferencia', default=True)
    accepts_debit = models.BooleanField('Acepta Débito', default=False)
    accepts_credit = models.BooleanField('Acepta Crédito', default=False)

    is_approved = models.BooleanField('Aprobado', default=True)
    is_featured = models.BooleanField('Destacado', default=False)
    is_active = models.BooleanField('Activo', default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Comercio'
        verbose_name_plural = 'Comercios'
        ordering = ['-is_featured', 'name']

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or 'comercio'
            candidate = base_slug
            counter = 1
            while Business.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f"{base_slug}-{counter}"
                counter += 1
            self.slug = candidate

        if self.logo and not getattr(self.logo, '_committed', True):
            self.logo = compress_to_webp(self.logo, max_width=600)
        if self.cover_photo and not getattr(self.cover_photo, '_committed', True):
            self.cover_photo = compress_to_webp(self.cover_photo, max_width=1000)

        super().save(*args, **kwargs)

    @property
    def display_category_name(self):
        if self.business_category:
            return f"{self.business_category.icon} {self.business_category.name}"
        return self.category or 'Comercio Local'

    @property
    def suggested_closing_time(self):
        now = timezone.localtime()
        sched = self.schedules.filter(day=now.isoweekday(), is_closed=False).first()
        if sched and sched.closing_time:
            return sched.closing_time.strftime('%H:%M')
        return '21:00'

    @property
    def shows_ads(self):
        if not self.admin_show_ads:
            return False
        if self.membership_plan:
            return self.membership_plan.show_ads
        return self.membership_tier == 0

    @property
    def has_active_catalog(self):
        if not self.admin_show_catalog or not self.show_catalog:
            return False
        if self.membership_plan and not self.membership_plan.allow_catalog:
            return False
        return True

    @property
    def has_active_prices(self):
        if not self.has_active_catalog or not self.admin_show_prices or not self.show_prices:
            return False
        if self.membership_plan and not self.membership_plan.allow_prices:
            return False
        return True

    @property
    def can_use_promos(self):
        if not self.admin_show_promos:
            return False
        if self.membership_plan and not self.membership_plan.allow_promos:
            return False
        return True

    @property
    def has_active_promos(self):
        return self.can_use_promos and self.show_promos

    @property
    def can_use_orders(self):
        if not self.admin_show_orders or not self.has_active_prices:
            return False
        if self.membership_plan and not self.membership_plan.allow_orders:
            return False
        return True

    @property
    def has_active_orders_panel(self):
        return self.can_use_orders and self.show_orders

    @property
    def table_numbers(self):
        if not self.table_count or self.table_count <= 0:
            return []
        return [str(i) for i in range(1, min(self.table_count, 200) + 1)]

    @property
    def live_status(self):
        now = timezone.localtime()
        today_date = now.date()
        now_time = now.time()
        weekday = now.isoweekday()

        closure = self.special_closures.filter(date=today_date).first()
        if closure:
            return {
                'state': 'closed',
                'closes_at': None,
                'opens_at': None,
                'opens_next': 'mañana' if not self.auto_open else None,
                'closure_reason': closure.reason,
            }

        today_scheds = list(self.schedules.filter(day=weekday, is_closed=False).order_by('opening_time'))

        # 1. Turno manual activo
        if self.current_status == 'open':
            if self.current_shift_ends_at and self.auto_close and now > self.current_shift_ends_at:
                return {'state': 'closed', 'closes_at': None, 'opens_at': None, 'opens_next': None, 'closure_reason': None}

            closes_at = self.current_shift_ends_at.time() if self.current_shift_ends_at else None
            if not closes_at and today_scheds:
                for s in today_scheds:
                    if s.opening_time and s.closing_time and s.opening_time <= now_time <= s.closing_time:
                        closes_at = s.closing_time
                        break
                if not closes_at and today_scheds[0].closing_time:
                    closes_at = today_scheds[0].closing_time

            if closes_at:
                close_dt = timezone.make_aware(datetime.combine(today_date, closes_at))
                if close_dt < now:
                    close_dt += timedelta(days=1)
                rem_secs = (close_dt - now).total_seconds()
                if 0 <= rem_secs <= 2400:
                    return {'state': 'closing_soon', 'closes_at': closes_at, 'opens_at': None, 'opens_next': None, 'closure_reason': None}

            return {'state': 'open', 'closes_at': closes_at, 'opens_at': None, 'opens_next': None, 'closure_reason': None}

        # 2. Horario automático
        for s in today_scheds:
            if not s.opening_time or not s.closing_time:
                continue
            if s.opening_time <= now_time <= s.closing_time:
                if self.auto_open:
                    close_dt = timezone.make_aware(datetime.combine(today_date, s.closing_time))
                    rem_secs = (close_dt - now).total_seconds()
                    if 0 <= rem_secs <= 2400:
                        return {'state': 'closing_soon', 'closes_at': s.closing_time, 'opens_at': None, 'opens_next': None, 'closure_reason': None}
                    return {'state': 'open', 'closes_at': s.closing_time, 'opens_at': None, 'opens_next': None, 'closure_reason': None}
                return {'state': 'closed', 'closes_at': None, 'opens_at': s.opening_time, 'opens_next': f"hoy a las {s.opening_time.strftime('%H:%M')}", 'closure_reason': None}

            open_dt = timezone.make_aware(datetime.combine(today_date, s.opening_time))
            diff_secs = (open_dt - now).total_seconds()
            if 0 < diff_secs <= 2400:
                return {'state': 'opening_soon', 'closes_at': None, 'opens_at': s.opening_time, 'opens_next': f"hoy a las {s.opening_time.strftime('%H:%M')}", 'closure_reason': None}

        # 3. Próxima apertura
        opens_next = None
        day_names = {1: 'lunes', 2: 'martes', 3: 'miércoles', 4: 'jueves', 5: 'viernes', 6: 'sábado', 7: 'domingo'}
        for offset in range(0, 8):
            check_date = today_date + timedelta(days=offset)
            if self.special_closures.filter(date=check_date).exists():
                continue
            check_day = check_date.isoweekday()
            for s in self.schedules.filter(day=check_day, is_closed=False).order_by('opening_time'):
                if not s.opening_time:
                    continue
                if offset == 0 and s.opening_time <= now_time:
                    continue
                t_str = s.opening_time.strftime('%H:%M')
                if offset == 0:
                    opens_next = f"hoy a las {t_str}"
                elif offset == 1:
                    opens_next = f"mañana a las {t_str}"
                else:
                    opens_next = f"el {day_names[check_day]} a las {t_str}"
                break
            if opens_next:
                break

        return {'state': 'closed', 'closes_at': None, 'opens_at': None, 'opens_next': opens_next, 'closure_reason': None}

    def __str__(self):
        return self.name

    @property
    def is_dynamic_status(self):
        """
        True si el local es móvil (food truck) o usa apertura/cierre manual.
        False si es un local establecido con horario semanal 100% automatizado.
        """
        if self.operation_mode == 'mobile_truck':
            return True
        if self.operation_type and self.operation_type.is_mobile:
            return True
        if not self.auto_open or not self.auto_close:
            return True
        if self.current_shift_ends_at is not None:
            return True
        return False


class BusinessLink(models.Model):
    GROUP_CHOICES = [('social', 'Red Social'), ('delivery', 'App de Delivery')]
    PLATFORM_CHOICES = [
        ('instagram', '📸 Instagram'),
        ('facebook', '📘 Facebook'),
        ('tiktok', '🎵 TikTok'),
        ('youtube', '▶️ YouTube'),
        ('ubereats', '🛵 Uber Eats'),
        ('pedidosya', '🟠 PedidosYa'),
        ('rappi', '🟡 Rappi'),
        ('didifood', '🟣 DiDi Food'),
        ('justo', '🟢 Justo'),
        ('other_delivery', '📦 Otra App de Delivery'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='external_links')
    link_group = models.CharField('Grupo', max_length=20, choices=GROUP_CHOICES, default='social')
    platform = models.CharField('Plataforma', max_length=25, choices=PLATFORM_CHOICES, default='instagram')
    label = models.CharField('Etiqueta Personalizada', max_length=80, blank=True, null=True)
    url = models.URLField('URL')
    is_active = models.BooleanField('Visible', default=True)
    display_order = models.PositiveSmallIntegerField('Orden', default=0)

    class Meta:
        verbose_name = 'Enlace Externo'
        verbose_name_plural = 'Enlaces Externos'
        ordering = ['display_order', 'platform']

    @property
    def display_title(self):
        return self.label or self.get_platform_display()

    def __str__(self):
        return f"{self.display_title} ({self.business.name})"


class BusinessSchedule(models.Model):
    DAYS_OF_WEEK = [
        (1, 'Lunes'), (2, 'Martes'), (3, 'Miércoles'),
        (4, 'Jueves'), (5, 'Viernes'), (6, 'Sábado'), (7, 'Domingo'),
    ]
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='schedules')
    day = models.IntegerField('Día', choices=DAYS_OF_WEEK)
    opening_time = models.TimeField('Apertura', blank=True, null=True)
    closing_time = models.TimeField('Cierre', blank=True, null=True)
    is_closed = models.BooleanField('Cerrado', default=False)

    class Meta:
        verbose_name = 'Horario Semanal'
        verbose_name_plural = 'Horarios Semanales'
        ordering = ['day', 'opening_time']


class SpecialClosure(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='special_closures')
    date = models.DateField('Fecha de Cierre')
    reason = models.CharField('Motivo', max_length=140, default='Feriado / Cierre especial')

    class Meta:
        verbose_name = 'Cierre Especial / Feriado'
        verbose_name_plural = 'Cierres Especiales / Feriados'
        ordering = ['date']
        unique_together = ('business', 'date')


class OperatingLog(models.Model):
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='operating_logs')
    opened_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Registro de Jornada'
        verbose_name_plural = 'Registros de Jornada'
        ordering = ['-opened_at']


# ==============================================================================
# 4. CARTA DIGITAL: CATEGORÍAS Y PRODUCTOS
# ==============================================================================
class ProductCategory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='product_categories')
    name = models.CharField('Categoría', max_length=80)
    display_order = models.PositiveSmallIntegerField('Orden', default=0)

    class Meta:
        verbose_name = 'Categoría de Producto'
        verbose_name_plural = 'Categorías de Productos'
        ordering = ['display_order', 'name']

    def __str__(self):
        return f"{self.name} - {self.business.name}"


class Product(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='products')
    category = models.ForeignKey(
        ProductCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='products'
    )
    name = models.CharField('Nombre', max_length=120)
    description = models.TextField('Descripción', blank=True, null=True)
    price = models.PositiveIntegerField('Precio (CLP)', default=0)
    image = models.ImageField('Imagen', upload_to='products/', blank=True, null=True)
    is_available = models.BooleanField('Disponible / En Stock', default=True)
    is_star_item = models.BooleanField('Producto Estrella', default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Producto'
        verbose_name_plural = 'Productos'
        ordering = ['-is_star_item', 'name']

    def save(self, *args, **kwargs):
        if self.image and not getattr(self.image, '_committed', True):
            self.image = compress_to_webp(self.image, max_width=800)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} (${self.price})"


# ==============================================================================
# 5. RESERVAS / PEDIDOS (#1, #2, #3)
# ==============================================================================
class Order(models.Model):
    STATUS_CHOICES = [
        ('pending', '⏳ Pendiente'),
        ('confirmed', '✅ Confirmado'),
        ('preparing', '👨‍🍳 En Preparación'),
        ('completed', '🎉 Completado'),
        ('cancelled', '❌ Cancelado'),
    ]
    DELIVERY_TYPE_CHOICES = [
        ('dine_in', '🍽️ Servir en Local'),
        ('pickup', '🛍️ Retiro en Local'),
        ('delivery', '🛵 Delivery Propio'),
    ]
    PAYMENT_METHOD_CHOICES = [
        ('cash', '💵 Efectivo'),
        ('transfer', '🏦 Transferencia'),
        ('debit', '💳 Débito'),
        ('credit', '💳 Crédito'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='orders')
    customer = models.ForeignKey(
        CustomerProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders'
    )
    order_code = models.CharField('Código Reserva', max_length=20, blank=True)

    customer_name = models.CharField('Nombre Cliente', max_length=120)
    customer_phone = models.CharField('Teléfono Cliente', max_length=25, blank=True, null=True)

    delivery_type = models.CharField('Modalidad', max_length=20, choices=DELIVERY_TYPE_CHOICES, default='pickup')
    table_number = models.CharField('Mesa', max_length=20, blank=True, null=True)
    delivery_address = models.CharField('Dirección Entrega', max_length=220, blank=True, null=True)
    delivery_reference = models.CharField('Referencia Entrega', max_length=160, blank=True, null=True)

    payment_method = models.CharField('Medio de Pago', max_length=20, choices=PAYMENT_METHOD_CHOICES, default='cash')
    payment_amount = models.PositiveIntegerField('Monto Pagado / Billete', blank=True, null=True)
    is_paid = models.BooleanField('Pago Registrado', default=False)

    total_amount = models.PositiveIntegerField('Total (CLP)', default=0)
    notes = models.TextField('Notas', blank=True, null=True)
    status = models.CharField('Estado', max_length=20, choices=STATUS_CHOICES, default='pending')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Pedido / Reserva'
        verbose_name_plural = 'Pedidos y Reservas'
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.order_code:
            self.order_code = f"MC-{str(self.id)[:6].upper()}"
        super().save(*args, **kwargs)

    @property
    def clean_customer_phone(self):
        return ''.join(ch for ch in (self.customer_phone or '') if ch.isdigit())

    @property
    def change_due(self):
        if self.payment_method == 'cash' and self.payment_amount and self.payment_amount >= self.total_amount:
            return self.payment_amount - self.total_amount
        return 0

    def recalculate_totals(self):
        self.total_amount = sum(i.quantity * i.unit_price for i in self.items.all())
        self.save(update_fields=['total_amount', 'updated_at'])

    def __str__(self):
        return f"{self.order_code} · {self.customer_name} (${self.total_amount})"


class OrderItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='order_items')
    product_name = models.CharField('Producto', max_length=140)
    quantity = models.PositiveSmallIntegerField('Cantidad', default=1)
    unit_price = models.PositiveIntegerField('Precio Unitario (CLP)', default=0)

    class Meta:
        verbose_name = 'Ítem de Pedido'
        verbose_name_plural = 'Ítems de Pedido'

    @property
    def subtotal(self):
        return self.quantity * self.unit_price

    def __str__(self):
        return f"{self.quantity}x {self.product_name}"


# ==============================================================================
# 6. PROMOCIONES PROGRAMADAS Y MULTI-PRODUCTO (#5)
# ==============================================================================
class Promotion(models.Model):
    PROMO_TYPE_CHOICES = [
        ('daily_deal', '🔥 Oferta del Día'),
        ('combo_2x1', '🎉 2x1 / Combo Pack'),
        ('happy_hour', '☕ Hora Valle'),
        ('rescue_pack', '♻️ Lote de Rescate'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='promotions')
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='promotions'
    )
    promo_type = models.CharField('Tipo', max_length=20, choices=PROMO_TYPE_CHOICES, default='daily_deal')
    title = models.CharField('Título', max_length=120)
    description = models.TextField('Descripción', blank=True, null=True)

    original_price = models.PositiveIntegerField('Precio Original (CLP)', blank=True, null=True)
    discount_pct = models.PositiveSmallIntegerField('Descuento %', default=20)
    promo_price = models.PositiveIntegerField('Precio Oferta (CLP)', default=0)

    stock_limit = models.PositiveSmallIntegerField('Cupos / Stock', blank=True, null=True, default=5)
    valid_from = models.DateTimeField('Válida Desde', default=timezone.now)
    valid_until = models.DateTimeField('Válida Hasta')
    is_active = models.BooleanField('Activa', default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Promoción'
        verbose_name_plural = 'Promociones'
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if self.product and not self.original_price:
            self.original_price = self.product.price

        if self.original_price is not None and self.discount_pct is not None:
            self.promo_price = max(0, int(round(self.original_price * (1 - (self.discount_pct / 100.0)))))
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
        return f"{self.title} ({self.business.name})"


class PromotionItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    promotion = models.ForeignKey(Promotion, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='promotion_items')
    quantity = models.PositiveSmallIntegerField('Cantidad', default=1)

    class Meta:
        verbose_name = 'Producto en Promoción'
        verbose_name_plural = 'Productos en Promoción'

    def __str__(self):
        return f"{self.quantity}x {self.product.name}"


# ==============================================================================
# 7. PUBLICIDAD SEGMENTADA Y TELEMETRÍA
# ==============================================================================
class AdBanner(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    advertiser_name = models.CharField('Anunciante', max_length=120)
    title = models.CharField('Título / Mensaje', max_length=160)
    image = models.ImageField('Imagen', upload_to='ads/', blank=True, null=True)
    target_url = models.URLField('URL Destino')
    target_commune = models.CharField('Comuna Objetivo', max_length=100, blank=True, null=True)
    target_categories = models.ManyToManyField(BusinessCategory, blank=True, related_name='targeted_ads')
    excluded_categories = models.ManyToManyField(BusinessCategory, blank=True, related_name='excluded_ads')
    valid_until = models.DateTimeField('Válido Hasta')
    is_active = models.BooleanField('Activo', default=True)

    class Meta:
        verbose_name = 'Banner Publicitario'
        verbose_name_plural = 'Banners Publicitarios'

    def __str__(self):
        return f"{self.advertiser_name} - {self.title}"


class AnalyticsEvent(models.Model):
    EVENT_TYPES = [
        ('qr_scan', 'Escaneo QR'),
        ('web_view', 'Vista Web'),
        ('click_map', 'Clic en Mapa'),
        ('click_whatsapp', 'Clic / Pedido WhatsApp'),
        ('promo_view', 'Vista Promoción'),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='analytics_events')
    event_type = models.CharField('Evento', max_length=30, choices=EVENT_TYPES)
    source = models.CharField('Origen', max_length=20, default='web')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = 'Evento de Analítica'
        verbose_name_plural = 'Eventos de Analítica'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.business.name} · {self.event_type}"