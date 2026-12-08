from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Max
from django.shortcuts import redirect, render
from django.utils import timezone

from ..models import Product, Purchase, PurchaseDetail, Supplier
from .helpers import admin_required, in_thread


@admin_required
async def stock_management_view(request):
    total_qty = low = out = 0
    rows = []
    async for p in Product.objects.select_related('producttype').order_by('-product_no'):
        qty = p.qty_on_hand or 0
        reorder = p.reorder_level if p.reorder_level is not None else 5
        total_qty += qty
        if qty == 0:
            out += 1
        elif qty <= reorder:
            low += 1

        try:
            photo_url = p.photo.url if p.photo else None
        except Exception:
            photo_url = None

        rows.append({
            'product_no': p.product_no,
            'productname': p.productname,
            'photo_url': photo_url,
            'category': str(p.producttype) if p.producttype_id else 'Uncategorized',
            'qty_on_hand': qty,
            'reorder_level': reorder,
        })

    return render(request, 'backoffice/inventory/stock.html', {
        'products': rows, 'total_qty': total_qty,
        'low_stock_count': low, 'out_of_stock_count': out,
    })


async def stock_adjustment_view(request):
    products = [p async for p in Product.objects.order_by('productname')]

    if request.method == 'POST':
        product_no = request.POST.get('product_no')
        adjustment_type = request.POST.get('adjustment_type')

        def _adjust(qty_change):
            with transaction.atomic():
                try:
                    p = Product.objects.select_for_update().get(product_no=product_no)
                except Product.DoesNotExist:
                    raise ValueError("រកមិនឃើញផលិតផលនេះនៅក្នុងប្រព័ន្ធទេ។")
                if adjustment_type == 'add':
                    p.qty_on_hand += qty_change
                elif adjustment_type == 'subtract':
                    if p.qty_on_hand < qty_change:
                        raise ValueError(f"ស្តុកបច្ចុប្បន្នមានត្រឹមតែ {p.qty_on_hand} មិនអាចកាត់បន្ថយលើសចំនួននេះបានទេ។")
                    p.qty_on_hand -= qty_change
                else:
                    raise ValueError("ប្រភេទនៃការកែតម្រូវមិនត្រឹមត្រូវ។")
                p.save()

        try:
            qty_change = int(request.POST.get('quantity'))
            if qty_change <= 0:
                raise ValueError("បរិមាណកែតម្រូវត្រូវតែជាចំនួនគត់វិជ្ជមានធំជាង 0។")
            await in_thread(lambda: _adjust(qty_change))
            messages.success(request, "កែតម្រូវស្តុកបានដោយជោគជ័យ!")
            return redirect('stock')
        except ValueError as e:
            messages.error(request, str(e))
        except Exception:
            messages.error(request, "មានបញ្ហាកើតឡើងពេលកំពុងកែតម្រូវស្តុក សូមព្យាយាមម្តងទៀត។")

    return render(request, 'backoffice/inventory/stock_adjustment.html', {'products': products})


@admin_required
async def add_purchase_view(request):
    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        product_no = request.POST.get('product')
        qty = int(request.POST.get('qty', 0))
        cost = Decimal(request.POST.get('cost', '0.00'))

        def _save():
            with transaction.atomic():
                product = Product.objects.select_for_update().get(product_no=product_no)
                product.qty_on_hand += qty
                product.save()
                max_no = Purchase.objects.aggregate(Max('purchase_no'))['purchase_no__max'] or 0
                purchase = Purchase.objects.create(
                    purchase_no=max_no + 1, supplier_id=supplier_id,
                    purchase_date=timezone.now(), purchase_status='Received',
                    total_amount=cost * qty)
                PurchaseDetail.objects.create(purchase=purchase, product=product,
                                              qty=qty, cost_price=cost)

        await in_thread(_save)
        messages.success(request, "Stock purchased and added successfully!")
        return redirect('stock')

    suppliers = [s async for s in Supplier.objects.all()]
    products = [p async for p in Product.objects.all()]
    return render(request, 'backoffice/inventory/add_purchase.html',
                  {'suppliers': suppliers, 'products': products})
    
    