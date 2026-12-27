from django.db import models
from django.contrib.auth.models import User
from django.db import transaction
from decimal import Decimal, ROUND_HALF_UP

from stores.models import Store, StorePaymentMethod, Warehouse
from accounts.models import Customer, StoreUser
from django.utils import timezone
import time


STATUS_CHOICES = [
    ("pending", "قيد الانتظار"),
    ("confirmed", "تم التأكيد"),
]

TRANSACTION_TYPES = [
    ("sale", "بيع"),
    ("purchase", "شراء"),
    ("sale_return", "مرتجع بيع"),
    ("purchase_return", "مرتجع شراء"),
]

PAYMENT_TYPES = [
    ("full", "تحويل كامل"),
    ("partial", "دفعة مسبقة + باقي عند التسليم"),
    ("cod", "الدفع عند الاستلام"),
]



def _touch_update_time(instance, kwargs):
    if getattr(instance, "_skip_update_time_touch", False):
        return
    if hasattr(instance, "access_id") and getattr(instance, "access_id", None) in (None, 0, ""):
        return
    instance.update_time = int(time.time() // 60)
    update_fields = kwargs.get("update_fields")
    if update_fields:
        update_fields = set(update_fields)
        update_fields.add("update_time")
        kwargs["update_fields"] = update_fields


def _touch_mobile_update_time(instance, kwargs):
    if getattr(instance, "_skip_mobile_update_time_touch", False):
        return
    instance.mobile_update_time = int(time.time() // 60)
    update_fields = kwargs.get("update_fields")
    if update_fields:
        update_fields = set(update_fields)
        update_fields.add("mobile_update_time")
        kwargs["update_fields"] = update_fields


class Order(models.Model):
    storefront_checkout_token = models.UUIDField(null=True, blank=True, unique=True, editable=False)
    @property
    def input_discount(self):
        from mobile_sync.input_money import source_values
        return source_values(self).get("discount", self.discount)

    @property
    def input_payment(self):
        from mobile_sync.input_money import source_values
        return source_values(self).get("payment", self.payment)

    @property
    def input_total(self):
        from mobile_sync.input_money import source_values
        return source_values(self).get("subtotal", self.items_total)

    @property
    def input_currency_label(self):
        import json
        currency = json.loads(self.input_data)['currency'] if self.input_data else (self.base_currency or self.store.pricing_currency)
        return '$' if currency == 'USD' else 'ل.س'

    @property
    def input_net(self):
        from mobile_sync.input_money import source_values
        return source_values(self).get('total', self.net_total)

    @property
    def input_remaining(self):
        return Decimal(str(self.input_net)) - Decimal(str(self.input_payment))

    input_data = models.TextField(blank=True, null=True)
    mobile_uploaded_digest = models.CharField(max_length=64, blank=True, default="")
    base_currency = models.CharField(max_length=3, blank=True, null=True)
    payment_currency = models.CharField(max_length=3, blank=True, null=True)
    exchange_rate = models.FloatField(blank=True, null=True)
    amount_payment_currency = models.FloatField(blank=True, null=True)
    subtotal_alt = models.FloatField(blank=True, null=True)
    discount_alt = models.FloatField(blank=True, null=True)
    total_alt = models.FloatField(blank=True, null=True)

    is_seen_by_store = models.BooleanField(default=False)
    update_time = models.BigIntegerField(blank=True, null=True)
    mobile_update_time = models.BigIntegerField(blank=True, null=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_orders",
    )
    created_by_store_user = models.ForeignKey(
        StoreUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_orders_store",
        help_text="رقم المستخدم الداخلي (StoreUser.id) الذي أنشأ الطلب ليتطابق مع الرقم الذي يصل إلى Access.",
    )
    warehouse = models.ForeignKey(
        Warehouse,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders",
    )

    customer = models.ForeignKey(
        Customer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders"
    )

    supplier = models.ForeignKey(
        "accounts.Supplier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders"
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name="orders"
    )
    mobile_sync_client_id = models.CharField(
        max_length=80,
        null=True,
        blank=True,
        help_text="معرف ثابت للتطبيق الذي أنشأ الفاتورة"
    )
    mobile_local_order_id = models.IntegerField(
        null=True,
        blank=True,
        help_text="رقم الفاتورة المحلي داخل التطبيق"
    )
    accounting_invoice_number = models.IntegerField(
        null=True,
        blank=True,
        help_text="رقم الفاتورة في برنامج المحاسبة"
    )

    created_at = models.DateTimeField(default=timezone.now)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="pending"
    )

    transaction_type = models.CharField(
        max_length=20,
        choices=TRANSACTION_TYPES,
        default="sale"
    )

    discount = models.DecimalField(
        max_digits=28,
        decimal_places=12,
        default=0
    )
    shipping_cost = models.DecimalField(
        max_digits=28,
        decimal_places=12,
        default=0,
        verbose_name="أجور الشحن للتكلفة",
    )

    payment = models.DecimalField(
        max_digits=28,
        decimal_places=12,
        default=0
    )

    amount = models.DecimalField(
        max_digits=28,
        decimal_places=12,
        default=0
    )

    note = models.TextField(
        blank=True,
        default=""
    )

    payment_method = models.ForeignKey(
        StorePaymentMethod,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders"
    )

    payment_method_name = models.CharField(
        max_length=120,
        blank=True,
        null=True
    )

    payment_recipient_name = models.CharField(
        max_length=120,
        blank=True,
        null=True
    )

    payment_account_info = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )

    payment_additional_info = models.TextField(
        blank=True,
        null=True
    )

    payment_type = models.CharField(
        max_length=20,
        choices=PAYMENT_TYPES,
        blank=True,
        null=True
    )

    payment_proof_image = models.ImageField(
        upload_to="payments/",
        blank=True,
        null=True
    )

    payment_transaction_id = models.CharField(
        max_length=120,
        blank=True,
        null=True
    )

    shipping_address = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )

    DOCUMENT_KINDS = (
        (1, "Invoice"),
        (2, "Notice"),
    )

    document_kind = models.SmallIntegerField(
        choices=DOCUMENT_KINDS,
        default=1,
        help_text="1 = فاتورة, 2 = إشعار قبض/صرف"
    )

    def __str__(self):
        return f"Order #{self.id} â€“ {self.store.name}"

    def save(self, *args, **kwargs):
        if self.document_kind == 2 and (not Decimal(str(self.discount)).is_finite() or Decimal(str(self.discount)) < 0):
            raise ValueError("Invalid notice discount")
        if (self.document_kind == 1 and self.transaction_type == "purchase" and self.warehouse_id
                and self.warehouse.is_representative and self.warehouse.sales_from_main):
            raise ValueError("لا يمكن إدخال بضاعة لمندوب البيع المباشر بفاتورة شراء.")
        _touch_mobile_update_time(self, kwargs)
        if not getattr(self, "_skip_update_time_touch", False):
            should_touch = False
            # لا نعبّي وقت التعديل عند الإنشاء.
            if self.pk:
                current_inv = getattr(self, "accounting_invoice_number", None)
                # لا نعبّي وقت التعديل إلا للسجلات المربوطة مسبقاً بالمحاسبة.
                if current_inv not in (None, ""):
                    old_inv = (
                        Order.objects.filter(pk=self.pk)
                        .values_list("accounting_invoice_number", flat=True)
                        .first()
                    )
                    if old_inv not in (None, ""):
                        should_touch = True
            if should_touch:
                self.update_time = int(time.time() // 60)
                update_fields = kwargs.get("update_fields")
                if update_fields:
                    update_fields = set(update_fields)
                    update_fields.add("update_time")
                    kwargs["update_fields"] = update_fields
        return super().save(*args, **kwargs)

    @property
    def items_total(self):
        from mobile_sync.input_money import source_base_value
        value = source_base_value(self, "subtotal", sum(item.subtotal for item in self.items.all()))
        if self.input_data:
            return value
        return Decimal(str(value)).quantize(
            Decimal(1).scaleb(-self.store.currency_decimal_places), rounding=ROUND_HALF_UP)

    @property
    def net_total(self):
        return self.items_total - self.discount

    @property
    def remaining(self):
        return self.net_total - self.payment

class OrderItem(models.Model):
    commission_data = models.TextField(blank=True, null=True)
    @property
    def input_price(self):
        from mobile_sync.input_money import source_values
        return source_values(self).get("price", self.price)

    @property
    def input_quantity(self):
        from mobile_sync.input_money import source_values
        return source_values(self).get("quantity", self.quantity)

    @property
    def input_subtotal(self):
        from mobile_sync.input_money import source_values
        return source_values(self).get("total", self.subtotal)

    input_data = models.TextField(blank=True, null=True)
    update_time = models.BigIntegerField(blank=True, null=True)
    mobile_update_time = models.BigIntegerField(blank=True, null=True)
    access_id = models.BigIntegerField(blank=True, null=True)
    warehouse = models.ForeignKey(
        "stores.Warehouse",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
    )
    representative_warehouse = models.ForeignKey("stores.Warehouse", on_delete=models.PROTECT,
        null=True, blank=True, related_name="commission_order_items")
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items"
    )

    # âœ… ط§ظ„ط±ط¨ط· ط§ظ„طµط­ظٹط­ (Lazy Reference)
    product = models.ForeignKey(
        "products.Product",
        on_delete=models.SET_NULL,
        null=True,
        related_name="order_items"
    )

    quantity = models.DecimalField(
        max_digits=28,
        decimal_places=12
    )

    bonus_quantity = models.DecimalField(
        max_digits=28,
        decimal_places=12,
        default=0,
        help_text="كمية البونص المجانية من نفس الصنف",
    )

    price = models.DecimalField(
        max_digits=28,
        decimal_places=12
    )

    direction = models.IntegerField(
        default=-1,
        help_text="ط¨ظٹط¹ = -1 / ط´ط±ط§ط، = +1"
    )

    line_note = models.TextField(blank=True, default="", verbose_name="ملاحظة البند")
    item_note = models.TextField(
        blank=True,
        null=True,
        verbose_name="ظ…ظ„ط§ط­ط¸ط§طھ ط§ظ„ظ…ظ†طھط¬"
    )

    buy_price = models.DecimalField(
        max_digits=28,
        decimal_places=12,
        null=True,
        blank=True,
        help_text="طھظƒظ„ظپط© ط§ظ„ظ‚ط·ط¹ط© ظˆظ‚طھ ط§ظ„ط¨ظٹط¹ / ط³ط¹ط± ط§ظ„ط´ط±ط§ط،"
    )

    @property
    def subtotal(self):
        from mobile_sync.input_money import source_base_value
        return source_base_value(self, "total", self.price * abs(self.quantity))

    @property
    def stock_quantity(self):
        return abs(self.quantity) + abs(self.bonus_quantity or 0)

    @property
    def profit(self):
        if self.direction == 1 or self.buy_price is None:
            return 0
        return self.subtotal - self.buy_price * self.stock_quantity

    def save(self, *args, **kwargs):
        if self.order_id and self.order.transaction_type == "purchase":
            selected = self.warehouse or self.order.warehouse
            if selected and selected.is_representative and selected.sales_from_main:
                raise ValueError("لا يمكن إدخال بضاعة لمندوب البيع المباشر بفاتورة شراء.")
        from products.variants import ensure_stock_product
        ensure_stock_product(self.product if self.product_id else None)
        if not self.pk and self.representative_warehouse_id is None and self.order_id:
            selected = self.warehouse or self.order.warehouse
            if (self.order.transaction_type in ("sale", "sale_return") and selected
                    and selected.is_representative and selected.sales_from_main):
                from stores.models import Warehouse
                main = Warehouse.objects.filter(store_id=self.order.store_id, is_main=True, is_active=True).first()
                if main is None:
                    raise ValueError("Main warehouse unavailable for direct representative sale")
                self.representative_warehouse = selected
                self.warehouse = main
        if self.representative_warehouse_id and self.representative_warehouse.store_id != self.order.store_id:
            raise ValueError("Representative warehouse belongs to another store")
        _touch_update_time(self, kwargs)
        _touch_mobile_update_time(self, kwargs)
        with transaction.atomic():
            result = super().save(*args, **kwargs)
            # Incremental mobile pulls select headers. A central line-only edit
            # must make its parent visible even after the header's minute passed.
            Order.objects.filter(pk=self.order_id).filter(
                models.Q(mobile_update_time__isnull=True)
                | models.Q(mobile_update_time__lt=self.mobile_update_time)
            ).update(mobile_update_time=self.mobile_update_time)
            return result
