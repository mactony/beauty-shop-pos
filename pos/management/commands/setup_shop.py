from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from pos.models import Profile
from pos.services import rights, importer


class Command(BaseCommand):
    help = "First set-up: create the owner account with a PIN and the product categories."

    def add_arguments(self, p):
        p.add_argument("--username", default="owner")
        p.add_argument("--pin", required=True, help="4-6 digits")
        p.add_argument("--name", default="Owner")

    def handle(self, username, pin, name, **kw):
        if not (pin.isdigit() and 4 <= len(pin) <= 6):
            raise CommandError("PIN must be 4 to 6 digits")
        User = get_user_model()
        u, created = User.objects.get_or_create(username=username.lower(), defaults={"first_name": name, "is_staff": True, "is_superuser": True})
        u.set_password(pin)  # also lets the owner open /admin/
        u.save()
        prof, _ = Profile.objects.get_or_create(user=u)
        prof.role = "owner"
        prof.save()
        rights.set_pin(u, pin)
        importer.ensure_categories()
        self.stdout.write(self.style.SUCCESS(f"Owner '{u.username}' {'created' if created else 'updated'}. Sign in at /login/ with this PIN."))
