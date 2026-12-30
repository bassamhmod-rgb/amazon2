"""SKU families travel in the existing lossless product sync envelope."""
import json
import re


def variant_metadata(raw):
    if not raw:
        return None
    data = json.loads(raw)
    variant = data.get("variant")
    if variant is None:
        return None
    if (not isinstance(variant, dict) or variant.get("version") != 1
            or variant.get("role") not in ("parent", "sku")
            or not isinstance(variant.get("family_id"), str)
            or not re.fullmatch(r"[a-f0-9]{32}", variant["family_id"])):
        raise ValueError("بيانات متغيرات المادة غير صالحة.")
    if variant["role"] == "sku":
        attrs = variant.get("attributes")
        if (not isinstance(attrs, dict) or not 1 <= len(attrs) <= 3
                or any(not isinstance(k, str) or not isinstance(v, str)
                       or not k.strip() or not v.strip() or len(k) > 50 or len(v) > 80
                       for k, v in attrs.items())):
            raise ValueError("صفات المتغير غير صالحة.")
    else:
        options = variant.get("options", {})
        if (not isinstance(options, dict) or len(options) > 3
                or any(not isinstance(k, str) or not k.strip() or len(k) > 50
                       or not isinstance(values, list) or not values or len(values) > 100
                       or any(not isinstance(v, str) or not v.strip() or len(v) > 80
                              for v in values)
                       or len(set(values)) != len(values)
                       for k, values in options.items())):
            raise ValueError("تعريف صفات المادة غير صالح.")
    return variant


def validate_product_variant(*, raw, previous=None, stock=0,
                             allow_negative=False, product=None, store=None):
    data = json.loads(raw) if raw else {}
    if data.get("values", {}).get("imei_tracking") == "1" and stock != 0:
        saved = (product.__class__.objects.filter(pk=product.pk)
                 .values("input_data", "stock").first()) if product and product.pk else None
        old_data = json.loads(saved["input_data"]) if saved and saved["input_data"] else {}
        if (not saved or old_data.get("values", {}).get("imei_tracking") != "1"
                or saved["stock"] != stock):
            raise ValueError("مواد الآيمي بلا كميات افتتاحية؛ أدخل الأجهزة بفاتورة شراء.")
    variant, old = variant_metadata(raw), variant_metadata(previous)
    if (old and old["role"] == "parent" and not variant and "variant" not in data
            and isinstance(data.get("values"), dict) and store is not None and product is not None):
        from .models import Product
        family = old["family_id"]
        candidates = Product.objects.filter(store=store, input_data__contains=family)
        for candidate in candidates.exclude(pk=product.pk).only("input_data"):
            other = variant_metadata(candidate.input_data)
            if other and other["role"] == "sku" and other["family_id"] == family:
                raise ValueError("لا يمكن إلغاء التفعيل لوجود متغيرات محفوظة.")
        return
    if old and (not variant or old["family_id"] != variant["family_id"]
                or old["role"] != variant["role"]
                or (old["role"] == "sku" and old["attributes"] != variant["attributes"])):
        raise ValueError("لا يمكن حذف هوية المتغير المحفوظ أو تغيير صفاته.")
    if not variant:
        return
    if stock != 0 or allow_negative:
        raise ValueError("المتغيرات بلا كميات افتتاحية؛ أدخل البضاعة بفاتورة شراء.")
    if product and not old:
        opening = product.__class__.objects.filter(pk=product.pk).values_list("stock", flat=True).first()
        if opening:
            raise ValueError("لا يمكن تفعيل المتغيرات لمادة لها كمية افتتاحية.")
        # All historical product references are retained. Conversion is limited
        # to unused cards, regardless of current balance or deleted documents.
        for relation in product._meta.related_objects:
            model, field = relation.related_model, relation.field.name
            if model._meta.model_name in ("productbarcode", "productdetails", "productgallery"):
                continue
            if model._default_manager.filter(**{field: product}).exists():
                raise ValueError("أنشئ مادة جديدة للمتغيرات؛ المادة الحالية مرتبطة بحركات سابقة.")
    if store is not None:
        from .models import Product
        candidates = Product.objects.filter(store=store, input_data__contains=variant["family_id"])
        if product is not None:
            candidates = candidates.exclude(pk=product.pk)
        for candidate in candidates.only("input_data"):
            other = variant_metadata(candidate.input_data)
            if not other or other["family_id"] != variant["family_id"]:
                continue
            if (variant["role"] == other["role"] == "parent"
                    or variant["role"] == other["role"] == "sku"
                    and variant["attributes"] == other["attributes"]):
                raise ValueError("هوية المادة أو تركيبة المتغير موجودة مسبقاً.")
    return variant


def ensure_stock_product(product):
    if product is not None and (variant_metadata(product.input_data) or {}).get("role") == "parent":
        raise ValueError("اختر متغيراً محدداً؛ المادة الأساسية لا تحمل مخزوناً.")


def synchronize_family_labels(parent):
    variant = variant_metadata(parent.input_data)
    if not variant or variant["role"] != "parent":
        return
    import time
    from .models import Product
    for child in Product.objects.filter(store_id=parent.store_id,
            input_data__contains=variant["family_id"]).exclude(pk=parent.pk):
        meta = variant_metadata(child.input_data)
        if not meta or meta["role"] != "sku" or meta["family_id"] != variant["family_id"]:
            continue
        label = " / ".join(f"{key}: {value}" for key, value in meta["attributes"].items())
        name = f"{parent.name} — {label}"
        if len(name) > 200:
            raise ValueError("اختصر اسم المادة؛ اسم المتغير لا يتجاوز 200 حرف.")
        changes = {}
        if child.name != name:
            changes["name"] = name
        if not parent.active and child.active:
            changes["active"] = False
        if changes:
            changes["mobile_update_time"] = int(time.time() // 60)
            if child.access_id:
                changes["update_time"] = changes["mobile_update_time"]
            Product.objects.filter(pk=child.pk).update(**changes)
