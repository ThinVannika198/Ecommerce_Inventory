from datetime import datetime
from functools import wraps
from urllib.parse import quote, urlparse

from asgiref.sync import sync_to_async
from django.contrib import messages
from django.contrib.auth import alogout
from django.db.models import DecimalField
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

MONEY = DecimalField(max_digits=12, decimal_places=2)


# ═════════════════════════════════════════════════════════════
# Helpers
# ═════════════════════════════════════════════════════════════
def in_thread(fn):
    """Run a sync function (transactions, raw SQL, forms) without blocking."""
    return sync_to_async(fn, thread_sensitive=True)()


def _parse_date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _safe_next(request, default):
    nxt = request.POST.get('next') or request.GET.get('next') or ''
    ok = url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()})
    return nxt if ok and nxt else default


async def user_ctx(request):
    u = await request.auser()
    return {
        'me': u,
        'user_is_authenticated': u.is_authenticated,
        'user_username': u.get_username(),
        'user_is_superuser': u.is_superuser,
    }


async def get_cart(request):
    return await request.session.aget('cart', {})


async def save_cart(request, cart):
    await request.session.aset('cart', cart)


# ═════════════════════════════════════════════════════════════
# Access control
# ═════════════════════════════════════════════════════════════
def admin_required(view):
    @wraps(view)
    async def wrapper(request, *args, **kwargs):
        user = await request.auser()
        if not user.is_authenticated:
            return redirect('login_admin')
        if not user.is_superuser:
            await alogout(request)
            messages.error(request, "You have been logged out. Admin privileges required.")
            return redirect('login_admin')
        return await view(request, *args, **kwargs)
    return wrapper


def staff_required(view):
    @wraps(view)
    async def wrapper(request, *args, **kwargs):
        user = await request.auser()
        if not user.is_authenticated:
            return redirect('login_admin')
        if not user.is_staff:
            messages.error(request, "You do not have permission to access this page.")
            return redirect('home')
        
        if user.is_superuser:
            await alogout(request)
            messages.error(request, "Admins cannot make sales. Use a cashier account.")
            return redirect('login_admin')
        return await view(request, *args, **kwargs)
    
    return wrapper


def login_required_async(view):
    @wraps(view)
    async def wrapper(request, *args, **kwargs):
        user = await request.auser()
        if user.is_authenticated:
            return await view(request, *args, **kwargs)
        if request.method == 'POST':
            back = urlparse(request.META.get('HTTP_REFERER', '')).path or '/'
        else:
            back = request.get_full_path()
        messages.info(request, "Please sign in to continue.")
        return redirect(f"{reverse('login')}?next={quote(back)}")
    return wrapper