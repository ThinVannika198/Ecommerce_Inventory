from decimal import Decimal

from django.contrib import messages
from django.db import connection, transaction
from django.db.models import Max
from django.shortcuts import aget_object_or_404, redirect, render
from django.utils import timezone

from ..models import Client, Product, ProductType
from .helpers import (
    get_cart, in_thread, login_required_async, save_cart, user_ctx,
)


# ═════════════════════════════════════════════════════════════
# Shop pages
# ═════════════════════════════════════════════════════════════
async def home_view(request):
    products = [p async for p in Product.objects.all()]
    cart = await get_cart(request)
    return render(request, 'shop/home.html', {
        'products': products, 'cart_count': len(cart), **await user_ctx(request),
    })


async def collection_view(request):
    categories = [c async for c in ProductType.objects.all()]
    qs = Product.objects.all()
    category_id = request.GET.get('category')
    if category_id:
        qs = qs.filter(producttype_id=category_id)
    products = [p async for p in qs]
    cart = await get_cart(request)
    return render(request, 'shop/collection.html', {
        'categories': categories, 'products': products,
        'cart_count': len(cart), **await user_ctx(request),
    })


async def about_view(request):
    cart = await get_cart(request)
    return render(request, 'shop/about.html', {'cart_count': len(cart), **await user_ctx(request)})


async def product_detail_view(request, product_no):
    product = await aget_object_or_404(Product, product_no=product_no)
    cart = await get_cart(request)
    return render(request, 'shop/product_detail.html', {
        'product': product, 'cart_count': len(cart), **await user_ctx(request),
    })


# ═════════════════════════════════════════════════════════════
# Cart
# ═════════════════════════════════════════════════════════════
@login_required_async
async def add_to_cart_view(request, product_no):
    if request.method != 'POST':
        return redirect('product_detail', product_no=product_no)

    product = await aget_object_or_404(Product, product_no=product_no)
    try:
        quantity = int(request.POST.get('quantity', 1))
    except (TypeError, ValueError):
        quantity = 0

    cart = await get_cart(request)
    key = str(product_no)
    already = cart.get(key, {}).get('quantity', 0)

    if quantity < 1:
        messages.error(request, "Invalid quantity.")
        return redirect('product_detail', product_no=product_no)
    if already + quantity > product.qty_on_hand:
        messages.error(request, f"Only {product.qty_on_hand} of {product.productname} in stock.")
        return redirect('product_detail', product_no=product_no)

    if key in cart:
        cart[key]['quantity'] += quantity
    else:
        cart[key] = {'productname': product.productname,
                     'price': float(product.sell_price), 'quantity': quantity}

    await save_cart(request, cart)
    return redirect('product_detail', product_no=product_no)


async def cart_view(request):
    cart = await get_cart(request)
    items, total = [], 0
    for product_no, item in cart.items():
        line = item['price'] * item['quantity']
        total += line
        items.append({'product_no': product_no, 'productname': item['productname'],
                      'price': item['price'], 'quantity': item['quantity'], 'total_price': line})
    return render(request, 'shop/cart.html', {
        'cart_items': items, 'cart_count': len(cart),
        'total_amount': total, **await user_ctx(request),
    })


@login_required_async
async def update_cart_view(request, product_no):
    if request.method == 'POST':
        try:
            quantity = int(request.POST.get('quantity', 1))
        except ValueError:
            quantity = 1
        cart = await get_cart(request)
        key = str(product_no)
        if key in cart:
            if quantity > 0:
                cart[key]['quantity'] = quantity
            else:
                del cart[key]
            await save_cart(request, cart)
    return redirect('cart_page')


@login_required_async
async def remove_from_cart_view(request, product_no):
    cart = await get_cart(request)
    if cart.pop(str(product_no), None) is not None:
        await save_cart(request, cart)
    return redirect('cart_page')


# ═════════════════════════════════════════════════════════════
# Online checkout  (atomic transaction => one sync block)
# ═════════════════════════════════════════════════════════════
@login_required_async
async def checkout_view(request):
    cart = await get_cart(request)
    if not cart:
        return redirect('cart_page')

    total_amount = sum(i['quantity'] * i['price'] for i in cart.values())
    ctx = {'total_amount': total_amount, 'cart_count': len(cart), 'errors': [], 'form': {}}

    if request.method != 'POST':
        return render(request, 'shop/checkout.html', ctx)

    clientname = (request.POST.get('full_name') or '').strip()
    address = (request.POST.get('shipping_address') or '').strip()
    phone = (request.POST.get('phone_number') or '').strip()
    ctx['form'] = {'full_name': clientname, 'shipping_address': address, 'phone_number': phone}

    if not clientname:
        ctx['errors'].append("Please enter your full name.")
    if not address:
        ctx['errors'].append("Please enter your shipping address.")
    if not phone:
        ctx['errors'].append("Please enter your phone number.")
    if ctx['errors']:
        return render(request, 'shop/checkout.html', ctx)   # fixed path

    def _do_checkout():
        with transaction.atomic():
            for product_no, item in cart.items():
                p = Product.objects.select_for_update().get(product_no=product_no)
                if p.qty_on_hand < int(item['quantity']):
                    raise ValueError(f"Product '{p.productname}' out of stock.")

            client = Client.objects.filter(phone=phone).first()
            if client:
                client.address = address
                if not client.clientname:
                    client.clientname = clientname
                client.save(update_fields=['address', 'clientname'])
            else:
                max_no = Client.objects.aggregate(Max('client_no'))['client_no__max'] or 0
                client = Client.objects.create(client_no=max_no + 1, clientname=clientname,
                                               address=address, phone=phone)

            total = sum(Decimal(str(i['price'])) * int(i['quantity']) for i in cart.values())

            with connection.cursor() as cur:
                cur.execute("""
                    INSERT INTO invoices
                        (invoice_date, client_no, invoice_status, invoicememo, total_amount, amount_paid)
                    VALUES (%s, %s, %s, %s, %s, %s) RETURNING invoiceno;
                """, [timezone.now(), client.client_no, 'Completed',
                      'Online Web Checkout', total, total])
                invoice_no = cur.fetchone()[0]

            for product_no, item in cart.items():
                with connection.cursor() as cur:
                    cur.execute("""
                        INSERT INTO invoice_details (invoiceno, product_no, qty, price)
                        VALUES (%s, %s, %s, %s)
                    """, [invoice_no, product_no, item['quantity'], item['price']])
                p = Product.objects.get(product_no=product_no)
                p.qty_on_hand -= int(item['quantity'])
                p.save()

    try:
        await in_thread(_do_checkout)
    except ValueError as e:
        ctx['errors'].append(str(e))
        return render(request, 'shop/checkout.html', ctx)   # fixed path

    await save_cart(request, {})
    return redirect('checkout_success')


@login_required_async
async def checkout_success_view(request):
    cart = await get_cart(request)
    return render(request, 'shop/checkout_success.html', {'cart_count': len(cart)})