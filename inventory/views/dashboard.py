import json
from datetime import date

from django.db.models import Count, F, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from ..models import Invoice, Product, ProductType, Purchase
from .helpers import MONEY, admin_required, user_ctx

SALES_TARGET = 4000


def _month_start(today, back):
    y, m = today.year, today.month - back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


async def _monthly_data(months=6):
    today = timezone.localdate()
    start = _month_start(today, months - 1)

    # cancelled bills are not sales
    sales_rows = (Invoice.objects.exclude(invoice_status='Cancelled')
                  .filter(invoice_date__date__gte=start)
                  .annotate(m=TruncMonth('invoice_date')).values('m')
                  .annotate(total=Sum('total_amount')))
    purchase_rows = (Purchase.objects.exclude(purchase_status='Cancelled')
                     .filter(purchase_date__date__gte=start)
                     .annotate(m=TruncMonth('purchase_date')).values('m')
                     .annotate(total=Sum('total_amount')))

    sales = {r['m'].strftime('%Y-%m'): float(r['total'] or 0) async for r in sales_rows}
    purchases = {r['m'].strftime('%Y-%m'): float(r['total'] or 0) async for r in purchase_rows}

    keys, labels = [], []
    for i in range(months - 1, -1, -1):
        d = _month_start(today, i)
        keys.append(d.strftime('%Y-%m'))
        labels.append(d.strftime('%b'))

    return {
        'keys': keys,
        'labels': labels,
        'target': [SALES_TARGET] * months,
        'sales': [sales.get(k, 0) for k in keys],
        'purchases': [purchases.get(k, 0) for k in keys],
    }


async def month_customers_view(request):
    try:
        year, month = [int(x) for x in request.GET.get('month', '').split('-')]
    except ValueError:
        return JsonResponse({'error': 'Invalid month.'}, status=400)

    inv = (Invoice.objects.exclude(invoice_status='Cancelled')
           .filter(invoice_date__year=year, invoice_date__month=month))
    rows = (inv.filter(client__isnull=False)
            .values('client_id', 'client__clientname')
            .annotate(orders=Count('invoiceno'), spent=Sum('total_amount'))
            .order_by('-spent'))
    customers = [
        {'name': r['client__clientname'], 'orders': r['orders'], 'spent': float(r['spent'] or 0)}
        async for r in rows
    ]
    total = (await inv.aaggregate(t=Sum('total_amount')))['t'] or 0

    return JsonResponse({
        'month': date(year, month, 1).strftime('%B %Y'),
        'customers_count': len(customers),
        'walkins': await inv.filter(client__isnull=True).acount(),
        'orders': await inv.acount(),
        'sales': float(total),
        'customers': customers,
    })


@admin_required
async def dashboard_view(request):
    # amount actually charged (after discounts); cancelled bills left out
    total_sale = (await Invoice.objects
                  .exclude(invoice_status='Cancelled')
                  .aaggregate(total=Coalesce(Sum('total_amount', output_field=MONEY),
                                             0, output_field=MONEY)))['total']

    total_cost = (await Product.objects.aaggregate(
        total=Coalesce(Sum(F('cost_price') * F('qty_on_hand'), output_field=MONEY),
                       0, output_field=MONEY)))['total']

    payment_sent = (await Purchase.objects.filter(
        purchase_status__in=['Received', 'Partial']
    ).aaggregate(total=Coalesce(Sum('total_amount'), 0, output_field=MONEY)))['total']

    # cash actually collected: works for POS, partial/later payments and online orders
    payment_received = (await Invoice.objects
                        .exclude(invoice_status='Cancelled')
                        .aaggregate(total=Coalesce(Sum('amount_paid', output_field=MONEY),
                                                   0, output_field=MONEY)))['total']

    # what customers still owe
    money_owed = (total_sale or 0) - (payment_received or 0)

    low_stock = await Product.objects.filter(
        qty_on_hand__lte=F('reorder_level'), qty_on_hand__gt=0).acount()
    out_of_stock = await Product.objects.filter(qty_on_hand=0).acount()
    total_products = await Product.objects.acount()

    recent_invoices = [
        i async for i in Invoice.objects.select_related('client').order_by('-invoice_date')[:5]
    ]
    brand_data = [
        b async for b in ProductType.objects
        .annotate(total_stock=Sum('product__qty_on_hand'))
        .filter(total_stock__gt=0).order_by('-total_stock')[:8]
    ]

    months = 12 if request.GET.get('months') == '12' else 6
    chart_data = await _monthly_data(months)

    context = {
        'total_sale': total_sale,
        'total_cost': total_cost,
        'payment_sent': payment_sent,
        'payment_received': payment_received,
        'money_owed': money_owed,
        'low_stock': low_stock,
        'out_of_stock': out_of_stock,
        'total_products': total_products,
        'recent_invoices': recent_invoices,
        'chart_data': chart_data,
        'brand_labels_json': json.dumps([str(b) for b in brand_data]),
        'brand_counts_json': json.dumps([b.total_stock for b in brand_data]),
        **await user_ctx(request),
    }
    return render(request, 'backoffice/dashboard/dashboard.html', context)