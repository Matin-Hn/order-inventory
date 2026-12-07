from django.core.management.base import BaseCommand
from orders.services import expire_overdue_reservations


class Command(BaseCommand):
    help = "Releases reserved stock for unpaid orders whose reservation TTL has expired."

    def handle(self, *args, **options):
        count = expire_overdue_reservations()
        self.stdout.write(self.style.SUCCESS(f"Released {count} expired reservation(s)."))
