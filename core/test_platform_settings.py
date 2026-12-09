from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .models import PlatformSettings


class PlatformSettingsTests(TestCase):
    def test_existing_content_is_seeded(self):
        settings = PlatformSettings.objects.get(pk=1)
        self.assertIn("أمازون سوريا", settings.about_text)
        self.assertEqual(settings.whatsapp_number, "963966836134")
        self.assertEqual(settings.contact_email, "amazon.syria.2026@gmail.com")

    def test_saved_content_appears_publicly_and_is_escaped(self):
        settings = PlatformSettings.objects.get(pk=1)
        settings.about_text = "Updated about <script>alert(1)</script>"
        settings.terms_text = "Updated terms"
        settings.whatsapp_number = "963999999999"
        settings.contact_email = "support@example.com"
        settings.save()
        response = self.client.get(reverse("core:about"))
        self.assertContains(response, "Updated about &lt;script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(self.client.get(reverse("core:terms")), "Updated terms")
        response = self.client.get(reverse("core:contact"))
        self.assertContains(response, "https://wa.me/963999999999")
        self.assertContains(response, "support@example.com")

    def test_blank_contact_details_hide_links(self):
        PlatformSettings.objects.filter(pk=1).update(whatsapp_number="", contact_email="")
        response = self.client.get(reverse("core:contact"))
        self.assertNotContains(response, "https://wa.me/")
        self.assertNotContains(response, 'id="contactEmailLink"')

    def test_contact_validation(self):
        settings = PlatformSettings.load()
        settings.whatsapp_number = "+963 123"
        with self.assertRaises(ValidationError):
            settings.full_clean()

    def test_admin_permissions_and_save(self):
        model_admin = admin.site._registry[PlatformSettings]
        request = RequestFactory().get("/admin/")
        request.user = User.objects.create_user("staff", is_staff=True)
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_module_permission(request))
        request.user = User.objects.create_superuser("owner", "owner@example.com", "test-password")
        self.assertTrue(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        self.client.force_login(request.user)
        response = self.client.post(reverse("admin:core_platformsettings_change", args=[1]), {
            "about_text": "Saved through admin", "terms_text": "Admin terms",
            "whatsapp_number": "963999999999", "contact_email": "admin@example.com",
            "_save": "Save",
        })
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        self.assertContains(self.client.get(reverse("core:about")), "Saved through admin")
