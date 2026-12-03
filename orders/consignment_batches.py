"""Quantity consignments. Receipt lot identities and allocations travel in JSON."""
from decimal import Decimal
from .consignment import data, native_cost, ConsignmentConflict

KEY = 'consignment'
EPS = Decimal('0.00000001')


def replay(orders, movement_events=(), openings=(), main_warehouse=None):
    lots, owned, initialized, effects, updates = {}, [], set(), {}, {}
    owned_sales = {}

    def add_owned(pool):
        if pool['remaining'] > 0:
            for previous in owned:
                if previous['product_id'] == pool['product_id'] and previous['warehouse_id'] == pool['warehouse_id'] and previous['remaining'] < 0:
                    covered = min(-previous['remaining'], pool['remaining'])
                    previous['remaining'] += covered
                    pool['remaining'] -= covered
        owned.append(pool)

    for product, quantity in openings:
        initialized.add(product)
        add_owned(dict(product_id=product, warehouse_id=main_warehouse,
            remaining=quantity, created_at=''))
    events = iter(sorted(movement_events, key=lambda event: event[0]))
    pending = next(events, None)

    def apply_events(until=None):
        nonlocal pending
        while pending is not None and (until is None or pending[0] <= until):
            date, product, warehouse, quantity = pending
            warehouse = warehouse or main_warehouse
            if quantity < 0:
                left = -quantity
                for pool in owned:
                    if pool['product_id'] != product or pool['warehouse_id'] != warehouse:
                        continue
                    take = min(max(pool['remaining'], Decimal(0)), left)
                    pool['remaining'] -= take
                    left -= take
                if left > EPS and any(lot['product_id'] == product and lot['warehouse_id'] == warehouse and lot['remaining'] > EPS for lot in lots.values()):
                    raise ConsignmentConflict('This stock movement would consume consignment; use an allocated invoice')
                if left > EPS:
                    add_owned(dict(product_id=product, warehouse_id=warehouse, remaining=-left, created_at=date))
            else:
                add_owned(dict(product_id=product, warehouse_id=warehouse, remaining=quantity, created_at=date))
            pending = next(events, None)

    def amount(order, supplier, currency, value):
        entries = effects.setdefault(order.pk, {})
        key = (supplier, currency)
        entries[key] = entries.get(key, Decimal(0)) + value

    def base_cost(lot, order):
        cost = Decimal(lot['cost'])
        rate = Decimal(str(order.exchange_rate or 1))
        return cost if lot['currency'] == order.base_currency else (
            cost / rate if order.base_currency == 'USD' else cost * rate)

    for order in orders:
        apply_events(order.created_at.isoformat())
        if order.document_kind != 1 or order.status not in ('confirmed', 'completed'):
            continue
        for line in order.items.all():
            raw = data(line.input_data)
            if raw.get('device'):
                continue
            fact = raw.get(KEY) or {}
            product = line.product_id
            warehouse = line.warehouse_id or order.warehouse_id or main_warehouse
            if product not in initialized:
                initialized.add(product)
                opening = Decimal(str(getattr(line.product, 'stock', 0) or 0))
                if opening:
                    add_owned(dict(product_id=product, warehouse_id=warehouse,
                        remaining=opening, created_at=''))
            quantity = abs(line.quantity) + abs(line.bonus_quantity or 0)
            sale_key = (product, warehouse)
            if quantity <= 0:
                continue
            kind = order.transaction_type
            is_receipt = kind == 'purchase' and fact.get('ownership') == 'consignment'
            if is_receipt:
                lot_id = fact.get('lot_id')
                if not isinstance(lot_id, str) or not lot_id or len(lot_id) > 100:
                    raise ConsignmentConflict('Consignment receipt requires a unique lot identity')
                if lot_id in lots or not order.supplier_id or line.bonus_quantity:
                    raise ConsignmentConflict('Duplicate lot, missing supplier, or unsupported receipt bonus')
                if order.discount or order.shipping_cost:
                    raise ConsignmentConflict('Consignment invoices require zero discount and shipping')
                cost, currency = native_cost(line, order)
                if cost < 0:
                    raise ConsignmentConflict('Consignment cost must not be negative')
                lots[lot_id] = dict(kind='lot', lot_id=lot_id, ownership='consignment',
                    receipt_number=order.accounting_invoice_number or order.pk,
                    product_id=product, supplier_server_id=order.supplier_id,
                    warehouse_id=warehouse, cost=str(cost), currency=currency,
                    quantity=quantity, remaining=quantity, sold=Decimal(0),
                    created_at=order.created_at.isoformat(), available=True)
                amount(order, order.supplier_id, currency, -cost * quantity)
                continue
            if kind == 'purchase':
                add_owned(dict(product_id=product, warehouse_id=warehouse,
                    remaining=quantity, created_at=order.created_at.isoformat()))
                continue
            candidates = [lot for lot in lots.values() if lot['product_id'] == product
                and lot['warehouse_id'] == warehouse]
            if not candidates and not fact:
                if kind in ('sale', 'sale_return'):
                    owned_sales[sale_key] = owned_sales.get(sale_key, Decimal(0)) + quantity * (1 if kind == 'sale' else -1)
                if kind in ('sale', 'purchase_return'):
                    left = quantity
                    for pool in owned:
                        if pool['product_id'] != product or pool['warehouse_id'] != warehouse:
                            continue
                        take = min(max(pool['remaining'], Decimal(0)), left)
                        pool['remaining'] -= take
                        left -= take
                    # Preserve existing negative-stock behavior before consignment starts.
                    if left:
                        add_owned(dict(product_id=product, warehouse_id=warehouse,
                            remaining=-left, created_at=order.created_at.isoformat()))
                elif kind == 'sale_return':
                    add_owned(dict(product_id=product, warehouse_id=warehouse,
                        remaining=quantity, created_at=order.created_at.isoformat()))
                continue
            if kind not in ('sale', 'sale_return', 'purchase_return'):
                raise ConsignmentConflict('Unsupported consignment movement')
            allocations = fact.get('allocations')
            if allocations is None:
                left, allocations = quantity, []
                selected = fact.get('selected_lot')
                if kind == 'sale_return' and selected is None:
                    sources = {(lot['supplier_server_id'], lot['currency'], lot['cost'])
                        for lot in candidates if lot['sold'] > EPS}
                    if owned_sales.get(sale_key, Decimal(0)) > EPS:
                        sources.add(('owned',))
                    if len(sources) > 1:
                        raise ConsignmentConflict('Select the returned lot or owned stock; this product was sold from multiple sources')
                options = []
                if kind != 'sale_return':
                    options += [(pool['created_at'], None, pool) for pool in owned
                        if pool['product_id'] == product and pool['warehouse_id'] == warehouse
                        and pool['remaining'] > EPS and selected in (None, 'owned')]
                options += [(lot['created_at'], lot['lot_id'], lot) for lot in candidates
                    if selected in (None, lot['lot_id']) and
                    (kind != 'purchase_return' or lot['supplier_server_id'] == order.supplier_id)]
                options.sort(key=lambda option: option[0], reverse=kind == 'sale_return')
                for _, lot_id, pool in options:
                    available = pool.get('sold', Decimal(0)) if kind == 'sale_return' else pool['remaining']
                    take = min(max(available, Decimal(0)), left)
                    if take > EPS:
                        allocations.append(dict(lot_id=lot_id, quantity=str(take)))
                        left -= take
                    if left <= EPS:
                        break
                # Ordinary return is still available explicitly, without reversing a supplier.
                if left > EPS and kind == 'sale_return' and selected in (None, 'owned') and owned_sales.get(sale_key, Decimal(0)) + EPS >= left:
                    allocations.append(dict(lot_id=None, quantity=str(left)))
                    left = Decimal(0)
                if left > EPS:
                    raise ConsignmentConflict('Insufficient quantity in the selected consignment/owned lots')
            if abs(sum((Decimal(str(a['quantity'])) for a in allocations), Decimal(0)) - quantity) > EPS:
                raise ConsignmentConflict('Lot allocations must match the invoice quantity')
            owned_cost = Decimal(str(fact.get('owned_unit_cost', line.buy_price or 0)))
            captured_cost = Decimal(0)
            for allocation in allocations:
                qty = Decimal(str(allocation['quantity']))
                if qty <= 0 or not qty.is_finite():
                    raise ConsignmentConflict('Invalid allocated quantity')
                lot_id = allocation.get('lot_id')
                if lot_id is None:
                    if kind == 'sale_return':
                        if owned_sales.get(sale_key, Decimal(0)) + EPS < qty:
                            raise ConsignmentConflict('Returned owned quantity exceeds sold owned quantity')
                        owned_sales[sale_key] -= qty
                        add_owned(dict(product_id=product, warehouse_id=warehouse,
                            remaining=qty, created_at=order.created_at.isoformat()))
                    else:
                        left = qty
                        for pool in owned:
                            if pool['product_id'] != product or pool['warehouse_id'] != warehouse:
                                continue
                            take = min(max(pool['remaining'], Decimal(0)), left)
                            pool['remaining'] -= take
                            left -= take
                        if left > EPS:
                            raise ConsignmentConflict('Owned quantity is insufficient; select the consignment lot')
                        if kind == 'sale':
                            owned_sales[sale_key] = owned_sales.get(sale_key, Decimal(0)) + qty
                    captured_cost += owned_cost * qty
                    continue
                lot = lots.get(lot_id)
                if not lot or lot not in candidates:
                    raise ConsignmentConflict('Consignment lot is unavailable or belongs to another warehouse/product')
                if allocation.get('source_cost') is not None and (
                    abs(Decimal(str(allocation['source_cost'])) - Decimal(lot['cost'])) > EPS or
                    allocation.get('source_currency') != lot['currency'] or
                    (allocation.get('source_supplier') is not None and
                        allocation.get('source_supplier') != lot['supplier_server_id'])):
                    raise ConsignmentConflict('A consumed consignment lot cannot change cost, currency or supplier')
                allocation.update(source_cost=lot['cost'], source_currency=lot['currency'],
                    source_supplier=lot['supplier_server_id'])
                if kind == 'purchase_return' and lot['supplier_server_id'] != order.supplier_id:
                    raise ConsignmentConflict('Consignment return belongs to another supplier')
                if order.discount or order.shipping_cost or line.bonus_quantity:
                    raise ConsignmentConflict('Consignment invoices require zero discount, shipping and bonus')
                if kind == 'sale_return':
                    if lot['sold'] + EPS < qty:
                        raise ConsignmentConflict('Returned quantity exceeds sold consignment quantity')
                    lot['sold'] -= qty
                    lot['remaining'] += qty
                else:
                    if lot['remaining'] + EPS < qty:
                        raise ConsignmentConflict('Consignment lot quantity already consumed')
                    lot['remaining'] -= qty
                    if kind == 'sale':
                        lot['sold'] += qty
                lot['available'] = lot['remaining'] > EPS
                if kind == 'purchase_return':
                    cost, currency = native_cost(line, order)
                    amount(order, lot['supplier_server_id'], currency, cost * qty)
                else:
                    amount(order, lot['supplier_server_id'], lot['currency'],
                        Decimal(lot['cost']) * qty * (1 if kind == 'sale' else -1))
                captured_cost += base_cost(lot, order) * qty
            metadata = dict(allocations=allocations, owned_unit_cost=str(owned_cost))
            updates[line.pk] = (metadata, captured_cost / quantity)
    apply_events()
    relevant = {lot['product_id'] for lot in lots.values()}
    snapshot = list(lots.values()) + [dict(kind='owned', ownership='owned', available=False, **pool)
        for pool in owned if pool['product_id'] in relevant and pool['remaining'] > EPS]
    snapshot += [dict(kind='owned_sale', ownership='owned', available=False,
        product_id=product, warehouse_id=warehouse, sold=str(quantity))
        for (product, warehouse), quantity in owned_sales.items() if product in relevant and quantity > EPS]
    for lot in snapshot:
        for key in ('quantity', 'remaining', 'sold'):
            if key in lot:
                lot[key] = str(lot[key])
    return snapshot, effects, updates


def replay_store(store, orders):
    if not any(KEY in data(line.input_data) for order in orders for line in order.items.all()):
        return [], {}, {}
    from stores.models import Warehouse, WarehouseTransferItem, InventoryAdjustment, StockMovement
    from products.models import Product
    main = Warehouse.objects.filter(store=store, is_main=True).values_list('pk', flat=True).first()
    events = [(item.adjusted_at.isoformat(), item.product_id, item.warehouse_id, item.difference_quantity)
        for item in InventoryAdjustment.objects.filter(store=store)]
    events += [(item.occurred_at.isoformat(), item.product_id, item.warehouse_id, item.quantity_change)
        for item in StockMovement.objects.filter(store=store)]
    for item in WarehouseTransferItem.objects.filter(store=store).select_related('transfer'):
        qty = item.quantity * item.unit_factor
        date = item.transfer.transfer_date.isoformat()
        events += [(date, item.product_id, item.transfer.from_warehouse_id, -qty),
            (date, item.product_id, item.transfer.to_warehouse_id, qty)]
    openings = [(product.pk, Decimal(str(product.stock or 0))) for product in Product.objects.filter(store=store)]
    return replay(orders, events, openings, main)
