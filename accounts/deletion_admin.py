from django.contrib import admin
from django.contrib.admin.actions import delete_selected
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User

from dashboard.store_user_deletion import has_store_documents
from orders.models import Order
from stores.models import Store
from .models import StoreUser


def deletion_impacts(users):
    impacts = []
    for user in users:
        stores = list(Store.objects.filter(owner=user).values_list("name", flat=True))
        profile = StoreUser.objects.filter(auth_user=user).select_related("store").first()
        impacts.append({"username": user.username, "stores": stores,
                        "employee_store": profile.store.name if profile and not stores else None})
    return impacts


def delete_linked_accounts_selected(modeladmin, request, queryset):
    impacts = deletion_impacts(queryset)
    response = delete_selected(modeladmin, request, queryset)
    if hasattr(response, "context_data"):
        response.context_data["account_deletion_impacts"] = impacts
    return response


class LinkedAccountUserAdmin(UserAdmin):
    delete_confirmation_template = "admin/auth/user/delete_confirmation.html"
    delete_selected_confirmation_template = "admin/auth/user/delete_selected_confirmation.html"

    def delete_view(self, request, object_id, extra_context=None):
        user = self.get_object(request, object_id)
        context = dict(extra_context or {})
        context["account_deletion_impacts"] = deletion_impacts([user]) if user else []
        return super().delete_view(request, object_id, extra_context=context)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if "delete_selected" in actions:
            _, name, description = actions["delete_selected"]
            actions["delete_selected"] = (delete_linked_accounts_selected, name, description)
        return actions

    def get_deleted_objects(self, objs, request):
        users = list(objs)
        result, counts, perms, protected = super().get_deleted_objects(users, request)
        deleting_stores = set(Store.objects.filter(owner__in=users).values_list("pk", flat=True))
        for profile in StoreUser.objects.filter(auth_user__in=users).select_related("store"):
            if profile.store_id not in deleting_stores and has_store_documents(profile):
                protected.append(f"المستخدم {profile.name} مرتبط بمستندات؛ عطّل الحساب بدل حذفه.")
        if Order.objects.filter(created_by__in=users).exclude(store_id__in=deleting_stores).exists():
            protected.append("توجد فواتير مرتبطة بالحساب خارج المتاجر المطلوب حذفها؛ عطّل الحساب للحفاظ على سجلها.")
        return result, counts, perms, protected


def register_linked_user_admin():
    if admin.site.is_registered(User):
        admin.site.unregister(User)
    admin.site.register(User, LinkedAccountUserAdmin)
