from .input_money import prepare_order_input
from .currency_conversion import CurrencyConversionError, execute_store_conversion
from accounts.customer_notes import apply_customer_private_note
from accounts.models import normalize_phone_number, customers_with_phone
# -*- coding: utf-8 -*-
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib.auth import update_session_auth_hash
from django.core.paginator import Paginator
from django.http import JsonResponse, HttpResponse
from django.http import Http404
import csv
import codecs
import io
import html
import logging
import zipfile
import time
from io import BytesIO
from contextlib import contextmanager
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.db.models import Sum
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.decorators.cache import never_cache
from orders.alerts import has_linked_app, order_alert_state
from products.models import ProductDetails ,Product, ProductGallery, ProductBarcode
from products.utils import fix_missing_buy_price_for_product, apply_purchase_price_to_empty_sales
# --- استيراد المودلز من التطبيقات المختلفة ---
from products.models import Category, Product
from products.forms import CategoryForm, ProductForm
from stores.models import Store, StorePaymentMethod, Warehouse, WarehouseTransfer, WarehouseTransferItem, InventoryAdjustment, StockMovement
from stores.forms import WarehouseForm
from orders.models import Order, OrderItem
from accounts.models import PointsTransaction, AccountingClient, SystemNotification, DeleteSync, StoreUser
from accounts.store_user_forms import StoreUserForm
from .user_sync_notice import notify_user_sync_required
from .store_user_deletion import has_store_documents
from .account_views import OwnerAccountForm, save_owner_account
from django.contrib.auth import update_session_auth_hash
from django.views.decorators.debug import sensitive_post_parameters
from cart.models import Cart, CartItem
from loyalty.models import LoyaltyPoints
from mobile_sync.models import MobileDeleteSync
from employees.forms import EmployeeForm, SalaryPaymentForm, SalaryPaymentVoucherForm
from employees.models import (
    Employee,
    EmployeeDepartment,
    EmployeeJobTitle,
    EmployeePayPeriod,
    SalaryPayment,
    SalaryPaymentVoucher,
)

# 1. الزبون موجود بـ accounts (حسب كلامك)
from accounts.models import Customer
from django.contrib import messages
###
from django.contrib.auth.hashers import check_password
from django.db.models import Q
from accounts.models import Supplier
from django.http import JsonResponse
# Expenses
from .models import Expense, ExpenseType, ExpenseReason, FixedAsset, ContactInfo

FIXED_EXPENSE_TYPES = ["صرفيات عمل", "صرفيات عامة"]
# أما إذا كنت ناقله كمان لـ accounts، الغي السطر اللي فوق واستخدم هاد:
from decimal import Decimal, InvalidOperation


@contextmanager
def _store_reset_delete_logging_disabled():
    from django.db.models.signals import pre_delete
    from accounts.party_fx_signals import suspend_party_fx_for_store_reset
    from accounts import signals as account_signals
    from mobile_sync import signals as mobile_signals
    from mobile_sync.order_identity import document_identity_reset

    receivers = [
        (account_signals.log_supplier_delete, Supplier),
        (account_signals.log_customer_delete, Customer),
        (account_signals.log_category_delete, Category),
        (account_signals.log_product_delete, Product),
        (account_signals.log_product_barcode_delete, ProductBarcode),
        (account_signals.log_order_delete, Order),
        (account_signals.log_order_item_delete, OrderItem),
        (account_signals.log_points_delete, PointsTransaction),
        (account_signals.log_expense_delete, Expense),
        (account_signals.log_warehouse_delete, Warehouse),
        (account_signals.log_store_user_delete, StoreUser),
        (mobile_signals.log_category_delete, Category),
        (mobile_signals.log_product_delete, Product),
        (mobile_signals.log_store_user_delete, StoreUser),
        (mobile_signals.log_customer_delete, Customer),
        (mobile_signals.log_order_delete, Order),
        (mobile_signals.log_product_barcode_delete, ProductBarcode),
        (mobile_signals.log_inventory_adjustment_delete, InventoryAdjustment),
        (mobile_signals.log_stock_movement_delete, StockMovement),
        (mobile_signals.log_expense_delete, Expense),
        (mobile_signals.log_expense_type_delete, ExpenseType),
        (mobile_signals.log_expense_reason_delete, ExpenseReason),
        (mobile_signals.log_fixed_asset_delete, FixedAsset),
        (mobile_signals.log_employee_department_delete, EmployeeDepartment),
        (mobile_signals.log_employee_job_title_delete, EmployeeJobTitle),
        (mobile_signals.log_employee_pay_period_delete, EmployeePayPeriod),
        (mobile_signals.log_employee_delete, Employee),
        (mobile_signals.log_salary_payment_voucher_delete, SalaryPaymentVoucher),
        (mobile_signals.log_salary_payment_delete, SalaryPayment),
    ]

    for receiver, sender in receivers:
        pre_delete.disconnect(receiver=receiver, sender=sender)
    try:
        with suspend_party_fx_for_store_reset(), document_identity_reset():
            yield
    finally:
        for receiver, sender in receivers:
            pre_delete.connect(receiver, sender=sender)


def _delete_reset_sync_rows(store, main_warehouse_id):
    delete_sync_targets = {
        "accounts.Supplier": Supplier.objects.filter(store=store).values("id"),
        "accounts.Customer": Customer.objects.filter(store=store).values("id"),
        "products.Category": Category.objects.filter(store=store).values("id"),
        "products.Product": Product.objects.filter(store=store).values("id"),
        "products.ProductBarcode": ProductBarcode.objects.filter(product__store=store).values("id"),
        "orders.Order": Order.objects.filter(store=store).values("id"),
        "orders.OrderItem": OrderItem.objects.filter(order__store=store).values("id"),
        "accounts.PointsTransaction": PointsTransaction.objects.filter(customer__store=store).values("id"),
        "dashboard.Expense": Expense.objects.filter(store=store).values("id"),
        "stores.Warehouse": Warehouse.objects.filter(store=store)
        .exclude(id=main_warehouse_id)
        .values("id"),
        "stores.WarehouseTransfer": WarehouseTransfer.objects.filter(store=store).values("id"),
        "stores.WarehouseTransferItem": WarehouseTransferItem.objects.filter(store=store).values("id"),
        "stores.InventoryAdjustment": InventoryAdjustment.objects.filter(store=store).values("id"),
        "stores.StockMovement": StockMovement.objects.filter(store=store).values("id"),
        "accounts.StoreUser": StoreUser.objects.filter(store=store).values("id"),
    }

    for model_name, ids in delete_sync_targets.items():
        DeleteSync.objects.filter(
            store_model_name=model_name,
            store_record_id__in=ids,
        ).delete()

    MobileDeleteSync.objects.filter(merchant_id=store.id).delete()


def _order_balance_delta(order):
    amount = order.net_total if order.document_kind == 1 else (
        (order.amount or Decimal("0")) - (order.discount or Decimal("0")))
    payment = order.payment or Decimal("0")
    delta = amount - payment
    if order.transaction_type in ("sale_return", "purchase_return"):
        return -delta
    return delta


def _preferred_price_level_from_request(value):
    try:
        level = int(value)
    except (TypeError, ValueError):
        return 0
    return level if level in (0, 1, 2, 3, 4, 5) else 0
from datetime import date as dt_date
from django.db.models import Sum
###

from django.db.models import (
    Sum, F, DecimalField, ExpressionWrapper,
    OuterRef, Subquery, Value, Case, When
)
from django.db.models.functions import Abs, Coalesce, Cast

from stores.models import Store
from products.models import Product, Category
from orders.models import OrderItem

from django.urls import reverse
from products.ordering import display_order, product_display_order
from stores.storefront_stock import with_storefront_stock, selected_warehouse_ids

logger = logging.getLogger(__name__)

INACTIVE_STORE_ALLOWED_DASHBOARD_VIEWS = {
    "store_users_list",
    "store_user_create",
    "store_user_update",
    "store_user_delete",
}


def _current_warehouse_for_request(request, store):
    if request.user.id == store.owner_id:
        return store.warehouses.filter(is_main=True, is_active=True).first()
    user = _current_store_user_for_request(request, store)
    if user and user.warehouse_id and user.warehouse.is_active:
        return user.warehouse
    return None


def _order_warehouse(request, store):
    if request.user.id == store.owner_id and request.POST.get("warehouse_id"):
        if not request.POST["warehouse_id"].isdigit():
            raise Http404
        return get_object_or_404(Warehouse, pk=request.POST["warehouse_id"], store=store, is_active=True)
    return _current_warehouse_for_request(request, store)


def _validate_order_stock(request, store, warehouse, order=None):
    if warehouse is None:
        return "يجب ربط المستخدم بمستودع فعال قبل إنشاء الطلب."
    if request.POST.get("transaction_type", "sale") not in ("sale", "purchase", "sale_return", "purchase_return"):
        return "نوع العملية غير صحيح."
    products = request.POST.getlist("product_id[]")
    quantities = request.POST.getlist("quantity[]")
    prices = request.POST.getlist("price[]")
    if not products or len(products) != len(quantities) or len(products) != len(prices):
        return "بيانات مواد الطلب غير مكتملة."
    totals = {}
    item_ids = request.POST.getlist("item_id[]")
    existing_items = {str(item.pk): item for item in order.items.all()} if order else {}
    for index, (product_id, raw_quantity, raw_price) in enumerate(zip(products, quantities, prices)):
        qty = _to_decimal(raw_quantity)
        price = _to_decimal(raw_price, default="NaN")
        if not qty.is_finite() or qty <= 0 or not price.is_finite() or price < 0:
            return "يجب أن تكون الكمية موجبة والسعر رقماً غير سالب."
        if not product_id.isdigit():
            return "المادة المحددة غير صحيحة."
        if index < len(item_ids) and item_ids[index] in existing_items:
            qty += existing_items[item_ids[index]].bonus_quantity
        totals[int(product_id)] = totals.get(int(product_id), Decimal("0")) + qty
    locked = list(Product.objects.select_for_update().filter(store=store, pk__in=totals).order_by("pk"))
    if len(locked) != len(totals):
        return "المادة المحددة غير موجودة في المتجر."
    if request.POST.get('transaction_type', 'sale') in ('sale', 'purchase_return') and OrderItem.objects.filter(
            order__store=store, product_id__in=totals).filter(Q(input_data__contains='"device"') | Q(input_data__contains='"consignment"')).exists():
        return 'بيع أو إرجاع الأجهزة المرتبطة بـIMEI متاح من التطبيق التجريبي حالياً.'
    if store.allow_negative_warehouse_sale or request.POST.get("transaction_type", "sale") not in ("sale", "purchase_return"):
        return None
    stock = with_storefront_stock(Product.objects.filter(pk__in=totals, store=store), store,
                                  [warehouse.pk], exclude_order=order)
    for product in stock:
        if product.real_stock_calc < totals[product.pk]:
            return f"الكمية غير كافية في المستودع {warehouse.name} للمادة {product.name}. البيع السالب غير مسموح."
    return None


def _current_store_user_for_request(request, store):
    store_user_id = request.session.get("store_user_id")
    if not store_user_id:
        return None
    return (
        StoreUser.objects.filter(
            pk=store_user_id,
            store=store,
            auth_user=request.user,
            is_active=True,
        )
        .select_related("warehouse")
        .first()
    )


def _ensure_owner_store_user_for_dashboard(store):
    from accounts.models import ensure_owner_store_user

    return ensure_owner_store_user(store)


def _can_access_store_permission(request, store, permission_key):
    if store.owner_id == request.user.id:
        return True
    store_user = _current_store_user_for_request(request, store)
    if not store_user:
        return False
    return bool((store_user.permissions or {}).get(permission_key))


def _get_store_for_dashboard(request, store_slug):
    store = Store.objects.filter(slug=store_slug).first()
    if not store:
        raise Http404

    is_owner = store.owner_id == request.user.id

    if not store.is_active:
        url_name = getattr(getattr(request, "resolver_match", None), "url_name", "")
        if not is_owner or url_name not in INACTIVE_STORE_ALLOWED_DASHBOARD_VIEWS:
            raise Http404

    if is_owner:
        return store

    store_user_id = request.session.get("store_user_id")
    if store_user_id:
        su = StoreUser.objects.filter(
            pk=store_user_id,
            auth_user=request.user,
            store=store,
            is_active=True,
        ).first()
        if su:
            return store

    raise Http404


def _rebuild_missing_cashback(store):
    generic_customer_name = "زبون عام"
    cashback_percent = Decimal(store.cashback_percentage or 0)
    created = 0
    skipped_existing = 0
    skipped_generic = 0
    skipped_empty = 0
    skipped_no_profit = 0

    orders = (
        Order.objects.filter(
            store=store,
            document_kind=1,
            transaction_type="sale",
            status="confirmed",
        )
        .select_related("customer")
        .prefetch_related("items", "items__product")
        .order_by("id")
    )

    for order in orders:
        customer = order.customer
        customer_name = (customer.name or "").strip() if customer else ""
        if not customer or customer_name == generic_customer_name:
            skipped_generic += 1
            continue

        note = f"كاش باك من طلب بيع رقم {order.id}"
        if PointsTransaction.objects.filter(customer=customer, note=note).exists():
            skipped_existing += 1
            continue

        total_profit = Decimal("0")
        has_items = False
        for item in order.items.all():
            has_items = True
            buy_price = item.buy_price
            if buy_price in (None, ""):
                buy_price = item.product.get_avg_buy_price() if item.product_id else Decimal("0")
            total_profit += Decimal(item.price or 0) * abs(Decimal(item.quantity or 0)) - Decimal(buy_price or 0) * item.stock_quantity

        if not has_items:
            skipped_empty += 1
            continue

        if total_profit <= 0 or cashback_percent <= 0:
            skipped_no_profit += 1
            continue

        cashback_value = (total_profit * cashback_percent / Decimal("100")).quantize(Decimal("0.01"))
        if cashback_value <= 0:
            skipped_no_profit += 1
            continue

        PointsTransaction.objects.create(
            customer=customer,
            customer_name=str(customer),
            points=cashback_value,
            transaction_type="add",
            note=note,
        )
        created += 1

    return {
        "created": created,
        "skipped_existing": skipped_existing,
        "skipped_generic": skipped_generic,
        "skipped_empty": skipped_empty,
        "skipped_no_profit": skipped_no_profit,
    }


def _is_store_owner(request, store):
    return store.owner_id == request.user.id


def _enforce_order_owner_for_store_user(request, store, order, store_slug):
    if _is_store_owner(request, store):
        return None
    # store user: only allowed to access own orders
    if order.created_by_id != request.user.id:
        messages.error(request, "لا تملك صلاحية تعديل/عرض فواتير مستخدم آخر.")
        return redirect("dashboard:orders_list", store_slug=store_slug)
    return None


@login_required
def warehouses_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    warehouses = Warehouse.objects.filter(store=store).order_by("-is_main", "name", "id")
    return render(
        request,
        "dashboard/warehouses_list.html",
        {"store": store, "warehouses": warehouses},
    )


@login_required
def warehouse_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if request.method == "POST":
        form = WarehouseForm(request.POST)
        if form.is_valid():
            obj = form.save(commit=False)
            obj.store = store
            obj.save()
            messages.success(request, "تم إضافة المستودع.")
            return redirect("dashboard:warehouses_list", store_slug=store.slug)
    else:
        form = WarehouseForm()
    return render(
        request,
        "dashboard/warehouse_form.html",
        {"store": store, "form": form, "title": "إضافة مستودع"},
    )


@login_required
def warehouse_update(request, store_slug, warehouse_id):
    store = _get_store_for_dashboard(request, store_slug)
    warehouse = get_object_or_404(Warehouse, pk=warehouse_id, store=store)
    if request.method == "POST":
        form = WarehouseForm(request.POST, instance=warehouse)
        if form.is_valid():
            form.save()
            messages.success(request, "تم تعديل المستودع.")
            return redirect("dashboard:warehouses_list", store_slug=store.slug)
    else:
        form = WarehouseForm(instance=warehouse)
    return render(
        request,
        "dashboard/warehouse_form.html",
        {"store": store, "form": form, "warehouse": warehouse, "title": "تعديل مستودع"},
    )


@login_required
@require_POST
def warehouse_delete(request, store_slug, warehouse_id):
    store = _get_store_for_dashboard(request, store_slug)
    warehouse = get_object_or_404(Warehouse, pk=warehouse_id, store=store)
    try:
        warehouse.delete()
        messages.success(request, "تم حذف المستودع.")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("dashboard:warehouses_list", store_slug=store.slug)


@login_required
def store_users_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    users = StoreUser.objects.filter(store=store).select_related("store").order_by("name", "id")
    for user in users:
        permissions = user.permissions or {}
        if permissions.get("stock.movement"):
            permissions["stock_movement"] = True
        user.permissions = permissions
    users_count = users.count()
    can_add_store_user = users_count < store.max_store_users
    return render(
        request,
        "dashboard/store_users_list.html",
        {
            "store": store,
            "users": users,
            "users_count": users_count,
            "can_add_store_user": can_add_store_user,
        },
    )


@login_required
def store_user_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    warehouses_qs = Warehouse.objects.filter(store=store).order_by("-is_main", "name", "id")
    main_warehouse = warehouses_qs.filter(is_main=True).first()
    users_count = StoreUser.objects.filter(store=store).count()
    if users_count >= store.max_store_users:
        messages.error(
            request,
            f"لا يمكن إضافة مستخدم جديد. الحد المسموح لهذا التاجر هو {store.max_store_users} مستخدم.",
        )
        return redirect("dashboard:store_users_list", store_slug=store.slug)
    if request.method == "POST":
        form = StoreUserForm(request.POST, warehouses_qs=warehouses_qs)
        if form.is_valid():
            obj = form.save(commit=False)
            obj.store = store
            if obj.warehouse_id is None:
                obj.warehouse = main_warehouse
            obj.save()
            messages.success(request, "تم إضافة المستخدم.")
            notify_user_sync_required(request)
            return redirect("dashboard:store_users_list", store_slug=store.slug)
    else:
        form = StoreUserForm(
            warehouses_qs=warehouses_qs,
            initial={"warehouse": main_warehouse},
        )
    return render(
        request,
        "dashboard/store_user_form.html",
        {"store": store, "form": form, "title": "إضافة مستخدم"},
    )


@login_required
def store_user_update(request, store_slug, user_id):
    store = _get_store_for_dashboard(request, store_slug)
    obj = get_object_or_404(StoreUser, pk=user_id, store=store)
    warehouses_qs = Warehouse.objects.filter(store=store).order_by("-is_main", "name", "id")
    if request.method == "POST":
        form = StoreUserForm(request.POST, instance=obj, warehouses_qs=warehouses_qs)
        if form.is_valid():
            form.save()
            if obj.is_owner and request.user.pk == obj.auth_user_id:
                update_session_auth_hash(request, User.objects.get(pk=obj.auth_user_id))
            messages.success(request, "تم تعديل المستخدم.")
            notify_user_sync_required(request)
            return redirect("dashboard:store_users_list", store_slug=store.slug)
    else:
        form = StoreUserForm(instance=obj, warehouses_qs=warehouses_qs)
    return render(
        request,
        "dashboard/store_user_form.html",
        {"store": store, "form": form, "obj": obj, "title": "تعديل مستخدم"},
    )


@login_required
@require_POST
def store_user_delete(request, store_slug, user_id):
    store = _get_store_for_dashboard(request, store_slug)
    with transaction.atomic():
        obj = get_object_or_404(
            StoreUser.objects.select_for_update(), pk=user_id, store=store,
        )
        if obj.is_owner:
            messages.error(request,
                "لا يمكن حذف ملف مالك المتجر من مستخدمي المتجر. حذف حساب المالك "
                "قد يحذف متاجره ومستخدميها وبياناتها؛ يتم ذلك من إدارة الحسابات مع مراجعة الروابط.")
            return redirect("dashboard:store_users_list", store_slug=store.slug)
        if has_store_documents(obj):
            messages.error(request,
                "لا يمكن حذف المستخدم لأنه مرتبط بفواتير أو مستندات في المتجر. "
                "يمكنك تعطيل حسابه بدلًا من حذفه للحفاظ على سجل المستندات.")
            return redirect("dashboard:store_users_list", store_slug=store.slug)
        obj.delete()
    messages.success(request, "تم حذف المستخدم.")
    notify_user_sync_required(request)
    return redirect("dashboard:store_users_list", store_slug=store.slug)


@login_required
def employees_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    q = (request.GET.get("q") or "").strip()
    employees = (
        Employee.objects
        .filter(store=store)
        .select_related("department", "job_title", "pay_period")
        .order_by("name", "id")
    )
    if q:
        employees = employees.filter(
            Q(name__icontains=q)
            | Q(national_id__icontains=q)
            | Q(mobile__icontains=q)
        )

    paginator = Paginator(employees, 20)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "dashboard/employees/list.html",
        {
            "store": store,
            "page_obj": page_obj,
            "q": q,
        },
    )


@login_required
def employee_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if request.method == "POST":
        form = EmployeeForm(request.POST, store=store)
        if form.is_valid():
            employee = form.save(commit=False)
            employee.store = store
            employee.historical_exchange_rate = store.exchange_rate if store.exchange_rate and store.exchange_rate > 0 else None
            employee.save()
            messages.success(request, "تم إضافة الموظف.")
            return redirect("dashboard:employees_list", store_slug=store.slug)
    else:
        form = EmployeeForm(store=store)
    return render(
        request,
        "dashboard/employees/form.html",
        {"store": store, "form": form, "title": "إضافة موظف"},
    )


@login_required
def employee_update(request, store_slug, employee_id):
    store = _get_store_for_dashboard(request, store_slug)
    employee = get_object_or_404(Employee, pk=employee_id, store=store)
    if request.method == "POST":
        form = EmployeeForm(request.POST, instance=employee, store=store)
        if form.is_valid():
            employee = form.save(commit=False)
            if "salary" in form.changed_data:
                employee.historical_exchange_rate = store.exchange_rate if store.exchange_rate and store.exchange_rate > 0 else None
            employee.save()
            messages.success(request, "تم تعديل بيانات الموظف.")
            return redirect("dashboard:employees_list", store_slug=store.slug)
    else:
        form = EmployeeForm(instance=employee, store=store)
    return render(
        request,
        "dashboard/employees/form.html",
        {"store": store, "form": form, "employee": employee, "title": "تعديل موظف"},
    )


@login_required
def employee_settings(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    model_map = {
        "department": EmployeeDepartment,
        "job_title": EmployeeJobTitle,
        "pay_period": EmployeePayPeriod,
    }
    action = request.POST.get("action", "")
    if request.method == "POST":
        action_parts = action.split("_", 1)
        if len(action_parts) == 2 and action_parts[1] in model_map:
            verb, key = action_parts
            model = model_map[key]
            obj_id = request.POST.get("id")
            name = (request.POST.get("name") or "").strip()
            notes = (request.POST.get("notes") or "").strip()

            if verb == "add" and name:
                model.objects.get_or_create(store=store, name=name, defaults={"notes": notes})
                messages.success(request, "تمت الإضافة.")
            elif verb == "update" and obj_id and name:
                model.objects.filter(pk=obj_id, store=store).update(name=name, notes=notes)
                messages.success(request, "تم الحفظ.")
            elif verb == "delete" and obj_id:
                model.objects.filter(pk=obj_id, store=store).delete()
                messages.success(request, "تم الحذف.")
        return redirect("dashboard:employee_settings", store_slug=store.slug)

    return render(
        request,
        "dashboard/employees/settings.html",
        {
            "store": store,
            "departments": EmployeeDepartment.objects.filter(store=store),
            "job_titles": EmployeeJobTitle.objects.filter(store=store),
            "pay_periods": EmployeePayPeriod.objects.filter(store=store),
        },
    )


@login_required
def salary_vouchers_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    vouchers = SalaryPaymentVoucher.objects.filter(store=store).order_by("-date", "-id")
    return render(
        request,
        "dashboard/employees/salary_vouchers_list.html",
        {"store": store, "vouchers": vouchers},
    )


@login_required
def salary_voucher_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if request.method == "POST":
        form = SalaryPaymentVoucherForm(request.POST)
        if form.is_valid():
            voucher = form.save(commit=False)
            voucher.store = store
            voucher.save()
            messages.success(request, "تم إنشاء سند صرف الراتب.")
            return redirect("dashboard:salary_vouchers_list", store_slug=store.slug)
    else:
        form = SalaryPaymentVoucherForm()
    return render(
        request,
        "dashboard/employees/salary_voucher_form.html",
        {"store": store, "form": form, "title": "إضافة سند صرف راتب"},
    )


@login_required
def salary_voucher_update(request, store_slug, voucher_id):
    store = _get_store_for_dashboard(request, store_slug)
    voucher = get_object_or_404(SalaryPaymentVoucher, pk=voucher_id, store=store)
    if request.method == "POST":
        form = SalaryPaymentVoucherForm(request.POST, instance=voucher)
        if form.is_valid():
            form.save()
            messages.success(request, "تم تعديل سند صرف الراتب.")
            return redirect("dashboard:salary_vouchers_list", store_slug=store.slug)
    else:
        form = SalaryPaymentVoucherForm(instance=voucher)
    return render(
        request,
        "dashboard/employees/salary_voucher_form.html",
        {"store": store, "form": form, "voucher": voucher, "title": "تعديل سند صرف راتب"},
    )


@login_required
def salary_payments_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    payments = (
        SalaryPayment.objects
        .filter(store=store)
        .select_related("employee", "voucher")
        .order_by("-date", "-id")
    )
    voucher_id = request.GET.get("voucher")
    if voucher_id:
        payments = payments.filter(voucher_id=voucher_id)
    employee_q = (request.GET.get("employee_q") or "").strip()
    if employee_q:
        payments = payments.filter(employee__name__icontains=employee_q)
    return render(
        request,
        "dashboard/employees/salary_payments_list.html",
        {
            "store": store,
            "payments": payments,
            "selected_voucher_id": voucher_id,
            "employee_q": employee_q,
            "vouchers": SalaryPaymentVoucher.objects.filter(store=store).order_by("-date", "-id"),
        },
    )


@login_required
def salary_payment_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    initial = {}
    voucher_id = request.GET.get("voucher")
    if voucher_id:
        initial["voucher"] = voucher_id
    if request.method == "POST":
        form = SalaryPaymentForm(request.POST, store=store)
        if form.is_valid():
            payment = form.save(commit=False)
            payment.store = store
            payment.historical_exchange_rate = store.exchange_rate if store.exchange_rate and store.exchange_rate > 0 else None
            payment.save()
            messages.success(request, "تم إضافة تقبيض الراتب.")
            return redirect("dashboard:salary_payments_list", store_slug=store.slug)
    else:
        form = SalaryPaymentForm(store=store, initial=initial)
    return render(
        request,
        "dashboard/employees/salary_payment_form.html",
        {
            "store": store,
            "form": form,
            "title": "إضافة تقبيض راتب",
            "employee_advance_remaining": _employee_advance_remaining_map(store),
        },
    )


@login_required
def salary_payment_update(request, store_slug, payment_id):
    store = _get_store_for_dashboard(request, store_slug)
    payment = get_object_or_404(SalaryPayment, pk=payment_id, store=store)
    if request.method == "POST":
        form = SalaryPaymentForm(request.POST, instance=payment, store=store)
        if form.is_valid():
            payment = form.save(commit=False)
            if set(form.changed_data) & {"salary", "extra_amount", "discount_amount", "advance_amount", "advance_installment_deduction"}:
                payment.historical_exchange_rate = store.exchange_rate if store.exchange_rate and store.exchange_rate > 0 else None
            payment.save()
            messages.success(request, "تم تعديل تقبيض الراتب.")
            return redirect("dashboard:salary_payments_list", store_slug=store.slug)
    else:
        form = SalaryPaymentForm(instance=payment, store=store)
    return render(
        request,
        "dashboard/employees/salary_payment_form.html",
        {
            "store": store,
            "form": form,
            "payment": payment,
            "title": "تعديل تقبيض راتب",
            "net_amount": payment.net_amount,
            "advance_remaining": payment.advance_remaining,
            "employee_advance_remaining": _employee_advance_remaining_map(store, exclude_payment_id=payment.id),
        },
    )


def _employee_advance_remaining_map(store, exclude_payment_id=None):
    payments = SalaryPayment.objects.filter(store=store)
    if exclude_payment_id:
        payments = payments.exclude(pk=exclude_payment_id)
    rows = payments.values("employee_id").annotate(
        total_advances=Coalesce(
            Sum("advance_amount"),
            Value(0, output_field=DecimalField(max_digits=14, decimal_places=2)),
        ),
        total_installments=Coalesce(
            Sum("advance_installment_deduction"),
            Value(0, output_field=DecimalField(max_digits=14, decimal_places=2)),
        ),
    )
    return {
        str(row["employee_id"]): row["total_advances"] - row["total_installments"]
        for row in rows
        if row["employee_id"]
    }


def _is_store_access_linked(store):
    return bool((store.rkmdb or "").strip() and (store.rkmtb or "").strip())


def _consume_access_delete_ack(request, ack_key, max_age_seconds=180):
    raw_ts = request.session.get(ack_key)
    request.session.pop(ack_key, None)
    if not raw_ts:
        return False
    try:
        ts = int(raw_ts)
    except (TypeError, ValueError):
        return False
    return (int(time.time()) - ts) <= max_age_seconds


def _set_access_delete_ack(request, ack_key):
    request.session[ack_key] = int(time.time())


HIDDEN_CUSTOMER_NAMES_IN_LISTS = [
    "اتلاف",
    "إتلاف",
    "مرتجع إلى مورد",
    "مرتجع الى مورد",
    "أخطاء التسجيل",
    "اخطاء التسجيل",
    "زبون عام",
]

HIDDEN_SUPPLIER_NAMES_IN_LISTS = [
    "مرتجع من زبون",
    "فاتورة بدء",
    "أخطاء التسجيل",
    "اخطاء التسجيل",
]

HIDDEN_CATEGORY_NAMES_IN_LISTS = [
    "بدون",
]


@login_required
def dashboard_home(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    # 🔴 عدد الطلبات الجديدة (اللي لسا ما شافها صاحب المتجر)
    new_orders_count = Order.objects.filter(
        store=store,
        is_seen_by_store=False
    ).count()

    orders_qs = Order.objects.filter(store=store)
    orders_count = orders_qs.count()

    # آخر الطلبات (10 فقط)
    orders = orders_qs.order_by("-created_at")[:10]

    # عدد أو قائمة المنتجات
    products = Product.objects.filter(store=store)

    return render(request, "dashboard/dashboard_home.html", {
        "store": store,
        "orders": orders,
        "orders_count": orders_count,
        "products": products,

        # 🔥 مهم جداً للـ sidebar 
        "new_orders_count": new_orders_count,
    })



# 🔹 قائمة المنتجات مع بحث + تصفية + Pagination
@login_required
def products_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    stock_movements_qs = (
        StockMovement.objects
        .filter(product=OuterRef("pk"), store=store)
        .values("product")
        .annotate(
            total_quantity=Coalesce(
                Sum("quantity_change"),
                Value(0, output_field=DecimalField(max_digits=12, decimal_places=2)),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        )
        .values("total_quantity")[:1]
    )
    movement_expr = ExpressionWrapper(
        (F("order_items__quantity") + F("order_items__bonus_quantity")) * Cast(F("order_items__direction"), DecimalField(max_digits=12, decimal_places=2)),
        output_field=DecimalField(max_digits=12, decimal_places=2)
    )
    movements = Coalesce(
        Sum(movement_expr),
        Value(0),
        output_field=DecimalField(max_digits=12, decimal_places=2)
    )
    real_stock_calc = ExpressionWrapper(
        Cast(F("stock"), DecimalField(max_digits=12, decimal_places=2))
        + movements
        + Coalesce(
            Subquery(stock_movements_qs, output_field=DecimalField(max_digits=12, decimal_places=2)),
            Value(0, output_field=DecimalField(max_digits=12, decimal_places=2)),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        ),
        output_field=DecimalField(max_digits=12, decimal_places=2)
    )
    sold_qty = Coalesce(
        Sum(Case(
            When(order_items__direction=-1, then=F("order_items__quantity") + F("order_items__bonus_quantity")),
            default=Value(0),
            output_field=DecimalField(max_digits=12, decimal_places=2)
        )),
        Value(0),
        output_field=DecimalField(max_digits=12, decimal_places=2)
    )
    products_qs = (
        Product.objects
        .filter(store=store)
        .annotate(real_stock_calc=real_stock_calc, sold_qty=sold_qty)
        .order_by(*product_display_order())
    )

    # البحث بالاسم
    q = request.GET.get("q")
    if q:
        products_qs = products_qs.filter(name__icontains=q)

    # التصفية حسب الفئة الأساسية
    category_id = request.GET.get("category")
    if category_id and category_id.isdigit():
        products_qs = products_qs.filter(category_id=category_id)

    # التصفية حسب الفئة الفرعية
    sub_category_id = request.GET.get("category2")
    if sub_category_id and sub_category_id.isdigit():
        products_qs = products_qs.filter(category2_id=sub_category_id)

    # التصفية حسب توفر المخزون
    stock_filter = request.GET.get("stock") or "positive"
    if stock_filter == "positive":
        products_qs = products_qs.filter(real_stock_calc__gt=0)

    # جلب كل الفئات الخاصة بهذا المتجر
    from products.models import Category
    categories = Category.objects.filter(store=store).order_by(display_order(), "id")

    # Pagination
    paginator = Paginator(products_qs, 10)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "store": store,
        "page_obj": page_obj,
        "categories": categories,
        "q": q or "",

        # الحالي المختار
        "current_category": int(category_id) if category_id and category_id.isdigit() else None,
        "current_sub_category": int(sub_category_id) if sub_category_id and sub_category_id.isdigit() else None,
        "current_stock_filter": stock_filter,
        "is_access_linked": _is_store_access_linked(store),

        "products_qs": products_qs,
        "product_list_query": request.GET.urlencode(),
    }
    return render(request, "dashboard/products_list.html", context)

# 🔹 إضافة منتج جديد
@login_required
def product_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method == "POST":
        form = ProductForm(request.POST, request.FILES, store=store)
        if form.is_valid():
            product = form.save(commit=False)
            product.store = store
            product.save()

            # 🔦 إضافة ال
            barcodes = request.POST.getlist("barcode_value")
            seen_codes = set()
            for code in barcodes:
                code = code.strip()
                if code and code not in seen_codes:
                    ProductBarcode.objects.create(
                        product=product,
                        value=code
                    )
                    seen_codes.add(code)

            # 🔥 إضافة المواصفات (ProductDetails)
            titles = request.POST.getlist("detail_title")
            values = request.POST.getlist("detail_value")

            for t, v in zip(titles, values):
                if t.strip() and v.strip():
                    ProductDetails.objects.create(
                        product=product,
                        title=t.strip(),
                        value=v.strip()
                    )

            # 🖼️ إضافة الصور الفرعية (ProductGallery)
            images = request.FILES.getlist("gallery_images")
            for img in images:
                ProductGallery.objects.create(
                    product=product,
                    image=img
                )

            return redirect("dashboard:products_list", store_slug=store.slug)

    else:
        form = ProductForm(store=store)

    return render(request, "dashboard/product_form.html", {
        "store": store,
        "form": form,
        "is_edit": False,
    })

# 🔹 تعديل منتج
@login_required
def product_update(request, store_slug, product_id):
    store = _get_store_for_dashboard(request, store_slug)
    product = get_object_or_404(Product, id=product_id, store=store)

    return_query = request.POST.get("return_query", request.GET.get("return_query", ""))
    return_url = reverse("dashboard:products_list", kwargs={"store_slug": store.slug})
    if return_query:
        return_url += "?" + return_query

    if request.method == "POST":
        form = ProductForm(request.POST, request.FILES, instance=product, store=store)
        if form.is_valid():
            product = form.save()

            # 🔦 تحديث ال
            existing_barcodes = list(
                ProductBarcode.objects.filter(product=product).only("id", "value", "access_id")
            )
            existing_values = {b.value for b in existing_barcodes if (b.value or "").strip()}

            submitted_values = set()
            for code in request.POST.getlist("barcode_value"):
                code = (code or "").strip()
                if code:
                    submitted_values.add(code)

            to_delete = set(existing_values - submitted_values)
            to_add = set(submitted_values - existing_values)

            # If the user "edited" a barcode (change value), the UI only gives us values,
            # not row IDs. In that case we'd otherwise delete+create, which would drop
            # access_id and break sync. Best-effort: convert 1:1 delete/add pairs into
            # in-place updates (preserving access_id) whenever possible.
            if to_delete and to_add:
                # Prefer updating rows that already have an access_id.
                candidates = [b for b in existing_barcodes if b.value in to_delete and b.access_id not in (None, 0, "")]
                fallback_candidates = [b for b in existing_barcodes if b.value in to_delete]
                update_targets = candidates if candidates else fallback_candidates

                while update_targets and to_delete and to_add:
                    barcode = update_targets.pop(0)
                    if barcode.value not in to_delete:
                        continue
                    new_value = to_add.pop()
                    to_delete.remove(barcode.value)
                    barcode.value = new_value
                    barcode.save(update_fields=["value"])

            if to_delete:
                ProductBarcode.objects.filter(product=product, value__in=list(to_delete)).delete()
            for code in to_add:
                ProductBarcode.objects.create(product=product, value=code)

            # 🔥 تحديث المواصفات (نحذف القديم ونضيف الجديد)
            ProductDetails.objects.filter(product=product).delete()

            titles = request.POST.getlist("detail_title")
            values = request.POST.getlist("detail_value")

            for t, v in zip(titles, values):
                if t.strip() and v.strip():
                    ProductDetails.objects.create(
                        product=product,
                        title=t.strip(),
                        value=v.strip()
                    )

            # 🖼️ إضافة صور فرعية جديدة (بدون حذف القديمة)
            images = request.FILES.getlist("gallery_images")
            for img in images:
                ProductGallery.objects.create(
                    product=product,
                    image=img
                )

            return redirect(return_url)

    else:
        form = ProductForm(instance=product, store=store)

    return render(request, "dashboard/product_form.html", {
        "store": store,
        "form": form,
        "is_edit": True,
        "return_query": return_query,
        "product_list_return_url": return_url,
        "product": product,
    })
#حذف صورة من المعرض
from django.http import HttpResponseForbidden
@login_required
def delete_gallery_image(request, image_id):
    image = get_object_or_404(ProductGallery, id=image_id)
    store = image.product.store

    if store.owner != request.user:
        return HttpResponseForbidden()

    product_id = image.product.id
    image.delete()

    return redirect("dashboard:product_update", store.slug, product_id)

# 🔹 حذف منتج
@login_required
def product_delete(request, store_slug, product_id):
    store = _get_store_for_dashboard(request, store_slug)

    if store.owner_id != request.user.id:
        messages.error(request, "لا تملك صلاحية حذف المنتجات.")
        return redirect("dashboard:products_list", store_slug=store.slug)

    product_qs = Product.objects.filter(
        id=product_id,
        store=store
    )

    if not product_qs.exists():
        messages.warning(
            request,
            "المنتج غير موجود أو تم حذفه مسبقًا"
        )
        return redirect("dashboard:products_list", store_slug=store.slug)

    if request.method == "POST":
        try:
            with transaction.atomic():
                candidate = product_qs.first()
                raw = getattr(candidate, "input_data", None)
                if isinstance(raw, str):
                    from products.variants import variant_metadata
                    if variant_metadata(raw):
                        messages.error(request, "أوقف المتغير أو المادة بدلاً من حذفها.")
                        return redirect("dashboard:products_list", store_slug=store.slug)
                product_qs.delete()
        except ProtectedError as error:
            from products.deletion import product_deletion_message
            messages.error(
                request,
                product_deletion_message(error)
            )
        else:
            messages.success(
                request,
                "تم حذف المنتج بنجاح"
            )

    return redirect("dashboard:products_list", store_slug=store.slug)

#تفاصيل المنتج
def product_detail(request, store_slug, product_id):
    store = _get_store_for_dashboard(request, store_slug)
    product = get_object_or_404(Product, id=product_id, store=store)

    return render(request, 'dashboard/product_detail.html', {
        'store': store,
        'product': product,
    })

#ادارة الفئات
#عرض
def categories_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    categories = Category.objects.filter(store=store).order_by(display_order(), "id").exclude(name__in=HIDDEN_CATEGORY_NAMES_IN_LISTS)

    return render(request, 'dashboard/categories_list.html', {
        'store': store,
        'categories': categories,   # ← تأكد من هذي
    })

# اضافة
@login_required
def add_category(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        image = request.FILES.get("image")
        try:
            display_order = int(request.POST.get("display_order") or "0")
            if not 0 <= display_order <= 2147483647:
                raise ValueError
        except (ValueError, TypeError):
            return render(request, "dashboard/category_form.html", {
                "store": store,
                "category": None,
                "is_edit": False,
                "error": "ترتيب العرض يجب أن يكون رقماً صحيحاً بين 0 و2147483647",
            })

        if not name:
            return render(request, "dashboard/category_form.html", {
                "store": store,
                "error": "الرجاء إدخال اسم الفئة",
            })

        # إنشاء الفئة وربطها تلقائياً بالمتجر
        Category.objects.create(
            display_order=display_order,
            show_in_storefront=request.POST.get("show_in_storefront") == "1",
            name=name,
            store=store,
            image=image,
        )

        return redirect("dashboard:categories_list", store_slug=store.slug)

    return render(request, "dashboard/category_form.html", {
        "store": store
    })


@login_required
def edit_category(request, store_slug, category_id):
    store = _get_store_for_dashboard(request, store_slug)
    category = get_object_or_404(Category, id=category_id, store=store)

    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        image = request.FILES.get("image")
        try:
            display_order = int(request.POST.get("display_order") or "0")
            if not 0 <= display_order <= 2147483647:
                raise ValueError
        except (ValueError, TypeError):
            return render(request, "dashboard/category_form.html", {
                "store": store,
                "category": category,
                "is_edit": True,
                "error": "ترتيب العرض يجب أن يكون رقماً صحيحاً بين 0 و2147483647",
            })
        clear_image = request.POST.get("clear_image") == "1"

        if not name:
            return render(request, "dashboard/category_form.html", {
                "store": store,
                "category": category,
                "error": "الرجاء إدخال اسم الفئة",
                "is_edit": True,
            })

        if Category.objects.filter(store=store, name=name).exclude(id=category.id).exists():
            return render(request, "dashboard/category_form.html", {
                "store": store,
                "category": category,
                "error": "اسم الفئة موجود مسبقاً",
                "is_edit": True,
            })

        category.display_order = display_order
        category.show_in_storefront = request.POST.get("show_in_storefront") == "1"
        category.name = name
        if clear_image:
            category.image = None
        elif image:
            category.image = image
        # save() يحدّث update_time تلقائياً إذا كانت الفئة مربوطة بالمحاسبة.
        category.save()
        return redirect("dashboard:categories_list", store_slug=store.slug)

    return render(request, "dashboard/category_form.html", {
        "store": store,
        "category": category,
        "is_edit": True,
    })

#حذف فئة
@login_required
# def delete_category(request, store_slug, category_id):
#     store = _get_store_for_dashboard(request, store_slug)
#     category = get_object_or_404(Category, id=category_id, store=store)

#     # حذف مباشر بدون صفحة
#     category.delete()
#     return redirect("dashboard:categories_list", store_slug=store.slug)
def delete_category(request, store_slug, category_id):
    store = _get_store_for_dashboard(request, store_slug)
    category = get_object_or_404(Category, id=category_id, store=store)

    if request.method == "POST":
        access_ack_key = f"access_delete_ack:category:{store.id}:{category.id}"
        linked_products = Product.objects.filter(
            store=store
        ).filter(
            Q(category=category) | Q(category2=category)
        ).count()
        if linked_products > 0:
            messages.error(
                request,
                f"لا يمكن حذف الفئة لأنها مرتبطة بـ {linked_products} منتج. احذف/عدّل الارتباطات أولاً."
            )
            request.session.pop(access_ack_key, None)
            return redirect("dashboard:categories_list", store_slug=store.slug)

        if _is_store_access_linked(store) and not _consume_access_delete_ack(request, access_ack_key):
            _set_access_delete_ack(request, access_ack_key)
            messages.warning(
                request,
                "متجرك مرتبط ببرنامج الأمان للمحاسبة. عند المزامنة رح يتم حذف كل المنتجات المرتبطة بهذه الفئة. اضغط حذف مرة ثانية للتأكيد."
            )
            return redirect("dashboard:categories_list", store_slug=store.slug)

        category.delete()
        return redirect("dashboard:categories_list", store_slug=store.slug)

    return render(request, "dashboard/delete_category.html", {
        "store": store,
        "category": category
    })


#ادارة الطلبات
#حذف
@login_required
def delete_order(request, store_slug, order_id):
    store = _get_store_for_dashboard(request, store_slug)
    order = get_object_or_404(Order, id=order_id, store=store)
    if request.method == 'POST' and order.items.filter(Q(input_data__contains='"device"') | Q(input_data__contains='"consignment"')).exists():
        messages.error(request, 'عدّل أو ألغِ فاتورة الأجهزة من التطبيق التجريبي للحفاظ على ربط IMEI.')
        return redirect('dashboard:order_detail_dashboard', store_slug=store.slug, order_id=order.pk)
    denied = _enforce_order_owner_for_store_user(request, store, order, store_slug)
    if denied:
        return denied

    if request.method == "POST":
        order.delete()
        return redirect("dashboard:orders_list", store_slug=store.slug)

    return render(request, "dashboard/delete_order.html", {
        "store": store,
        "order": order,
    })


#تفاصيل الطلب
@login_required
def order_detail_dashboard(request, store_slug, order_id):
    store = _get_store_for_dashboard(request, store_slug)
    order = get_object_or_404(Order, id=order_id, store=store)
    denied = _enforce_order_owner_for_store_user(request, store, order, store_slug)
    if denied:
        return denied

    # ⭐ حساب النسبة والمبلغ المقترَح للدفع المسبق
    required_percent = store.payment_required_percentage or 0
    required_amount = 0

    if required_percent > 0:
        required_amount = (order.net_total * required_percent) / 100

    # ✅ تحديد نص المبلغ المطلوب حسب طريقة الدفع
    required_payment_text = ""
    if order.payment_type == "full":
        required_payment_text = f"المبلغ الكامل: {order.net_total:.2f} $"
    elif order.payment_type == "partial":
        required_payment_text = f"الحد الأدنى للدفع المسبق ({required_percent}%): {required_amount:.2f} $"
    elif order.payment_type == "cod":
        required_payment_text = "الدفع عند الاستلام"

    # 👁️ تعليم الطلب كمقروء
    if not order.is_seen_by_store:
        order.is_seen_by_store = True
        order.save(update_fields=["is_seen_by_store"])

    # ===============================
    # 🎁 حساب الكاش باك (للبيع فقط)
    # ===============================
    total_profit = 0
    suggested_cashback = 0
    has_cashback = False

    if order.transaction_type == "sale" and order.customer:
        for item in order.items.all():
            buy_price = item.buy_price or 0
            total_profit += item.price * item.quantity - buy_price * item.stock_quantity

        percent = store.cashback_percentage or 0
        suggested_cashback = (total_profit * percent) / 100 if total_profit > 0 else 0

        # 🛡️ هل تم تسجيل كاش باك سابقًا؟
        has_cashback = PointsTransaction.objects.filter(
            customer=order.customer,
            note=f"\u0643\u0627\u0634 \u0628\u0627\u0643 \u0645\u0646 \u0637\u0644\u0628 \u0628\u064a\u0639 \u0631\u0642\u0645 {order.id}"
        ).exists()

    return render(request, "dashboard/order_detail_dashboard.html", {
        "store": store,
        "order": order,

        # الدفع المسبق
        "required_percent": required_percent,
        "required_amount": required_amount,
        "required_payment_text": required_payment_text,

        # الكاش باك
        "total_profit": total_profit,
        "suggested_cashback": suggested_cashback,
        "has_cashback": has_cashback,
    })

#تأكيد الطلب
@require_POST
@login_required
def confirm_order(request, store_slug, order_id):
    store = _get_store_for_dashboard(request, store_slug)
    order = get_object_or_404(Order, id=order_id, store=store)
    denied = _enforce_order_owner_for_store_user(request, store, order, store_slug)
    if denied:
        return denied

    if order.status != "pending":
        return redirect("dashboard:order_detail_dashboard", store_slug=store.slug, order_id=order.id)

    confirming_store_user = _current_store_user_for_request(request, store)

    # تأكيد الطلب
    order.status = "confirmed"
    order.update_time = int(time.time() // 60)
    if confirming_store_user:
        order.created_by_store_user = confirming_store_user
        if confirming_store_user.auth_user_id:
            order.created_by = confirming_store_user.auth_user
    elif store.owner_id == request.user.id:
        order.created_by_store_user = _ensure_owner_store_user_for_dashboard(store)
        order.created_by = store.owner
    order.save(update_fields=[
        "status",
        "created_by_store_user",
        "created_by",
        "update_time",
    ])

    # ===============================
    # 🎁 حفظ الكاش باك (للبيع فقط)
    # ===============================
    if order.transaction_type == "sale" and order.customer:

        # منع التكرار
        exists = PointsTransaction.objects.filter(
            customer=order.customer,
            note=f"\u0643\u0627\u0634 \u0628\u0627\u0643 \u0645\u0646 \u0637\u0644\u0628 \u0628\u064a\u0639 \u0631\u0642\u0645 {order.id}"
        ).exists()

        if not exists:
            cashback_raw = request.POST.get("cashback_amount", "").strip()

            try:
                cashback_value = Decimal(cashback_raw) if cashback_raw != "" else Decimal("0")
            except:
                cashback_value = Decimal("0")

            if cashback_value > 0:
                PointsTransaction.objects.create(
                    customer=order.customer,
                    customer_name=str(order.customer),
                    points=cashback_value,
                    transaction_type="add",
                    note=f"\u0643\u0627\u0634 \u0628\u0627\u0643 \u0645\u0646 \u0637\u0644\u0628 \u0628\u064a\u0639 \u0631\u0642\u0645 {order.id}",
                )

    return redirect("dashboard:order_detail_dashboard", store_slug=store.slug, order_id=order.id)


#اضافة طلب من التاجر بيع او شراء



from decimal import Decimal, InvalidOperation

def _to_decimal(val, default="0"):
    try:
        # إذا القيمة Decimal أصلًا
        if isinstance(val, Decimal):
            return val

        # إذا None
        if val is None:
            return Decimal(default)

        # إذا رقم (int / float)
        if isinstance(val, (int, float)):
            return Decimal(str(val))

        # إذا نص
        val = str(val).strip()
        if val == "":
            return Decimal(default)

        return Decimal(val)

    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


@login_required
@transaction.atomic
def order_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method == "POST":
        try:
            input_data, input_items, input_base, input_currency, input_rate = prepare_order_input(request, store)
        except (ValueError, ArithmeticError):
            messages.error(request, "أرقام عملة الإدخال غير صالحة.")
            return redirect("dashboard:order_create", store_slug=store.slug)

        # 1) نوع العملية
        transaction_type = request.POST.get("transaction_type", "sale")

        # 2) جلب الزبون أو المورد
        customer = None
        supplier = None

        if transaction_type in ("sale", "sale_return"):
            customer_id = request.POST.get("customer_id")
            if customer_id and customer_id.isdigit():
                customer = Customer.objects.filter(id=customer_id, store=store).first()

        elif transaction_type in ("purchase", "purchase_return"):
            supplier_id = request.POST.get("supplier_id")
            if supplier_id and supplier_id.isdigit():
                supplier = Supplier.objects.filter(id=supplier_id, store=store).first()

        if transaction_type in ("sale", "sale_return") and not customer:
            messages.error(request, "يجب اختيار زبون لإتمام عملية البيع.")
            return redirect("dashboard:order_create", store_slug=store.slug)

        if transaction_type in ("purchase", "purchase_return") and not supplier:
            messages.error(request, "يجب اختيار مورد لإتمام عملية الشراء.")
            return redirect("dashboard:order_create", store_slug=store.slug)

        status = "confirmed"
        discount_value = _to_decimal(request.POST.get("discount", 0))
        payment_value = _to_decimal(request.POST.get("payment", 0))
        note_value = (request.POST.get("note") or "").strip()
        if transaction_type == "sale" and customer:
            note_value = apply_customer_private_note(note_value, customer.private_note)
        warehouse = _order_warehouse(request, store)
        error = _validate_order_stock(request, store, warehouse)
        if error:
            messages.error(request, error)
            return redirect("dashboard:order_create", store_slug=store.slug)

        # 3) إنشاء الطلب
        store_user = None
        store_user_id = request.session.get("store_user_id")
        if store_user_id:
            store_user = StoreUser.objects.filter(
                id=store_user_id,
                store=store,
                auth_user=request.user,
                is_active=True,
            ).first()

        order = Order.objects.create(
            input_data=input_data, base_currency=input_base, payment_currency=input_currency, exchange_rate=input_rate,
            store=store,
            warehouse=warehouse,
            created_by=request.user,
            created_by_store_user=store_user,
            transaction_type=transaction_type,
            customer=customer if transaction_type in ("sale", "sale_return") else None,
            supplier=supplier if transaction_type in ("purchase", "purchase_return") else None,
            discount=discount_value,
            payment=payment_value,
            note=note_value,
            status=status,
        )

        # 4) عناصر الطلب
        products = request.POST.getlist("product_id[]")
        prices   = request.POST.getlist("price[]")
        qtys     = request.POST.getlist("quantity[]")

        total_profit = Decimal("0")  # فقط للبيع
        purchase_product_prices = {}

        for i in range(len(products)):
            product = Product.objects.filter(id=products[i], store=store).first()
            if not product:
                continue

            price = _to_decimal(prices[i])
            qty   = _to_decimal(qtys[i])

            if transaction_type in ("sale", "purchase_return"):
                buy_price = _to_decimal(product.get_avg_buy_price())

                OrderItem.objects.create(
                    order=order,
                    input_data=input_items[i],
                    product=product,
                    price=price,
                    quantity=qty,
                    direction=-1,
                    buy_price=buy_price,
                    warehouse=order.warehouse,
                )

                # الربح = (سعر البيع - سعر الشراء) * الكمية
                total_profit += (price - buy_price) * qty

            else:  # purchase / sale_return
                OrderItem.objects.create(
                    order=order,
                    input_data=input_items[i],
                    product=product,
                    price=price,
                    quantity=qty,
                    direction=1,
                    buy_price=price,
                    warehouse=order.warehouse,
                )
                if transaction_type == "purchase":
                    purchase_product_prices[product.id] = (product, price)

        if transaction_type == "purchase" and purchase_product_prices:
            for _, (product, price) in purchase_product_prices.items():
                apply_purchase_price_to_empty_sales(product, price)
                fix_missing_buy_price_for_product(product)

        # للزبون العام: اعتبر فاتورة البيع مدفوعة ومرتجع البيع مردوداً بالكامل تلقائياً.
        if transaction_type in ("sale", "sale_return") and customer and (customer.name or "").strip() == "زبون عام":
            order.payment = order.net_total
            order.save(update_fields=["payment"])

        # 5) ⭐ إضافة النقاط (الكاش باك) — فقط عند البيع
        if transaction_type == "sale" and customer:

            cashback_manual = (request.POST.get("cashback_amount") or "").strip()

            try:
                if cashback_manual != "":
                    points_value = Decimal(cashback_manual)
                else:
                    percent = store.cashback_percentage or Decimal("0")
                    points_value = (total_profit * percent) / Decimal("100")
            except InvalidOperation:
                points_value = Decimal("0")

            # حماية
            if points_value < 0:
                points_value = Decimal("0")

            if points_value > 0:
                PointsTransaction.objects.create(
                    customer=customer,
                    customer_name=str(customer),
                    points=points_value,
                    transaction_type="add",
                    note=f"\u0643\u0627\u0634 \u0628\u0627\u0643 \u0645\u0646 \u0637\u0644\u0628 \u0628\u064a\u0639 \u0631\u0642\u0645 {order.id}",
                )

        return redirect("dashboard:orders_list", store_slug=store.slug)

    return render(request, "dashboard/order_create.html", {
        "store": store,
        "can_select_warehouse": request.user.id == store.owner_id,
        "order_warehouses": store.warehouses.filter(is_active=True),
        "selected_order_warehouse": _current_warehouse_for_request(request, store),
    })

# تعديل الطلب (بيع + شراء) — بدون حقول supplier
@login_required
@transaction.atomic
def order_update(request, store_slug, order_id):
    store = _get_store_for_dashboard(request, store_slug)
    order = get_object_or_404(Order, id=order_id, store=store)
    if request.method == 'POST' and order.items.filter(Q(input_data__contains='"device"') | Q(input_data__contains='"consignment"')).exists():
        messages.error(request, 'تعديل فاتورة الأجهزة المرتبطة بـIMEI متاح من التطبيق التجريبي حالياً.')
        return redirect('dashboard:orders_list', store_slug=store.slug)
    denied = _enforce_order_owner_for_store_user(request, store, order, store_slug)
    if denied:
        return denied
    new_orders_count = Order.objects.filter(store=store, is_seen_by_store=False).count()

    if request.method == "POST":
        try:
            input_data, input_items, input_base, input_currency, input_rate = prepare_order_input(request, store, order)
        except (ValueError, ArithmeticError):
            messages.error(request, "أرقام عملة الإدخال غير صالحة.")
            return redirect("dashboard:order_update", store_slug=store.slug, order_id=order.pk)
        previous_customer = order.customer
        previous_transaction_type = order.transaction_type

        warehouse = _order_warehouse(request, store)
        error = _validate_order_stock(request, store, warehouse, order)
        if error:
            messages.error(request, error)
            return redirect("dashboard:order_update", store_slug=store.slug, order_id=order.pk)
        order.warehouse = warehouse

        # 🟦 1) نوع العملية (بيع / شراء)
        transaction_type = request.POST.get("transaction_type", "sale")
        order.transaction_type = transaction_type

        # 🟦 2) خصم ودفع (❌ بدون total)
        order.discount = request.POST.get("discount", 0)
        order.payment = request.POST.get("payment", 0)
        order.note = (request.POST.get("note") or "").strip()

        # 🟦 3) زبون أو مورد (حسب النوع)
        if transaction_type in ("sale", "sale_return"):
            customer_id = request.POST.get("customer_id")
            order.customer_id = customer_id if customer_id else None
            order.supplier = None  # ← مهم جداً

        else:  # purchase / purchase_return
            supplier_id = request.POST.get("supplier_id")
            order.supplier_id = supplier_id if supplier_id else None
            order.customer = None  # ← مهم جداً

        if not order.warehouse_id:
            order.warehouse = _current_warehouse_for_request(request, store)

        if transaction_type == "sale" and order.customer_id and (previous_customer is None or str(previous_customer.pk) != str(order.customer_id)):
            customer = get_object_or_404(Customer, pk=order.customer_id, store=store)
            order.note = apply_customer_private_note(order.note, customer.private_note,
                previous_customer.private_note if previous_customer else "")
        order.input_data = input_data
        order.base_currency = input_base
        order.payment_currency = input_currency
        order.exchange_rate = input_rate
        order.save()

        products = request.POST.getlist("product_id[]")
        prices   = request.POST.getlist("price[]")
        qtys     = request.POST.getlist("quantity[]")
        item_ids = request.POST.getlist("item_id[]")
        purchase_product_prices = {}
        kept_item_ids = set()
        existing_items = {
            oi.id: oi for oi in order.items.select_related("product")
        }

        for i in range(len(products)):
            product = Product.objects.filter(id=products[i], store=store).first()
            if not product:
                continue

            price = _to_decimal(prices[i])
            qty = _to_decimal(qtys[i])
            direction = -1 if transaction_type in ("sale", "purchase_return") else 1
            item_id = None
            if i < len(item_ids):
                raw_item_id = (item_ids[i] or "").strip()
                if raw_item_id.isdigit():
                    item_id = int(raw_item_id)

            existing_item = existing_items.get(item_id) if item_id else None
            if transaction_type in ("sale", "sale_return"):
                saved_buy_price = (
                    existing_item.buy_price
                    if existing_item is not None
                    and existing_item.product_id == product.id
                    and previous_transaction_type == transaction_type
                    else None
                )
                buy_price = product.get_sale_item_buy_price(order, saved_buy_price)
            elif transaction_type == "purchase_return":
                buy_price = _to_decimal(product.get_avg_buy_price())
            else:
                buy_price = _to_decimal(price)
            if existing_item:
                kept_item_ids.add(existing_item.id)
                changed = (
                    existing_item.product_id != product.id or
                    existing_item.price != price or
                    existing_item.quantity != qty or
                    existing_item.direction != direction or
                    existing_item.buy_price != buy_price or
                    existing_item.warehouse_id != order.warehouse_id
                )
                if changed or (order.warehouse_id and existing_item.warehouse_id is None):
                    existing_item.product = product
                    existing_item.input_data = input_items[i]
                    existing_item.price = price
                    existing_item.quantity = qty
                    existing_item.direction = direction
                    existing_item.buy_price = buy_price
                    if order.warehouse_id:
                        existing_item.warehouse_id = order.warehouse_id
                    existing_item.save()
            else:
                new_item = OrderItem.objects.create(
                    order=order,
                    input_data=input_items[i],
                    product=product,
                    price=price,
                    quantity=qty,
                    direction=direction,
                    buy_price=buy_price,
                    warehouse=order.warehouse,
                )
                kept_item_ids.add(new_item.id)

            if transaction_type == "purchase":
                purchase_product_prices[product.id] = (product, price)

        for old_id, old_item in existing_items.items():
            if old_id not in kept_item_ids:
                old_item.delete()

        if transaction_type == "purchase" and purchase_product_prices:
            for _, (product, price) in purchase_product_prices.items():
                apply_purchase_price_to_empty_sales(product, price)
                fix_missing_buy_price_for_product(product)

        return redirect("dashboard:orders_list", store.slug)

    return render(request, "dashboard/order_update.html", {
        "store": store,
        "can_select_warehouse": request.user.id == store.owner_id,
        "order_warehouses": store.warehouses.filter(is_active=True),
        "selected_order_warehouse": order.warehouse or _current_warehouse_for_request(request, store),
        "order": order,
        "new_orders_count": new_orders_count,
    })

#فلترة طلبات
#بالحالة
#برقم الطلب
# قائمة الطلبات
@login_required
@never_cache
def orders_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    from .forms import OrderDateRangeForm

    date_range_form = OrderDateRangeForm(request.GET)
    valid_date_range = date_range_form.is_valid()
    filter_params = request.GET.copy()
    filter_params.pop("page", None)
    status_filter = request.GET.get("status", "")
    order_id = request.GET.get("order_id", "")
    mobile_order_id = request.GET.get("mobile_order_id", "")
    transaction_type = request.GET.get("transaction_type", "")
    store_user_id = request.GET.get("store_user_id", "")
    customer_id = request.GET.get("customer_id", "")
    supplier_id = request.GET.get("supplier_id", "")
    order_load_errors = []
    orders = []

    store_users = StoreUser.objects.filter(store=store).order_by("name", "id")
    selected_store_user = store_users.filter(pk=store_user_id).first() if store_user_id.isdigit() else None
    selected_customer = (
        Customer.objects.filter(store=store, pk=customer_id).first()
        if transaction_type == "sale" and customer_id.isdigit()
        else None
    )
    selected_supplier = (
        Supplier.objects.filter(store=store, pk=supplier_id).first()
        if transaction_type == "purchase" and supplier_id.isdigit()
        else None
    )

    try:
        # كل طلبات المتجر (الطلبات فقط بدون إشعارات القبض/الصرف)
        item_total = ExpressionWrapper(
            F("items__price") * F("items__quantity"),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
        orders_qs = (
            Order.objects
            .filter(store=store, document_kind=1)
            .select_related("created_by_store_user", "customer", "supplier")
            .annotate(
                display_items_total=Coalesce(
                    Sum(item_total),
                    Decimal("0"),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                )
            )
        )

        if valid_date_range:
            if date_range_form.cleaned_data["date_from"]:
                orders_qs = orders_qs.filter(
                    created_at__date__gte=date_range_form.cleaned_data["date_from"])
            if date_range_form.cleaned_data["date_to"]:
                orders_qs = orders_qs.filter(
                    created_at__date__lte=date_range_form.cleaned_data["date_to"])
        else:
            orders_qs = orders_qs.none()

        # فلترة حسب الحالة
        if status_filter:
            orders_qs = orders_qs.filter(status=status_filter)

        # فلترة حسب رقم الطلب
        if order_id:
            orders_qs = orders_qs.filter(id=order_id)

        # فلترة حسب رقم الطلب في التطبيق
        if mobile_order_id:
            orders_qs = orders_qs.filter(mobile_local_order_id=mobile_order_id)

        if selected_store_user:
            orders_qs = orders_qs.filter(created_by_store_user=selected_store_user)

        if selected_customer:
            orders_qs = orders_qs.filter(customer=selected_customer)

        if selected_supplier:
            orders_qs = orders_qs.filter(supplier=selected_supplier)

        # فلترة حسب نوع المعاملة (بيع / شراء)
        if transaction_type:
            orders_qs = orders_qs.filter(transaction_type=transaction_type)

        # ترتيب حسب التاريخ (الأحدث أولاً)
        paginator = Paginator(orders_qs.order_by("-created_at", "-id"), 100)
        orders = paginator.get_page(request.GET.get("page"))
        linked_app = has_linked_app(store)
        for order in orders:
            order.alert_state = order_alert_state(order, linked_app)

        # 🟢 عدد الطلبات الجديدة (لسّا is_seen_by_store = False)
        new_orders_count = Order.objects.filter(
            store=store,
            is_seen_by_store=False
        ).count()
        orders_page_error = ""
    except Exception as exc:
        logger.exception("Failed to load orders list for store_id=%s", store.id)
        orders_page_error = f"{type(exc).__name__}: {exc}"
        new_orders_count = 0

    context = {
        "store": store,
        "orders": orders,
        "current_status": status_filter,
        "current_id": order_id,
        "current_mobile_id": mobile_order_id,
        "current_transaction_type": transaction_type,
        "current_store_user_id": selected_store_user.id if selected_store_user else "",
        "current_store_user_name": selected_store_user.name if selected_store_user else "",
        "current_customer_id": selected_customer.id if selected_customer else "",
        "current_customer_name": selected_customer.name if selected_customer else "",
        "current_supplier_id": selected_supplier.id if selected_supplier else "",
        "current_supplier_name": selected_supplier.name if selected_supplier else "",
        "store_users": store_users,
        "new_orders_count": new_orders_count,  # مهم للـ sidebar
        "orders_page_error": orders_page_error,
        "order_load_errors": order_load_errors,
        "date_range_form": date_range_form,
        "orders_filter_query": filter_params.urlencode(),
    }

    # 🔴 انتبه: هون ما عم نغيّر is_seen_by_store
    # الطلب بيتعلَّم كمقروء لما تفتح صفحة تفاصيل الطلب (منسوّيها بعدين)

    return render(request, "dashboard/orders_list.html", context)
# البحث باسماء المنتجات

def search_products(request, store_slug):
    q = request.GET.get("q", "")
    products = Product.objects.filter(store__slug=store_slug, name__icontains=q)

    results = [
        {"id": p.id, "name": p.name, "price": float(p.price)}
        for p in products
    ]

    return JsonResponse({"results": results})

def search_products_by_barcode(request, store_slug):
    code = request.GET.get("barcode", "").strip()
    if not code:
        return JsonResponse({"results": []})

    barcodes = (
        ProductBarcode.objects
        .filter(product__store__slug=store_slug, value=code)
        .select_related("product")
    )

    seen = set()
    results = []
    for b in barcodes:
        if b.product_id in seen:
            continue
        seen.add(b.product_id)
        results.append({
            "id": b.product.id,
            "name": b.product.name,
            "price": float(b.product.price),
        })

    return JsonResponse({"results": results})
#البحث باسماء المستخدمين

@login_required
def search_customers(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    q = request.GET.get("q", "")
    
    # جلب زبائن هذا المتجر فقط
    customers = Customer.objects.filter(store=store, name__icontains=q) | Customer.objects.filter(
        store=store,
        phone__icontains=q
    )

    results = [
        {
            "id": c.id,
            "name": c.name,
            "private_note": c.private_note,
            "phone": c.phone,
            "preferred_price_level": getattr(c, "preferred_price_level", 0) or 0,
        }
        for c in customers
    ]

    return JsonResponse({"results": results})
# 🔍 بحث الموردين


@login_required
def search_suppliers(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    q = request.GET.get("q", "").strip()

    # جلب الموردين حسب المتجر والكلمة المكتوبة
    suppliers = Supplier.objects.filter(
        store=store
    ).filter(
        Q(name__icontains=q) | Q(phone__icontains=q)
    )

    results = [
        {
            "id": s.id,
            "name": s.name,
            "phone": s.phone or "",
        }
        for s in suppliers
    ]

    return JsonResponse({"results": results})
#اشعارات القبض و الصرف
#العرض
@login_required
def notices_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if not _can_access_store_permission(request, store, "receipt_notices"):
        messages.error(request, "لا تملك صلاحية الوصول إلى الإشعارات.")
        return redirect("dashboard:home", store_slug=store.slug)

    notices = Order.objects.filter(
        store=store,
        document_kind=2
    )

    # ===== فلتر النوع (قبض / صرف) =====
    transaction_type = request.GET.get("transaction_type")
    normalized_type = None
    if transaction_type:
        if transaction_type in ["in", "sale", "-1"]:
            normalized_type = "sale"
        elif transaction_type in ["out", "purchase", "1"]:
            normalized_type = "purchase"
        else:
            normalized_type = transaction_type

    if normalized_type:
        notices = notices.filter(transaction_type=normalized_type)

    # ===== فلترة الاسم حسب نوع الحركة =====
    keyword = (request.GET.get("keyword") or "").strip()
    notice_id = (request.GET.get("notice_id") or "").strip()
    mobile_notice_id = (request.GET.get("mobile_notice_id") or "").strip()

    if keyword:
        if normalized_type == "sale":
            # فلترة حسب اسم الزبون
            notices = notices.filter(customer__name__icontains=keyword)
        elif normalized_type == "purchase":
            # فلترة حسب اسم المورد
            notices = notices.filter(supplier__name__icontains=keyword)

    if notice_id:
        notices = notices.filter(id=notice_id)

    if mobile_notice_id:
        notices = notices.filter(mobile_local_order_id=mobile_notice_id)

    notices = notices.order_by("-created_at")

    return render(request, "dashboard/notices_list.html", {
        "store": store,
        "notices": notices,
        "current_type": transaction_type,
        "current_keyword": keyword,
        "current_notice_id": notice_id,
        "current_mobile_notice_id": mobile_notice_id,
        "can_create_notice": True,
        "can_delete_notice": store.owner_id == request.user.id,
    })
#للفلترة
@login_required
def notices_filter(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if not _can_access_store_permission(request, store, "receipt_notices"):
        return JsonResponse({"detail": "forbidden"}, status=403)

    notices = Order.objects.filter(
        store=store,
        document_kind=2
    )

    transaction_type = request.GET.get("transaction_type")
    customer_id = request.GET.get("customer_id")
    supplier_id = request.GET.get("supplier_id")
    notice_id = (request.GET.get("notice_id") or "").strip()
    mobile_notice_id = (request.GET.get("mobile_notice_id") or "").strip()

    if transaction_type:
        if transaction_type == "in":
            notices = notices.filter(transaction_type="sale")
        elif transaction_type == "out":
            notices = notices.filter(transaction_type="purchase")
        else:
            notices = notices.filter(transaction_type=transaction_type)


    if customer_id and customer_id.isdigit():
        notices = notices.filter(customer_id=customer_id)

    if supplier_id and supplier_id.isdigit():
        notices = notices.filter(supplier_id=supplier_id)

    if notice_id:
        notices = notices.filter(id=notice_id)

    if mobile_notice_id:
        notices = notices.filter(mobile_local_order_id=mobile_notice_id)

    notices = notices.order_by("-created_at")

    return render(request, "dashboard/partials/notices_rows.html", {
        "notices": notices,
        "store": store,
        "can_delete_notice": store.owner_id == request.user.id,
    })


#اضافة اشغار


from decimal import Decimal, InvalidOperation

@login_required
@login_required
def notice_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if not _can_access_store_permission(request, store, "receipt_notices"):
        messages.error(request, "لا تملك صلاحية إضافة إشعار قبض.")
        return redirect("dashboard:home", store_slug=store.slug)

    can_add_purchase_notice = store.owner_id == request.user.id

    if request.method == "POST":
        # ===== نوع العملية =====
        transaction_type = request.POST.get("transaction_type")

        if transaction_type not in ["sale", "purchase"]:
            messages.error(request, "نوع الإشعار غير صالح.")
            return redirect("dashboard:notice_create", store_slug=store.slug)

        if transaction_type == "purchase" and not can_add_purchase_notice:
            messages.error(request, "لا تملك صلاحية إضافة إشعار صرف.")
            return redirect("dashboard:notice_create", store_slug=store.slug)

        # ===== الطرف =====
        customer = None
        supplier = None

        if transaction_type == "sale":
            customer_id = request.POST.get("customer_id")
            if customer_id and customer_id.isdigit():
                customer = Customer.objects.filter(id=customer_id, store=store).first()

            if not customer:
                messages.error(request, "يجب اختيار زبون لإشعار القبض.")
                return redirect("dashboard:notice_create", store_slug=store.slug)

        if transaction_type == "purchase":
            supplier_id = request.POST.get("supplier_id")
            if supplier_id and supplier_id.isdigit():
                supplier = Supplier.objects.filter(id=supplier_id, store=store).first()

            if not supplier:
                messages.error(request, "يجب اختيار مورد لإشعار الصرف.")
                return redirect("dashboard:notice_create", store_slug=store.slug)

        # ===== المبالغ =====
        try:
            amount_raw = request.POST.get("amount")
            payment_raw = request.POST.get("payment")
            discount_raw = request.POST.get("discount") or "0"
            discount = Decimal(discount_raw)
            amount = Decimal(amount_raw) if amount_raw not in [None, ""] else Decimal("0")
            payment = Decimal(payment_raw) if payment_raw not in [None, ""] else Decimal("0")
        except InvalidOperation:
            messages.error(request, "قيمة المبلغ غير صحيحة.")
            return redirect("dashboard:notice_create", store_slug=store.slug)

        if not all(value.is_finite() and value >= 0 for value in (amount, payment, discount)):
            messages.error(request, "القيم يجب أن تكون موجبة.")
            return redirect("dashboard:notice_create", store_slug=store.slug)

        if amount == 0 and payment == 0 and discount == 0:
            messages.error(request, "يرجى إدخال دفعة أو مبلغ.")
            return redirect("dashboard:notice_create", store_slug=store.slug)

        # ===== إنشاء الإشعار =====
        store_user = None
        store_user_id = request.session.get("store_user_id")
        if store_user_id:
            store_user = StoreUser.objects.filter(
                id=store_user_id,
                store=store,
                auth_user=request.user,
                is_active=True,
            ).first()

        Order.objects.create(
            store=store,
            document_kind=2,
            input_data=json.dumps(dict(version=1, currency=store.pricing_currency, values={'subtotal': amount_raw or '0', 'payment': payment_raw or '0', 'discount': discount_raw})),
            base_currency=store.pricing_currency, payment_currency=store.pricing_currency,
            exchange_rate=store.exchange_rate, amount_payment_currency=payment,
            transaction_type=transaction_type,
            customer=customer,
            supplier=supplier,
            amount=amount,
            discount=discount,
            payment=payment,
            status="confirmed",
            created_by=request.user,
            created_by_store_user=store_user,
        )

        messages.success(request, "تم إنشاء الإشعار بنجاح.")
        return redirect("dashboard:notices_list", store_slug=store.slug)

    return render(request, "dashboard/notice_create.html", {
        "store": store,
        "can_add_purchase_notice": can_add_purchase_notice,
    })


@login_required
def notice_delete(request, store_slug, notice_id):
    store = _get_store_for_dashboard(request, store_slug)
    if store.owner_id != request.user.id:
        messages.error(request, "لا تملك صلاحية حذف الإشعارات.")
        return redirect("dashboard:notices_list", store_slug=store.slug)

    notice = get_object_or_404(
        Order,
        id=notice_id,
        store=store,
        document_kind=2
    )

    if request.method == "POST":
        notice.delete()
        messages.success(request, "تم حذف الإشعار.")

    return redirect("dashboard:notices_list", store_slug=store.slug)


@login_required
def notice_bulk_delete(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if store.owner_id != request.user.id:
        messages.error(request, "لا تملك صلاحية حذف الإشعارات.")
        return redirect("dashboard:notices_list", store_slug=store.slug)

    if request.method != "POST":
        return redirect("dashboard:notices_list", store_slug=store.slug)

    notice_ids = []
    for raw_id in request.POST.getlist("notice_ids"):
        try:
            notice_ids.append(int(raw_id))
        except (TypeError, ValueError):
            continue

    if not notice_ids:
        messages.warning(request, "يرجى تحديد إشعار واحد على الأقل.")
        return redirect("dashboard:notices_list", store_slug=store.slug)

    notices = Order.objects.filter(
        id__in=notice_ids,
        store=store,
        document_kind=2,
    )
    deleted_count = 0
    for notice in notices:
        notice.delete()
        deleted_count += 1

    if deleted_count:
        messages.success(request, f"تم حذف {deleted_count} إشعار.")
    else:
        messages.warning(request, "لم يتم العثور على إشعارات مطابقة للحذف.")

    return redirect("dashboard:notices_list", store_slug=store.slug)


@login_required
def expenses_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    expense_types = ExpenseType.objects.filter(store=store).order_by("name")
    expense_reasons = ExpenseReason.objects.filter(store=store).order_by("name")

    if request.method == "POST":
        amount = _to_decimal(request.POST.get("amount"), default="0")
        if amount < 0:
            messages.error(request, "قيمة المبلغ يجب أن تكون موجبة.")
            return redirect("dashboard:expenses_list", store_slug=store.slug)

        date_raw = (request.POST.get("date") or "").strip()
        if date_raw:
            try:
                date_value = dt_date.fromisoformat(date_raw)
            except ValueError:
                messages.error(request, "تاريخ غير صحيح.")
                return redirect("dashboard:expenses_list", store_slug=store.slug)
        else:
            date_value = timezone.localdate()

        type_id = request.POST.get("expense_type")
        reason_id = request.POST.get("expense_reason")

        expense_type = None
        expense_reason = None

        if type_id and type_id.isdigit():
            expense_type = ExpenseType.objects.filter(id=type_id, store=store).first()
        if reason_id and reason_id.isdigit():
            expense_reason = ExpenseReason.objects.filter(id=reason_id, store=store).first()

        Expense.objects.create(
            store=store,
            amount=amount,
            input_data=json.dumps(dict(version=1, currency=store.pricing_currency,
                values={'amount': request.POST.get('amount') or '0'})),
            payment_currency=store.pricing_currency,
            exchange_rate=store.exchange_rate,
            amount_payment_currency=amount,
            date=date_value,
            expense_type=expense_type,
            expense_reason=expense_reason,
            notes=(request.POST.get("notes") or "").strip(),
        )

        messages.success(request, "تمت إضافة الصرفية.")
        return redirect("dashboard:expenses_list", store_slug=store.slug)

    expenses = (
        Expense.objects
        .filter(store=store)
        .select_related("expense_type", "expense_reason")
        .order_by("-date", "-id")
    )

    date_from_raw = (request.GET.get("date_from") or "").strip()
    date_to_raw = (request.GET.get("date_to") or "").strip()
    type_id = (request.GET.get("type_id") or "").strip()
    reason_id = (request.GET.get("reason_id") or "").strip()

    date_from = None
    date_to = None
    if date_from_raw:
        try:
            date_from = dt_date.fromisoformat(date_from_raw)
            expenses = expenses.filter(date__gte=date_from)
        except ValueError:
            messages.error(request, "تاريخ البداية غير صحيح.")
    if date_to_raw:
        try:
            date_to = dt_date.fromisoformat(date_to_raw)
            expenses = expenses.filter(date__lte=date_to)
        except ValueError:
            messages.error(request, "تاريخ النهاية غير صحيح.")

    if type_id.isdigit():
        expenses = expenses.filter(expense_type_id=type_id)
    if reason_id.isdigit():
        expenses = expenses.filter(expense_reason_id=reason_id)

    total_amount = (
        expenses.aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )

    return render(request, "dashboard/expenses_list.html", {
        "store": store,
        "expenses": expenses,
        "expense_types": expense_types,
        "expense_reasons": expense_reasons,
        "today": timezone.localdate(),
        "date_from": date_from_raw,
        "date_to": date_to_raw,
        "selected_type_id": type_id,
        "selected_reason_id": reason_id,
        "total_amount": total_amount,
    })


@login_required
def fixed_assets_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method == "POST":
        asset_id = request.POST.get("asset_id")
        action = request.POST.get("action", "save")
        if action == "delete" and asset_id:
            asset = get_object_or_404(FixedAsset, id=asset_id, store=store)
            asset.delete()
            messages.success(request, "تم حذف الأصل.")
            return redirect("dashboard:fixed_assets_list", store_slug=store.slug)

        name = (request.POST.get("name") or "").strip()
        value_raw = (request.POST.get("value") or "0").replace(",", ".")
        existed_before_program = request.POST.get("existed_before_program") == "on"
        try:
            value = Decimal(value_raw)
        except Exception:
            value = Decimal("0")

        if not name:
            messages.error(request, "اسم الأصل مطلوب.")
        else:
            if asset_id:
                asset = get_object_or_404(FixedAsset, id=asset_id, store=store)
                asset.name = name
                if asset.value != value:
                    asset.historical_exchange_rate = store.exchange_rate if store.exchange_rate and store.exchange_rate > 0 else None
                asset.value = value
                asset.existed_before_program = existed_before_program
                asset.save()
                messages.success(request, "تم تعديل الأصل.")
            else:
                FixedAsset.objects.create(
                    store=store,
                    name=name,
                    value=value,
                    historical_exchange_rate=store.exchange_rate if store.exchange_rate and store.exchange_rate > 0 else None,
                    existed_before_program=existed_before_program,
                )
                messages.success(request, "تمت إضافة الأصل.")
            return redirect("dashboard:fixed_assets_list", store_slug=store.slug)

    assets = FixedAsset.objects.filter(store=store).order_by("-id")
    total_value = assets.aggregate(total=Sum("value"))["total"] or Decimal("0")
    opening_value = (
        assets.filter(existed_before_program=True).aggregate(total=Sum("value"))["total"]
        or Decimal("0")
    )
    return render(request, "dashboard/fixed_assets_list.html", {
        "store": store,
        "assets": assets,
        "total_value": total_value,
        "opening_value": opening_value,
    })


@login_required
def expense_edit(request, store_slug, expense_id):
    store = _get_store_for_dashboard(request, store_slug)
    expense = get_object_or_404(Expense, id=expense_id, store=store)

    expense_types = ExpenseType.objects.filter(store=store).order_by("name")
    expense_reasons = ExpenseReason.objects.filter(store=store).order_by("name")

    if request.method == "POST":
        amount = _to_decimal(request.POST.get("amount"), default="0")
        if amount < 0:
            messages.error(request, "قيمة المبلغ يجب أن تكون موجبة.")
            return redirect("dashboard:expense_edit", store_slug=store.slug, expense_id=expense.id)

        date_raw = (request.POST.get("date") or "").strip()
        if date_raw:
            try:
                expense.date = dt_date.fromisoformat(date_raw)
            except ValueError:
                messages.error(request, "تاريخ غير صحيح.")
                return redirect("dashboard:expense_edit", store_slug=store.slug, expense_id=expense.id)
        else:
            expense.date = timezone.localdate()

        type_id = request.POST.get("expense_type")
        reason_id = request.POST.get("expense_reason")

        expense.expense_type = (
            ExpenseType.objects.filter(id=type_id, store=store).first()
            if type_id and type_id.isdigit()
            else None
        )
        expense.expense_reason = (
            ExpenseReason.objects.filter(id=reason_id, store=store).first()
            if reason_id and reason_id.isdigit()
            else None
        )
        source = json.loads(expense.input_data) if expense.input_data else None
        currency = source['currency'] if source else store.pricing_currency
        expense.input_data = json.dumps(dict(version=1, currency=currency,
            values={'amount': request.POST.get('amount') or '0'}))
        expense.amount_payment_currency = amount
        rate = Decimal(str(expense.exchange_rate or store.exchange_rate or 1))
        expense.amount = amount if currency == store.pricing_currency else amount / rate if store.pricing_currency == 'USD' else amount * rate
        expense.notes = (request.POST.get("notes") or "").strip()
        expense.save()

        messages.success(request, "تم تعديل الصرفية.")
        return redirect("dashboard:expenses_list", store_slug=store.slug)

    return render(request, "dashboard/expense_edit.html", {
        "store": store,
        "expense": expense,
        "expense_types": expense_types,
        "expense_reasons": expense_reasons,
    })


@login_required
def expense_delete(request, store_slug, expense_id):
    store = _get_store_for_dashboard(request, store_slug)
    expense = get_object_or_404(Expense, id=expense_id, store=store)

    if request.method == "POST":
        expense.delete()
        messages.success(request, "تم حذف الصرفية.")

    return redirect("dashboard:expenses_list", store_slug=store.slug)


@login_required
def expense_settings(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "add_type":
            name = (request.POST.get("name") or "").strip()
            if name:
                if ExpenseType.objects.filter(store=store, name=name).exists():
                    messages.info(request, "هذا النوع موجود مسبقًا.")
                else:
                    ExpenseType.objects.create(store=store, name=name)
                    messages.success(request, "تمت إضافة نوع صرفية.")
            else:
                messages.error(request, "يرجى إدخال اسم النوع.")

        elif action == "update_type":
            type_id = request.POST.get("type_id")
            name = (request.POST.get("name") or "").strip()
            expense_type = ExpenseType.objects.filter(id=type_id, store=store).first()
            if expense_type and name:
                if expense_type.name in FIXED_EXPENSE_TYPES:
                    messages.error(request, "هذا النوع ثابت ولا يمكن تعديله.")
                elif name in FIXED_EXPENSE_TYPES:
                    messages.error(request, "لا يمكن استخدام اسم نوع ثابت.")
                else:
                    expense_type.name = name
                    expense_type.save()
                    messages.success(request, "تم تعديل نوع الصرفية.")

        elif action == "delete_type":
            type_id = request.POST.get("type_id")
            expense_type = ExpenseType.objects.filter(id=type_id, store=store).first()
            if expense_type:
                if expense_type.name in FIXED_EXPENSE_TYPES:
                    messages.error(request, "هذا النوع ثابت ولا يمكن حذفه.")
                else:
                    expense_type.delete()
                    messages.success(request, "تم حذف نوع الصرفية.")

        elif action == "add_reason":
            name = (request.POST.get("name") or "").strip()
            if name:
                ExpenseReason.objects.create(store=store, name=name)
                messages.success(request, "تمت إضافة سبب صرفية.")
            else:
                messages.error(request, "يرجى إدخال اسم السبب.")

        elif action == "update_reason":
            reason_id = request.POST.get("reason_id")
            name = (request.POST.get("name") or "").strip()
            expense_reason = ExpenseReason.objects.filter(id=reason_id, store=store).first()
            if expense_reason and name:
                expense_reason.name = name
                expense_reason.save()
                messages.success(request, "تم تعديل سبب الصرفية.")

        elif action == "delete_reason":
            reason_id = request.POST.get("reason_id")
            expense_reason = ExpenseReason.objects.filter(id=reason_id, store=store).first()
            if expense_reason:
                expense_reason.delete()
                messages.success(request, "تم حذف سبب الصرفية.")

        return redirect("dashboard:expense_settings", store_slug=store.slug)

    for fixed_name in FIXED_EXPENSE_TYPES:
        ExpenseType.objects.get_or_create(store=store, name=fixed_name)

    expense_types = ExpenseType.objects.filter(store=store).order_by("name")
    expense_reasons = ExpenseReason.objects.filter(store=store).order_by("name")

    return render(request, "dashboard/expense_settings.html", {
        "store": store,
        "expense_types": expense_types,
        "expense_reasons": expense_reasons,
        "fixed_type_names": FIXED_EXPENSE_TYPES,
    })


@login_required
def suppliers_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    suppliers = Supplier.objects.filter(store=store).exclude(name__in=HIDDEN_SUPPLIER_NAMES_IN_LISTS)
    q = (request.GET.get("q") or "").strip()
    if q:
        suppliers = suppliers.filter(
            Q(name__icontains=q)
            | Q(phone__icontains=q)
            | Q(address__icontains=q)
            | Q(email__icontains=q)
        )
    suppliers = list(suppliers.order_by("-id"))

    supplier_ids = [supplier.id for supplier in suppliers]
    supplier_balances = {}
    orders_qs = Order.objects.filter(
        store=store,
        supplier_id__in=supplier_ids,
        document_kind__in=[1, 2],
        status="confirmed",
    )
    for order in orders_qs:
        balance_delta = _order_balance_delta(order)
        supplier_balances[order.supplier_id] = supplier_balances.get(order.supplier_id, Decimal("0")) + balance_delta

    from orders.consignment import supplier_balances as device_supplier_balances
    device_balances = device_supplier_balances(store)
    for supplier in suppliers:
        supplier.calc_balance = (supplier.opening_balance or Decimal("0")) + supplier_balances.get(supplier.id, Decimal("0"))
        supplier.calc_balance = device_balances.get(supplier.pk, supplier.calc_balance)
        supplier.calc_balance_abs = abs(supplier.calc_balance)
        if supplier.calc_balance > 0:
            supplier.calc_balance_label = "مدين"
        elif supplier.calc_balance < 0:
            supplier.calc_balance_label = "دائن"
        else:
            supplier.calc_balance_label = "متوازن"

    return render(request, "dashboard/suppliers_list.html", {
        "store": store,
        "suppliers": suppliers,
        "q": q,
        "currency_symbol": "$" if store.pricing_currency == "USD" else "ل.س",
    })


@login_required
def customers_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    customers = Customer.objects.filter(store=store).exclude(name__in=HIDDEN_CUSTOMER_NAMES_IN_LISTS)
    active_customers_count = customers.filter(is_subscription_active=True).count()
    q = (request.GET.get("q") or "").strip()
    balance_gt_zero = request.GET.get("balance_gt_zero") == "1"
    if q:
        customers = customers.filter(
            Q(name__icontains=q)
            | Q(phone__icontains=q)
            | Q(address__icontains=q)
            | Q(note__icontains=q)
        )
    customers = list(customers.order_by("-id"))

    customer_ids = [customer.id for customer in customers]
    customer_balances = {}
    orders_qs = (
        Order.objects
        .filter(store=store, customer_id__in=customer_ids, document_kind__in=[1, 2], status="confirmed")
        .prefetch_related("items")
    )
    for order in orders_qs:
        balance_delta = _order_balance_delta(order)
        customer_balances[order.customer_id] = customer_balances.get(order.customer_id, Decimal("0")) + balance_delta

    for customer in customers:
        customer.calc_balance = (customer.opening_balance or Decimal("0")) + customer_balances.get(customer.id, Decimal("0"))
        customer.calc_balance_abs = abs(customer.calc_balance)
        if customer.calc_balance > 0:
            customer.calc_balance_label = "مدين"
        elif customer.calc_balance < 0:
            customer.calc_balance_label = "دائن"
        else:
            customer.calc_balance_label = "متوازن"

    if balance_gt_zero:
        customers = [customer for customer in customers if customer.calc_balance > 0]

    queue_key = f"bulk_customer_delete_queue:{store.id}"
    bulk_delete_queue = request.session.get(queue_key, [])
    bulk_delete_customer = None
    bulk_delete_remaining = len(bulk_delete_queue)
    if bulk_delete_queue:
        bulk_delete_customer = Customer.objects.filter(store=store, id=bulk_delete_queue[0]).first()

    return render(request, "dashboard/customers_list.html", {
        "store": store,
        "customers": customers,
        "active_customers_count": active_customers_count,
        "q": q,
        "balance_gt_zero": balance_gt_zero,
        "bulk_delete_customer": bulk_delete_customer,
        "bulk_delete_remaining": bulk_delete_remaining,
    })


def _customer_delete_links(store, customer):
    linked_orders_qs = Order.objects.filter(store=store, customer=customer)
    return {
        "orders_qs": linked_orders_qs,
        "orders": linked_orders_qs.filter(document_kind=1).count(),
        "notices": linked_orders_qs.filter(document_kind=2).count(),
        "points": PointsTransaction.objects.filter(customer=customer).count(),
    }


def _customer_delete_warning_summary(links):
    warnings = []
    if links["orders"]:
        warnings.append(f"{links['orders']} طلب")
    if links["notices"]:
        warnings.append(f"{links['notices']} إشعار")
    if links["points"]:
        warnings.append(f"{links['points']} سجل نقاط")
    return "، ".join(warnings) if warnings else "سجلات مرتبطة"


def _delete_customer_with_related(store, customer, links=None):
    links = links or _customer_delete_links(store, customer)
    with transaction.atomic():
        links["orders_qs"].delete()
        PointsTransaction.objects.filter(customer=customer).delete()
        customer.delete()


@login_required
def customer_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        phone = normalize_phone_number(request.POST.get("phone"))
        balance_raw = (request.POST.get("balance") or "0").strip()
        opening_balance_raw = (request.POST.get("opening_balance") or "0").strip()
        preferred_price_level = _preferred_price_level_from_request(
            request.POST.get("preferred_price_level")
        )
        is_subscription_active = request.POST.get("is_subscription_active") == "on"

        try:
            balance = Decimal(balance_raw.replace(",", "."))
            opening_balance = Decimal(opening_balance_raw.replace(",", "."))
        except (InvalidOperation, TypeError):
            messages.error(request, "قيمة الاشتراك أو الرصيد الافتتاحي غير صالحة.")
            return render(request, "dashboard/customer_create.html", {
                "store": store,
                "form_data": request.POST,
            })

        duplicate_name = Customer.objects.filter(store=store, name=name).exists()
        duplicate_phone = customers_with_phone(Customer.objects.filter(store=store), phone).exists()

        if duplicate_name or duplicate_phone:
            if duplicate_name and duplicate_phone:
                messages.error(request, "لم تتم الإضافة: الاسم ورقم الموبايل مسجلان مسبقًا.")
            elif duplicate_name:
                messages.error(request, "لم تتم الإضافة: الاسم مسجل مسبقًا.")
            else:
                messages.error(request, "لم تتم الإضافة: رقم الموبايل مسجل مسبقًا.")
            return redirect("dashboard:customers_list", store_slug=store.slug)

        Customer.objects.create(
            store=store,
            name=name,
            phone=phone,
            private_note=(request.POST.get("private_note") or "").strip(),
            balance=balance,
            opening_balance=opening_balance,
            preferred_price_level=preferred_price_level,
            is_subscription_active=is_subscription_active
        )

        return redirect("dashboard:customers_list", store_slug=store.slug)

    return render(request, "dashboard/customer_create.html", {
        "store": store
    })


@login_required
def customer_update(request, store_slug, customer_id):
    store = _get_store_for_dashboard(request, store_slug)
    customer = get_object_or_404(Customer, id=customer_id, store=store)

    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        phone = normalize_phone_number(request.POST.get("phone"))
        address = (request.POST.get("address") or "").strip()
        note = (request.POST.get("note") or "").strip()
        balance_raw = (request.POST.get("balance") or "0").strip()
        opening_balance_raw = (request.POST.get("opening_balance") or "0").strip()
        preferred_price_level = _preferred_price_level_from_request(
            request.POST.get("preferred_price_level")
        )
        is_subscription_active = request.POST.get("is_subscription_active") == "on"

        if not name:
            messages.error(request, "اسم العميل مطلوب.")
            return render(request, "dashboard/customer_update.html", {
                "store": store,
                "customer": customer,
            })

        try:
            balance = Decimal(balance_raw.replace(",", "."))
            opening_balance = Decimal(opening_balance_raw.replace(",", "."))
        except (InvalidOperation, TypeError):
            messages.error(request, "قيمة الاشتراك أو الرصيد الافتتاحي غير صالحة.")
            return render(request, "dashboard/customer_update.html", {
                "store": store,
                "customer": customer,
            })

        duplicate_name = Customer.objects.filter(
            store=store,
            name=name
        ).exclude(id=customer.id).exists()
        duplicate_phone = customers_with_phone(
            Customer.objects.filter(store=store).exclude(id=customer.id), phone).exists()

        if duplicate_name or duplicate_phone:
            if duplicate_name and duplicate_phone:
                messages.error(request, "لم يتم التعديل: الاسم ورقم الموبايل مسجلان مسبقًا.")
            elif duplicate_name:
                messages.error(request, "لم يتم التعديل: الاسم مسجل مسبقًا.")
            else:
                messages.error(request, "لم يتم التعديل: رقم الموبايل مسجل مسبقًا.")
            return render(request, "dashboard/customer_update.html", {
                "store": store,
                "customer": customer,
            })

        update_data = {
            "name": name,
            "phone": phone,
            "address": address,
            "note": note,
            "private_note": (request.POST.get("private_note") or "").strip(),
            "balance": balance,
            "opening_balance": opening_balance,
            "preferred_price_level": preferred_price_level,
            "is_subscription_active": is_subscription_active,
            "update_time": int(timezone.now().timestamp() // 60),
            "mobile_update_time": int(timezone.now().timestamp() // 60),
        }
        Customer.objects.filter(id=customer.id, store=store).update(**update_data)
        messages.success(request, "تم تعديل بيانات العميل بنجاح.")
        return redirect("dashboard:customers_list", store_slug=store.slug)

    return render(request, "dashboard/customer_update.html", {
        "store": store,
        "customer": customer,
    })


@login_required
def delete_customer(request, store_slug, customer_id):
    store = _get_store_for_dashboard(request, store_slug)
    customer = get_object_or_404(Customer, id=customer_id, store=store)

    if request.method == "POST":
        access_ack_key = f"access_delete_ack:customer:{store.id}:{customer.id}"
        links = _customer_delete_links(store, customer)
        has_linked_records = links["orders"] > 0 or links["notices"] > 0 or links["points"] > 0
        is_access_linked = _is_store_access_linked(store)
        delete_confirmed = _consume_access_delete_ack(request, access_ack_key)

        if (has_linked_records or is_access_linked) and not delete_confirmed:
            _set_access_delete_ack(request, access_ack_key)
            linked_summary = _customer_delete_warning_summary(links)
            sync_note = " ومزامنة حذفها مع برنامج الأمان للمحاسبة" if is_access_linked else ""
            messages.warning(
                request,
                f"هذا العميل مرتبط بـ {linked_summary}. إذا وافقت على الحذف سيتم حذف العميل وكل السجلات المرتبطة به{sync_note}. اضغط حذف مرة ثانية للتأكيد."
            )
            return redirect("dashboard:customers_list", store_slug=store.slug)

        _delete_customer_with_related(store, customer, links)
        messages.success(request, "تم حذف العميل وكل السجلات المرتبطة به بنجاح.")
        return redirect("dashboard:customers_list", store_slug=store.slug)

    return render(request, "dashboard/delete_customer.html", {
        "store": store,
        "customer": customer,
    })


@login_required
@require_POST
def bulk_delete_customers(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    queue_key = f"bulk_customer_delete_queue:{store.id}"
    deleted_key = f"bulk_customer_delete_deleted:{store.id}"
    skipped_key = f"bulk_customer_delete_skipped:{store.id}"
    action = request.POST.get("bulk_delete_action") or "start"

    if action == "start":
        customer_ids = []
        for raw_id in request.POST.getlist("customer_ids"):
            try:
                customer_ids.append(int(raw_id))
            except (TypeError, ValueError):
                continue
        customer_ids = list(
            Customer.objects
            .filter(store=store, id__in=customer_ids)
            .exclude(name__in=HIDDEN_CUSTOMER_NAMES_IN_LISTS)
            .order_by("id")
            .values_list("id", flat=True)
        )
        if not customer_ids:
            messages.warning(request, "لم يتم تحديد أي عميل للحذف.")
            return redirect("dashboard:customers_list", store_slug=store.slug)
        request.session[queue_key] = customer_ids
        request.session[deleted_key] = 0
        request.session[skipped_key] = 0
    elif action == "skip":
        queue = request.session.get(queue_key, [])
        if queue:
            queue.pop(0)
            request.session[queue_key] = queue
            request.session[skipped_key] = int(request.session.get(skipped_key, 0)) + 1
    elif action == "confirm":
        queue = request.session.get(queue_key, [])
        if queue:
            customer = Customer.objects.filter(store=store, id=queue[0]).first()
            if customer:
                _delete_customer_with_related(store, customer)
                request.session[deleted_key] = int(request.session.get(deleted_key, 0)) + 1
            queue.pop(0)
            request.session[queue_key] = queue
    else:
        return redirect("dashboard:customers_list", store_slug=store.slug)

    while True:
        queue = request.session.get(queue_key, [])
        if not queue:
            deleted = int(request.session.pop(deleted_key, 0))
            skipped = int(request.session.pop(skipped_key, 0))
            request.session.pop(queue_key, None)
            messages.success(request, f"انتهى حذف العملاء المحددين: تم حذف {deleted}، وتم تخطي {skipped}.")
            return redirect("dashboard:customers_list", store_slug=store.slug)

        customer = Customer.objects.filter(store=store, id=queue[0]).first()
        if not customer:
            queue.pop(0)
            request.session[queue_key] = queue
            request.session[skipped_key] = int(request.session.get(skipped_key, 0)) + 1
            continue

        links = _customer_delete_links(store, customer)
        has_linked_records = links["orders"] > 0 or links["notices"] > 0 or links["points"] > 0
        if has_linked_records:
            request.session.modified = True
            messages.warning(
                request,
                f"العميل {customer.name} مرتبط بـ {_customer_delete_warning_summary(links)}. اختر حذف هذا العميل والمتابعة أو تخطيه."
            )
            return redirect("dashboard:customers_list", store_slug=store.slug)

        _delete_customer_with_related(store, customer, links)
        queue.pop(0)
        request.session[queue_key] = queue
        request.session[deleted_key] = int(request.session.get(deleted_key, 0)) + 1


def points_page(request, store_slug):
    store = get_object_or_404(Store, slug=store_slug)

    if request.method == "POST" and request.POST.get("rebuild_missing_cashback") == "1":
        summary = _rebuild_missing_cashback(store)
        messages.success(
            request,
            f"تمت معالجة الكاش باك: أضيف {summary['created']}، موجود مسبقاً {summary['skipped_existing']}، زبون عام {summary['skipped_generic']}، بدون عناصر {summary['skipped_empty']}، بدون ربح {summary['skipped_no_profit']}.",
        )
        return redirect(f"/dashboard/{store_slug}/points/")

    customer_id = request.GET.get("customer")
    customer = None
    balance = Decimal("0.0")

    if customer_id:
        customer = get_object_or_404(Customer, id=customer_id, store=store)

        balance = (
            PointsTransaction.objects
            .filter(customer=customer)
            .aggregate(total=Sum("points"))["total"]
            or Decimal("0.0")
        )

        if request.method == "POST":
            raw_value = request.POST.get("points")
            note = request.POST.get("note", "")

            try:
                value = Decimal(raw_value)
            except (TypeError, InvalidOperation):
                messages.error(request, "قيمة النقاط غير صالحة")
                return redirect(f"/dashboard/{store_slug}/points/?customer={customer.id}")

            if value > 0:
                transaction_type = "add"
            elif value < 0:
                transaction_type = "subtract"
            else:
                transaction_type = "adjust"

            PointsTransaction.objects.create(
                customer=customer,
                customer_name=str(customer),
                points=value,
                transaction_type=transaction_type,
                note=note,
            )

            messages.success(request, "تم تعديل الرصيد بنجاح")

            return redirect(f"/dashboard/{store_slug}/points/?customer={customer.id}")

    customers = Customer.objects.filter(store=store)

    return render(request, "dashboard/points.html", {
        "store": store,
        "customers": customers,
        "selected_customer": customer,
        "balance": balance,
        "history": (
            PointsTransaction.objects
            .filter(customer=customer)
            .order_by("-id")
            if customer else []
        ),
    })


@login_required
def delete_points_transaction(request, store_slug, transaction_id):
    store = _get_store_for_dashboard(request, store_slug)

    transaction = get_object_or_404(
        PointsTransaction,
        id=transaction_id
    )

    transaction.delete()

    messages.success(request, "تم حذف سجل النقاط بنجاح.")

    return redirect(request.META.get("HTTP_REFERER", "/"))


@login_required
@sensitive_post_parameters("current_password", "new_password", "confirmation")
def store_settings(request, store_slug):
    store = get_object_or_404(Store, slug=store_slug)
    original_pricing_currency = store.pricing_currency

    if request.user != store.owner:
        messages.error(request, "غير مسموح لك بالدخول إلى إعدادات هذا المتجر.")
        return redirect("/")

    if request.method == "POST":
        if request.POST.get("reset_action") == "1":
            return _perform_store_reset(request, store)

        selected_ids = None
        if request.method == "POST":
            raw_ids = request.POST.getlist("storefront_warehouses")
            if any(not value.isdigit() for value in raw_ids):
                messages.error(request, "Invalid warehouse selection.")
                return redirect("dashboard:store_settings", store_slug=store.slug)
            if not raw_ids:
                messages.error(request, "يجب تحديد مستودع واحد على الأقل للمتجر الإلكتروني.")
                return redirect("dashboard:store_settings", store_slug=store.slug)
            selected_ids = {int(value) for value in raw_ids}
            valid_ids = set(store.warehouses.filter(pk__in=selected_ids, is_active=True).values_list("pk", flat=True))
            if selected_ids != valid_ids:
                messages.error(request, "Invalid warehouse selection.")
                return redirect("dashboard:store_settings", store_slug=store.slug)

        new_slug = request.POST.get("slug", "").strip()

        product_layout = request.POST.get("product_layout", store.product_layout)
        product_image_size = request.POST.get("product_image_size", store.product_image_size)
        if product_layout not in dict(Store._meta.get_field("product_layout").choices):
            messages.error(request, "طريقة عرض المنتجات غير صحيحة.")
            return redirect(f"/dashboard/{store.slug}/settings/")
        if product_image_size not in dict(Store._meta.get_field("product_image_size").choices):
            messages.error(request, "حجم صور المنتجات غير صحيح.")
            return redirect(f"/dashboard/{store.slug}/settings/")
        store.show_product_description = "show_product_description" in request.POST
        store.show_product_categories = "show_product_categories" in request.POST
        store.product_layout = product_layout
        store.product_image_size = product_image_size
        display_currency = request.POST.get("display_currency", store.display_currency)
        if display_currency not in dict(Store._meta.get_field("display_currency").choices):
            messages.error(request, "عملة العرض غير صحيحة.")
            return redirect(f"/dashboard/{store.slug}/settings/")
        store.display_currency = display_currency

        if new_slug != store.slug:
            if Store.objects.filter(slug=new_slug).exclude(id=store.id).exists():
                messages.error(request, "هذا الاسم مستخدم مسبقًا.")
                return redirect(f"/dashboard/{store.slug}/settings/")
            store.slug = new_slug

        store.description = request.POST.get("description", "")
        store.description2 = request.POST.get("description2", "")
        store.description3 = request.POST.get("description3", "")
        store.description4 = request.POST.get("description4", "")
        store.description5 = request.POST.get("description5", "")
        store.facebook_url = request.POST.get("facebook_url", "").strip()
        store.instagram_url = request.POST.get("instagram_url", "").strip()
        store.telegram_url = request.POST.get("telegram_url", "").strip()
        store.whatsapp_url = request.POST.get("whatsapp_url", "").strip()
        store.allow_negative_warehouse_sale = "allow_negative_warehouse_sale" in request.POST
        store.sales_paused = "sales_paused" in request.POST
        store.sales_pause_message = request.POST.get("sales_pause_message", "").strip()

        theme_value = request.POST.get("theme")
        if theme_value and theme_value.isdigit():
            store.theme = int(theme_value)

        if "logo" in request.FILES:
            store.logo = request.FILES["logo"]

        percent = request.POST.get("payment_required_percentage", "").strip()
        if percent.isdigit():
            store.payment_required_percentage = int(percent)

        store.allow_full_payment = "allow_full_payment" in request.POST
        store.allow_partial_payment = "allow_partial_payment" in request.POST
        store.allow_cash_on_delivery = "allow_cash_on_delivery" in request.POST
        store.auto_confirm_customer_orders = request.POST.get("auto_confirm_customer_orders") == "1"

        cashback = request.POST.get("cashback_percentage", "").strip()
        try:
            if cashback != "":
                cashback_value = Decimal(cashback)
                if Decimal("0") <= cashback_value <= Decimal("100"):
                    store.cashback_percentage = cashback_value
                else:
                    messages.error(request, "نسبة الكاش باك يجب أن تكون بين 0 و 100.")
                    return redirect(f"/dashboard/{store.slug}/settings/")
        except InvalidOperation:
            messages.error(request, "قيمة نسبة الكاش باك غير صحيحة.")
            return redirect(f"/dashboard/{store.slug}/settings/")

        hero_height = request.POST.get("hero_height", "").strip()
        if hero_height.isdigit():
            store.hero_height = int(hero_height)

        hero_fit = request.POST.get("hero_fit")
        if hero_fit in ["contain", "cover"]:
            store.hero_fit = hero_fit

        pricing_currency = (request.POST.get("pricing_currency") or "").strip()
        if pricing_currency in ["USD", "SYP"]:
            store.pricing_currency = pricing_currency
        else:
            messages.error(request, "طريقة التسعير غير صحيحة.")
            return redirect(f"/dashboard/{store.slug}/settings/")

        currency_changed = pricing_currency != original_pricing_currency
        if currency_changed:
            if request.POST.get("currency_conversion_confirm") != "1":
                messages.error(request, "أكد إكمال المزامنة ومراجعة خيارات تحويل العملة قبل المتابعة.")
                return redirect("dashboard:store_settings", store_slug=store_slug)
            conversion_rates = request.POST.get("currency_conversion_rates")
            conversion_policy = request.POST.get("currency_conversion_payment_policy")
            if conversion_rates not in ("saved", "current") or conversion_policy not in ("preserve", "revalue"):
                messages.error(request, "اختر طريقة أسعار المستندات وسياسة الدفعات لتحويل العملة.")
                return redirect("dashboard:store_settings", store_slug=store_slug)

        try:
            places = int(request.POST.get("currency_decimal_places", store.currency_decimal_places))
            if not 0 <= places <= 6:
                raise ValueError()
        except (ValueError, TypeError):
            messages.error(request, "عدد المنازل العشرية يجب أن يكون بين 0 و6.")
            return redirect(f"/dashboard/{store.slug}/settings/")
        store.currency_decimal_places = places
        exchange_rate_raw = (request.POST.get("exchange_rate") or "").strip()
        if exchange_rate_raw != "":
            try:
                exchange_rate = Decimal(exchange_rate_raw)
            except InvalidOperation:
                messages.error(request, "سعر الصرف غير صحيح.")
                return redirect(f"/dashboard/{store.slug}/settings/")
            if not exchange_rate.is_finite() or exchange_rate <= 0:
                messages.error(request, "سعر الصرف يجب أن يكون أكبر من صفر.")
                return redirect(f"/dashboard/{store.slug}/settings/")
            store.exchange_rate = exchange_rate
        else:
            if store.pricing_currency == "USD":
                messages.error(request, "سعر الصرف مطلوب عند اختيار التسعير بالدولار.")
                return redirect(f"/dashboard/{store.slug}/settings/")

        if (store.pricing_currency == "USD" or store.display_currency in ("USD", "BOTH")) and store.exchange_rate <= 0:
            messages.error(request, "سعر الصرف يجب أن يكون أكبر من صفر لعرض الأسعار بالعملة الأخرى.")
            return redirect(f"/dashboard/{store.slug}/settings/")

        account_data = {
            "username": request.POST.get("username", store.owner.username),
            "current_password": request.POST.get("current_password", ""),
            "new_password": request.POST.get("new_password", ""),
            "confirmation": request.POST.get("confirmation", ""),
        }
        account_changed = (account_data["username"].strip() != store.owner.username or
                           bool(account_data["new_password"] or account_data["confirmation"]))
        try:
            with transaction.atomic():
                locked_store = Store.objects.select_for_update().get(pk=store.pk)
                if locked_store.pricing_currency != original_pricing_currency:
                    raise CurrencyConversionError("تغيرت عملة المتجر أثناء المراجعة؛ أعد المحاولة.")
                if account_changed:
                    owner = User.objects.select_for_update().get(pk=store.owner_id)
                    account_form = OwnerAccountForm(account_data, owner=owner)
                    if not account_form.is_valid():
                        for errors in account_form.errors.values():
                            for error in errors:
                                messages.error(request, error)
                        return redirect("dashboard:store_settings", store_slug=store_slug)
                    save_owner_account(store, owner, account_form.cleaned_data)
                if currency_changed:
                    execute_store_conversion(store.pk, original_pricing_currency,
                        pricing_currency, store.exchange_rate,
                        conversion_rates == "saved", conversion_policy)
                    converted_store = Store.objects.get(pk=store.pk)
                    if locked_store.currency_alt_decimal_places is not None:
                        store.currency_decimal_places = converted_store.currency_decimal_places
                    store.currency_alt_decimal_places = converted_store.currency_alt_decimal_places
                store.save()
                if selected_ids is not None:
                    store.storefront_warehouses.set(selected_ids)
        except CurrencyConversionError as error:
            messages.error(request, str(error))
            return redirect("dashboard:store_settings", store_slug=store_slug)
        except IntegrityError:
            messages.error(request, "تعذر حفظ التغييرات؛ اسم المستخدم أو اسم المتجر مستخدم مسبقاً.")
            return redirect("dashboard:store_settings", store_slug=store_slug)

        if account_changed:
            update_session_auth_hash(request, owner)
            notify_user_sync_required(request)

        messages.success(request, "تم حفظ إعدادات المتجر بنجاح.")
        return redirect(f"/dashboard/{store.slug}/settings/")

    products_count = Product.objects.filter(store=store).count()
    return render(request, "dashboard/store_settings.html", {"store": store, "products_count": products_count,
        "storefront_warehouses": store.warehouses.filter(is_active=True).order_by("name"),
        "selected_storefront_warehouse_ids": set(selected_warehouse_ids(store))})


@login_required
def reset_store_data(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method != "POST":
        return redirect(f"/dashboard/{store.slug}/settings/")

    return _perform_store_reset(request, store)


@login_required
@require_POST
def reset_access_export_flags(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.user != store.owner:
        messages.error(request, "غير مسموح لك بتعديل إعدادات هذا المتجر.")
        return redirect(f"/dashboard/{store.slug}/settings/")

    password = (request.POST.get("access_reset_password") or "").strip()
    if not password or not check_password(password, request.user.password):
        messages.error(request, "كلمة المرور غير صحيحة.")
        return redirect(f"/dashboard/{store.slug}/settings/")

    reset_count = 0
    access_models = [
        Store.objects.filter(id=store.id),
        Warehouse.objects.filter(store=store),
        StoreUser.objects.filter(store=store),
        Customer.objects.filter(store=store),
        Supplier.objects.filter(store=store),
        PointsTransaction.objects.filter(customer__store=store),
        Category.objects.filter(store=store),
        Product.objects.filter(store=store),
        ProductDetails.objects.filter(product__store=store),
        ProductGallery.objects.filter(product__store=store),
        ProductBarcode.objects.filter(product__store=store),
        OrderItem.objects.filter(order__store=store),
        ExpenseType.objects.filter(store=store),
        ExpenseReason.objects.filter(store=store),
        Expense.objects.filter(store=store),
        WarehouseTransfer.objects.filter(store=store),
        WarehouseTransferItem.objects.filter(store=store),
        InventoryAdjustment.objects.filter(store=store),
        StockMovement.objects.filter(store=store),
        StorePaymentMethod.objects.filter(store=store),
        Cart.objects.filter(store=store),
        CartItem.objects.filter(cart__store=store),
    ]

    with transaction.atomic():
        for queryset in access_models:
            reset_count += queryset.exclude(access_id__isnull=True).update(access_id=None)

        reset_count += (
            Order.objects.filter(store=store)
            .exclude(accounting_invoice_number__isnull=True)
            .update(accounting_invoice_number=None)
        )

        DeleteSync.objects.filter(
            source_flag=2,
            store_model_name=DeleteSync.RESET_MARKER_MODEL,
            store_record_id=store.id,
        ).delete()

    messages.success(
        request,
        f"تم السماح بإعادة إرسال بيانات المتجر إلى أكسس. عدد السجلات التي تم تجهيزها: {reset_count}.",
    )
    return redirect(f"/dashboard/{store.slug}/settings/")


@login_required
@require_POST
def allow_mobile_resend(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.user != store.owner:
        messages.error(request, "غير مسموح لك بتعديل إعدادات هذا المتجر.")
        return redirect(f"/dashboard/{store.slug}/settings/")

    password = (request.POST.get("mobile_resend_password") or "").strip()
    if not password or not check_password(password, request.user.password):
        messages.error(request, "كلمة المرور غير صحيحة.")
        return redirect(f"/dashboard/{store.slug}/settings/")

    now_minute = int(time.time() // 60)
    resend_count = 0
    mobile_models = [
        Store.objects.filter(id=store.id),
        Warehouse.objects.filter(store=store),
        Customer.objects.filter(store=store),
        Supplier.objects.filter(store=store),
        Category.objects.filter(store=store),
        Product.objects.filter(store=store),
        ProductBarcode.objects.filter(product__store=store),
        Order.objects.filter(store=store),
        OrderItem.objects.filter(order__store=store),
        ExpenseType.objects.filter(store=store),
        ExpenseReason.objects.filter(store=store),
        Expense.objects.filter(store=store),
        FixedAsset.objects.filter(store=store),
        ContactInfo.objects.all(),
        WarehouseTransfer.objects.filter(store=store),
        WarehouseTransferItem.objects.filter(transfer__store=store),
        InventoryAdjustment.objects.filter(store=store),
        StockMovement.objects.filter(store=store),
        StorePaymentMethod.objects.filter(store=store),
    ]

    with transaction.atomic():
        for queryset in mobile_models:
            resend_count += queryset.update(mobile_update_time=now_minute)

    messages.success(
        request,
        f"تم السماح بإعادة إرسال بيانات المتجر إلى التطبيق. عدد السجلات التي تم تجهيزها: {resend_count}.",
    )
    return redirect(f"/dashboard/{store.slug}/settings/")


def _perform_store_reset(request, store):
    from accounts.account_lifecycle import allow_store_account_reset
    products_count = Product.objects.filter(store=store).count()

    password = (request.POST.get("reset_password") or "").strip()
    if not password or not check_password(password, request.user.password):
        messages.error(request, "كلمة المرور غير صحيحة.")
        return redirect(f"/dashboard/{store.slug}/settings/")

    with transaction.atomic():
        # Serialize full reset with invoice pushes for this store.
        Store.objects.select_for_update().get(pk=store.pk)
        main_warehouse_id = (
            Warehouse.objects.filter(store=store, is_main=True)
            .values_list("id", flat=True)
            .first()
        )

        # Remove pending delete-log records for rows cleared by store reset.
        _delete_reset_sync_rows(store, main_warehouse_id)

        with _store_reset_delete_logging_disabled(), allow_store_account_reset(store.pk):
            # Payroll payments protect their employee; delete children first.
            SalaryPayment.objects.filter(store=store).delete()
            SalaryPaymentVoucher.objects.filter(store=store).delete()
            Employee.objects.filter(store=store).delete()
            EmployeeDepartment.objects.filter(store=store).delete()
            EmployeeJobTitle.objects.filter(store=store).delete()
            EmployeePayPeriod.objects.filter(store=store).delete()
            FixedAsset.objects.filter(store=store).delete()

            StockMovement.objects.filter(store=store).delete()
            InventoryAdjustment.objects.filter(store=store).delete()
            WarehouseTransferItem.objects.filter(store=store).delete()
            WarehouseTransfer.objects.filter(store=store).delete()

            from django.db.models import Max
            from mobile_sync.models import OrderDocumentIdentity, OrderResetBoundary
            last_id = Order.objects.filter(store=store).aggregate(last=Max('pk'))['last'] or 0
            boundary, _ = OrderResetBoundary.objects.get_or_create(store=store)
            boundary.last_order_id = max(boundary.last_order_id, last_id)
            boundary.save(update_fields=['last_order_id'])
            # A full store reset explicitly permits restoring these documents.
            # Ordinary deletion retains identity tombstones instead.
            OrderDocumentIdentity.objects.filter(store=store, order__isnull=False).delete()
            Order.objects.filter(store=store).delete()
            Cart.objects.filter(store=store).delete()

            Product.objects.filter(store=store).delete()
            Category.objects.filter(store=store).delete()

            Customer.objects.filter(store=store).delete()
            Supplier.objects.filter(store=store).delete()
            LoyaltyPoints.objects.filter(store=store).delete()

            StorePaymentMethod.objects.filter(store=store).delete()

            Expense.objects.filter(store=store).delete()
            ExpenseReason.objects.filter(store=store).delete()
            ExpenseType.objects.filter(store=store).delete()

            # Clear store users and warehouses, but keep the main warehouse record.
            StoreUser.objects.filter(store=store).delete()
            Warehouse.objects.filter(store=store).exclude(id=main_warehouse_id).delete()

            AccountingClient.objects.filter(store=store).delete()
            SystemNotification.objects.filter(target_store=store).delete()

            # These records have logical document IDs or integer merchant IDs,
            # so deleting their business parents does not cascade to them.
            from accounts.models import PartyFxState
            from mobile_sync.models import (
                MovementAttribution, CustomerSyncOrigin, CustomerSyncAlias,
                CustomerResolutionReceipt,
            )
            PartyFxState.objects.filter(store=store).delete()
            MovementAttribution.objects.filter(store=store).delete()
            CustomerSyncOrigin.objects.filter(merchant_id=store.pk).delete()
            CustomerSyncAlias.objects.filter(merchant_id=store.pk).delete()
            CustomerResolutionReceipt.objects.filter(merchant_id=store.pk).delete()

        # Mark that this store was fully reset, so sync clients can warn
        # the user to enable full re-send from Access settings.
        DeleteSync.objects.filter(
            source_flag=2,
            store_model_name=DeleteSync.RESET_MARKER_MODEL,
            store_record_id=store.id,
        ).delete()
        DeleteSync.objects.create(
            source_flag=2,
            store_record_id=store.id,
            store_model_name=DeleteSync.RESET_MARKER_MODEL,
            access_record_id=int(timezone.now().timestamp()),
            access_table_name=DeleteSync.RESET_MARKER_TABLE,
        )

    messages.success(
        request,
        "تم تفريغ بيانات المتجر بنجاح (مع الاحتفاظ ببيانات المتجر والمستودع الرئيسي). "
        "يجب مزامنة المستخدمين في التطبيق أولاً قبل المزامنة أو استبدال البيانات.",
    )
    return redirect(f"/dashboard/{store.slug}/settings/")

def balances_report(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if not _can_access_store_permission(request, store, "customer_balances"):
        messages.error(request, "لا تملك صلاحية الاطلاع على أرصدة العملاء.")
        return redirect("dashboard:home", store_slug=store.slug)

    customers = list(
        Customer.objects
        .filter(store=store)
        .exclude(name__in=HIDDEN_CUSTOMER_NAMES_IN_LISTS)
        .order_by("name")
    )
    suppliers = list(Supplier.objects.filter(store=store).order_by("name"))

    # احسب الرصيد من الطلبات: صافي الطلب - الدفعات
    orders_qs = (
        Order.objects
        .filter(store=store, document_kind__in=[1, 2], status="confirmed")
        .select_related("customer", "supplier")
        .prefetch_related("items")
    )

    customer_balances = {}
    supplier_balances = {}

    for order in orders_qs:
        balance_delta = _order_balance_delta(order)

        if order.customer_id:
            customer_balances[order.customer_id] = customer_balances.get(order.customer_id, Decimal("0")) + balance_delta
        elif order.supplier_id:
            supplier_balances[order.supplier_id] = supplier_balances.get(order.supplier_id, Decimal("0")) + balance_delta

    customer_total = Decimal("0.0")
    supplier_total = Decimal("0.0")

    for customer in customers:
        bal = (customer.opening_balance or Decimal("0")) + customer_balances.get(customer.id, Decimal("0"))
        customer_total += bal
        customer.calc_balance = bal
        customer.calc_balance_abs = abs(bal)
        if bal > 0:
            customer.calc_balance_label = "مدين"
        elif bal < 0:
            customer.calc_balance_label = "دائن"
        else:
            customer.calc_balance_label = "متوازن"

    from orders.consignment import supplier_balances as device_supplier_balances
    device_balances = device_supplier_balances(store)
    for supplier in suppliers:
        bal = (supplier.opening_balance or Decimal("0")) + supplier_balances.get(supplier.id, Decimal("0"))
        bal = device_balances.get(supplier.pk, bal)
        supplier_total += bal
        supplier.calc_balance = bal
        supplier.calc_balance_abs = abs(bal)
        if bal > 0:
            supplier.calc_balance_label = "مدين"
        elif bal < 0:
            supplier.calc_balance_label = "دائن"
        else:
            supplier.calc_balance_label = "متوازن"

    customer_count = len(customers)
    customers = [customer for customer in customers if customer.calc_balance != 0]
    suppliers = [supplier for supplier in suppliers if supplier.calc_balance != 0]

    customer_total_abs = abs(customer_total)
    supplier_total_abs = abs(supplier_total)
    customer_total_label = "مدين" if customer_total > 0 else "دائن" if customer_total < 0 else "متوازن"
    supplier_total_label = "مدين" if supplier_total > 0 else "دائن" if supplier_total < 0 else "متوازن"

    return render(request, "dashboard/balances_report.html", {
        "store": store,
        "customers": customers,
        "suppliers": suppliers,
        "customer_total": customer_total,
        "supplier_total": supplier_total,
        "customer_total_abs": customer_total_abs,
        "supplier_total_abs": supplier_total_abs,
        "customer_total_label": customer_total_label,
        "supplier_total_label": supplier_total_label,
        "customer_count": customer_count,
        "currency_symbol": "$" if store.pricing_currency == "USD" else "ل.س",
    })


@login_required
def profits_report(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    stock_movements_qs = (
        StockMovement.objects
        .filter(product=OuterRef("pk"), store=store)
        .values("product")
        .annotate(
            total_quantity=Coalesce(
                Sum("quantity_change"),
                Value(0, output_field=DecimalField(max_digits=14, decimal_places=2)),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        )
        .values("total_quantity")[:1]
    )

    negative_stock_count = (
        Product.objects
        .filter(store=store)
        .annotate(
            movements=Coalesce(
                Sum(
                    ExpressionWrapper(
                        (F("order_items__quantity") + F("order_items__bonus_quantity")) * F("order_items__direction"),
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )
                ),
                Value(0, output_field=DecimalField(max_digits=14, decimal_places=2)),
            )
        )
        .annotate(
            real_stock=ExpressionWrapper(
                F("stock")
                + F("movements")
                + Coalesce(
                    Subquery(stock_movements_qs, output_field=DecimalField(max_digits=14, decimal_places=2)),
                    Value(0, output_field=DecimalField(max_digits=14, decimal_places=2)),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        )
        .filter(real_stock__lt=0)
        .count()
    )

    orders = Order.objects.filter(
        store=store,
        status="confirmed",
        transaction_type__in=["sale", "sale_return"],
        document_kind=1,
    )

    date_from_raw = (request.GET.get("date_from") or "").strip()
    date_to_raw = (request.GET.get("date_to") or "").strip()

    date_from = None
    date_to = None
    if date_from_raw:
        try:
            date_from = dt_date.fromisoformat(date_from_raw)
            orders = orders.filter(created_at__date__gte=date_from)
        except ValueError:
            messages.error(request, "تاريخ البداية غير صحيح.")
    if date_to_raw:
        try:
            date_to = dt_date.fromisoformat(date_to_raw)
            orders = orders.filter(created_at__date__lte=date_to)
        except ValueError:
            messages.error(request, "تاريخ النهاية غير صحيح.")

    profit_expr = ExpressionWrapper(
        (F("price") * Abs(F("quantity")) -
         Coalesce(F("buy_price"), Value(0)) * (Abs(F("quantity")) + F("bonus_quantity"))) *
        Case(
            When(order__transaction_type="sale_return", then=Value(-1)),
            default=Value(1),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        ),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )

    items_profit = (
        OrderItem.objects
        .filter(order__in=orders)
        .aggregate(total=Coalesce(
            Sum(profit_expr),
            Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))
        ))
    )["total"]

    discount_expr = ExpressionWrapper(
        F("discount") *
        Case(
            When(transaction_type="sale_return", then=Value(-1)),
            default=Value(1),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        ),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )
    discount_total = orders.aggregate(total=Coalesce(
        Sum(discount_expr),
        Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))
    ))["total"]
    notice_discounts = Order.objects.filter(store=store, status="confirmed", document_kind=2,
                                            transaction_type__in=["sale", "purchase"])
    if date_from:
        notice_discounts = notice_discounts.filter(created_at__date__gte=date_from)
    if date_to:
        notice_discounts = notice_discounts.filter(created_at__date__lte=date_to)
    notice_discount_expr = ExpressionWrapper(F("discount") * Case(
        When(transaction_type="purchase", then=Value(-1)), default=Value(1),
        output_field=DecimalField(max_digits=14, decimal_places=2)),
        output_field=DecimalField(max_digits=14, decimal_places=2))
    discount_total += notice_discounts.aggregate(total=Coalesce(Sum(notice_discount_expr),
        Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))))["total"]

    general_profit = items_profit - discount_total

    expenses_base = Expense.objects.filter(store=store)
    if date_from:
        expenses_base = expenses_base.filter(date__gte=date_from)
    if date_to:
        expenses_base = expenses_base.filter(date__lte=date_to)

    work_expenses = (
        expenses_base.filter(expense_type__name="صرفيات عمل")
        .aggregate(total=Coalesce(
            Sum("amount"),
            Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))
        ))
    )["total"]

    general_expenses = (
        expenses_base.filter(expense_type__name="صرفيات عامة")
        .aggregate(total=Coalesce(
            Sum("amount"),
            Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))
        ))
    )["total"]

    inventory_adjustments = InventoryAdjustment.objects.filter(store=store)
    if date_from:
        inventory_adjustments = inventory_adjustments.filter(adjusted_at__date__gte=date_from)
    if date_to:
        inventory_adjustments = inventory_adjustments.filter(adjusted_at__date__lte=date_to)

    inventory_adjustments_total = (
        inventory_adjustments.aggregate(total=Coalesce(
            Sum("difference_value"),
            Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))
        ))
    )["total"]

    salary_payments = SalaryPayment.objects.filter(store=store, is_received=True)
    if date_from:
        salary_payments = salary_payments.filter(date__gte=date_from)
    if date_to:
        salary_payments = salary_payments.filter(date__lte=date_to)

    salary_expr = ExpressionWrapper(
        F("salary")
        + F("extra_amount")
        - F("discount_amount"),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )
    salaries_total = salary_payments.aggregate(total=Coalesce(
        Sum(salary_expr),
        Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))
    ))["total"]

    disposals = StockMovement.objects.filter(store=store, reference_type="stock_disposal")
    if date_from:
        disposals = disposals.filter(occurred_at__date__gte=date_from)
    if date_to:
        disposals = disposals.filter(occurred_at__date__lte=date_to)
    disposal_loss = disposals.aggregate(total=Coalesce(
        Sum(ExpressionWrapper(-F("quantity_change") * F("unit_cost"),
                              output_field=DecimalField(max_digits=18, decimal_places=2))),
        Value(0, output_field=DecimalField(max_digits=18, decimal_places=2)),
    ))["total"]
    actual_profit = general_profit - work_expenses - salaries_total - inventory_adjustments_total - disposal_loss
    net_profit = actual_profit - general_expenses

    return render(request, "dashboard/profits_report.html", {
        "store": store,
        "date_from": date_from_raw,
        "date_to": date_to_raw,
        "negative_stock_count": negative_stock_count,
        "items_profit": items_profit,
        "discount_total": discount_total,
        "general_profit": general_profit,
        "work_expenses": work_expenses,
        "salaries_total": salaries_total,
        "actual_profit": actual_profit,
        "general_expenses": general_expenses,
        "inventory_adjustments_total": inventory_adjustments_total,
        "disposal_loss": disposal_loss,
        "net_profit": net_profit,
    })
#اضافة 


@login_required
def supplier_create(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        phone = request.POST.get("phone", "").strip()
        address = request.POST.get("address")
        email = request.POST.get("email")
        opening_balance_raw = (request.POST.get("opening_balance") or "0").strip()

        try:
            opening_balance = Decimal(opening_balance_raw.replace(",", "."))
        except (InvalidOperation, TypeError):
            messages.error(request, "قيمة الرصيد الافتتاحي غير صالحة.")
            return render(request, "dashboard/supplier_create.html", {
                "store": store,
                "form_data": request.POST,
            })

        duplicate_name = bool(name) and Supplier.objects.filter(store=store, name=name).exists()
        duplicate_phone = bool(phone) and Supplier.objects.filter(store=store, phone=phone).exists()

        if duplicate_name or duplicate_phone:
            if duplicate_name and duplicate_phone:
                messages.error(request, "لم تتم الإضافة: الاسم ورقم الموبايل مسجلان مسبقًا.")
            elif duplicate_name:
                messages.error(request, "لم تتم الإضافة: الاسم مسجل مسبقًا.")
            else:
                messages.error(request, "لم تتم الإضافة: رقم الموبايل مسجل مسبقًا.")
            return redirect("dashboard:suppliers_list", store_slug=store.slug)

        Supplier.objects.create(
            store=store,
            name=name,
            phone=phone,
            address=address,
            email=email,
            opening_balance=opening_balance
        )

        return redirect("dashboard:suppliers_list", store_slug=store.slug)

    return render(request, "dashboard/supplier_create.html", {
        "store": store
    })


@login_required
def supplier_update(request, store_slug, supplier_id):
    store = _get_store_for_dashboard(request, store_slug)
    supplier = get_object_or_404(Supplier, id=supplier_id, store=store)

    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        phone = (request.POST.get("phone") or "").strip()
        address = (request.POST.get("address") or "").strip()
        email = (request.POST.get("email") or "").strip()
        opening_balance_raw = (request.POST.get("opening_balance") or "0").strip()

        if not name:
            messages.error(request, "اسم المورد مطلوب.")
            return render(request, "dashboard/supplier_update.html", {
                "store": store,
                "supplier": supplier,
            })

        duplicate_name = Supplier.objects.filter(
            store=store,
            name=name
        ).exclude(id=supplier.id).exists()
        duplicate_phone = bool(phone) and Supplier.objects.filter(
            store=store,
            phone=phone
        ).exclude(id=supplier.id).exists()

        if duplicate_name or duplicate_phone:
            if duplicate_name and duplicate_phone:
                messages.error(request, "لم يتم التعديل: الاسم ورقم الموبايل مسجلان مسبقًا.")
            elif duplicate_name:
                messages.error(request, "لم يتم التعديل: الاسم مسجل مسبقًا.")
            else:
                messages.error(request, "لم يتم التعديل: رقم الموبايل مسجل مسبقًا.")
            return render(request, "dashboard/supplier_update.html", {
                "store": store,
                "supplier": supplier,
            })

        try:
            opening_balance = Decimal(opening_balance_raw.replace(",", "."))
        except (InvalidOperation, TypeError):
            messages.error(request, "قيمة الرصيد الافتتاحي غير صالحة.")
            return render(request, "dashboard/supplier_update.html", {
                "store": store,
                "supplier": supplier,
            })

        update_data = {
            "name": name,
            "phone": phone,
            "address": address,
            "email": email,
            "opening_balance": opening_balance,
        }
        if supplier.access_id not in (None, 0, ""):
            update_data["update_time"] = int(timezone.now().timestamp() // 60)
        Supplier.objects.filter(id=supplier.id, store=store).update(**update_data)
        messages.success(request, "تم تعديل بيانات المورد بنجاح.")
        return redirect("dashboard:suppliers_list", store_slug=store.slug)

    return render(request, "dashboard/supplier_update.html", {
        "store": store,
        "supplier": supplier,
    })
#حذف مورد
@login_required
def delete_supplier(request, store_slug, supplier_id):
    store = _get_store_for_dashboard(request, store_slug)
    supplier = get_object_or_404(Supplier, id=supplier_id, store=store)

    if request.method == "POST":
        access_ack_key = f"access_delete_ack:supplier:{store.id}:{supplier.id}"
        linked_orders = Order.objects.filter(store=store, supplier=supplier).count()
        if linked_orders > 0:
            messages.error(
                request,
                f"لا يمكن حذف المورد لأنه مرتبط بـ {linked_orders} طلب. احذف السجلات المرتبطة أولاً."
            )
            request.session.pop(access_ack_key, None)
            return redirect("dashboard:suppliers_list", store_slug=store.slug)

        if _is_store_access_linked(store) and not _consume_access_delete_ack(request, access_ack_key):
            _set_access_delete_ack(request, access_ack_key)
            messages.warning(
                request,
                "متجرك مرتبط ببرنامج الأمان للمحاسبة. عند المزامنة رح يتم حذف كل الفواتير المرتبطة بهذا المورد. اضغط حذف مرة ثانية للتأكيد."
            )
            return redirect("dashboard:suppliers_list", store_slug=store.slug)

        supplier.delete()
        return redirect("dashboard:suppliers_list", store_slug=store.slug)

    return render(request, "dashboard/delete_supplier.html", {
        "store": store,
        "supplier": supplier,
    })
# اظهار قيمة الكاش باك بالطلب و تعديلو و تفاصيلو
# dashboard/views.py

import json
@login_required
def cashback_preview(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)

    data = json.loads(request.body)
    total_cashback = Decimal("0")

    for item in data.get("items", []):
        # ⛑️ حماية
        if not item.get("product_id"):
            continue

        price = Decimal(item.get("price") or 0)
        qty = Decimal(item.get("quantity") or 0)

        if qty <= 0 or price <= 0:
            continue

        product = Product.objects.get(id=item["product_id"], store=store)
        buy_price = product.get_avg_buy_price()

        profit = (price - buy_price) * qty
        if profit > 0:
            total_cashback += (
                profit * Decimal(store.cashback_percentage) / Decimal("100")
            )

    return JsonResponse({
        "cashback": float(total_cashback.quantize(Decimal("0.01")))
    })
#جرد المنتجات
from django.db.models import (
    Sum, F, DecimalField, ExpressionWrapper,
    OuterRef, Subquery, Value
)
from django.db.models.functions import Coalesce, Cast




@login_required
def inventory_list(request, store_slug):
    store = _get_store_for_dashboard(request, store_slug)
    if not _can_access_store_permission(request, store, "stock.view"):
        messages.error(request, "لا تملك صلاحية عرض المخزون والجرد.")
        return redirect("dashboard:home", store_slug=store.slug)

    # 🔹 آخر سعر شراء لكل منتج
    last_buy_price_qs = OrderItem.objects.filter(
        product=OuterRef("pk"),
        order__document_kind=1,
        order__status__in=["confirmed", "completed"],
        order__transaction_type="purchase",
    ).exclude(input_data__regex=r'"ownership"\s*:\s*"consignment"').order_by("-order__created_at", "-id").values("price")[:1]

    warehouses = store.warehouses.all().order_by("name")
    warehouse_id = request.GET.get("warehouse", "")
    if warehouse_id and not warehouse_id.isdigit():
        raise Http404
    selected_warehouse = get_object_or_404(warehouses, pk=warehouse_id) if warehouse_id else None

    base_qs = Product.objects.filter(store=store)

    # 🔍 البحث
    q = (request.GET.get("q") or "").strip()
    if q:
        base_qs = base_qs.filter(name__icontains=q)

    barcode = (request.GET.get("barcode") or "").strip()
    if barcode:
        base_qs = base_qs.filter(barcodes__value__icontains=barcode).distinct()

    # 📂 الفئات
    category_id = request.GET.get("category")
    if category_id and category_id.isdigit():
        base_qs = base_qs.filter(category_id=category_id)

    sub_category_id = request.GET.get("category2")
    if sub_category_id and sub_category_id.isdigit():
        base_qs = base_qs.filter(category2_id=sub_category_id)

    qty_filter = (request.GET.get("qty_filter") or "").strip()

    products_qs = with_storefront_stock(
        base_qs, store, [selected_warehouse.pk] if selected_warehouse else [], active_only=False
    ).annotate(
        remaining_qty=F("real_stock_calc"),
        last_buy_price=Coalesce(Subquery(last_buy_price_qs,
            output_field=DecimalField(max_digits=10, decimal_places=2)), "buy_price",
            Value(0, output_field=DecimalField(max_digits=10, decimal_places=2))),
    ).annotate(stock_value=ExpressionWrapper(
        F("remaining_qty") * F("last_buy_price"),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )).order_by("name", "id")

    if qty_filter == "gt0":
        products_qs = products_qs.filter(remaining_qty__gt=0)
    elif qty_filter == "eq0":
        products_qs = products_qs.filter(remaining_qty=0)
    elif qty_filter == "lt0":
        products_qs = products_qs.filter(remaining_qty__lt=0)

    # تصدير الجرد إلى CSV (يفتح في Excel)
    from orders.consignment import stock_snapshot
    devices = [value for value in stock_snapshot(store) if value['available']
        and (selected_warehouse is None or value['warehouse_id'] == selected_warehouse.pk)]
    consignments = [value for value in devices if value['ownership'] == 'consignment']
    products_qs = list(products_qs)
    for product in products_qs:
        product.consignment_quantity = sum(Decimal(str(value.get('remaining', 1))) for value in consignments if value['product_id'] == product.pk)
        product.owned_quantity = product.remaining_qty - product.consignment_quantity
        product.stock_value = product.owned_quantity * product.last_buy_price

    if (request.GET.get("export") or "").lower() == "excel":
        rows = [
            ["اسم المنتج", "الكمية المتبقية", "آخر سعر شراء", "قيمة المخزون"],
        ]
        for p in products_qs:
            rows.append([
                p.name,
                str(p.remaining_qty),
                f"{p.last_buy_price:.2f}",
                f"{p.stock_value:.2f}",
            ])

        # Build a minimal XLSX to avoid Excel warning dialogs
        def cell_ref(col_idx, row_idx):
            col = ""
            x = col_idx
            while x:
                x, rem = divmod(x - 1, 26)
                col = chr(65 + rem) + col
            return f"{col}{row_idx}"

        sheet_rows = []
        for r_idx, row in enumerate(rows, start=1):
            cells = []
            for c_idx, val in enumerate(row, start=1):
                ref = cell_ref(c_idx, r_idx)
                escaped = html.escape(str(val))
                cells.append(
                    f'<c r="{ref}" t="inlineStr"><is><t>{escaped}</t></is></c>'
                )
            sheet_rows.append(f'<row r="{r_idx}">' + "".join(cells) + "</row>")

        sheet_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            + "".join(sheet_rows) +
            "</sheetData></worksheet>"
        )

        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Inventory" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>"
        )

        rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>"
        )

        workbook_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            "</Relationships>"
        )

        content_types_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>"
        )

        output = BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types_xml)
            zf.writestr("_rels/.rels", rels_xml)
            zf.writestr("xl/workbook.xml", workbook_xml)
            zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml)
            zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="inventory_{store.slug}.xlsx"'
        return response

    categories = Category.objects.filter(store=store).order_by(display_order(), "id")

    # 💰 إجمالي قيمة المخزون
    total_inventory_value = sum(product.stock_value for product in products_qs)

    # Pagination
    paginator = Paginator(products_qs, 10)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    query_params = request.GET.copy()
    if "page" in query_params:
        del query_params["page"]

    context = {
        "store": store,
        "consignment_devices": consignments,
        "inventory_warehouses": warehouses,
        "selected_inventory_warehouse": selected_warehouse,
        "page_obj": page_obj,
        "categories": categories,
        "q": q,
        "barcode": barcode,
        "current_qty_filter": qty_filter,
        "current_category": int(category_id) if category_id and category_id.isdigit() else None,
        "current_sub_category": int(sub_category_id) if sub_category_id and sub_category_id.isdigit() else None,
        "total_inventory_value": total_inventory_value,
        "querystring": query_params.urlencode(),
    }

    return render(request, "dashboard/inventory_list.html", context)

