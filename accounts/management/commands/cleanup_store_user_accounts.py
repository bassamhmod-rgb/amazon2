import re

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from accounts.account_lifecycle import cleanup_detached_account


class Command(BaseCommand):
    help = "Audit orphaned generated store logins; read-only unless --apply is given."

    def add_arguments(self, parser):
        parser.add_argument("--store-id", type=int, required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        store_id = options["store_id"]
        if store_id <= 0:
            raise CommandError("A positive store ID is required")
        prefix = f"su:{store_id}:"
        accounts = User.objects.filter(username__startswith=prefix,
                                       store_user_profile__isnull=True).order_by("pk")
        for account in accounts.iterator():
            if not re.match(r"^su:[1-9][0-9]*:.+", account.username):
                continue
            result = cleanup_detached_account(account.pk, apply=options["apply"])
            self.stdout.write(f"{account.pk}\t{account.username}\t{result}")
        self.stdout.write("APPLIED" if options["apply"] else "READ ONLY; no accounts changed")
