from django.core.management.base import BaseCommand
from pos.services import importer


class Command(BaseCommand):
    help = "Import the price list workbook (.xlsx). The file is only read, never changed."

    def add_arguments(self, p):
        p.add_argument("path")

    def handle(self, path, **kw):
        res = importer.import_pricelist(path)
        self.stdout.write(self.style.SUCCESS(f"Imported {res['created']} items: {res['flagged']} flagged, {res['inactive']} inactive (no selling price)."))
