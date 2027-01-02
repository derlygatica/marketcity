import json
import os
import secrets
import urllib.request
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .models import (
    Business,
    DigitalScreen,
    Product,
    Promotion,
    ScreenPairingSession,
    ScreenPlan,
    ScreenPlaylistItem,
    ScreenQuotaRequest,
    SystemModuleVersion,
)


def _get_owner_biz(request):
    user = request.user
    qs = Business.objects.filter(owner=user).order_by('created_at')
    if user.is_superuser:
        qs = Business.objects.all().order_by('created_at')
    biz_id = request.POST.get('business_id') or request.session.get('active_business_id')
    biz = qs.filter(pk=biz_id).first() if biz_id else None
    return biz or qs.first()


def _is_superadmin(user):
    if not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return True
    prof = getattr(user, 'profile', None)
    return bool(prof and prof.role == 'admin')


def _send_screen_fcm_push(screen):
    """Envía push silencioso vía FCM si FCM_SERVER_KEY está configurado en el servidor."""
    if not screen.fcm_token:
        return False, "El televisor aún no registra token Push FCM."
    fcm_key = getattr(settings, 'FCM_SERVER_KEY', '') or os.environ.get('FCM_SERVER_KEY', '')
    if not fcm_key:
        return False, "Push FCM en espera (configure FCM_SERVER_KEY en producción; el TV sincronizará al encender, cada 24h o con 'Sincronizar ahora')."

    payload = json.dumps({
        'to': screen.fcm_token,
        'priority': 'high',
        'data': {
            'action': 'sync_now',
            'screen_id': str(screen.id),
            'content_version': str(screen.content_version),
        },
    }).encode('utf-8')
    req = urllib.request.Request(
        'https://fcm.googleapis.com/fcm/send',
        data=payload,
        headers={
            'Authorization': f'key={fcm_key}',
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            if 200 <= resp.status < 300:
                screen.last_push_requested_at = timezone.now()
                screen.save(update_fields=['last_push_requested_at'])
                return True, "Orden de actualización enviada al televisor vía Push FCM."
    except Exception as exc:
        return False, f"No se pudo enviar Push FCM: {exc}"
    return False, "Respuesta inesperada de FCM."


def _authenticate_screen_request(request):
    """Autenticación exclusiva y acotada: solo permite leer esa única pantalla."""
    auth_header = (request.META.get('HTTP_AUTHORIZATION') or '').strip()
    token = ''
    if auth_header.lower().startswith('bearer '):
        token = auth_header[7:].strip()
    if not token:
        token = (request.GET.get('token') or '').strip()

    device_id = (request.META.get('HTTP_X_DEVICE_ID') or request.GET.get('device_id') or '').strip()
    if not token or not device_id:
        return None, JsonResponse({'ok': False, 'error': 'Faltan credenciales de pantalla (token y device_id).'}, status=401)

    screen = DigitalScreen.objects.select_related('business').filter(
        screen_token=token,
        bound_device_id=device_id,
    ).first()
    if not screen:
        return None, JsonResponse({'ok': False, 'error': 'Pantalla desvinculada o dispositivo no autorizado.'}, status=403)

    if not screen.is_active or screen.approval_status != 'approved':
        return None, JsonResponse({'ok': False, 'error': 'Esta pantalla está pausada o pendiente de aprobación.'}, status=403)

    biz = screen.business
    if not biz.is_active or not biz.is_approved or not biz.is_digital_screens_enabled:
        return None, JsonResponse({'ok': False, 'error': 'El módulo de Pantallas Digitales está desactivado para este local.'}, status=403)

    return screen, None


# ==============================================================================
# API REST EXCLUSIVA ANDROID TV & REPRODUCTOR WEB (QR PAIRING + SYNC)
# ==============================================================================

@csrf_exempt
@require_POST
def screen_pairing_start(request):
    """El TV o navegador solicita un QR temporal para vincularse sin escribir claves en el TV."""
    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else request.POST
    except Exception:
        data = request.POST

    device_id = str(data.get('device_id', '')).strip()[:120]
    device_name = str(data.get('device_name', 'Android TV')).strip()[:120] or 'Android TV'
    if not device_id:
        return JsonResponse({'ok': False, 'error': 'device_id es obligatorio.'}, status=400)

    pairing_token = secrets.token_urlsafe(24)
    pairing_code = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(6))
    expires_at = timezone.now() + timezone.timedelta(minutes=10)

    ScreenPairingSession.objects.filter(device_id=device_id, status='pending').update(status='expired')
    session = ScreenPairingSession.objects.create(
        device_id=device_id,
        device_name=device_name,
        pairing_token=pairing_token,
        pairing_code=pairing_code,
        expires_at=expires_at,
    )
    qr_url = request.build_absolute_uri(reverse('screen_pairing_confirm', kwargs={'pairing_token': session.pairing_token}))
    return JsonResponse({
        'ok': True,
        'pairing_token': session.pairing_token,
        'pairing_code': session.pairing_code,
        'qr_url': qr_url,
        'expires_in_seconds': 600,
    })


@require_GET
def screen_pairing_status(request, pairing_token):
    """Consultado solo mientras el TV muestra el QR esperando ser escaneado."""
    device_id = (request.GET.get('device_id') or '').strip()
    session = ScreenPairingSession.objects.select_related('linked_screen__business').filter(
        pairing_token=pairing_token,
        device_id=device_id,
    ).first()
    if not session:
        return JsonResponse({'ok': False, 'status': 'not_found'}, status=404)

    if session.status == 'pending' and timezone.now() > session.expires_at:
        session.status = 'expired'
        session.save(update_fields=['status'])

    if session.status == 'paired' and session.linked_screen and session.linked_screen.is_bound:
        scr = session.linked_screen
        return JsonResponse({
            'ok': True,
            'status': 'paired',
            'screen_id': str(scr.id),
            'screen_name': scr.name,
            'business_name': scr.business.name,
            'orientation': scr.orientation,
            'screen_token': scr.screen_token,
            'content_version': scr.content_version,
        })

    return JsonResponse({'ok': True, 'status': session.status})


@login_required
def screen_pairing_confirm_view(request, pairing_token):
    """Vista móvil donde el administrador escanea el QR del TV y elige qué pantalla proyectar."""
    session = get_object_or_404(ScreenPairingSession, pairing_token=pairing_token)
    if timezone.now() > session.expires_at and session.status == 'pending':
        session.status = 'expired'
        session.save(update_fields=['status'])

    user_businesses = Business.objects.filter(owner=request.user, is_active=True, is_approved=True)
    if request.user.is_superuser:
        user_businesses = Business.objects.filter(is_active=True, is_approved=True)

    screens = list(
        DigitalScreen.objects.filter(
            business__in=user_businesses,
            is_active=True,
            approval_status='approved',
        ).select_related('business').order_by('business__name', 'name')
    )

    if request.method == 'POST' and session.status == 'pending':
        screen_id = (request.POST.get('screen_id') or '').strip()
        screen = get_object_or_404(
            DigitalScreen,
            pk=screen_id,
            business__in=user_businesses,
            is_active=True,
            approval_status='approved',
        )
        if not screen.business.is_digital_screens_enabled:
            messages.error(request, f"El módulo de Pantallas Digitales está apagado en '{screen.business.name}'.")
            return redirect('screen_pairing_confirm', pairing_token=pairing_token)

        if screen.is_bound and screen.bound_device_id != session.device_id:
            messages.error(
                request,
                f"La pantalla '{screen.name}' ya está vinculada a otro dispositivo ({screen.bound_device_name}). Desvincúlala primero desde el Panel del Locatario."
            )
            return redirect('screen_pairing_confirm', pairing_token=pairing_token)

        with transaction.atomic():
            screen.bound_device_id = session.device_id
            screen.bound_device_name = session.device_name or 'TV Vinculado'
            screen.bound_at = timezone.now()
            screen.issue_screen_token()
            screen.save()
            session.linked_screen = screen
            session.status = 'paired'
            session.save(update_fields=['linked_screen', 'status'])

        messages.success(request, f"✓ Televisor vinculado a '{screen.name}' ({screen.business.name}). Ya está proyectando.")
        return redirect('screen_pairing_confirm', pairing_token=pairing_token)

    return render(request, 'pantallas_vincular.html', {
        'pairing': session,
        'screens': screens,
    })


@csrf_exempt
@require_POST
def screen_api_register_fcm(request):
    """Registra el token Push FCM del Android TV para recibir órdenes manuales 'Actualizar ahora'."""
    screen, err = _authenticate_screen_request(request)
    if err:
        return err
    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else request.POST
    except Exception:
        data = request.POST
    fcm_token = str(data.get('fcm_token', '')).strip()[:255]
    if fcm_token:
        screen.fcm_token = fcm_token
        screen.save(update_fields=['fcm_token'])
    return JsonResponse({'ok': True})


@require_GET
def screen_api_sync(request):
    """
    Endpoint liviano de sincronización (al encender, cada 24h, manual o tras Push FCM).
    Devuelve changed=False si la versión local coincide, o la playlist completa si cambió.
    """
    screen, err = _authenticate_screen_request(request)
    if err:
        return err

    client_ver_raw = (request.GET.get('version') or '0').strip()
    client_ver = int(client_ver_raw) if client_ver_raw.isdigit() else 0

    now = timezone.now()
    screen.last_heartbeat_at = now
    if client_ver == screen.content_version:
        screen.last_synced_version = screen.content_version
        screen.save(update_fields=['last_heartbeat_at', 'last_synced_version'])
        return JsonResponse({
            'ok': True,
            'changed': False,
            'content_version': screen.content_version,
            'screen_name': screen.name,
            'orientation': screen.orientation,
        })

    items_payload = []
    for item in screen.playlist_items.filter(is_active=True).select_related('linked_product', 'linked_promo').order_by('order', 'created_at'):
        image_url = ''
        video_url = ''
        title = item.title
        subtitle = item.subtitle

        if item.image:
            image_url = request.build_absolute_uri(item.image.url)
        elif item.linked_product and item.linked_product.image:
            image_url = request.build_absolute_uri(item.linked_product.image.url)
        elif item.linked_promo and item.linked_promo.image:
            image_url = request.build_absolute_uri(item.linked_promo.image.url)

        if item.video_file:
            video_url = request.build_absolute_uri(item.video_file.url)

        if item.item_type == 'product' and item.linked_product:
            title = title or item.linked_product.name
            subtitle = subtitle or f"${item.linked_product.base_price:,}".replace(',', '.')
        elif item.item_type == 'promo' and item.linked_promo:
            title = title or item.linked_promo.title
            subtitle = subtitle or f"Oferta ${item.linked_promo.promo_price:,}".replace(',', '.')

        items_payload.append({
            'id': str(item.id),
            'item_type': item.item_type,
            'title': title,
            'subtitle': subtitle,
            'image_url': image_url,
            'video_url': video_url,
            'duration_seconds': max(3, int(item.duration_seconds or 8)),
        })

    screen.last_synced_version = screen.content_version
    screen.save(update_fields=['last_heartbeat_at', 'last_synced_version'])

    return JsonResponse({
        'ok': True,
        'changed': True,
        'content_version': screen.content_version,
        'screen_id': str(screen.id),
        'screen_name': screen.name,
        'business_name': screen.business.name,
        'orientation': screen.orientation,
        'items': items_payload,
    })


def screen_web_player(request):
    """Reproductor Web Offline-Capable con QR Pairing y sincronización al encender / 24h / manual."""
    return render(request, 'pantallas_player.html', {})


# ==============================================================================
# ACCIONES LOCATARIO (PANEL DE ADMINISTRACIÓN DEL COMERCIO)
# ==============================================================================

@login_required
@require_POST
def owner_screen_save(request):
    business = _get_owner_biz(request)
    if not business:
        return redirect('owner_dashboard')
    if not business.can_use_digital_screens:
        messages.error(request, "El módulo de Pantallas Digitales no está habilitado en tu plan.")
        return redirect('/panel/?tab=pantallas')

    screen_id = (request.POST.get('screen_id') or '').strip()
    name = (request.POST.get('name') or '').strip()[:100]
    location_label = (request.POST.get('location_label') or '').strip()[:120]
    orientation = (request.POST.get('orientation') or 'landscape').strip()
    if orientation not in ('landscape', 'portrait'):
        orientation = 'landscape'

    if not name:
        messages.error(request, "Debes ingresar un nombre para la pantalla.")
        return redirect('/panel/?tab=pantallas')

    if screen_id:
        screen = get_object_or_404(DigitalScreen, pk=screen_id, business=business)
        screen.name = name
        screen.location_label = location_label
        screen.orientation = orientation
        screen.save(update_fields=['name', 'location_label', 'orientation', 'updated_at'])
        screen.bump_version()
        messages.success(request, f"✓ Pantalla '{screen.name}' actualizada.")
    else:
        current_count = business.digital_screens.count()
        if current_count >= business.max_allowed_screens and not request.user.is_superuser:
            messages.warning(
                request,
                f"Alcanzaste tu cupo máximo ({business.max_allowed_screens} pantalla(s)). Solicita cupos adicionales abajo."
            )
            return redirect('/panel/?tab=pantallas')
        is_free = current_count == 0
        business.enable_digital_screens_module = True
        business.save(update_fields=['enable_digital_screens_module'])
        DigitalScreen.objects.create(
            business=business,
            name=name,
            location_label=location_label,
            orientation=orientation,
            is_free_slot=is_free,
            approval_status='approved',
        )
        messages.success(request, f"✓ Pantalla '{name}' creada. Ya puedes agregar contenido y vincular tu TV con QR.")
    return redirect('/panel/?tab=pantallas')


@login_required
@require_POST
def owner_screen_action(request, screen_id):
    business = _get_owner_biz(request)
    if not business:
        return redirect('owner_dashboard')
    screen = get_object_or_404(DigitalScreen, pk=screen_id, business=business)
    action = (request.POST.get('action') or '').strip()

    if action == 'toggle':
        screen.is_active = not screen.is_active
        screen.save(update_fields=['is_active'])
        messages.success(request, f"Pantalla '{screen.name}' {'activada' if screen.is_active else 'pausada'}.")
    elif action == 'unbind':
        screen.unbind_device()
        messages.info(request, f"Televisor desvinculado de '{screen.name}'. Escanea un nuevo QR para enlazar otro dispositivo.")
    elif action == 'push_sync':
        screen.bump_version()
        ok, msg = _send_screen_fcm_push(screen)
        if ok:
            messages.success(request, msg)
        else:
            messages.info(request, f"Versión v{screen.content_version} lista. {msg}")
    elif action == 'delete':
        name = screen.name
        screen.delete()
        messages.info(request, f"Pantalla '{name}' eliminada.")
    return redirect('/panel/?tab=pantallas')


@login_required
@require_POST
def owner_screen_item_save(request, screen_id):
    business = _get_owner_biz(request)
    if not business:
        return redirect('owner_dashboard')
    screen = get_object_or_404(DigitalScreen, pk=screen_id, business=business)

    item_type = (request.POST.get('item_type') or 'image').strip()
    if item_type not in dict(ScreenPlaylistItem.ITEM_TYPE_CHOICES):
        item_type = 'image'
    title = (request.POST.get('title') or '').strip()[:140]
    subtitle = (request.POST.get('subtitle') or '').strip()[:240]
    dur_raw = (request.POST.get('duration_seconds') or '8').strip()
    duration_seconds = max(3, min(120, int(dur_raw))) if dur_raw.isdigit() else 8
    order_raw = (request.POST.get('order') or '0').strip()
    order = int(order_raw) if order_raw.isdigit() else 0

    linked_product = None
    prod_id = (request.POST.get('linked_product_id') or '').strip()
    if prod_id.isdigit():
        linked_product = Product.objects.filter(pk=int(prod_id), business=business).first()

    linked_promo = None
    promo_id = (request.POST.get('linked_promo_id') or '').strip()
    if promo_id.isdigit():
        linked_promo = Promotion.objects.filter(pk=int(promo_id), business=business).first()

    image_file = request.FILES.get('image')
    video_file = request.FILES.get('video_file')
    if video_file:
        max_mb = screen.business.screen_plan.max_video_mb if screen.business.screen_plan else 20
        if video_file.size > max_mb * 1024 * 1024:
            messages.error(request, f"El video supera el límite de {max_mb} MB.")
            return redirect('/panel/?tab=pantallas')

    ScreenPlaylistItem.objects.create(
        screen=screen,
        item_type=item_type,
        title=title,
        subtitle=subtitle,
        image=image_file,
        video_file=video_file,
        linked_product=linked_product,
        linked_promo=linked_promo,
        duration_seconds=duration_seconds,
        order=order,
        is_active=True,
    )
    screen.bump_version()
    messages.success(request, f"✓ Elemento agregado a '{screen.name}' (Versión v{screen.content_version}).")
    return redirect('/panel/?tab=pantallas')


@login_required
@require_POST
def owner_screen_item_delete(request, item_id):
    business = _get_owner_biz(request)
    if not business:
        return redirect('owner_dashboard')
    item = get_object_or_404(ScreenPlaylistItem, pk=item_id, screen__business=business)
    screen = item.screen
    item.delete()
    screen.bump_version()
    messages.info(request, f"Elemento eliminado de '{screen.name}' (Versión v{screen.content_version}).")
    return redirect('/panel/?tab=pantallas')


@login_required
@require_POST
def owner_screen_quota_request(request):
    business = _get_owner_biz(request)
    if not business:
        return redirect('owner_dashboard')
    qty_raw = (request.POST.get('requested_extra_screens') or '1').strip()
    qty = max(1, min(50, int(qty_raw))) if qty_raw.isdigit() else 1
    notes = (request.POST.get('notes') or '').strip()[:240]
    ScreenQuotaRequest.objects.create(
        business=business,
        requested_extra_screens=qty,
        notes=notes,
    )
    messages.success(request, f"✓ Solicitud de +{qty} pantalla(s) adicional(es) enviada a Administración.")
    return redirect('/panel/?tab=pantallas')


# ==============================================================================
# CONSOLA SUPERADMIN (PLANES, APROBACIONES Y MANTENEDORES DE PANTALLAS)
# ==============================================================================

@login_required
@require_POST
def superadmin_screen_plan_save(request):
    if not _is_superadmin(request.user):
        return HttpResponseForbidden("Acceso denegado.")
    plan_id = (request.POST.get('plan_id') or '').strip()
    name = (request.POST.get('name') or '').strip()[:80]
    code = (request.POST.get('code') or '').strip()[:40]
    free_raw = (request.POST.get('free_screens_included') or '1').strip()
    price_raw = (request.POST.get('extra_screen_price_clp') or '9990').strip()
    max_vid_raw = (request.POST.get('max_video_mb') or '20').strip()
    description = (request.POST.get('description') or '').strip()[:200]
    allow_video = request.POST.get('allow_video') == 'on'
    is_active = request.POST.get('is_active') == 'on'

    if not name or not code:
        messages.error(request, "Nombre y código del plan de pantallas son obligatorios.")
        return redirect('/superadmin/?tab=pantallas')

    free_screens = max(0, int(free_raw)) if free_raw.isdigit() else 1
    extra_price = max(0, int(price_raw)) if price_raw.isdigit() else 9990
    max_vid = max(1, int(max_vid_raw)) if max_vid_raw.isdigit() else 20

    if plan_id and plan_id.isdigit():
        plan = get_object_or_404(ScreenPlan, pk=int(plan_id))
        plan.name = name
        plan.code = code
        plan.free_screens_included = free_screens
        plan.extra_screen_price_clp = extra_price
        plan.allow_video = allow_video
        plan.max_video_mb = max_vid
        plan.description = description
        plan.is_active = is_active
        plan.save()
        messages.success(request, f"✓ Plan de pantallas '{plan.name}' actualizado.")
    else:
        ScreenPlan.objects.create(
            name=name,
            code=code,
            free_screens_included=free_screens,
            extra_screen_price_clp=extra_price,
            allow_video=allow_video,
            max_video_mb=max_vid,
            description=description,
            is_active=is_active,
        )
        messages.success(request, f"✓ Plan de pantallas '{name}' creado.")
    return redirect('/superadmin/?tab=pantallas')


@login_required
@require_POST
def superadmin_screen_plan_delete(request, plan_id):
    if not _is_superadmin(request.user):
        return HttpResponseForbidden("Acceso denegado.")
    plan = get_object_or_404(ScreenPlan, pk=plan_id)
    plan.delete()
    messages.info(request, "Plan de pantallas eliminado.")
    return redirect('/superadmin/?tab=pantallas')


@login_required
@require_POST
def superadmin_screen_quota_action(request, req_id):
    if not _is_superadmin(request.user):
        return HttpResponseForbidden("Acceso denegado.")
    qreq = get_object_or_404(ScreenQuotaRequest, pk=req_id)
    action = (request.POST.get('action') or '').strip()
    if qreq.status == 'pending':
        if action == 'approve':
            qreq.status = 'approved'
            qreq.reviewed_by = request.user
            qreq.reviewed_at = timezone.now()
            qreq.save()
            biz = qreq.business
            biz.extra_screen_slots = (biz.extra_screen_slots or 0) + qreq.requested_extra_screens
            biz.enable_digital_screens_module = True
            biz.save(update_fields=['extra_screen_slots', 'enable_digital_screens_module'])
            messages.success(request, f"✓ Cupo de +{qreq.requested_extra_screens} pantalla(s) aprobado para '{biz.name}'.")
        elif action == 'reject':
            qreq.status = 'rejected'
            qreq.reviewed_by = request.user
            qreq.reviewed_at = timezone.now()
            qreq.save()
            messages.info(request, f"Solicitud de '{qreq.business.name}' rechazada.")
    return redirect('/superadmin/?tab=pantallas')


@login_required
@require_POST
def superadmin_screen_admin_action(request):
    if not _is_superadmin(request.user):
        return HttpResponseForbidden("Acceso denegado.")
    action = (request.POST.get('action') or '').strip()

    if action == 'assign_business':
        biz = get_object_or_404(Business, pk=request.POST.get('business_id'))
        plan_id = (request.POST.get('screen_plan_id') or '').strip()
        extra_raw = (request.POST.get('extra_screen_slots') or '0').strip()
        biz.screen_plan = ScreenPlan.objects.filter(pk=int(plan_id)).first() if plan_id.isdigit() else None
        biz.extra_screen_slots = max(0, int(extra_raw)) if extra_raw.isdigit() else 0
        biz.enable_digital_screens_module = request.POST.get('enable_module') == 'on'
        biz.save(update_fields=['screen_plan', 'extra_screen_slots', 'enable_digital_screens_module'])
        messages.success(request, f"✓ Cupos y plan de pantallas actualizados para '{biz.name}'.")
    elif action == 'create_free_screen':
        biz = get_object_or_404(Business, pk=request.POST.get('business_id'))
        name = (request.POST.get('name') or 'Pantalla Principal').strip()[:100]
        orientation = (request.POST.get('orientation') or 'landscape').strip()
        biz.enable_digital_screens_module = True
        biz.save(update_fields=['enable_digital_screens_module'])
        DigitalScreen.objects.create(
            business=biz,
            name=name,
            orientation=orientation if orientation in ('landscape', 'portrait') else 'landscape',
            is_free_slot=True,
            approval_status='approved',
        )
        messages.success(request, f"✓ Pantalla gratuita '{name}' asignada a '{biz.name}'.")
    else:
        screen = get_object_or_404(DigitalScreen, pk=request.POST.get('screen_id'))
        if action == 'toggle':
            screen.is_active = not screen.is_active
            screen.save(update_fields=['is_active'])
            messages.success(request, f"Pantalla '{screen.name}' {'activada' if screen.is_active else 'pausada'}.")
        elif action == 'approve':
            screen.approval_status = 'approved'
            screen.save(update_fields=['approval_status'])
            messages.success(request, f"Pantalla '{screen.name}' aprobada.")
        elif action == 'unbind':
            screen.unbind_device()
            messages.info(request, f"Dispositivo desvinculado de '{screen.name}'.")
        elif action == 'edit':
            screen.name = (request.POST.get('name') or screen.name).strip()[:100]
            screen.location_label = (request.POST.get('location_label') or '').strip()[:120]
            ori = (request.POST.get('orientation') or screen.orientation).strip()
            if ori in ('landscape', 'portrait'):
                screen.orientation = ori
            screen.save(update_fields=['name', 'location_label', 'orientation', 'updated_at'])
            screen.bump_version()
            messages.success(request, f"✓ Pantalla '{screen.name}' modificada.")
        elif action == 'delete':
            screen.delete()
            messages.info(request, "Pantalla eliminada por administración.")

    return redirect('/superadmin/?tab=pantallas')
