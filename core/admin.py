from django.contrib import admin
from .models import PlatformSettings


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        ("حول المنصة", {"fields": ("about_text",)}),
        ("تواصل معنا", {"fields": ("whatsapp_number", "contact_email")}),
        ("الشروط والأحكام", {"fields": ("terms_text",)}),
    )
    actions = None

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser and not PlatformSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
