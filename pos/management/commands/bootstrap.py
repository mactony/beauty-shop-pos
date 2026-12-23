"""Run on every start of a hosted server (e.g. Render): creates the owner the first time only, and loads
the sample data once if LOAD_DEMO=1. Safe to run again – it never resets PINs or data."""
import os
from django.core.management import call_command
from django.core.management.base import BaseCommand
from pos.models import Profile, Product


class Command(BaseCommand):
    help = "First-start set-up for hosted servers (uses OWNER_PIN and LOAD_DEMO from the environment)."

    def handle(self, **kw):
        if not Profile.objects.filter(role="owner").exists():
            pin = os.environ.get("OWNER_PIN", "")
            if not (pin.isdigit() and 4 <= len(pin) <= 6):
                self.stdout.write(self.style.ERROR("OWNER_PIN must be 4-6 digits – owner not created"))
                return
            call_command("setup_shop", pin=pin)
        if os.environ.get("LOAD_DEMO") == "1" and not Product.objects.exists():
            call_command("import_pricelist", "sample_data/sample_pricelist.xlsx")
            call_command("seed_demo")
        self.stdout.write("Bootstrap done")
