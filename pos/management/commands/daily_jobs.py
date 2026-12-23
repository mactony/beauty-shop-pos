from django.core.management.base import BaseCommand
from pos.services import loyalty, etims, stock, notify


class Command(BaseCommand):
    help = "Run once a day (e.g. 23:30): birthday points, points expiry, eTIMS retries, repeat out-of-stock alerts."

    def handle(self, **kw):
        b = loyalty.birthday_bonuses()
        n = loyalty.expire_points()
        etims.process_queue()
        alerts = stock.daily_alerts()
        notify.retry_failed()
        self.stdout.write(f"Birthday bonuses: {b}; expired balances: {n}; stock alerts sent: {alerts}")
