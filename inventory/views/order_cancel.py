from django.contrib import messages
from django.db import transaction
from django.db.models import F
from django.shortcuts import redirect

from ..models import Invoice, InvoiceDetail, Product
from .helpers import in_thread, staff_required


@staff_required
async def order_cancel_view(request, invoiceno):
    """Cancel a whole bill and return every item to stock, exactly once."""
    if request.method != 'POST':
        return redirect('order_detail', invoiceno=invoiceno)

    user = await request.auser()
    username = user.get_username()
    reason = (request.POST.get('reason') or '').strip()[:40]

    def _cancel():
        with transaction.atomic():
            # lock the invoice so two clicks / two cashiers cannot cancel it twice
            inv = Invoice.objects.select_for_update().get(invoiceno=invoiceno)
            if inv.invoice_status == 'Cancelled':
                raise ValueError("This order is already cancelled.")

            # quantity sold per product on this bill
            sold = {}
            for row in (InvoiceDetail.objects
                        .filter(invoiceno_id=invoiceno)
                        .values('product_no', 'qty')):
                sold[row['product_no']] = sold.get(row['product_no'], 0) + row['qty']

            # give the exact quantity back (sorted = same lock order every time)
            for product_no in sorted(sold):
                updated = (Product.objects.filter(product_no=product_no)
                           .update(qty_on_hand=F('qty_on_hand') + sold[product_no]))
                if not updated:
                    raise ValueError(f"Product #{product_no} no longer exists, "
                                     "so its stock cannot be restored.")

            note = f"Cancelled by {username}" + (f": {reason}" if reason else "")
            inv.invoicememo = f"{inv.invoicememo or ''} | {note}".strip(' |')
            inv.invoice_status = 'Cancelled'
            inv.save(update_fields=['invoice_status', 'invoicememo'])

            return inv.amount_paid, sum(sold.values())

    try:
        paid, items = await in_thread(_cancel)
    except Invoice.DoesNotExist:
        messages.error(request, "Order not found.")
        return redirect('orders')
    except ValueError as e:
        messages.error(request, str(e))
        return redirect('order_detail', invoiceno=invoiceno)

    msg = f"Order #{invoiceno} cancelled. {items} item(s) returned to stock."
    if paid and paid > 0:
        msg += f" Refund the customer ${paid:.2f}."
    messages.success(request, msg)
    return redirect('order_detail', invoiceno=invoiceno)
