"""Pure currency conversion calculations shared by the store conversion flow.

These helpers do not write to the database. Callers must validate the entire
conversion and persist all affected records in one transaction.
"""
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP
import json
import time


class CurrencyConversionError(ValueError):
    pass


def number(value, description):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise CurrencyConversionError(f"{description} غير صالح.")
    if not result.is_finite():
        raise CurrencyConversionError(f"{description} غير صالح.")
    return result


def quote(value):
    result = number(value, "سعر الصرف")
    if result <= 0:
        raise CurrencyConversionError("سعر الصرف يجب أن يكون أكبر من صفر.")
    return result


def convert(amount, source, target, rate):
    if source not in ("SYP", "USD") or target not in ("SYP", "USD"):
        raise CurrencyConversionError("العملة غير صالحة.")
    amount = number(amount, "المبلغ")
    rate = quote(rate)
    if source == target:
        return amount
    try:
        result = amount / rate if source == "SYP" else amount * rate
    except DecimalException as exc:
        raise CurrencyConversionError("نتيجة التحويل غير صالحة.") from exc
    if not result.is_finite():
        raise CurrencyConversionError("نتيجة التحويل غير صالحة.")
    return result


def document_rate(saved_rate, confirmed_rate, use_saved_rates):
    confirmed = quote(confirmed_rate)
    if use_saved_rates:
        try:
            return quote(saved_rate)
        except CurrencyConversionError:
            pass
    return confirmed


def payroll_asset_rate(historical_rate, current_rate, selected_rate, use_saved_rates):
    """Use the current stored quote for legacy rows even in saved-rate mode."""
    if historical_rate is None:
        return quote(current_rate)
    # Validate evidence even when the caller selected a different conversion rate.
    historical = quote(historical_rate)
    return historical if use_saved_rates else quote(selected_rate)


def payroll_asset_payment(data):
    if data is None or data == "":
        return None
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (ValueError, TypeError) as exc:
            raise CurrencyConversionError("بيانات دفعة الأصل أو الراتب غير صالحة.") from exc
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("currency") not in ("SYP", "USD"):
        raise CurrencyConversionError("بيانات دفعة الأصل أو الراتب غير صالحة.")
    return {"version": 1, "currency": data["currency"],
            "amount": str(number(data.get("amount"), "مبلغ الدفعة")),
            "exchange_rate": str(quote(data.get("exchange_rate")))}


def capture_payroll_asset_payment(store, amount):
    return payroll_asset_payment({"version": 1, "currency": store.pricing_currency,
                                 "amount": str(amount), "exchange_rate": str(store.exchange_rate)})


def payroll_asset_values(obj, fields, source, target, current_rate, selected_rate,
                        use_saved_rates, policy, *, has_payment=False):
    rate = payroll_asset_rate(obj.historical_exchange_rate, current_rate, selected_rate, use_saved_rates)
    previous = {field: number(getattr(obj, field), field) for field in fields}
    values = {field: convert(amount, source, target, rate) for field, amount in previous.items()}
    values["historical_exchange_rate"] = obj.historical_exchange_rate
    if hasattr(obj, "payment_data"):
        if not has_payment:
            values["payment_data"] = None
        else:
            total = (previous["value"] if "value" in previous else
                     previous["salary"] + previous["extra_amount"] - previous["discount_amount"] +
                     previous["advance_amount"] - previous["advance_installment_deduction"])
            original_rate = quote(obj.historical_exchange_rate if obj.historical_exchange_rate is not None else current_rate)
            payment = payroll_asset_payment(obj.payment_data) or {
                "version": 1, "currency": source, "amount": str(total), "exchange_rate": str(original_rate)}
            if policy == "revalue":
                payment["amount"] = str(total if payment["currency"] == source else convert(total, source, target, rate))
                payment["exchange_rate"] = str(rate)
            elif policy not in ("preserve", "requireReview"):
                raise CurrencyConversionError("سياسة الدفعات غير صالحة.")
            values["payment_data"] = payment
    return values


def payment_amounts(*, base_amount, native_amount, payment_currency,
                    source, target, chosen_rate, saved_payment_rate, policy):
    """Return the actual payment and its value in the new base currency."""
    if source == target or {source, target} != {"SYP", "USD"}:
        raise CurrencyConversionError("اتجاه التحويل غير صالح.")
    if payment_currency not in (source, target):
        raise CurrencyConversionError("عملة الدفع غير صالحة.")
    if policy not in ("preserve", "revalue"):
        raise CurrencyConversionError("سياسة الدفعات غير صالحة.")
    base = number(base_amount, "مبلغ الدفعة")
    native = number(native_amount, "المبلغ الفعلي")
    selected = quote(chosen_rate)
    if base == 0:
        return Decimal(0), Decimal(0)
    if policy == "preserve":
        if native == 0:
            if payment_currency == source:
                native = base
            else:
                try:
                    original_rate = quote(saved_payment_rate)
                except CurrencyConversionError:
                    raise CurrencyConversionError(
                        "الدفعة بالعملة الثانية تحتاج مبلغاً فعلياً أو سعر صرف محفوظاً صالحاً.")
                native = convert(base, source, target, original_rate)
        if payment_currency == target:
            return native, native
        try:
            payment_rate = quote(saved_payment_rate)
        except CurrencyConversionError:
            payment_rate = selected
        return native, convert(native, source, target, payment_rate)
    native = base if payment_currency == source else convert(base, source, target, selected)
    return native, native if payment_currency == target else convert(native, source, target, selected)


def input_data(raw):
    if not raw:
        return {"version": 1, "values": {}}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise CurrencyConversionError("بيانات إدخال المستند غير صالحة.") from exc
    if (not isinstance(data, dict) or data.get("version") != 1 or
            data.get("currency") not in ("SYP", "USD") or
            not isinstance(data.get("values"), dict)):
        raise CurrencyConversionError("بيانات إدخال المستند غير صالحة.")
    return data


def encoded_source(raw, currency, amounts):
    data = input_data(raw)
    values = dict(data["values"])
    for key, amount in amounts.items():
        value = number(amount, "مبلغ الإدخال")
        if data.get("currency") != currency or key not in values or number(values[key], "مبلغ الإدخال") != value:
            values[key] = str(value)
    data.update(version=1, currency=currency, values=values)
    return json.dumps(data)


def product_values(product, source, target, rate):
    fields = ("price", "price2", "price3", "unit2_price", "buy_price")
    previous = {field: number(getattr(product, field), "سعر المادة") for field in fields}
    return {**{field: convert(value, source, target, rate)
               for field, value in previous.items()},
            "input_data": encoded_source(product.input_data, source, previous)}


def item_values(item, order, source, target, rate, product=None):
    data = input_data(item.input_data)
    if data.get("consignment") is not None and not isinstance(data["consignment"], dict):
        raise CurrencyConversionError("بيانات تكلفة الأمانة غير صالحة.")
    if data.get("sale_cost_approval") is not None and not isinstance(data["sale_cost_approval"], dict):
        raise CurrencyConversionError("بيانات اعتماد تكلفة البيع غير صالحة.")
    values = data["values"]
    currency = order.payment_currency or source
    if "consumer_price" in values and data.get("currency") != currency:
        raise CurrencyConversionError("بند المستند يتطلب مراجعة عملة سعر المستهلك.")
    factor = 1
    if (product is not None and product.unit2 and
            item.item_note == product.unit2 and product.unit2_pieces > 0):
        factor = product.unit2_pieces
    factor = number(factor, "معامل الوحدة")
    if factor <= 0:
        raise CurrencyConversionError("معامل وحدة المستند غير صالح.")
    old_price = number(item.price, "سعر بند المستند")
    quantity = number(item.quantity, "كمية بند المستند")
    unit_price = old_price * factor
    total = old_price * quantity
    if currency != source:
        unit_price = convert(unit_price, source, target, rate)
        total = convert(total, source, target, rate)
    source_data = json.loads(encoded_source(item.input_data, currency, {
        "price": unit_price, "quantity": quantity / factor, "total": total,
    }))
    consignment = source_data.get("consignment")
    if isinstance(consignment, dict) and consignment.get("owned_unit_cost") is not None:
        consignment["owned_unit_cost"] = str(convert(consignment["owned_unit_cost"], source, target, rate))
    approval = source_data.get("sale_cost_approval")
    if (isinstance(approval, dict) and approval.get("currency") == source and
            item.buy_price is not None and approval.get("unit_cost") is not None and
            number(approval["unit_cost"], "تكلفة الاعتماد") == number(item.buy_price, "تكلفة البند")):
        approval["currency"] = target
        approval["unit_cost"] = str(convert(item.buy_price, source, target, rate))
    return {"price": convert(old_price, source, target, rate),
            "buy_price": None if item.buy_price is None else convert(item.buy_price, source, target, rate),
            "input_data": json.dumps(source_data)}


def order_values(order, source, target, confirmed_rate, use_saved_rates, policy):
    """Prepare order fields; persist only with all other affected rows atomically."""
    if order.base_currency and order.base_currency != source:
        raise CurrencyConversionError("عملة المستند لا تطابق عملة المتجر قبل التحويل.")
    data = input_data(order.input_data)
    values = dict(data["values"])
    secondary = number(values.get("secondary_payment", 0), "الدفعة الثانية")
    if secondary < 0:
        raise CurrencyConversionError("الدفعة الثانية غير صالحة.")
    currency = order.payment_currency or source
    selected = document_rate(order.exchange_rate, confirmed_rate, use_saved_rates)
    original_payment_rate = values.get("payment_exchange_rate", order.exchange_rate)
    if secondary > 0 and "payment_exchange_rate" not in values:
        raise CurrencyConversionError("دفعة بعملتين دون سعر التصريف المرتبط؛ يلزم مراجعتها قبل التحويل.")
    if secondary > 0:
        quote(original_payment_rate)
    old_primary_precision = values.get("total_decimal_places")
    old_alternate_precision = values.get("alt_decimal_places")
    amount = number(order.amount, "مبلغ المستند")
    discount = number(order.discount, "الحسم")
    shipping = number(order.shipping_cost, "أجور الشحن")
    paid = number(order.payment, "الدفعة")
    native_payment, base_payment = payment_amounts(
        base_amount=paid,
        native_amount=order.amount_payment_currency or values.get("payment", 0),
        payment_currency=currency,
        source=source, target=target, chosen_rate=selected,
        saved_payment_rate=original_payment_rate, policy=policy)

    def input_value(value):
        return value if currency == source else convert(value, source, target, selected)

    def native_factor(native_currency):
        if policy != "revalue" or native_currency != target:
            return Decimal(1)
        try:
            saved = quote(original_payment_rate)
        except CurrencyConversionError:
            return Decimal(1)
        return convert(1, source, target, selected) / convert(1, source, target, saved)

    for key in ("payment_input", "settlement_syp", "settlement_usd"):
        if key in values:
            key_currency = "SYP" if key == "settlement_syp" else "USD" if key == "settlement_usd" else currency
            values[key] = str(number(values[key], "مبلغ التسوية") * native_factor(key_currency))
    if secondary > 0:
        other_currency = "SYP" if currency == "USD" else "USD"
        values["secondary_payment"] = str(secondary * native_factor(other_currency))

    values.update({"subtotal": str(input_value(amount)),
                   "discount": str(input_value(discount)),
                   "total": str(input_value(amount - discount)),
                   "shipping": str(input_value(shipping)),
                   "payment": str(native_payment),
                   "payment_exchange_rate": str(
                       document_rate(original_payment_rate, selected, policy == "preserve"))})
    if secondary == 0:
        values["payment_input"] = str(native_payment)
    if values.get("discount_is_percent") != "1":
        values["discount_input"] = str(input_value(discount))
    if old_primary_precision is not None:
        values["alt_decimal_places"] = old_primary_precision
    else:
        values.pop("alt_decimal_places", None)
    if old_primary_precision is not None and old_alternate_precision is not None:
        values["total_decimal_places"] = old_alternate_precision
    else:
        values.pop("total_decimal_places", None)
    data.update(version=1, currency=currency, values=values)
    return {"amount": convert(amount, source, target, selected),
            "discount": convert(discount, source, target, selected),
            "shipping_cost": convert(shipping, source, target, selected),
            "payment": base_payment, "amount_payment_currency": native_payment,
            "base_currency": target, "payment_currency": currency, "exchange_rate": selected,
            "subtotal_alt": amount, "discount_alt": discount,
            "total_alt": amount - discount, "input_data": json.dumps(data)}


def expense_values(expense, source, target, confirmed_rate, use_saved_rates, policy):
    data = input_data(expense.input_data)
    values = data["values"]
    currency = expense.payment_currency or source
    selected = document_rate(expense.exchange_rate, confirmed_rate, use_saved_rates)
    saved_payment_rate = values.get("payment_exchange_rate", expense.exchange_rate)
    native, base = payment_amounts(
        base_amount=expense.amount,
        native_amount=expense.amount_payment_currency or values.get("amount", 0),
        payment_currency=currency,
        source=source, target=target, chosen_rate=selected,
        saved_payment_rate=saved_payment_rate, policy=policy)
    payment_rate = document_rate(saved_payment_rate, selected, policy == "preserve")
    return {"amount": base, "exchange_rate": selected,
            "payment_currency": currency, "amount_payment_currency": native,
            "input_data": encoded_source(expense.input_data, currency,
                                         {"amount": native, "payment_exchange_rate": payment_rate})}


def prepare_store_conversion(store_id, target, rate, use_saved_rates, policy):
    """Lock and calculate a conversion without writing any financial data.

    Must be called inside a transaction, and the returned plan must remain in
    that transaction. Unsupported records cause the entire plan to be rejected.
    """
    from django.db import connection
    from accounts.models import Customer, Supplier
    from dashboard.models import Expense, FixedAsset
    from employees.models import Employee, SalaryPayment
    from orders.models import Order, OrderItem
    from products.models import Product
    from stores.models import InventoryAdjustment, StockMovement, Store

    if not connection.in_atomic_block:
        raise CurrencyConversionError("يلزم تحضير التحويل داخل معاملة واحدة.")
    store = Store.objects.select_for_update().get(pk=store_id)
    source = store.pricing_currency
    if source == target or {source, target} != {"SYP", "USD"}:
        raise CurrencyConversionError("اتجاه التحويل غير صالح.")
    quote(rate)
    if policy not in ("preserve", "revalue") or not isinstance(use_saved_rates, bool):
        raise CurrencyConversionError("خيارات التحويل غير صالحة.")

    plan = []
    for model, fields in ((FixedAsset, ("value",)), (Employee, ("salary",)),
                          (SalaryPayment, ("salary", "extra_amount", "discount_amount", "advance_amount", "advance_installment_deduction"))):
        for obj in model.objects.select_for_update().filter(store=store).order_by("pk"):
            has_payment = (not obj.existed_before_program if isinstance(obj, FixedAsset) else
                           obj.is_received if isinstance(obj, SalaryPayment) else False)
            plan.append((obj, payroll_asset_values(obj, fields, source, target, store.exchange_rate,
                                                  rate, use_saved_rates, policy, has_payment=has_payment)))
    for product in Product.objects.select_for_update().filter(store=store).order_by("pk"):
        plan.append((product, product_values(product, source, target, rate)))
    orders = list(Order.objects.select_for_update().filter(store=store).order_by("pk"))
    items_by_order = {}
    for item in (OrderItem.objects.select_for_update(of=("self",))
                 .filter(order__store=store).select_related("product").order_by("pk")):
        items_by_order.setdefault(item.order_id, []).append(item)
    for order in orders:
        fields = order_values(order, source, target, rate, use_saved_rates, policy)
        plan.append((order, fields))
        for item in items_by_order.get(order.pk, []):
            plan.append((item, item_values(item, order, source, target,
                                           fields["exchange_rate"], item.product)))
    for expense in Expense.objects.select_for_update().filter(store=store).order_by("pk"):
        plan.append((expense, expense_values(expense, source, target, rate, use_saved_rates, policy)))
    for model in (Customer, Supplier):
        for party in model.objects.select_for_update().filter(store=store).order_by("pk"):
            plan.append((party, {field: convert(getattr(party, field), source, target, rate)
                                 for field in ("balance", "opening_balance")}))
    for adjustment in InventoryAdjustment.objects.select_for_update().filter(store=store).order_by("pk"):
        plan.append((adjustment, {field: convert(getattr(adjustment, field), source, target, rate)
                                 for field in ("unit_cost", "difference_value")}))
    for movement in StockMovement.objects.select_for_update().filter(store=store).order_by("pk"):
        plan.append((movement, {"unit_cost": convert(movement.unit_cost, source, target, rate)}))
    return store, plan


def execute_store_conversion(store_id, expected_currency, target, rate, use_saved_rates, policy):
    """Apply a validated store conversion and its evidence in one transaction.

    Native payroll and asset payments retain their independent currency evidence.
    """
    from django.core.exceptions import ValidationError
    from django.db import models, transaction
    from stores.models import StoreCurrencyConversionAudit

    confirmed = quote(rate)
    if confirmed > Decimal("9999999999.99") or confirmed != confirmed.quantize(Decimal("0.01")):
        raise CurrencyConversionError("سعر الصرف لا يتوافق مع دقة المتجر أو حدوده.")
    with transaction.atomic():
        store, plan = prepare_store_conversion(store_id, target, confirmed, use_saved_rates, policy)
        if store.pricing_currency != expected_currency:
            raise CurrencyConversionError("تغيرت عملة المتجر أثناء المراجعة؛ أعد المحاولة.")
        evidence = [{"model": "stores.store", "id": store.pk, "record_conversion_version": 2,
                     "values": {"pricing_currency": store.pricing_currency,
                                "exchange_rate": store.exchange_rate,
                                "currency_decimal_places": store.currency_decimal_places,
                                "currency_alt_decimal_places": store.currency_alt_decimal_places}}]
        normalized = []
        for obj, values in plan:
            evidence.append({"model": obj._meta.label_lower, "id": obj.pk,
                             "values": {key: getattr(obj, key) for key in values}})
            clean_values = {}
            for key, value in values.items():
                field = obj._meta.get_field(key)
                try:
                    if value is not None and isinstance(field, models.DecimalField):
                        exact = number(value, "قيمة التحويل")
                        value = exact.quantize(
                            Decimal(1).scaleb(-field.decimal_places), rounding=ROUND_HALF_UP)
                        if exact != 0 and value == 0:
                            raise CurrencyConversionError("المبلغ المحول أصغر من دقة الحفظ؛ لم تُحفظ العملية.")
                        if field.decimal_places < 6 and value != exact:
                            raise CurrencyConversionError(
                                f"دقة {obj._meta.verbose_name} رقم {obj.pk} لا تكفي لحفظ المبلغ المحوّل دون فقدان.")
                    clean_values[key] = field.clean(value, obj)
                except CurrencyConversionError:
                    raise
                except (ValidationError, DecimalException, ValueError, TypeError) as exc:
                    raise CurrencyConversionError(
                        f"قيمة محوّلة خارج حدود {obj._meta.verbose_name} رقم {obj.pk}.") from exc
            normalized.append((obj, clean_values))
        audit = StoreCurrencyConversionAudit.objects.create(
            store=store, from_currency=store.pricing_currency, to_currency=target,
            confirmed_rate=confirmed, use_saved_rates=use_saved_rates,
            payment_policy=policy, previous_values=evidence)
        now = int(time.time() // 60)
        for obj, values in normalized:
            field_names = {field.name for field in obj._meta.concrete_fields}
            for key in ("update_time", "mobile_update_time"):
                if key in field_names:
                    values[key] = max(now, getattr(obj, key) or 0)
            obj.__class__.objects.filter(pk=obj.pk).update(**values)
        if store.currency_alt_decimal_places is not None:
            store.currency_decimal_places, store.currency_alt_decimal_places = (
                store.currency_alt_decimal_places, store.currency_decimal_places)
        store.pricing_currency = target
        store.exchange_rate = confirmed
        store.save(update_fields=["pricing_currency", "exchange_rate", "currency_decimal_places", "currency_alt_decimal_places"])
        return audit.pk
