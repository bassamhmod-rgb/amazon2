"""Expand grouped invoice devices for replay; stored invoice lines stay grouped."""
import copy
import json
import re
from decimal import Decimal


def units(fact):
    from .consignment import ConsignmentConflict
    entries = fact.get('units')
    if entries is not None and (not isinstance(entries, list) or not entries):
        raise ConsignmentConflict('Invalid device list')
    result = [fact] if entries is None else entries
    seen = set()
    for entry in result:
        if not isinstance(entry, dict) or entry.get('ownership', fact.get('ownership')) != fact.get('ownership'):
            raise ConsignmentConflict('Device line ownership must match')
        for key in ('imei', 'imei2'):
            number = entry.get(key)
            if key == 'imei2' and number in (None, ''):
                continue
            if not isinstance(number, str) or re.fullmatch(r'[0-9]{15}', number) is None:
                raise ConsignmentConflict('IMEI must contain 15 digits')
            if number in seen:
                raise ConsignmentConflict('Duplicate device IMEI: ' + number)
            seen.add(number)
    if result[0]['imei'] != fact.get('imei'):
        raise ConsignmentConflict('Device list identity mismatch')
    return [dict(ownership=fact['ownership'], **{k: v for k, v in entry.items() if k != 'ownership'}) for entry in result]


def expand(line):
    from .consignment import ConsignmentConflict, device
    fact = device(line.input_data)
    if fact is None:
        yield line
        return
    entries = units(fact)
    if abs(line.quantity) != len(entries) or line.bonus_quantity:
        raise ConsignmentConflict('Device count must match quantity without bonus')
    for entry in entries:
        item = copy.copy(line)
        raw = json.loads(line.input_data)
        raw['device'] = entry
        if isinstance(raw.get('values'), dict):
            raw['values'] = dict(raw['values'])
            if raw['values'].get('total') is not None:
                raw['values']['total'] = str(Decimal(raw['values']['total']) / len(entries))
            raw['values']['quantity'] = '1'
            raw['values']['factor'] = '1'
        item.input_data = json.dumps(raw)
        item.quantity = Decimal(-1 if line.quantity < 0 else 1)
        yield item


def validate_invoice(order):
    """Apply current product requirements only to the invoice being saved."""
    from .consignment import ConsignmentConflict, data
    if order.document_kind != 1 or order.status not in ('confirmed', 'completed'):
        return
    for line in order.items.select_related('product').all():
        raw = data(line.input_data)
        tracking = data(line.product.input_data).get('values', {}).get('imei_tracking') == '1'
        if tracking and not raw.get('device'):
            raise ConsignmentConflict('Select device IMEIs for this product before saving')
        list(expand(line))
