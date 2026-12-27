# Generated manually by splitting v3.5 baseline schema from isolated BusinessStaff migration

import django.db.models.deletion
import django.utils.timezone
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0004_systemmoduleversion'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='PlatformSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('site_name', models.CharField(default='Market City App', max_length=100, verbose_name='Nombre de la Plataforma')),
                ('site_tagline', models.CharField(default='Directorio Hiperlocal en Vivo', max_length=160, verbose_name='Subtítulo / Bajada')),
                ('logo', models.ImageField(blank=True, null=True, upload_to='platform/', verbose_name='Logo de la Plataforma')),
                ('footer_description', models.TextField(blank=True, default='Conectamos comercios locales, cartas digitales y ofertas en tiempo real con vecinos de tu comuna.', verbose_name='Descripción en Footer')),
                ('support_email', models.EmailField(blank=True, default='contacto@marketcityapp.cl', max_length=254, verbose_name='Correo de Contacto')),
                ('support_whatsapp', models.CharField(blank=True, max_length=25, verbose_name='WhatsApp de Soporte (ej: 569...)')),
                ('instagram_url', models.URLField(blank=True, verbose_name='URL Instagram')),
                ('facebook_url', models.URLField(blank=True, verbose_name='URL Facebook')),
                ('copyright_text', models.CharField(blank=True, default='© 2026 Market City App · Todos los derechos reservados.', max_length=160, verbose_name='Texto de Copyright')),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'Configuración de Plataforma',
                'verbose_name_plural': 'Configuración de Plataforma',
            },
        ),
        migrations.AddField(
            model_name='adbanner',
            name='is_national',
            field=models.BooleanField(default=False, verbose_name='Alcance Nacional / Venta Online'),
        ),
        migrations.AddField(
            model_name='adbanner',
            name='target_region',
            field=models.CharField(blank=True, max_length=80, verbose_name='Región Objetivo (opcional)'),
        ),
        migrations.AddField(
            model_name='business',
            name='region',
            field=models.CharField(default='Biobío', max_length=80, verbose_name='Región'),
        ),
        migrations.AddField(
            model_name='order',
            name='delivered_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Hora entrega / cierre'),
        ),
        migrations.AddField(
            model_name='order',
            name='preparing_started_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Inicio preparación'),
        ),
        migrations.AddField(
            model_name='order',
            name='table_closed',
            field=models.BooleanField(default=False, verbose_name='¿Mesa cerrada / liberada?'),
        ),
        migrations.AddField(
            model_name='order',
            name='tip_amount',
            field=models.PositiveIntegerField(default=0, verbose_name='Propina (10% opcional)'),
        ),
        migrations.AddField(
            model_name='order',
            name='waiter',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='waiter_orders', to=settings.AUTH_USER_MODEL, verbose_name='Garzón Responsable'),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='created_at',
            field=models.DateTimeField(auto_now_add=True, default=django.utils.timezone.now),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='orderitem',
            name='delivered_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='description',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='is_delivered',
            field=models.BooleanField(default=False, verbose_name='Entregado en mesa'),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='promotion',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to='core.promotion'),
        ),
        migrations.AddField(
            model_name='productcategory',
            name='parent',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='subcategories', to='core.productcategory', verbose_name='Categoría Padre (opcional)'),
        ),
        migrations.AddField(
            model_name='userprofile',
            name='email_verified',
            field=models.BooleanField(default=False, verbose_name='Correo verificado'),
        ),
        migrations.AlterField(
            model_name='business',
            name='is_approved',
            field=models.BooleanField(default=True, verbose_name='Aprobado por Market City App'),
        ),
        migrations.AlterField(
            model_name='order',
            name='payment_method',
            field=models.CharField(blank=True, choices=[('', 'Por definir al cierre'), ('cash', 'Efectivo'), ('transfer', 'Transferencia Bancaria'), ('card', 'Tarjeta / Redcompra')], default='', max_length=20),
        ),
        migrations.AlterField(
            model_name='promotion',
            name='channel',
            field=models.CharField(choices=[('all', 'Todas (Local y Web)'), ('local_only', 'Exclusiva en Local'), ('web_only', 'Solo Web'), ('marketcity_only', 'Exclusiva Market City App')], default='all', max_length=20, verbose_name='Canal de Validez'),
        ),
        migrations.AlterField(
            model_name='systemmoduleversion',
            name='active_version',
            field=models.CharField(default='v3.5', max_length=25, verbose_name='Versión Activa'),
        ),
        migrations.AlterField(
            model_name='userprofile',
            name='phone',
            field=models.CharField(blank=True, max_length=20, verbose_name='Teléfono'),
        ),
        migrations.AlterField(
            model_name='userprofile',
            name='role',
            field=models.CharField(choices=[('comerciante', 'Locatario / Comerciante'), ('garzon', 'Garzón / Personal de Salón'), ('admin', 'Administrador Market City App'), ('cliente', 'Cliente / Vecino')], default='comerciante', max_length=20),
        ),
        migrations.AlterField(
            model_name='userprofile',
            name='rut',
            field=models.CharField(blank=True, max_length=20, verbose_name='RUT Propietario / Usuario'),
        ),
        migrations.CreateModel(
            name='BusinessApplication',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('owner_full_name', models.CharField(blank=True, max_length=140, verbose_name='Nombre Completo Propietario')),
                ('owner_rut', models.CharField(max_length=20, verbose_name='RUT Propietario')),
                ('phone', models.CharField(max_length=25, verbose_name='Teléfono / WhatsApp')),
                ('email', models.EmailField(max_length=254, verbose_name='Correo Electrónico')),
                ('username', models.CharField(blank=True, max_length=150, verbose_name='Usuario Solicitado')),
                ('password_hash', models.CharField(blank=True, max_length=255)),
                ('business_name', models.CharField(max_length=140, verbose_name='Nombre del Comercio')),
                ('business_rut', models.CharField(blank=True, max_length=20, verbose_name='RUT Empresa (opcional)')),
                ('legal_name', models.CharField(blank=True, max_length=160, verbose_name='Razón Social (opcional)')),
                ('region', models.CharField(default='Biobío', max_length=80, verbose_name='Región')),
                ('commune', models.CharField(default='Hualpén', max_length=80, verbose_name='Comuna')),
                ('address', models.CharField(blank=True, max_length=220, verbose_name='Dirección Validada')),
                ('latitude', models.FloatField(blank=True, null=True)),
                ('longitude', models.FloatField(blank=True, null=True)),
                ('supporting_document', models.FileField(blank=True, null=True, upload_to='applications/docs/', verbose_name='Documento de Respaldo (Patente / Inicio Actividades / Foto)')),
                ('email_verification_code', models.CharField(blank=True, max_length=12)),
                ('email_verification_token', models.CharField(blank=True, max_length=64)),
                ('email_verified', models.BooleanField(default=False)),
                ('status', models.CharField(choices=[('pending_email', 'Pendiente Validación Correo'), ('pending_review', 'En Revisión por Administración'), ('needs_info', 'Documentación Solicitada'), ('approved', 'Aprobado y Dado de Alta'), ('rejected', 'Rechazado')], default='pending_review', max_length=20)),
                ('admin_notes', models.TextField(blank=True, verbose_name='Notas / Documentos solicitados por SuperAdmin')),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('category', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to='core.businesscategory')),
                ('created_business', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='source_application', to='core.business')),
                ('existing_owner', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='business_applications', to=settings.AUTH_USER_MODEL, verbose_name='Locatario existente (si agrega nuevo local)')),
                ('operation_type', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to='core.operationtype')),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='reviewed_applications', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Pre-Registro / Postulación de Local',
                'verbose_name_plural': 'Pre-Registros / Postulaciones de Locales',
                'ordering': ['-created_at'],
            },
        ),
        migrations.CreateModel(
            name='TurnLoginToken',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('code', models.CharField(db_index=True, max_length=12)),
                ('link_token', models.CharField(db_index=True, max_length=64, unique=True)),
                ('session_key', models.CharField(blank=True, db_index=True, max_length=64)),
                ('is_active', models.BooleanField(default=True)),
                ('verified_at', models.DateTimeField(blank=True, null=True)),
                ('revoked_at', models.DateTimeField(blank=True, null=True)),
                ('expires_at', models.DateTimeField()),
                ('failed_attempts', models.PositiveSmallIntegerField(default=0)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='turn_login_tokens', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Token de Sesión / Turno',
                'verbose_name_plural': 'Tokens de Sesión / Turno',
                'ordering': ['-created_at'],
            },
        ),
    ]
