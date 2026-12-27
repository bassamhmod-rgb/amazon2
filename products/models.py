from django.db import models
import time
from stores.models import Store
from django.db.models import Sum, F, Q
from decimal import Decimal
from orders.models import OrderItem
from django.core.exceptions import ValidationError


def _touch_update_time(instance, kwargs):
    if hasattr(instance, "access_id") and getattr(instance, "access_id", None) in (None, 0, ""):
        return
    instance.update_time = int(time.time() // 60)
    update_fields = kwargs.get("update_fields")
    if update_fields:
        update_fields = set(update_fields)
        update_fields.add("update_time")
        kwargs["update_fields"] = update_fields


def _touch_mobile_update_time(instance, kwargs):
    instance.mobile_update_time = int(time.time() // 60)
    update_fields = kwargs.get("update_fields")
    if update_fields:
        update_fields = set(update_fields)
        update_fields.add("mobile_update_time")
        kwargs["update_fields"] = update_fields


class Category(models.Model):
    show_in_storefront = models.BooleanField(default=True,
        verbose_name="عرض منتجات الفئة بصفحة العرض")
    display_order = models.PositiveIntegerField(default=0, verbose_name="ترتيب العرض")
    update_time = models.BigIntegerField(blank=True, null=True)
    mobile_update_time = models.BigIntegerField(blank=True, null=True)
    access_id = models.BigIntegerField(blank=True, null=True)
    store = models.ForeignKey("stores.Store", on_delete=models.CASCADE, related_name="categories")
    name = models.CharField(max_length=255)
    image = models.ImageField(upload_to="categories/", blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["store", "name"],
                name="unique_category_name_per_store"
            ),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        _touch_update_time(self, kwargs)
        _touch_mobile_update_time(self, kwargs)
        return super().save(*args, **kwargs)




class ProductQuerySet(models.QuerySet):
    def storefront_visible(self):
        from django.db.models.functions import Cast
        from django.db import connections
        if connections[self.db].vendor == "postgresql":
            role = models.Func(Cast("input_data", models.JSONField()),
                models.Value("variant"), models.Value("role"),
                function="jsonb_extract_path_text", output_field=models.CharField())
        else:
            role = models.Func(models.F("input_data"), models.Value("$.variant.role"),
                function="json_extract", output_field=models.CharField())
        return self.annotate(_variant_role=role).filter(
            Q(_variant_role__isnull=True) | ~Q(_variant_role="parent")
        ).filter(active=True, show_in_storefront=True).exclude(
            Q(category__show_in_storefront=False) |
            Q(category2__show_in_storefront=False))


class Product(models.Model):
    objects = ProductQuerySet.as_manager()
    show_in_storefront = models.BooleanField(default=True,
        verbose_name="عرض المنتج بصفحة العرض")

    @property
    def is_storefront_visible(self):
        from .variants import variant_metadata
        if (variant_metadata(self.input_data) or {}).get("role") == "parent":
            return False
        return (self.active and self.show_in_storefront and
                (self.category_id is None or self.category.show_in_storefront) and
                (self.category2_id is None or self.category2.show_in_storefront))

    input_data = models.TextField(blank=True, null=True)
    display_order = models.PositiveIntegerField(default=0, verbose_name="ترتيب العرض")
    update_time = models.BigIntegerField(blank=True, null=True)
    mobile_update_time = models.BigIntegerField(blank=True, null=True)
    access_id = models.BigIntegerField(blank=True, null=True)
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name="products"
    )

    name = models.CharField(max_length=200)
    product_number = models.CharField(max_length=100, blank=True, default="", verbose_name="رقم المادة")
    description = models.TextField(blank=True)

    price = models.DecimalField(max_digits=28, decimal_places=12)
    price2 = models.DecimalField(max_digits=28, decimal_places=12, default=0, blank=True)
    price3 = models.DecimalField(max_digits=28, decimal_places=12, default=0, blank=True)

    unit2 = models.CharField(max_length=100, default="", blank=True)
    unit2_price = models.DecimalField(max_digits=28, decimal_places=12, default=0, blank=True)
    unit2_pieces = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        default=0,
        blank=True,
        help_text="عدد القطع ضمن الوحدة الثانية",
    )
    show_price = models.BooleanField(default=True)
    purchase_from_center_only = models.BooleanField(
        default=False, verbose_name="الشراء من المركز حصراً")

    buy_price = models.DecimalField(
        max_digits=28,
        decimal_places=12,
        default=0,
        help_text="متوسط سعر شراء المنتج"
    )

    stock = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    stock_alert_threshold = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    allow_negative_stock_sale = models.BooleanField(default=False)
    main_image = models.ImageField(upload_to="products/", blank=True, null=True)

    category = models.ForeignKey(
        "products.Category",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products"
    )

    category2 = models.ForeignKey(
        "products.Category",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="secondary_products"
    )

    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["store", "name"],
                name="unique_product_name_per_store"
            ),
        ]

    def __str__(self):
        return self.name

    def _validate_variant(self):
        from .variants import validate_product_variant
        previous = None
        if self.pk:
            previous = Product.objects.filter(pk=self.pk).values_list("input_data", flat=True).first()
        return validate_product_variant(raw=self.input_data, previous=previous,
            stock=self.stock, allow_negative=self.allow_negative_stock_sale,
            product=self if self.pk else None, store=self.store if self.store_id else None)

    def clean(self):
        super().clean()
        try:
            self._validate_variant()
        except ValueError as error:
            raise ValidationError(str(error)) from error

    def delete(self, *args, **kwargs):
        from .variants import variant_metadata
        if variant_metadata(self.input_data):
            from django.db.models.deletion import ProtectedError
            raise ProtectedError("أوقف المتغير أو المادة بدلاً من حذفها.", {self})
        return super().delete(*args, **kwargs)

    def save(self, *args, **kwargs):
        variant = self._validate_variant()
        _touch_update_time(self, kwargs)
        _touch_mobile_update_time(self, kwargs)
        if not variant or variant["role"] != "parent":
            return super().save(*args, **kwargs)
        from django.db import transaction
        from .variants import synchronize_family_labels
        with transaction.atomic():
            result = super().save(*args, **kwargs)
            synchronize_family_labels(self)
            return result

    # ⭐⭐⭐ المخزون الحقيقي = المخزون الابتدائي + الحركات
    @property
    def real_stock(self):
        movements = self.order_items.aggregate(
            total=Sum((F("quantity") + F("bonus_quantity")) * F("direction"))
        )["total"] or 0
        stock_movements = self.stock_movements.aggregate(
            total=Sum("quantity_change")
        )["total"] or 0
        return self.stock + movements + stock_movements

    # ⭐ حساب متوسط سعر الشراء (آمن 100%)
    def get_sale_item_buy_price(self, order, saved_buy_price=None):
        if saved_buy_price is not None:
            saved_buy_price = Decimal(saved_buy_price)
            if saved_buy_price.is_finite() and saved_buy_price > 0:
                return saved_buy_price
        return self.get_avg_buy_price(before_order=order)

    def get_avg_buy_price(self, before_order=None):
        total_qty = Decimal(self.stock or 0)
        total_cost = total_qty * Decimal(self.buy_price or 0)
        purchase_subtotals = {}

        items = (
            OrderItem.objects
            .filter(product=self)
            .select_related("order")
            .order_by("order__created_at", "order_id", "id")
        )
        if before_order is not None:
            items = items.exclude(order_id=before_order.pk).filter(
                Q(order__created_at__lt=before_order.created_at)
                | Q(order__created_at=before_order.created_at, order_id__lt=before_order.pk),
                order__status__in=("confirmed", "completed"),
                order__document_kind=1,
            )

        for item in items:
            from orders.consignment import device, data
            if (device(item.input_data) or data(item.input_data).get('consignment') or {}).get('ownership') == 'consignment':
                continue
            qty = Decimal(item.quantity or 0) + Decimal(item.bonus_quantity or 0)
            batch = data(item.input_data).get('consignment') or {}
            qty -= sum((Decimal(str(entry['quantity'])) for entry in batch.get('allocations', [])
                if entry.get('lot_id') is not None), Decimal(0))
            if qty <= Decimal('0.00000001'):
                continue
            transaction_type = item.order.transaction_type if item.order_id else ""
            is_inbound_cost = transaction_type in ("purchase", "sale_return")
            is_outbound_cost = transaction_type in ("sale", "purchase_return")

            if batch.get('owned_unit_cost') is not None:
                buy_price = Decimal(str(batch['owned_unit_cost']))
            elif item.buy_price is not None:
                buy_price = Decimal(item.buy_price)
            elif is_inbound_cost and item.price is not None:
                buy_price = Decimal(item.price)
            else:
                buy_price = Decimal("0")

            cost = (Decimal(item.price or 0) * Decimal(item.quantity or 0)
                    if transaction_type in ("purchase", "purchase_return") else buy_price * qty)
            full_quantity = Decimal(item.quantity or 0) + Decimal(item.bonus_quantity or 0)
            if transaction_type == 'purchase_return' and full_quantity > qty:
                cost *= qty / full_quantity
            if transaction_type == "purchase":
                if item.order_id not in purchase_subtotals:
                    purchase_subtotals[item.order_id] = item.order.items.aggregate(
                        total=Sum(F("price") * F("quantity"))
                    )["total"] or Decimal("0")
                subtotal = purchase_subtotals[item.order_id]
                landed_total = max(
                    Decimal("0"),
                    subtotal - Decimal(item.order.discount or 0)
                    + Decimal(item.order.shipping_cost or 0),
                )
                cost = cost * landed_total / subtotal if subtotal > 0 else Decimal("0")

            if is_inbound_cost:
                total_qty += qty
                total_cost += cost
            elif is_outbound_cost:
                if item.buy_price is None or (before_order is not None and item.buy_price <= 0):
                    current_avg = (total_cost / total_qty) if total_qty > 0 else Decimal("0")
                    cost = current_avg * qty
                total_qty -= qty
                total_cost -= cost

            if total_qty <= 0:
                total_qty = Decimal("0")
                total_cost = Decimal("0")

        if total_qty > 0:
            return total_cost / total_qty

        return Decimal("0") if before_order is not None else self.buy_price or Decimal("0")

class ProductDetails(models.Model):
    update_time = models.BigIntegerField(blank=True, null=True)
    access_id = models.BigIntegerField(blank=True, null=True)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="details")
    title = models.CharField(max_length=200)
    value = models.CharField(max_length=200)
    order = models.IntegerField(default=0)

    def __str__(self):
        return f"{self.product.name} - {self.title}"

class ProductGallery(models.Model):
    update_time = models.BigIntegerField(blank=True, null=True)
    access_id = models.BigIntegerField(blank=True, null=True)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="gallery")
    image = models.ImageField(upload_to="product_gallery/")

    def __str__(self):
        return f"Image for {self.product.name}"


class ProductBarcode(models.Model):
    update_time = models.BigIntegerField(blank=True, null=True)
    mobile_update_time = models.BigIntegerField(blank=True, null=True)
    access_id = models.BigIntegerField(blank=True, null=True)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="barcodes")
    value = models.CharField(max_length=120)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "value"],
                name="unique_product_barcode_value"
            ),
        ]

    def __str__(self):
        return f"{self.product.name} - {self.value}"

    def save(self, *args, **kwargs):
        _touch_update_time(self, kwargs)
        _touch_mobile_update_time(self, kwargs)
        return super().save(*args, **kwargs)
