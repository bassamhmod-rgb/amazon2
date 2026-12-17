"""Versioned account links. No names, balances or accounting documents are edited."""
import re
import uuid

from django.db import transaction
from django.db.models import F, Q
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from accounts.models import Customer, Supplier
from stores.models import Store
from .models import PartyAccountLink, CustomerSyncAlias


def serialize(link):
    return {'link_key': link.link_key, 'customer_id': link.customer_id,
            'supplier_id': link.supplier_id, 'revision': link.revision,
            'mutation_key': link.mutation_key,
            'deleted': link.deleted or link.customer_id is None or link.supplier_id is None}


@api_view(['POST'])
@permission_classes([AllowAny])
def sync(request):
    # Import lazily because the legacy views module also imports URL handlers.
    from .views import _ensure_store_user_sync_device, _can_product_enrichment
    payload = request.data if isinstance(request.data, dict) else {}
    try:
        merchant_id = int(payload.get('merchant_id'))
    except (ValueError, TypeError):
        return Response({'detail': 'Invalid merchant_id'}, status=400)
    actor, error = _ensure_store_user_sync_device(request, merchant_id)
    if error is not None:
        return error
    changes = payload.get('changes', [])
    if not isinstance(changes, list) or len(changes) > 10000:
        return Response({'detail': 'Invalid link changes'}, status=400)
    # POS reads relationship IDs to display the final balance, without managing links.
    views = [_can_product_enrichment(actor, p) for p in
             ['customers.view', 'suppliers.view']]
    if not any(views) or (changes and not all(views)):
        if changes:
            return Response({'detail': 'لا تملك صلاحية ربط العميل والمورد.'}, status=403)
        return Response({'version': 1, 'items': [], 'applied': []})
    if changes and not all(_can_product_enrichment(actor, p) for p in
                           ['customers.edit', 'suppliers.edit']):
        return Response({'detail': 'لا تملك صلاحية ربط العميل والمورد.'}, status=403)
    try:
        with transaction.atomic():
            store = Store.objects.select_for_update().get(pk=merchant_id)
            PartyAccountLink.objects.filter(store=store, deleted=False).filter(
                Q(customer__isnull=True) | Q(supplier__isnull=True)).update(
                    deleted=True, revision=F('revision') + 1, mutation_key=uuid.uuid4().hex)
            applied = []
            # Unlinks must precede new links when an account was reassigned offline.
            for change in sorted(changes, key=lambda x: not x.get('deleted', False)):
                key, mutation = change.get('link_key'), change.get('mutation_key')
                if not all(isinstance(v, str) and re.fullmatch(r'[a-f0-9]{32}', v)
                           for v in (key, mutation)):
                    raise ValueError('Invalid relationship identity')
                if not isinstance(change.get('deleted'), bool):
                    raise ValueError('Invalid deletion state')
                link = PartyAccountLink.objects.filter(link_key=key).first()
                if link is not None and link.store_id != store.pk:
                    raise ValueError('Relationship belongs to another store')
                if link is not None and link.mutation_key == mutation:
                    applied.append(serialize(link))
                    continue
                if link is not None and link.deleted and change['deleted']:
                    applied.append({**serialize(link), 'mutation_key': mutation})
                    continue
                if link is not None and link.deleted:
                    raise ValueError('تم فك هذا الربط. أنشئ ربطاً جديداً من البطاقتين.')
                expected = change.get('revision')
                if (not isinstance(expected, int) or expected < 0 or
                        (link is not None and expected != link.revision)):
                    raise ValueError('تغيّر الربط على جهاز آخر. حدّث الربط من المتجر قبل إعادة المحاولة.')
                deleted = change['deleted']
                cid, sid = change.get('customer_id'), change.get('supplier_id')
                if not deleted:
                    alias = CustomerSyncAlias.objects.filter(
                        merchant_id=merchant_id, source_id=cid).first()
                    cid = alias.customer_id if alias else cid
                    customer = Customer.objects.filter(pk=cid, store=store).first()
                    supplier = Supplier.objects.filter(pk=sid, store=store).first()
                    if not customer or not supplier or customer.name.strip() in {
                        'عميل عام', 'زبون عام', 'اتلاف', 'أخطاء التسجيل', 'مرتجع إلى مورد'}:
                        raise ValueError('الحسابان غير متاحين في هذا المتجر. زامن البطاقات أولاً.')
                    conflict = PartyAccountLink.objects.filter(store=store, deleted=False).exclude(link_key=key)
                    if conflict.filter(customer_id=cid).exists() or conflict.filter(supplier_id=sid).exists():
                        raise ValueError('أحد الحسابين مرتبط مسبقاً بحساب آخر في المتجر.')
                if link is None:
                    link = PartyAccountLink(store=store, link_key=key,
                        customer_id=None if deleted else cid,
                        supplier_id=None if deleted else sid, revision=0)
                elif not deleted and (link.customer_id != cid or link.supplier_id != sid):
                    raise ValueError('لا يمكن تغيير هوية حسابي الربط. فك الربط وأنشئ ربطاً جديداً.')
                link.deleted, link.mutation_key = deleted, mutation
                link.revision += 1
                link.save()
                applied.append(serialize(link))
            links = list(PartyAccountLink.objects.filter(store=store).order_by('-deleted', 'pk'))
            return Response({'version': 1, 'items': [serialize(x) for x in links],
                             'applied': applied})
    except Store.DoesNotExist:
        return Response({'detail': 'Merchant not found'}, status=404)
    except (ValueError, TypeError, AttributeError) as error:
        return Response({'detail': str(error)}, status=409)
