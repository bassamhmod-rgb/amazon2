"""Serial ownership facts and replayable consignment accounting.

Facts live in invoice input_data so the existing invoice identity, transport and
transaction boundary apply to devices too. Ordinary invoices have no device key.
"""
import json
from decimal import Decimal
from .device_units import units, expand

KEY = 'device'
LEDGER = 'device_ledger'


class ConsignmentConflict(ValueError):
    def __init__(self, message, conflict=None):
        super().__init__(message)
        self.conflict = conflict


def data(raw):
    return json.loads(raw) if raw else {}


def device(raw):
    value = data(raw).get(KEY)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ConsignmentConflict('Invalid device metadata')
    imei = value.get('imei')
    if not isinstance(imei, str) or not imei.isdigit() or len(imei) != 15:
        raise ConsignmentConflict('IMEI must contain 15 digits')
    if value.get('ownership') not in ('owned', 'consignment'):
        raise ConsignmentConflict('Invalid device ownership')
    units(value)
    return value


def native_cost(line, order):
    money = data(line.input_data)
    currency = money.get('currency', order.base_currency)
    total = money.get('values', {}).get('total')
    if total is not None:
        return Decimal(total) / abs(line.quantity), currency
    cost = line.price
    if currency != order.base_currency:
        rate = Decimal(str(order.exchange_rate or 1))
        cost = cost * rate if order.base_currency == 'USD' else cost / rate
    return cost, currency


def replay(orders):
    """Return stock and per-invoice ledger effects; reject double consumption.

    Caller must hold the store lock. Replay makes retries and replacements
    idempotent and prevents editing/deleting a receipt underneath a sold device.
    """
    stock, receipts, effects, untracked = {}, {}, {}, {}
    for order in orders:
        if order.document_kind != 1 or order.status not in ('confirmed', 'completed'):
            continue
        lines = list(order.items.all())
        for line in (item for original in lines for item in expand(original)):
            fact = device(line.input_data)
            if fact is None:
                product_id = line.product_id
                if product_id not in untracked:
                    untracked[product_id] = Decimal(str(getattr(getattr(line, 'product', None), 'stock', 0) or 0))
                quantity = abs(line.quantity) + abs(line.bonus_quantity or 0)
                sign = 1 if order.transaction_type in ('purchase', 'sale_return') else -1
                if sign < 0 and untracked[product_id] < quantity and any(
                        unit['product_id'] == product_id and unit['available'] for unit in stock.values()):
                    raise ConsignmentConflict('Scan the device IMEI instead of selling tracked stock anonymously')
                untracked[product_id] += quantity * sign
                continue
            if abs(line.quantity) != 1 or line.bonus_quantity:
                raise ConsignmentConflict('A device line must contain exactly one piece without bonus')
            imei = fact['imei']
            kind = order.transaction_type
            if kind == 'purchase':
                previous = next((u for u in receipts.values()
                    if any(number and number in (u['imei'], u.get('imei2'))
                           for number in (imei, fact.get('imei2')))), None)
                if previous is not None:
                    raise ConsignmentConflict(
                        'IMEI already received: ' + imei
                        + ' — الرقم مسجل في فاتورة شراء رقم '
                        + str(previous['history'][0]['number'])
                        + ' (معرّف ' + str(previous['receipt_id']) + ')'
                        + '، ويتكرر في فاتورة شراء رقم '
                        + str(getattr(order, 'accounting_invoice_number', None) or order.pk)
                        + ' (معرّف ' + str(order.pk) + ').'
                        + ' راجع الفاتورتين وأرقام الأجهزة؛ قد يكون التكرار ضمن الفاتورة نفسها.',
                        conflict={'imei': imei, 'invoices': [
                            {'server_order_id': previous['receipt_id'],
                             'number': previous['history'][0]['number']},
                            {'server_order_id': order.pk,
                             'number': getattr(order, 'accounting_invoice_number', None) or order.pk}]})
                if fact['ownership'] == 'consignment' and not order.supplier_id:
                    raise ConsignmentConflict('Consignment requires a supplier')
                cost, currency = native_cost(line, order)
                source = dict(imei=imei, imei2=fact.get('imei2'), history=[], ownership=fact['ownership'],
                    supplier_server_id=order.supplier_id, product_id=line.product_id,
                    cost=str(cost), currency=currency,
                    base_cost=str(line.price), base_currency=order.base_currency,
                    warehouse_id=line.warehouse_id or order.warehouse_id,
                    receipt_id=order.pk, available=True)
                receipts[imei] = source
                stock[imei] = source.copy()
            else:
                if imei not in stock:
                    raise ConsignmentConflict('Device receipt is unavailable: ' + imei)
                source = stock[imei]
                if line.product_id != source['product_id']:
                    raise ConsignmentConflict('IMEI belongs to another product')
                if fact['ownership'] != source['ownership'] or (fact.get('imei2') and fact['imei2'] != source.get('imei2')):
                    raise ConsignmentConflict('Device ownership does not match receipt')
                if fact.get('cost') is not None and abs(Decimal(str(fact['cost'])) - Decimal(source['cost'])) > Decimal('0.00000001'):
                    raise ConsignmentConflict('A device receipt cost cannot change underneath an existing sale')
                if fact.get('supplier_server_id') is not None and fact['supplier_server_id'] != source['supplier_server_id']:
                    raise ConsignmentConflict('A device receipt supplier cannot change underneath an existing sale')
                if kind in ('sale', 'purchase_return'):
                    if not source['available']:
                        raise ConsignmentConflict('Device already sold or returned: ' + imei)
                    if (line.warehouse_id or order.warehouse_id) != source['warehouse_id']:
                        raise ConsignmentConflict('Device belongs to another warehouse')
                    if kind == 'purchase_return' and order.supplier_id != source['supplier_server_id']:
                        raise ConsignmentConflict('Return supplier does not own this device')
                    source['available'] = False
                    source['last_kind'] = kind
                elif kind == 'sale_return':
                    if source['available'] or source.get('last_kind') != 'sale':
                        raise ConsignmentConflict('Device has no active sale to return: ' + imei)
                    source['available'] = True
                    source['warehouse_id'] = line.warehouse_id or order.warehouse_id
                else:
                    raise ConsignmentConflict('Unsupported device transaction')
            source.setdefault('history', []).append(dict(
                order_id=order.pk, number=getattr(order, 'accounting_invoice_number', None) or order.pk,
                date=order.created_at.isoformat(), kind=kind,
                customer_server_id=getattr(order, 'customer_id', None),
                supplier_server_id=order.supplier_id,
                customer_name=getattr(getattr(order, 'customer', None), 'name', None),
                supplier_name=getattr(getattr(order, 'supplier', None), 'name', None),
                price=str(native_cost(line, order)[0]), currency=native_cost(line, order)[1],
                warehouse_id=line.warehouse_id or order.warehouse_id))
            if source['ownership'] != 'consignment':
                continue
            if order.discount or order.shipping_cost:
                raise ConsignmentConflict('Consignment invoices currently require zero discount and shipping')
            # Purchase / supplier return already affect the ordinary supplier
            # ledger. Offset those; recognize cost on sale / customer return.
            sign = {'purchase': -1, 'purchase_return': 1,
                    'sale': 1, 'sale_return': -1}[kind]
            if kind in ('purchase', 'purchase_return'):
                cost, currency = native_cost(line, order)
                amount = cost * sign
            else:
                amount = Decimal(source['cost']) * sign
                currency = source['currency']
            key = (source['supplier_server_id'], currency)
            ledger = effects.setdefault(order.pk, {})
            ledger[key] = ledger.get(key, Decimal('0')) + amount
    return stock, effects


def ledger_document(order, supplier_id, currency, amount):
    """Virtual notice: no cash, stock movement, or new sync identity."""
    rate = Decimal(str(order.exchange_rate or 1))
    base = amount if currency == order.base_currency else (
        amount / rate if order.base_currency == 'USD' else amount * rate)
    synthetic_id = -(order.pk * 1000000000 + supplier_id * 2 + (currency == 'USD'))
    return dict(id=synthetic_id, transaction_type='purchase', document_kind=2,
        created_at=order.created_at.isoformat(), base_currency=order.base_currency,
        payment_currency=currency, exchange_rate=str(rate), amount=str(base),
        discount='0', payment='0', amount_payment_currency='0',
        accounting_invoice_number=None,
        input_data=json.dumps({'version': 1, 'currency': currency,
            'values': {'subtotal': str(amount), 'discount': '0', 'payment': '0'},
            'device_source_order': order.pk}))


def document_sort_key(document):
    source = data(document.get('input_data')).get('device_source_order')
    return document['created_at'], source if source is not None else document['id'], source is not None


def stock_snapshot(store):
    from .models import Order, OrderItem
    from django.db.models import Q
    if not OrderItem.objects.filter(order__store=store).filter(Q(input_data__contains='"device"') | Q(input_data__contains='"consignment"')).exists():
        return []
    orders = list(Order.objects.filter(store=store).prefetch_related('items__product').order_by('created_at', 'pk'))
    stock, _ = replay(orders)
    from .consignment_batches import replay_store
    batches, _, _ = replay_store(store, orders)
    return list(stock.values()) + batches


def supplier_balances(store):
    """Use the same authoritative ledger in browser reports and POS sync."""
    from .models import Order
    from accounts.models import PartyFxState
    from accounts.party_fx import refresh_dirty
    ids = {entry['supplier_server_id'] for order in Order.objects.filter(
        store=store, input_data__contains=LEDGER)
        for entry in data(order.input_data).get(LEDGER, [])}
    if not ids:
        return {}
    refresh_dirty(store)
    return {state.party_id: Decimal(state.snapshot['base_balance'])
        for state in PartyFxState.objects.filter(store=store, party_kind='supplier', party_id__in=ids)}


def refresh(store):
    """Validate complete store history and persist only derived ledger summaries."""
    from .models import Order
    from accounts.party_fx import mark_dirty
    from .models import OrderItem
    from django.db.models import Q
    if not OrderItem.objects.filter(order__store=store).filter(Q(input_data__contains='"device"') | Q(input_data__contains='"consignment"')).exists() and not Order.objects.filter(store=store, input_data__contains=LEDGER).exists():
        return {}
    orders = list(Order.objects.filter(store=store).prefetch_related('items__product').order_by('created_at', 'pk'))
    stock, effects = replay(orders)
    from .consignment_batches import replay_store, KEY as BATCH_KEY
    _, batch_effects, batch_updates = replay_store(store, orders)
    for order_id, entries in batch_effects.items():
        target = effects.setdefault(order_id, {})
        for key, amount in entries.items():
            target[key] = target.get(key, Decimal(0)) + amount
    for order in orders:
        for line in order.items.all():
            update = batch_updates.get(line.pk)
            if update is None:
                continue
            metadata, cost = update
            raw = data(line.input_data)
            raw[BATCH_KEY] = metadata
            encoded = json.dumps(raw)
            if encoded != line.input_data or line.buy_price != cost:
                line.input_data = encoded
                line.buy_price = cost
                line.save(update_fields=['input_data', 'buy_price', 'mobile_update_time'])
    for order in orders:
        if order.transaction_type not in ('sale', 'sale_return'):
            continue
        for line in order.items.all():
            fact = device(line.input_data)
            if fact is None:
                continue
            costs = []
            for item in expand(line):
                source = stock[device(item.input_data)['imei']]
                cost = Decimal(source['cost'])
                if source['ownership'] == 'owned' and source['base_currency'] == order.base_currency:
                    cost = Decimal(source['base_cost'])
                elif source['currency'] != order.base_currency:
                    rate = Decimal(str(order.exchange_rate or 1))
                    cost = cost / rate if order.base_currency == 'USD' else cost * rate
                costs.append(cost)
            cost = sum(costs) / len(costs)
            if line.buy_price != cost:
                line.buy_price = cost
                line.save(update_fields=['buy_price', 'mobile_update_time'])
    for order in orders:
        raw = data(order.input_data)
        old = raw.pop(LEDGER, [])
        entries = [dict(supplier_server_id=supplier, currency=currency, amount=str(amount))
            for (supplier, currency), amount in sorted(effects.get(order.pk, {}).items())]
        if old == entries:
            continue
        if entries:
            raw[LEDGER] = entries
        # All new app invoices include source money. Legacy ordinary headers
        # remain untouched; only device invoices require this metadata.
        if not raw.get('values'):
            raise ConsignmentConflict('Device invoices require original currency amounts')
        order.input_data = json.dumps(raw)
        order.save(update_fields=['input_data', 'mobile_update_time'])
        for entry in old + entries:
            mark_dirty(store.pk, 'supplier', entry['supplier_server_id'])
    return stock
