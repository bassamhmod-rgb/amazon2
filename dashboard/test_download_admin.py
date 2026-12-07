from django.contrib import admin
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from unittest.mock import patch

from .admin import AppUpdateAdmin, WindowsInstallerAdmin
from .models import AppUpdate, WindowsInstaller


@override_settings(MEDIA_URL="/media/")
class DownloadAdminTests(SimpleTestCase):
    def test_both_update_platforms_expose_stable_link(self):
        model_admin = AppUpdateAdmin(AppUpdate, admin.site)
        for platform, extension in (("windows", "exe"), ("android", "apk")):
            with self.subTest(platform=platform):
                obj = AppUpdate(pk=11, platform=platform, file=f"app_updates/release.{extension}")
                html = str(model_admin.download_link(obj))
                self.assertIn('data-copy-download="/api/mobile/v1/app-update/11/download/"', html)
                self.assertIn('type="button"', html)
                obj.file = f"app_updates/replacement.{extension}"
                self.assertEqual(html, str(model_admin.download_link(obj)))

    def test_new_records_have_no_copy_button(self):
        model_admin = WindowsInstallerAdmin(WindowsInstaller, admin.site)
        for obj in (None, WindowsInstaller(), WindowsInstaller(pk=1)):
            self.assertNotIn("data-copy-download", str(model_admin.download_link(obj)))

    def test_windows_installer_has_its_own_upload_and_copy_link(self):
        obj = WindowsInstaller(pk=1, title="Setup", file="windows_installers/setup.exe")
        model_admin = WindowsInstallerAdmin(WindowsInstaller, admin.site)
        self.assertIn('data-copy-download="/dashboard/downloads/windows/1/"', str(model_admin.download_link(obj)))
        self.assertIn(WindowsInstaller, admin.site._registry)
        self.assertIn("admin/js/download_link.js", model_admin.media._js)
        self.assertIn("admin/js/installer_upload_progress.js", model_admin.media._js)
        self.assertIn("admin/js/installer_upload_progress.js", AppUpdateAdmin(AppUpdate, admin.site).media._js)

    def test_installer_rejects_non_windows_extensions(self):
        field = WindowsInstaller._meta.get_field("file")
        for name in ("setup.exe", "setup.msi", "SETUP.EXE"):
            field.clean(SimpleUploadedFile(name, b"installer"), None)
        for name in ("app.apk", "payload.html", "setup.exe.txt"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                field.clean(SimpleUploadedFile(name, b"other"), None)

    def test_installer_copy_link_survives_file_replacement(self):
        obj = WindowsInstaller(pk=1, file="windows_installers/old.exe")
        model_admin = WindowsInstallerAdmin(WindowsInstaller, admin.site)
        html = str(model_admin.download_link(obj))
        obj.file = "windows_installers/new.msi"
        self.assertEqual(html, str(model_admin.download_link(obj)))

    def test_public_installer_link_follows_replacement_without_caching(self):
        url = reverse("dashboard:windows_installer_download", args=[1])
        obj = WindowsInstaller(pk=1, file="windows_installers/old.exe")
        with patch("dashboard.download_views.get_object_or_404", return_value=obj):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], "/media/windows_installers/old.exe")
            self.assertIn("no-store", response["Cache-Control"])
            obj.file = "windows_installers/new.msi"
            response = self.client.get(url)
            self.assertEqual(response["Location"], "/media/windows_installers/new.msi")
            self.assertEqual(self.client.head(url).status_code, 302)
            self.assertEqual(self.client.post(url).status_code, 405)
