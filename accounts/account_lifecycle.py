"""Retire detached employee logins without cascading into business history."""
from functools import partial
from contextlib import contextmanager
from contextvars import ContextVar

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models.deletion import ProtectedError

_reset_stores = ContextVar("account_reset_stores", default=frozenset())


@contextmanager
def allow_store_account_reset(store_id):
    token = _reset_stores.set(_reset_stores.get() | {store_id})
    try:
        yield
    finally:
        _reset_stores.reset(token)


def require_safe_profile_deletion(profile, origin, using="default"):
    from stores.models import Store
    from dashboard.store_user_deletion import has_store_documents
    model = getattr(origin, "model", None)
    parent_deleted = (
        isinstance(origin, Store) and origin.pk == profile.store_id or
        model is Store and origin.filter(pk=profile.store_id).exists() or
        isinstance(origin, User) and origin.pk == profile.store.owner_id or
        model is User and origin.filter(pk=profile.store.owner_id).exists())
    if parent_deleted or profile.store_id in _reset_stores.get():
        return
    if profile.is_owner:
        raise ProtectedError("لا يمكن حذف ملف مالك المتجر منفردًا؛ راجع حساب المالك والمتاجر المرتبطة به.", [profile])
    if has_store_documents(profile):
        raise ProtectedError("المستخدم مرتبط بمستندات؛ عطّل الحساب بدل حذفه للحفاظ على سجلها.", [profile])


def retained_account(user, using="default"):
    return (user.is_staff or user.is_superuser or
            user.stores.using(using).exists())


def has_account_references(user, using="default"):
    # Include SET_NULL links (original invoice creators) and admin history,
    # not just the objects Django would cascade-delete.
    for relation in User._meta.related_objects:
        if relation.one_to_many or relation.one_to_one:
            if relation.related_model._base_manager.using(using).filter(
                    **{relation.field.attname: user.pk}).exists():
                return True
    return False


def cleanup_detached_account(auth_id, using="default", *, apply=False):
    with transaction.atomic(using=using):
        user = User.objects.using(using).select_for_update().filter(pk=auth_id).first()
        if user is None:
            return "missing"
        if retained_account(user, using):
            return "protected_account"
        if User.objects.using(using).filter(pk=user.pk, store_user_profile__isnull=False).exists():
            return "linked"
        referenced = has_account_references(user, using)
        if apply:
            User.objects.using(using).filter(pk=user.pk).update(is_active=False)
            if not referenced:
                user.delete(using=using)
                return "deleted"
        return "retained_history" if referenced else "deletable"


def retire_account_after_unlink(auth_id, using="default"):
    if not auth_id:
        return
    user = User.objects.using(using).filter(pk=auth_id).first()
    if user is None or retained_account(user, using):
        return
    # Disable within the deletion transaction; rollback restores the login too.
    User.objects.using(using).filter(pk=auth_id).update(is_active=False)
    # Defer cleanup until the outer collector has finished deleting a user/store.
    # Recursively deleting a parent User from a child signal is unsafe.
    transaction.on_commit(partial(cleanup_detached_account, auth_id, using,
                                  apply=True), using=using, robust=True)
