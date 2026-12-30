from decimal import Decimal

from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from django.core.exceptions import ValidationError

from .models import Store, Warehouse


@receiver(post_save, sender=Store)
def create_main_warehouse_for_store(sender, instance, created, **kwargs):
    if not created:
        return

    if Warehouse.objects.filter(store=instance).exists():
        return

    warehouse = Warehouse.objects.create(
        store=instance,
        is_main=True,
        identifier="main",
        name=Warehouse.MAIN_WAREHOUSE_NAME,
        percentage=Decimal("0.00"),
    )

    instance.storefront_warehouses.add(warehouse)


@receiver(post_save, sender=Store)
def create_owner_store_user_for_store(sender, instance, created, **kwargs):
    if not created:
        return

    from accounts.models import ensure_owner_store_user

    ensure_owner_store_user(instance)


@receiver(pre_delete, sender=Warehouse)
def prevent_main_warehouse_delete(sender, instance, **kwargs):
    from django.contrib.auth.models import User
    origin = kwargs.get("origin")
    origin_model = getattr(origin, "model", None)
    deleting_store = isinstance(origin, Store) or origin_model is Store
    if isinstance(origin, User):
        deleting_store |= instance.store.owner_id == origin.pk
    elif origin_model is User:
        deleting_store |= origin.filter(pk=instance.store.owner_id).exists()
    if instance.is_main and not deleting_store:
        raise ValidationError("لا يمكن حذف المستودع الرئيسي.")
