from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase
from django.urls import reverse

from accounts.models import StoreUser
from accounts.account_lifecycle import allow_store_account_reset
from orders.models import Order
from stores.models import Store, Warehouse


class AccountLifecycleTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="lifecycle-owner")
        self.store = Store.objects.create(owner=self.owner, name="Lifecycle shop", slug="lifecycle-shop")
        self.employee = StoreUser(store=self.store, identifier="cashier", name="Cashier")
        self.employee.set_password("test-only")
        self.employee.save()
        self.auth_id = self.employee.auth_user_id
        self.admin = User.objects.create_superuser(username="lifecycle-admin", password="test-only")
        self.client.force_login(self.admin)

    def test_employee_login_disabled_in_transaction_and_deleted_after_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.employee.delete()
            self.assertFalse(User.objects.get(pk=self.auth_id).is_active)
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())
        self.assertTrue(Store.objects.filter(pk=self.store.pk).exists())
        self.assertTrue(User.objects.get(pk=self.owner.pk).is_active)

    def test_rollback_restores_profile_and_active_login(self):
        employee_id = self.employee.pk
        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(RuntimeError):
                with transaction.atomic():
                    self.employee.delete()
                    raise RuntimeError("rollback")
        self.assertTrue(StoreUser.objects.filter(pk=employee_id).exists())
        self.assertTrue(User.objects.get(pk=self.auth_id).is_active)

    def test_bulk_profile_reset_cleans_employee_and_preserves_owner(self):
        with self.captureOnCommitCallbacks(execute=True), allow_store_account_reset(self.store.pk):
            StoreUser.objects.filter(store=self.store).delete()
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())
        self.assertTrue(User.objects.get(pk=self.owner.pk).is_active)
        self.assertTrue(Store.objects.filter(pk=self.store.pk).exists())

    def test_real_store_reset_cleans_login_and_retains_owner(self):
        from django.test import RequestFactory
        from django.contrib.messages.storage.fallback import FallbackStorage
        from dashboard.views import _perform_store_reset
        self.owner.set_password("reset-test-only")
        self.owner.save()
        Order.objects.create(store=self.store, created_by_store_user=self.employee,
                             created_by_id=self.auth_id)
        request = RequestFactory().post("/", {"reset_password": "reset-test-only"})
        request.user = self.owner
        request.session = {}
        request._messages = FallbackStorage(request)
        with self.captureOnCommitCallbacks(execute=True):
            response = _perform_store_reset(request, self.store)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())
        self.assertTrue(User.objects.get(pk=self.owner.pk).is_active)
        self.assertTrue(Store.objects.filter(pk=self.store.pk).exists())

    def test_repeated_recreation_does_not_accumulate_login_accounts(self):
        for _ in range(3):
            with self.captureOnCommitCallbacks(execute=True):
                self.employee.delete()
            self.employee = StoreUser(store=self.store, identifier="cashier", name="Cashier")
            self.employee.set_password("test-only")
            self.employee.save()
            self.assertEqual(User.objects.filter(username__startswith=f"su:{self.store.pk}:cashier").count(), 1)

    def test_detached_historical_login_cannot_be_deleted_directly(self):
        from django.db.models.deletion import ProtectedError
        historical = User.objects.create_user(username="detached-historical")
        Order.objects.create(store=self.store, created_by=historical)
        with self.assertRaises(ProtectedError), transaction.atomic():
            historical.delete()
        self.assertTrue(User.objects.filter(pk=historical.pk).exists())

    def test_direct_and_bulk_profile_deletion_cannot_bypass_document_guard(self):
        from django.db.models.deletion import ProtectedError
        Order.objects.create(store=self.store, created_by_store_user=self.employee)
        for action in (self.employee.delete,
                       lambda: StoreUser.objects.filter(pk=self.employee.pk).delete(),
                       lambda: User.objects.filter(pk=self.auth_id).delete()):
            with self.assertRaises(ProtectedError), transaction.atomic():
                action()
        self.assertTrue(User.objects.get(pk=self.auth_id).is_active)
        self.assertTrue(StoreUser.objects.filter(pk=self.employee.pk).exists())

    def test_owner_profile_and_reset_scope_cannot_delete_another_store_owner(self):
        from django.db.models.deletion import ProtectedError
        owner_profile = StoreUser.objects.get(auth_user=self.owner)
        with allow_store_account_reset(self.store.pk + 100):
            with self.assertRaises(ProtectedError), transaction.atomic():
                owner_profile.delete()

    def test_owner_admin_confirmed_post_deletes_declared_cascade(self):
        owner_id, store_id = self.owner.pk, self.store.pk
        Order.objects.create(store=self.store, created_by_store_user=self.employee,
                             created_by_id=self.auth_id)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("admin:auth_user_delete", args=[owner_id]), {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Store.objects.filter(pk=store_id).exists())
        self.assertFalse(User.objects.filter(pk__in=[owner_id, self.auth_id]).exists())

    def test_owner_bulk_admin_confirmed_post_deletes_declared_cascade(self):
        owner_id, store_id = self.owner.pk, self.store.pk
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("admin:auth_user_changelist"), {
                "action": "delete_selected", "post": "yes",
                "_selected_action": [owner_id, self.auth_id]})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Store.objects.filter(pk=store_id).exists())
        self.assertFalse(User.objects.filter(pk__in=[owner_id, self.auth_id]).exists())

    def test_store_cascade_cleans_employee_but_retains_owner(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.store.delete()
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())
        self.assertTrue(User.objects.get(pk=self.owner.pk).is_active)

    def test_owner_auth_cascade_deletes_store_and_employee_login(self):
        store_id = self.store.pk
        with self.captureOnCommitCallbacks(execute=True):
            self.owner.delete()
        self.assertFalse(Store.objects.filter(pk=store_id).exists())
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())

    def test_owner_queryset_cascade_is_safe(self):
        with self.captureOnCommitCallbacks(execute=True):
            User.objects.filter(pk=self.owner.pk).delete()
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())
        self.assertFalse(Store.objects.filter(pk=self.store.pk).exists())

    def test_separate_main_warehouse_deletion_still_blocked(self):
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            Warehouse.objects.get(store=self.store, is_main=True).delete()

    def test_external_history_is_retained_and_login_disabled(self):
        other = Store.objects.create(owner=User.objects.create_user(username="history-owner"),
                                     name="History shop", slug="history-shop")
        order = Order.objects.create(store=other, created_by_id=self.auth_id)
        with self.captureOnCommitCallbacks(execute=True):
            self.employee.delete()
        self.assertFalse(User.objects.get(pk=self.auth_id).is_active)
        order.refresh_from_db()
        self.assertEqual(order.created_by_id, self.auth_id)

    def test_staff_login_not_removed_by_profile_deletion(self):
        User.objects.filter(pk=self.auth_id).update(is_staff=True)
        with self.captureOnCommitCallbacks(execute=True):
            self.employee.delete()
        self.assertTrue(User.objects.get(pk=self.auth_id).is_active)

    def test_stale_save_reuses_existing_login(self):
        profile = StoreUser.objects.create(store=self.store, name="New", identifier="new")
        stale = StoreUser.objects.get(pk=profile.pk)
        profile.set_password("test-only")
        profile.save()
        stale.set_password("new-test-only")
        stale.save()
        profile.refresh_from_db()
        self.assertEqual(profile.auth_user_id, stale.auth_user_id)
        self.assertEqual(User.objects.filter(username__startswith=f"su:{self.store.pk}:new").count(), 1)

    def test_manual_relink_retires_old_login(self):
        replacement = User.objects.create_user(username="replacement-login")
        with self.captureOnCommitCallbacks(execute=True):
            self.employee.auth_user = replacement
            self.employee.save(update_fields=["auth_user"])
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())
        self.assertTrue(User.objects.filter(pk=replacement.pk).exists())

    def test_partial_save_does_not_apply_an_unsaved_login_relink(self):
        replacement = User.objects.create_user(username="unsaved-replacement")
        self.employee.auth_user = replacement
        self.employee.name = "Updated cashier"
        with self.captureOnCommitCallbacks(execute=True):
            self.employee.save(update_fields=["name"])
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.auth_user_id, self.auth_id)
        self.assertTrue(User.objects.get(pk=self.auth_id).is_active)
        self.assertTrue(User.objects.filter(pk=replacement.pk).exists())

    def test_explicit_auth_id_partial_save_retires_old_login(self):
        replacement = User.objects.create_user(username="explicit-replacement")
        self.employee.auth_user_id = replacement.pk
        with self.captureOnCommitCallbacks(execute=True):
            self.employee.save(update_fields=["auth_user_id"])
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.auth_user_id, replacement.pk)
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())

    def test_cleanup_command_dry_run_and_store_scope(self):
        candidate = User.objects.create_user(username=f"su:{self.store.pk}:orphan")
        unrelated = User.objects.create_user(username=f"su:{self.store.pk}0:orphan")
        output = StringIO()
        call_command("cleanup_store_user_accounts", store_id=self.store.pk, stdout=output)
        self.assertIn("READ ONLY", output.getvalue())
        self.assertTrue(User.objects.get(pk=candidate.pk).is_active)
        call_command("cleanup_store_user_accounts", store_id=self.store.pk, apply=True, stdout=StringIO())
        self.assertFalse(User.objects.filter(pk=candidate.pk).exists())
        self.assertTrue(User.objects.filter(pk=unrelated.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.auth_id).exists())

    def test_cleanup_command_retains_audit_history(self):
        candidate = User.objects.create_user(username=f"su:{self.store.pk}:historic")
        order = Order.objects.create(store=self.store, created_by=candidate)
        call_command("cleanup_store_user_accounts", store_id=self.store.pk, apply=True, stdout=StringIO())
        self.assertFalse(User.objects.get(pk=candidate.pk).is_active)
        order.refresh_from_db()
        self.assertEqual(order.created_by_id, candidate.pk)

    def test_owner_admin_confirmation_lists_cascade_and_does_not_delete_on_get(self):
        response = self.client.get(reverse("admin:auth_user_delete", args=[self.owner.pk]))
        self.assertContains(response, "حذف حساب المالك سيؤدي إلى حذف")
        self.assertContains(response, self.store.name)
        self.assertTrue(Store.objects.filter(pk=self.store.pk).exists())

    def test_bulk_admin_confirmation_lists_owner_and_employee_effects(self):
        response = self.client.post(reverse("admin:auth_user_changelist"), {
            "action": "delete_selected", "_selected_action": [self.owner.pk, self.auth_id]})
        self.assertContains(response, "حذف حساب المالك سيؤدي إلى حذف")
        self.assertContains(response, "ولا يحذف المتجر أو مالكه")
        self.assertTrue(User.objects.filter(pk=self.auth_id).exists())

    def test_auth_admin_protects_employee_document_history_single_and_bulk(self):
        Order.objects.create(store=self.store, created_by_store_user=self.employee)
        response = self.client.post(reverse("admin:auth_user_delete", args=[self.auth_id]), {"post": "yes"})
        self.assertContains(response, "مرتبط بمستندات")
        response = self.client.post(reverse("admin:auth_user_changelist"), {
            "action": "delete_selected", "post": "yes", "_selected_action": [self.auth_id]})
        self.assertContains(response, "مرتبط بمستندات")
        self.assertTrue(User.objects.filter(pk=self.auth_id).exists())

    def test_store_user_admin_protects_owner_and_employee_history(self):
        owner_profile = StoreUser.objects.get(auth_user=self.owner)
        response = self.client.post(reverse("admin:accounts_storeuser_delete", args=[owner_profile.pk]), {"post": "yes"})
        self.assertContains(response, "لا يمكن حذف ملف مالك المتجر")
        Order.objects.create(store=self.store, created_by_store_user=self.employee)
        response = self.client.post(reverse("admin:accounts_storeuser_delete", args=[self.employee.pk]), {"post": "yes"})
        self.assertContains(response, "مرتبط بمستندات")
        self.assertTrue(StoreUser.objects.filter(pk=self.employee.pk).exists())

    def test_store_admin_confirmation_explains_owner_retained(self):
        response = self.client.get(reverse("admin:stores_store_delete", args=[self.store.pk]))
        self.assertContains(response, "حساب المالك نفسه لا يُحذف")

    def test_employee_profile_and_auth_confirmations_explain_scope(self):
        response = self.client.get(reverse("admin:accounts_storeuser_delete", args=[self.employee.pk]))
        self.assertContains(response, "حذف مستخدم تابع لا يحذف المتجر")
        response = self.client.get(reverse("admin:auth_user_delete", args=[self.auth_id]))
        self.assertContains(response, "ولا يحذف المتجر أو مالكه")
        self.assertTrue(User.objects.get(pk=self.auth_id).is_active)

    def test_sync_cannot_delete_document_actor_or_discard_blocked_request(self):
        from accounts.models import DeleteSync
        from accounts.views_api import _apply_delete_sync_from_access
        Order.objects.create(store=self.store, created_by_store_user=self.employee)
        request = DeleteSync.objects.create(source_flag=1,
            store_model_name="accounts.StoreUser", store_record_id=self.employee.pk,
            access_table_name="mror")
        result = _apply_delete_sync_from_access(self.store.pk)
        self.assertEqual(result, {"applied": 0, "cleared": 0, "errors": 1})
        self.assertTrue(DeleteSync.objects.filter(pk=request.pk).exists())
        self.assertTrue(StoreUser.objects.filter(pk=self.employee.pk).exists())
        self.assertTrue(User.objects.get(pk=self.auth_id).is_active)

    def test_unblocked_sync_deletion_cleans_login(self):
        from accounts.models import DeleteSync
        from accounts.views_api import _apply_delete_sync_from_access
        DeleteSync.objects.create(source_flag=1, store_model_name="accounts.StoreUser",
                                   store_record_id=self.employee.pk, access_table_name="mror")
        with self.captureOnCommitCallbacks(execute=True):
            result = _apply_delete_sync_from_access(self.store.pk)
        self.assertEqual(result["applied"], 1)
        self.assertFalse(User.objects.filter(pk=self.auth_id).exists())
