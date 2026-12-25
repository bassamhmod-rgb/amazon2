#للاشعارات
from django.contrib import admin
from .models import AccountingClient, SystemNotification, StoreUser
from .models import SupportQuestion


@admin.register(SupportQuestion)
class SupportQuestionAdmin(admin.ModelAdmin):
    change_list_template = 'admin/accounts/supportquestion/change_list.html'
    list_display = ('question', 'sort_order', 'is_active')
    list_editable = ('sort_order', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('question', 'answer')
    fields = ('question', 'answer', 'sort_order', 'is_active')

    def get_urls(self):
        from django.urls import path
        from .support_import_admin import import_support_docx
        return [path('import-word/', self.admin_site.admin_view(
            lambda request: import_support_docx(self, request)),
            name='accounts_supportquestion_import_word')] + super().get_urls()


@admin.register(AccountingClient)
class AccountingClientAdmin(admin.ModelAdmin):
    list_display = (
        "access_id",
        "store",
        "last_notification_id",
        "last_seen",
        "created_at",
    )

    search_fields = ("access_id",)
    list_filter = ("store",)


@admin.register(SystemNotification)
class SystemNotificationAdmin(admin.ModelAdmin):
    pass
    list_display = (
        "title",
        "channel",
        "severity",
        "is_global",
        "target_store",
        "target_accounting_client",
        "created_at",
    )

    list_filter = (
        "channel",
        "severity",
        "is_global",
        "created_at",
    )

    search_fields = (
        "title",
        "message",
    )

    ordering = ("-created_at",)

    fieldsets = (
        ("📢 محتوى الإشعار", {
            "fields": ("title", "message", "severity")
        }),
        ("📡 قناة الإرسال", {
            "fields": ("channel",)
        }),
        ("🎯 الاستهداف", {
            "fields": (
                "is_global",
                "target_store",
                "target_accounting_client",
            )
        }),
        ("⏱️ إعدادات زمنية", {
            "fields": ("expires_at",),
            "classes": ("collapse",),
        }),
        ("⚙️ إعدادات متقدمة", {
            "fields": ("require_ack", "version_min"),
            "classes": ("collapse",),
        }),
    )

    class Media:
        js = ("admin/js/system_notification_admin.js",)
# للتحديث
from django.contrib import admin
from .models import AppUpdate


@admin.register(AppUpdate)
class AppUpdateAdmin(admin.ModelAdmin):
    list_display = (
        "app_name",
        "version",
        "prices_version",
        "updated_at",
    )

    readonly_fields = ("updated_at",)


@admin.register(StoreUser)
class StoreUserAdmin(admin.ModelAdmin):
    delete_confirmation_template = "admin/accounts/storeuser/delete_confirmation.html"
    delete_selected_confirmation_template = "admin/accounts/storeuser/delete_selected_confirmation.html"
    list_display = ("name", "store", "identifier", "warehouse", "is_active", "sync_device_id", "update_time", "access_id")
    search_fields = ("name", "identifier", "sync_device_id", "store__name", "warehouse__name")
    list_filter = ("store", "warehouse", "is_active")

    def get_deleted_objects(self, objs, request):
        from dashboard.store_user_deletion import has_store_documents
        users = list(objs)
        result, counts, perms, protected = super().get_deleted_objects(users, request)
        for user in users:
            if user.is_owner:
                protected.append("لا يمكن حذف ملف مالك المتجر منفردًا؛ راجع حساب المالك والمتاجر المرتبطة به من إدارة الحسابات.")
            elif has_store_documents(user):
                protected.append(f"المستخدم {user.name} مرتبط بمستندات؛ عطّله بدل حذفه.")
        return result, counts, perms, protected


from .deletion_admin import register_linked_user_admin
register_linked_user_admin()
