from django.contrib import messages
from django.contrib.auth import aauthenticate, alogin, alogout
from django.contrib.auth.models import User
from django.db.models import Max
from django.shortcuts import redirect, render

from ..models import Client
from .helpers import _safe_next


# ═════════════════════════════════════════════════════════════
# Customer sign in / register
# ═════════════════════════════════════════════════════════════
async def login_view(request):
    user = await request.auser()
    if user.is_authenticated:
        return redirect('home')

    if request.method == 'POST':
        user = await aauthenticate(
            request,
            username=request.POST.get('username'),
            password=request.POST.get('password'),
        )
        if user is not None:
            await alogin(request, user)
            return redirect(_safe_next(request, 'home'))
        messages.error(request, "Invalid username or password.")

    return render(request, 'shop/login.html', {'next': request.GET.get('next', '')})


async def register_view(request):
    user = await request.auser()
    if user.is_authenticated:
        return redirect('home')

    errors, form = [], {}
    if request.method == 'POST':
        form = {k: (request.POST.get(k) or '').strip() for k in
                ('username', 'full_name', 'phone', 'email')}
        password = request.POST.get('password') or ''
        confirm = request.POST.get('confirm') or ''

        if len(form['username']) < 3:
            errors.append("Username must be at least 3 characters.")
        if not form['full_name']:
            errors.append("Full name is required.")
        if not form['phone']:
            errors.append("Phone number is required.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if form['username'] and await User.objects.filter(
                username__iexact=form['username']).aexists():
            errors.append("That username is already taken.")

        if not errors:
            new_user = await User.objects.acreate_user(
                username=form['username'], email=form['email'],
                password=password, first_name=form['full_name'])

            if not await Client.objects.filter(phone=form['phone']).aexists():
                max_no = (await Client.objects.aaggregate(m=Max('client_no')))['m'] or 0
                await Client.objects.acreate(client_no=max_no + 1,
                                             clientname=form['full_name'], phone=form['phone'])

            await alogin(request, new_user)
            messages.success(request, "Account created. Welcome!")
            return redirect(_safe_next(request, 'home'))

    return render(request, 'shop/register.html',
                  {'errors': errors, 'form': form, 'next': request.GET.get('next', '')})


async def logout_view(request):
    if request.method == 'POST':
        await alogout(request)
    return redirect('home')


# ═════════════════════════════════════════════════════════════
# Admin / staff sign in
# ═════════════════════════════════════════════════════════════
async def _staff_role(user):
    if user.is_superuser:
        return 'admin'
    if await user.groups.filter(name='Stock Controllers').aexists():
        return 'stock'
    return 'cashier'


def _role_redirect(role):
    return redirect({'admin': 'dashboard', 'stock': 'products'}.get(role, 'pos'))


async def login_admin_view(request):
    user = await request.auser()

    if user.is_authenticated and not user.is_staff:
        return redirect('home')
    if user.is_authenticated and user.is_staff:
        return _role_redirect(await _staff_role(user))

    if request.method == 'POST':
        ident = (request.POST.get('username') or '').strip()
        password = request.POST.get('password')

        username = ident
        if '@' in ident:
            by_email = await User.objects.filter(email=ident).afirst()
            username = by_email.username if by_email else ''

        user = await aauthenticate(request, username=username, password=password)
        if user is not None and user.is_staff:
            await alogin(request, user)
            return _role_redirect(await _staff_role(user))

        messages.error(request, "Access denied. Invalid credentials.")

    return render(request, 'backoffice/auth/login_admin.html')


async def logout_admin_view(request):
    await alogout(request)
    return redirect('login_admin')