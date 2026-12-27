# Generated for isolated BusinessStaff authentication per business

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0005_v35_baseline_sync'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='businessstaff',
            options={'ordering': ['business__name', 'username'], 'verbose_name': 'Personal / Garzón del Local', 'verbose_name_plural': 'Personal / Garzones del Local'},
        ),
        migrations.AlterUniqueTogether(
            name='businessstaff',
            unique_together=set(),
        ),
        migrations.AddField(
            model_name='businessstaff',
            name='email',
            field=models.EmailField(blank=True, default='', max_length=254, verbose_name='Correo para Token de Turno'),
        ),
        migrations.AddField(
            model_name='businessstaff',
            name='first_name',
            field=models.CharField(blank=True, default='', max_length=120, verbose_name='Nombre'),
        ),
        migrations.AddField(
            model_name='businessstaff',
            name='password_hash',
            field=models.CharField(blank=True, default='', max_length=255, verbose_name='Hash de Contraseña'),
        ),
        migrations.AddField(
            model_name='businessstaff',
            name='username',
            field=models.CharField(default='', max_length=80, verbose_name='Usuario de Acceso'),
        ),
        migrations.AlterField(
            model_name='businessstaff',
            name='user',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='business_staff_roles', to=settings.AUTH_USER_MODEL, verbose_name='Usuario (legacy)'),
        ),
        migrations.AlterUniqueTogether(
            name='businessstaff',
            unique_together={('business', 'username')},
        ),
        migrations.AddField(
            model_name='turnlogintoken',
            name='staff',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='turn_login_tokens', to='core.businessstaff'),
        ),
        migrations.AlterField(
            model_name='turnlogintoken',
            name='user',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='turn_login_tokens', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='order',
            name='waiter_staff',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='staff_orders', to='core.businessstaff', verbose_name='Personal / Garzón (Aislado)'),
        ),
    ]
