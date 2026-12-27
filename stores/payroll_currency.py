"""Capture payment currency at local creation/payment, never during a sync pull."""


def stamp_payroll_asset_currency(instance, kwargs, kind):
    if getattr(instance, "_currency_from_sync", False):
        return
    from dashboard.currency_conversion import capture_payroll_asset_payment, number, quote

    fields = {"asset": ("value",), "employee": ("salary",),
              "salary": ("salary", "extra_amount", "discount_amount", "advance_amount",
                         "advance_installment_deduction")}[kind]
    flag = "existed_before_program" if kind == "asset" else "is_received" if kind == "salary" else None
    tracked = fields + ((flag,) if flag else ())
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and not set(update_fields).intersection(tracked):
        return
    previous = None if instance._state.adding else instance.__class__.objects.filter(pk=instance.pk).values(*tracked).first()
    effective = {name: getattr(instance, name) if update_fields is None or name in update_fields or previous is None
                 else previous[name] for name in tracked}
    for name in fields:
        effective[name] = number(effective[name], name)
    changed = previous is None or any(previous[name] != effective[name] for name in tracked)
    if not changed:
        return
    rate = quote(instance.store.exchange_rate)
    active = not effective[flag] if kind == "asset" else effective[flag] if kind == "salary" else False
    assigned = {"historical_exchange_rate"}
    if previous is not None or instance.historical_exchange_rate is None:
        instance.historical_exchange_rate = rate
    if kind != "employee":
        if active:
            total = effective['value'] if kind == 'asset' else (effective['salary'] + effective['extra_amount'] -
                effective['discount_amount'] + effective['advance_amount'] - effective['advance_installment_deduction'])
            if previous is not None or instance.payment_data is None:
                instance.payment_data = capture_payroll_asset_payment(instance.store, total)
                instance.payment_data['exchange_rate'] = str(quote(instance.historical_exchange_rate))
        else:
            instance.payment_data = None
        assigned.add("payment_data")
    if update_fields is not None:
        kwargs["update_fields"] = set(update_fields) | assigned
