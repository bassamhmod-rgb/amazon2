from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse

from .models import AppUpdate, ContactInfo, Expense, ExpenseReason, ExpenseType, WindowsInstaller


class DownloadLinkAdmin(admin.ModelAdmin):
    readonly_fields = ("download_link",)

    @admin.display(description="رابط التنزيل")
    def download_link(self, obj):
        if not obj or not obj.pk or not obj.file:
            return "احفظ الملف أولاً ليظهر رابط التنزيل."
        url = self.download_url(obj)
        return format_html(
            '<div class="download-link-tools">'
            '<input type="url" readonly value="{}" aria-label="رابط التنزيل" '
            'dir="ltr" style="width: min(100%, 600px); box-sizing: border-box;"> '
            '<button type="button" class="button" data-copy-download="{}">'
            'نسخ رابط التنزيل</button> '
            '<a href="{}" target="_blank" rel="noopener">تنزيل الملف</a>'
            '<span role="status" aria-live="polite" style="margin: 0 8px;"></span>'
            '</div>', url, url, url,
        )

    class Media:
        js = ("admin/js/download_link.js", "admin/js/app_update_upload_progress.js")


@admin.register(AppUpdate)
class AppUpdateAdmin(DownloadLinkAdmin):
    def download_url(self, obj):
        return reverse("mobile_sync:app_update_download", args=[obj.pk])

    list_display = (
        "platform",
        "version",
        "build",
        "required",
        "is_active",
        "created_at",
    )
    list_filter = ("platform", "required", "is_active")
    search_fields = ("version", "notes", "file")
    ordering = ("platform", "-build", "-id")


@admin.register(WindowsInstaller)
class WindowsInstallerAdmin(DownloadLinkAdmin):
    def download_url(self, obj):
        return reverse("dashboard:windows_installer_download", args=[obj.pk])

    list_display = ("title", "version", "created_at", "updated_at")
    search_fields = ("title", "version", "notes", "file")
    fields = ("title", "version", "file", "download_link", "notes", "created_at", "updated_at")
    readonly_fields = ("download_link", "created_at", "updated_at")


admin.site.register(ExpenseType)
admin.site.register(ExpenseReason)
admin.site.register(Expense)


@admin.register(ContactInfo)
class ContactInfoAdmin(admin.ModelAdmin):
    list_display = ("label", "statement_preview", "mobile_update_time")
    search_fields = ("label", "statement")
    ordering = ("label", "id")

    def statement_preview(self, obj):
        text = (obj.statement or "").strip()
        return text[:80] + ("..." if len(text) > 80 else "")

    statement_preview.short_description = "البيان"

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
