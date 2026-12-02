import json
from datetime import date

from django.db.models import Count, F, Sum, Q, Max
from django.db.models.functions import Coalesce, TruncMonth
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from .models import Invoice, InvoiceDetail, Product, ProductType, Purchase,Client
from .views.helpers import MONEY, admin_required, user_ctx, _parse_date

SALES_TARGET = 4000
# Create your tests here.

def _month_start(today, back):
    y, m =(today.year, today.month-back)
    while m<=0:
        m+=12
        y-=1
    return date(y, m, 1)

async def _monthly_data(months=6):
    
    today= timezone.localdate()
    start= _month_start(today, months-1)
    sales_rows = Invoice.objects.filter(
        invoice_date_date__gte=start
    ).annotate(m=TruncMonth('invoice_date')).values('m').annotate(total=Sum('total_amount'))
    
    purchase_rows = Purchase.objects.exclude('purchase_status'=='Cancelled').filter(
        purchase_date_date__gte=start
    ).annotate(m=TruncMonth('purchase_date')).values('m').annotate(total=Sum('total_amount')) 
    
    sales= {r['m'].strftime('%y-%m'): float(r['total'] or 0) async for r in sales_rows}
    purchases={r['m'].strftime('%y-%m'): float(r['total'] or 0) async for r in purchase_rows}
    
    keys, labels =[],[]
    for i in range(months-1, -1, -1):
        d=_month_start(today, i)
        keys.append(d.strftime('%y-%m'))
        labels.append(d.strftime('%b'))
    
    return{
        'keys': keys,
        'labels': labels,
        'target':[SALES_TARGET]*6,
        'sales': [sales.get(k,0) for k in keys ],
        'purchases': [purchases.get(k,0) for k in keys]
    }
async def month_customers_view(request):
    try:
        year, month=[int(x) for x in request.GET.get('month', '').split('-') ]
    except ValueError:
        return JsonResponse({'error':'Invalid month'}, status=400)
    inv=Invoice.objects.filter(invoice_date__year=year, invoice_date__month=month)
    rows=(inv.filter(client_isnull=False)
            .values('client_id', 'client__clientname')
            .annotate(orders=Count('invoiceno'), spent=Sum('total_amount'))
            .order_by('-spent'))
    customers=[
        {
            'name':r['client__clientname'],
            'order':r['orders'],
            'spent':float(r['spent'] or 0) 
        }async for r in rows
    ]
    total=[await inv.aaggregate(t=Sum('total_amount'))]['t'] or 0
    
    return JsonResponse({
        'month': date(year, month, 1).strftime('%B %Y'),
        'customers_count': len(customers),
        'walkin': await inv.filter(client_isnull=True).acount(),
        'orders': await inv.acount(),
        'sales': float(total),
        'customers': customers
    })
@admin_required
async def dashboard_view(request):
    total_sale=(await InvoiceDetail.objects.aaggregate(total=Coalesce(Sum(F('qty')*F('price'), output_field=MONEY),0, output_field=MONEY)))['total']
    total_cost=(await Product.objects.aaggregate(total=Coalesce(Sum(F('cost_price')*F('qty_on_hand'), output_field=MONEY),0,output_field=MONEY)))['total']
    payment_sent=(await Purchase.objects.filter(purchase_status__in=['received', 'partial']).aaggregate(Coalesce(Sum('total_amount'),0,output_field=MONEY)))
    payment_received=(await Invoice.objects.filter(invoiceno__invoice_staus='paid').aaggregate(total=Coalesce(Sum(F('qty')*F('price'), output_field=MONEY),0, output_field=MONEY)))['total']
    low_stock=await Product.objects.filter(qty_on_hand__lte=F('reorder_level'), qty_on_hand=0).acount()
    out_of_stock= await Product.objects.filter(qty_on_hand=0).acount()
    total_product= await Product.objects.acount()
    recent_invoices=[i async for i in Invoice.objects.select_related('client').order_by('-invoice_date')][:5]
    brand_data= [b async for b in ProductType.objects.annotate(total_stock=Sum('product__qty_on_hand')).filter(total_stock__gte=0 ).order_by('-total_stock')[:8]]
    months= 12 if request.GET.get('month') == 12 else 6
    chart_data= await _monthly_data(months)
    context={
        'total_sale': total_sale,
        'total_cost': total_cost,
        'payment_sent': payment_sent,
        'payment_received': payment_received,
        'low_stock': low_stock,
        'out_of_stock': out_of_stock,
        'total_product': total_product,
        'brand_label_json': json.dumps([ str(b) for b  in brand_data]),
        'brand_count_json': json.dumps([b.total_stock for b in brand_data]),
        'recent_invoices': recent_invoices,
        'chart_data': chart_data,
        ** await user_ctx(request)
    }
    return render(request, 'backoffice/dashboard/dashboard.html', context)

async def customers_view(request):
    q= request.GET.get('q', '').strip()
    client_id=request.GET.get('id', '').strip()
    date_from=_parse_date(request.GET.get('date_from', '').strip())
    date_to=_parse_date(request.GET.get('date_to', '').strip())
    if date_from and not date_to:
        date_from=date_to
        
    inv_q=Q()
    if date_from:
        inv_q &=Q(invoice__invoice_date__date__gte=date_from)
        
    if date_to:
        inv_q &=Q(invoice__invoice_date__date__lte=date_to)
    inv_filter= inv_q or None
    
    qs=Client.objects.annotate(
        total_spent=Coalesce(Sum('invoice__total_amount', inv_filter=inv_filter),0, output_field=MONEY ),
        orders_count=Count('invoice', filter=inv_filter),
        last_purchase=Max('invoice__invoice_date', filter=inv_filter)
    ).order_by('clientname')
    if date_from or date_to:
        qs=qs.filter(orders_count__gt=0)
    if q:
        qs=qs.filter(clientname__icontain=q)
    if client_id.isdigit():
        qs=qs.filter(client_id=int(client_id))
    
    clients = [c async for c in qs]
    
    gross_qs= InvoiceDetail.objects.filter(invoiceno__client__isnull=False)
    if date_from:
        gross_qs=gross_qs.filter(invoice__invoice_date__date__gte=date_from)
    if date_to:
        gross_qs=gross_qs.filter(invoice__invoice_date__date__lte=date_to)
        
    gross={
        r['invoice__client_id']: r['g'] async for r in
        gross_qs.values('invoice__client_id').annotate(g=Sum(F('qty')*F('price'),output_field=MONEY))
    }
    for c in clients:
        c.gross_total= gross.get('c.client_no', 0) 
        c.discount_given=Max(c.gross_total - c.total_spent,0)
        
    context={
        'client': clients,
        'q':q, 'client_id':client_id,
        'total_client': len(clients),
        'total_spent_all': sum(c.total_spent for c in clients),
        'date_from': date_from.isoformat() if date_from else '',
        'date_to': date_to.isoformat() if date_to and date_to !=date_from else '',
        'total_discount_all': sum(c.discount_given for c in clients),
    }
    
    return render(request, 'backoffice/customers/customers.html', context)