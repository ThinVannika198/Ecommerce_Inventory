import json
from decimal import Decimal

from asgiref.sync import sync_to_async
from django.contrib import messages
from django.db import connection, transaction
from django.db.models import F, Max, Sum
from django.http import JsonResponse
from django.shortcuts import aget_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from ..models import Client, Employee, Invoice, InvoiceDetail, Product
from .helpers import MONEY, _parse_date, in_thread, staff_required, user_ctx


# ═════════════════════════════════════════════════════════════
# Orders
# ═════════════════════════════════════════════════════════════
@staff_required
async def orders_view(request):
    day = _parse_date(request.GET.get('date', '').strip())
    channel = request.GET.get('channel', '')

    qs = Invoice.objects.select_related('client', 'employee').order_by('-invoice_date')
    if day:
        qs = qs.filter(invoice_date__date=day)
    invoices = [i async for i in qs]

    # totals per invoice with the ORM (no raw SQL)
    totals = {
        r['invoiceno']: r['t'] async for r in
        InvoiceDetail.objects.values('invoiceno')
        .annotate(t=Sum(F('qty') * F('price'), output_field=MONEY))
    }

    for inv in invoices:
        inv.computed_total = totals.get(inv.invoiceno, 0)
        inv.in_store = bool(inv.employee_id) or (inv.invoicememo or '').startswith('In-Store')
        inv.cashier_name = inv.employee.employeename if inv.employee else "Unlinked / Admin"

    def summary(rows):
        rows = [r for r in rows if r.invoice_status != 'Cancelled']
        return {
            'orders': len(rows),
            'clients': len({r.client_id for r in rows if r.client_id}),
            'walkins': sum(1 for r in rows if not r.client_id),
            'sales': sum(r.computed_total for r in rows),
    }

    online = [i for i in invoices if not i.in_store]
    store = [i for i in invoices if i.in_store]
    shown = online if channel == 'online' else store if channel == 'store' else invoices

    return render(request, 'backoffice/sales/orders.html', {
        'orders': shown, 'day': day,
        'day_iso': day.isoformat() if day else '',
        'channel': channel,
        'all_s': summary(invoices), 'online_s': summary(online), 'store_s': summary(store),
        **await user_ctx(request),
    })

@staff_required
async def order_detail_view(request, invoiceno):
    invoice = await aget_object_or_404(
        Invoice.objects.select_related('client', 'employee'), invoiceno=invoiceno)

    items = [
        {'product_no': r['product_no'], 'productname': r['product_no__productname'],
         'qty': r['qty'], 'price': float(r['price']),
         'line_total': float(r['qty'] * r['price'])}
        async for r in InvoiceDetail.objects.filter(invoiceno_id=invoiceno)
        .values('product_no', 'product_no__productname', 'qty', 'price')
    ]

    subtotal = sum(i['line_total'] for i in items)
    total_amount = float(invoice.total_amount or 0)
    discount = max(subtotal - total_amount, 0)
    paid = float(invoice.amount_paid or 0)

    return render(request, 'backoffice/sales/order_detail.html', {
        'order': invoice, 'items': items,
        'subtotal': subtotal, 'discount': discount,
        'balance': total_amount - paid,
        'cashier_name': invoice.employee.employeename if invoice.employee else "Not Recorded",
    })

@staff_required
async def add_payment_view(request, invoiceno):
    if request.method != 'POST':
        return redirect('order_detail', invoiceno=invoiceno)   # fixed: URL name, not template path

    def _pay():
        try:
            amount = Decimal(request.POST.get('amount', '0'))
        except Exception:
            raise ValueError("Invalid amount format.")

        with transaction.atomic():
            inv = Invoice.objects.select_for_update().get(invoiceno=invoiceno)

            if inv.invoice_status == 'Cancelled':
                raise ValueError("This order is cancelled.") #add cancell func
            
            if amount <= 0 or amount > inv.balance:
                raise ValueError(f"Enter an amount between 0.01 and {inv.balance:.2f}.")

            inv.amount_paid += amount

            if inv.amount_paid >= inv.total_amount:
                inv.invoice_status = 'Paid'
            else:
                inv.invoice_status = 'Partial'

            inv.save(update_fields=['amount_paid', 'invoice_status'])

    try:
        await sync_to_async(_pay, thread_sensitive=True)()
        messages.success(request, "Payment recorded successfully.")
    except ValueError as e:
        messages.error(request, str(e))
    except Invoice.DoesNotExist:
        messages.error(request, "Order not found.")
        return redirect('orders')

    return redirect('order_detail', invoiceno=invoiceno)


# ═════════════════════════════════════════════════════════════
# POS
# ═════════════════════════════════════════════════════════════
@staff_required
async def pos_view(request):
    products = [
        {'product_no': p.product_no, 'name': p.productname,
         'price': float(p.sell_price or 0), 'qty': p.qty_on_hand or 0,
         'photo': p.photo.url if p.photo else ''}
        async for p in Product.objects.order_by('productname')
    ]
    employees = [e async for e in Employee.objects.order_by('employeename')]
    return render(request, 'backoffice/sales/pos.html', {
        'products': products, 'employees': employees, **await user_ctx(request),
    })


async def pos_checkout_view(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'POST only.'}, status=405)

    user = await request.auser()
    if not (user.is_authenticated and user.is_staff) or user.is_superuser:
        return JsonResponse({'ok': False, 'error': 'Not allowed.'}, status=403)

    try:
        data = json.loads(request.body)
        lines = data.get('items', [])
        payment = data.get('payment_method', 'Cash')
        received = Decimal(str(data.get('received') or 0))
        name = (data.get('name') or '').strip()
        phone = (data.get('phone') or '').strip()
        allow_debt = bool(data.get('allow_debt'))
        cashier_id = data.get('cashier_id')
    except Exception:
        return JsonResponse({'ok': False, 'error': 'Invalid data.'}, status=400)

    if not lines:
        return JsonResponse({'ok': False, 'error': 'The cart is empty.'}, status=400)
    if not cashier_id:
        return JsonResponse({'ok': False, 'error': 'Please select a cashier.'}, status=400)

    def _do_sale():
        with transaction.atomic():
            total_final = Decimal('0')
            priced = []

            for line in lines:
                qty = int(line['qty'])
                if qty <= 0:
                    raise ValueError("Invalid quantity.")
                product = Product.objects.select_for_update().get(
                    product_no=int(line['product_no']))
                if product.qty_on_hand < qty:
                    raise ValueError(f"Not enough stock for {product.productname} "
                                     f"(only {product.qty_on_hand} left).")
                disc = Decimal(str(line.get('discount') or 0))
                if not (0 <= disc <= 100):
                    raise ValueError("Discount must be between 0 and 100%.")

                original_unit = product.sell_price
                total_final += original_unit * (1 - disc / 100) * qty
                priced.append((product, qty, original_unit))

            paid = total_final
            if payment == 'Cash' and received < total_final:
                if allow_debt:
                    paid = received
                else:
                    raise ValueError("Cash received is less than the total. "
                                     "Tick 'Customer pays the rest later'.")

            client = None
            if phone:
                client = Client.objects.filter(phone=phone).first()
                if not client and name:
                    max_no = Client.objects.aggregate(Max('client_no'))['client_no__max'] or 0
                    client = Client.objects.create(client_no=max_no + 1,
                                                   clientname=name, phone=phone)
            if paid < total_final and client is None:
                raise ValueError("Enter the customer's name and phone to record a balance.")

            status = 'Paid' if paid >= total_final else ('Partial' if paid > 0 else 'Unpaid')
            memo = f"In-Store | {payment}"
            if paid < total_final:
                memo += f" | Balance {total_final - paid:.2f}"

            try:
                emp = Employee.objects.get(employeeid=cashier_id)
            except Employee.DoesNotExist:
                raise ValueError("Selected Cashier does not exist in the employee database.")

            with connection.cursor() as cur:
                cur.execute("""
                    INSERT INTO invoices
                        (invoice_date, client_no, employeeid, invoice_status,
                         invoicememo, total_amount, amount_paid)
                    VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING invoiceno;
                """, [timezone.now(), client.client_no if client else None,
                      emp.employeeid, status, memo, total_final, paid])
                invoice_no = cur.fetchone()[0]

            for product, qty, unit in priced:
                with connection.cursor() as cur:
                    cur.execute("""
                        INSERT INTO invoice_details (invoiceno, product_no, qty, price)
                        VALUES (%s, %s, %s, %s)
                    """, [invoice_no, product.product_no, qty, unit])
                product.qty_on_hand -= qty
                product.save()

            return invoice_no

    try:
        invoice_no = await in_thread(_do_sale)
    except Product.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Product not found.'}, status=400)
    except ValueError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    return JsonResponse({'ok': True, 'receipt_url': reverse('pos_receipt', args=[invoice_no])})

@staff_required
async def pos_receipt_view(request, invoiceno):
    invoice = await aget_object_or_404(
        Invoice.objects.select_related('client'), invoiceno=invoiceno)

    items = [
        {'productname': r['product_no__productname'], 'qty': r['qty'],
         'price': float(r['price']), 'line_total': float(r['qty'] * r['price'])}
        async for r in InvoiceDetail.objects.filter(invoiceno_id=invoiceno)
        .order_by('product_no__productname')
        .values('product_no__productname', 'qty', 'price')
    ]

    total = float(invoice.total_amount or 0)
    paid = float(invoice.amount_paid or 0)
    return render(request, 'backoffice/sales/pos_receipt.html', {
        'order': invoice, 'items': items, 'subtotal': total, 'discount': 0.00,
        'total_amount': total, 'paid': paid, 'balance': total - paid,
    })