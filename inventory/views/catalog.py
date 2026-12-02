from asgiref.sync import sync_to_async
from django.db.models import Count, F, Max, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import aget_object_or_404, redirect, render

from ..form import ProductForm, ProductTypeForm, SupplierForm
from ..models import Product, ProductType, Supplier
from .helpers import MONEY, admin_required


# ═════════════════════════════════════════════════════════════
# Categories
# ═════════════════════════════════════════════════════════════
@admin_required
async def categories_view(request):
    categories = [c async for c in ProductType.objects.all()]
    return render(request, 'backoffice/catalog/categories.html', {'categories': categories})


async def add_category_view(request):
    if request.method == 'POST':
        max_id = (await ProductType.objects.aaggregate(m=Max('producttype_id')))['m'] or 0
        await ProductType.objects.acreate(
            producttype_id=max_id + 1,
            producttypename=request.POST.get('producttype_name'),
            remarks=request.POST.get('remarks', ''),
            photo=request.FILES.get('photo'),
        )
        return redirect('categories')
    return render(request, 'backoffice/catalog/add_category.html')


async def edit_category_view(request, category_id):
    category = await aget_object_or_404(ProductType, producttype_id=category_id)

    if request.method == 'POST':
        form = ProductTypeForm(request.POST, request.FILES, instance=category)
        if await sync_to_async(form.is_valid)():
            await sync_to_async(form.save)()
            return redirect('categories')
    else:
        form = ProductTypeForm(instance=category)

    return render(request, 'backoffice/catalog/add_category.html',
                  {'form': form, 'category': category})


async def delete_category_view(request, pk):
    category = await aget_object_or_404(ProductType, pk=pk)
    await category.adelete()
    return redirect('categories')


# ═════════════════════════════════════════════════════════════
# Products
# ═════════════════════════════════════════════════════════════
@admin_required
async def products_view(request):
    q = request.GET.get('q', '')
    qs = Product.objects.select_related('producttype').order_by('-product_no')
    if q:
        qs = qs.filter(productname__icontains=q)
    products = [p async for p in qs]
    return render(request, 'backoffice/catalog/products.html', {'products': products})


async def add_product_view(request):
    if request.method == 'POST':
        form = ProductForm(request.POST, request.FILES)
        if await sync_to_async(form.is_valid)():
            await sync_to_async(form.save)()
            return redirect('products')
    else:
        form = ProductForm()
    categories = [c async for c in ProductType.objects.all()]
    return render(request, 'backoffice/catalog/add_product.html',
                  {'form': form, 'categories': categories})


async def edit_product_view(request, product_no):
    product = await aget_object_or_404(Product, product_no=product_no)
    if request.method == 'POST':
        form = ProductForm(request.POST, request.FILES, instance=product)
        if await sync_to_async(form.is_valid)():
            await sync_to_async(form.save)()
            return redirect('products')
    else:
        form = ProductForm(instance=product)
    categories = [c async for c in ProductType.objects.all()]
    return render(request, 'backoffice/catalog/edit_product.html',
                  {'form': form, 'product': product, 'categories': categories})


async def delete_product_view(request, product_no):
    product = await aget_object_or_404(Product, product_no=product_no)
    if request.method == 'POST':
        await product.adelete()
        return redirect('products')
    return render(request, 'backoffice/catalog/delete_product.html', {'product': product})


# ═════════════════════════════════════════════════════════════
# Suppliers
# ═════════════════════════════════════════════════════════════
@admin_required
async def suppliers_view(request):
    q = request.GET.get('q', '')
    status = request.GET.get('status', '')
    tab = request.GET.get('tab', '')

    valid = Q(purchases__purchase_status__in=['Received', 'Partial'])

    qs = Supplier.objects.annotate(
        purchases_count=Count('purchases', filter=valid, distinct=True),
        items_bought=Coalesce(Sum('purchases__details__qty', filter=valid), 0),
        total_spent=Coalesce(
            Sum(F('purchases__details__qty') * F('purchases__details__cost_price'),
                filter=valid, output_field=MONEY),
            0, output_field=MONEY),
    )

    if q:
        qs = qs.filter(suppliername__icontains=q)
    if status:
        qs = qs.filter(status=status)

    if tab == 'top':
        qs = qs.order_by('-items_bought')[:20]   # slice last, after all filters

    suppliers = [s async for s in qs]
    return render(request, 'backoffice/catalog/suppliers.html', {
        'suppliers': suppliers,
        'q': q,
        'current_status': status,
        'current_tab': tab,
    })


async def add_supplier_view(request):
    if request.method == 'POST':
        form = SupplierForm(request.POST, request.FILES)
        if await sync_to_async(form.is_valid)():
            await sync_to_async(form.save)()
            return redirect('suppliers')
    else:
        form = SupplierForm()
    return render(request, 'backoffice/catalog/add_supplier.html', {'form': form})


async def edit_supplier_view(request, supplier_no):
    supplier = await aget_object_or_404(Supplier, supplier_no=supplier_no)
    if request.method == 'POST':
        form = SupplierForm(request.POST, request.FILES, instance=supplier)
        if await sync_to_async(form.is_valid)():
            await sync_to_async(form.save)()
            return redirect('suppliers')
    else:
        form = SupplierForm(instance=supplier)
    return render(request, 'backoffice/catalog/edit_supplier.html',
                  {'form': form, 'supplier': supplier})


async def delete_supplier_view(request, supplier_no):
    supplier = await aget_object_or_404(Supplier, supplier_no=supplier_no)
    if request.method == 'POST':
        await supplier.adelete()
        return redirect('suppliers')
    return render(request, 'backoffice/catalog/delete_supplier.html', {'supplier': supplier})