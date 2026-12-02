from decimal import Decimal

from asgiref.sync import sync_to_async
from django.contrib import messages
from django.db.models import Count, F, Max, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import aget_object_or_404, redirect, render

from ..models import Client, ClientType, Invoice, InvoiceDetail
from .helpers import MONEY, _parse_date, admin_required, user_ctx


@admin_required
async def customers_view(request):
    q = request.GET.get('q', '').strip()
    client_id = request.GET.get('id', '').strip()
    date_from = _parse_date(request.GET.get('date_from', '').strip())
    date_to = _parse_date(request.GET.get('date_to', '').strip())
    if date_from and not date_to:
        date_to = date_from

    # CHANGED: cancelled bills never count
    inv_q = ~Q(invoice__invoice_status='Cancelled')
    if date_from:
        inv_q &= Q(invoice__invoice_date__date__gte=date_from)
    if date_to:
        inv_q &= Q(invoice__invoice_date__date__lte=date_to)
    inv_filter = inv_q

    qs = Client.objects.annotate(
        total_spent=Coalesce(Sum('invoice__total_amount', filter=inv_filter), 0, output_field=MONEY),
        orders_count=Count('invoice', filter=inv_filter),
        last_purchase=Max('invoice__invoice_date', filter=inv_filter),
    ).order_by('clientname')

    if date_from or date_to:
        qs = qs.filter(orders_count__gt=0)
    if q:
        qs = qs.filter(clientname__icontains=q)
    if client_id.isdigit():
        qs = qs.filter(client_no=int(client_id))

    clients = [c async for c in qs]

    # gross (before discount) per client, same date filter as the page
    # CHANGED: cancelled bills excluded
    gross_qs = (InvoiceDetail.objects
                .filter(invoiceno__client__isnull=False)
                .exclude(invoiceno__invoice_status='Cancelled'))
    if date_from:
        gross_qs = gross_qs.filter(invoiceno__invoice_date__date__gte=date_from)
    if date_to:
        gross_qs = gross_qs.filter(invoiceno__invoice_date__date__lte=date_to)

    gross = {
        r['invoiceno__client_id']: r['g'] async for r in
        gross_qs.values('invoiceno__client_id')
        .annotate(g=Sum(F('qty') * F('price'), output_field=MONEY))
    }

    for c in clients:
        c.gross_total = gross.get(c.client_no, 0)
        c.discount_given = max(c.gross_total - c.total_spent, 0)

    return render(request, 'backoffice/customers/customers.html', {
        'clients': clients,
        'total_clients': len(clients),
        'total_spent_all': sum(c.total_spent for c in clients),
        'q': q, 'client_id': client_id,
        'date_from': date_from.isoformat() if date_from else '',
        'date_to': date_to.isoformat() if date_to and date_to != date_from else '',
        'total_discount_all': sum(c.discount_given for c in clients),
    })


async def add_customer_view(request):
    client_types = [t async for t in ClientType.objects.all()]
    errors, form_data = [], {}

    if request.method == 'POST':
        form_data = {k: (request.POST.get(k) or '').strip() for k in
                     ('clientname', 'address', 'city', 'phone', 'client_type', 'discount')}

        if not form_data['clientname']:
            errors.append("Customer name is required.")

        discount = None
        if form_data['discount']:
            try:
                discount = Decimal(form_data['discount'])
                if not (0 <= discount <= 100):
                    raise ValueError
            except Exception:
                errors.append("Discount must be a number between 0 and 100.")

        phone = form_data['phone']
        if not errors and phone and await Client.objects.filter(phone=phone).aexists():
            errors.append("A customer with this phone number already exists.")

        if not errors:
            ctype = None
            if form_data['client_type'].isdigit():
                ctype = await ClientType.objects.filter(pk=int(form_data['client_type'])).afirst()
            max_no = (await Client.objects.aaggregate(m=Max('client_no')))['m'] or 0

            await Client.objects.acreate(
                client_no=max_no + 1,
                clientname=form_data['clientname'],
                address=form_data['address'] or None,
                city=form_data['city'] or None,
                phone=phone or None,
                client_type=ctype,
                discount=discount,
            )
            messages.success(request, "Customer added successfully.")
            return redirect('customers')

    return render(request, 'backoffice/customers/add_customers.html',
                  {'errors': errors, 'form_data': form_data, 'client_types': client_types})


@admin_required
async def report_view(request):
    invoiceno = request.GET.get('invoiceno', '').strip()
    client_no = request.GET.get('client_no', '').strip()
    clientname = request.GET.get('clientname', '').strip()

    qs = Invoice.objects.select_related('client', 'employee').order_by('-invoice_date')
    if invoiceno.isdigit():
        qs = qs.filter(invoiceno=int(invoiceno))
    if client_no.isdigit():
        qs = qs.filter(client_id=int(client_no))
    if clientname:
        qs = qs.filter(client__clientname__icontains=clientname)

    invoices = [i async for i in qs]
    inv_ids = [i.invoiceno for i in invoices]

    gross_by_inv = {
        r['invoiceno']: r['g']
        async for r in (
            InvoiceDetail.objects.filter(invoiceno_id__in=inv_ids)
            .values('invoiceno')
            .annotate(g=Coalesce(Sum(F('qty') * F('price'), output_field=MONEY), Decimal('0.00')))
        )
    }

    for inv in invoices:
        gross = gross_by_inv.get(inv.invoiceno, Decimal('0.00'))
        total = inv.total_amount if inv.total_amount is not None else Decimal('0.00')
        discount_amt = max(gross - total, Decimal('0.00'))

        if gross > Decimal('0.00') and discount_amt > Decimal('0.00'):
            discount_pct = (discount_amt / gross) * Decimal('100')
        elif inv.client and inv.client.discount:
            discount_pct = inv.client.discount
        else:
            discount_pct = Decimal('0.00')

        inv.gross_total = gross
        inv.discount_amount = discount_amt
        inv.discount_pct = discount_pct
        inv.total_after_discount = total

    return render(request, 'backoffice/dashboard/report.html', {
        'invoices': invoices,
        'invoiceno': invoiceno,
        'client_no': client_no,
        'clientname': clientname,
        'total_rows': len(invoices),
    })


async def outstanding_balances_view(request):
    def _get_balances():
        # CHANGED: cancelled bills are not money owed
        not_cancelled = ~Q(invoice__invoice_status='Cancelled')
        clients = Client.objects.annotate(
            total_invoiced=Sum('invoice__total_amount', filter=not_cancelled),
            total_paid=Sum('invoice__amount_paid', filter=not_cancelled),
        ).filter(total_invoiced__gt=0)

        outstanding_list = []
        total_outstanding_all = 0

        for c in clients:
            invoiced = c.total_invoiced or 0
            paid = c.total_paid or 0
            balance = invoiced - paid

            if balance > 0:
                outstanding_list.append({
                    'client_no': c.client_no,
                    'clientname': c.clientname,
                    'phone': c.phone or 'N/A',
                    'invoiced': invoiced,
                    'paid': paid,
                    'balance': balance,
                })
                total_outstanding_all += balance

        outstanding_list.sort(key=lambda x: x['balance'], reverse=True)
        return outstanding_list, total_outstanding_all

    outstanding_list, total_outstanding_all = await sync_to_async(
        _get_balances, thread_sensitive=True)()

    # user_ctx uses request.auser(), which is safe in async views
    return render(request, 'backoffice/customers/outstanding_balances.html', {
        'clients': outstanding_list,
        'total_outstanding': total_outstanding_all,
        **await user_ctx(request),
    })


async def customer_statement_view(request, client_no):
    def _get_data():
        client = Client.objects.filter(client_no=client_no).first()
        if not client:
            return None, [], 0, 0

        # list every bill (cancelled ones stay visible)...
        invoices = list(Invoice.objects.filter(client_id=client_no).order_by('-invoice_date'))

        # CHANGED: ...but only count real ones in the totals
        active = [i for i in invoices if i.invoice_status != 'Cancelled']
        total_invoiced = sum(i.total_amount for i in active)
        total_paid = sum(i.amount_paid for i in active)
        balance = total_invoiced - total_paid

        return client, invoices, total_invoiced, balance

    client, invoices, total_invoiced, balance = await sync_to_async(
        _get_data, thread_sensitive=True)()

    if not client:
        return redirect('outstanding_balances')

    return render(request, 'backoffice/customers/customer_statement.html', {
        'client': client,
        'invoices': invoices,
        'total_invoiced': total_invoiced,
        'balance': balance,
    })


# ═════════════════════════════════════════════════════════════
# Customer types (unchanged from your file)
# ═════════════════════════════════════════════════════════════
# Real field names from your ClientType model
NAME_FIELD = 'type_name'
DISCOUNT_FIELD = 'discount_rate'
REMARKS_FIELD = 'remarks'

PK = ClientType._meta.pk.name   # 'client_type'


@admin_required
async def client_types_view(request):
    rows = [
        {
            'pk': t.pk,
            'name': getattr(t, NAME_FIELD),
            'discount': getattr(t, DISCOUNT_FIELD),
            'remarks': getattr(t, REMARKS_FIELD) or '',
        }
        async for t in ClientType.objects.order_by(NAME_FIELD)
    ]
    editing = None
    edit_id = request.GET.get('edit', '')
    if edit_id.isdigit():
        editing = next((r for r in rows if r['pk'] == int(edit_id)), None)

    return render(request, 'backoffice/customers/client_types.html',
                  {'types': rows, 'editing': editing})


@admin_required
async def client_type_save_view(request, pk=None):
    if request.method != 'POST':
        return redirect('client_types')

    name = (request.POST.get('name') or '').strip()
    remarks = (request.POST.get('remarks') or '').strip()
    raw_discount = (request.POST.get('discount') or '').strip()

    if not name:
        messages.error(request, "Customer type name is required.")
        return redirect('client_types')

    try:
        discount = Decimal(raw_discount) if raw_discount else Decimal('0')
        if not (0 <= discount <= 100):
            raise ValueError
    except Exception:
        messages.error(request, "Discount must be a number between 0 and 100.")
        return redirect('client_types')

    same_name = ClientType.objects.filter(**{f'{NAME_FIELD}__iexact': name})
    if pk is not None:
        same_name = same_name.exclude(pk=pk)
    if await same_name.aexists():
        messages.error(request, "That customer type already exists.")
        return redirect('client_types')

    if pk is not None:
        obj = await ClientType.objects.filter(pk=pk).afirst()
        if obj is None:
            messages.error(request, "Customer type not found.")
            return redirect('client_types')
        setattr(obj, NAME_FIELD, name)
        setattr(obj, DISCOUNT_FIELD, discount)
        setattr(obj, REMARKS_FIELD, remarks)
        await obj.asave()
    else:
        max_no = (await ClientType.objects.aaggregate(m=Max('pk')))['m'] or 0
        obj = ClientType(**{
            PK: max_no + 1,
            NAME_FIELD: name,
            DISCOUNT_FIELD: discount,
            REMARKS_FIELD: remarks,
        })
        await obj.asave(force_insert=True)

    messages.success(request, "Customer type saved.")
    return redirect('client_types')


@admin_required
async def client_type_delete_view(request, pk):
    if request.method == 'POST':
        try:
            obj = await aget_object_or_404(ClientType, pk=pk)
            await obj.adelete()
            messages.success(request, "Customer type deleted.")
        except Exception:
            messages.error(request, "This type cannot be deleted (customers may be using it).")
    return redirect('client_types')