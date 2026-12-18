from django.contrib import admin
from . import models

for m in [models.Category, models.Supplier, models.Product, models.Promotion, models.Customer, models.Setting,
          models.Shift, models.Message, models.MpesaIncoming, models.EtimsInvoice]:
    admin.site.register(m)


@admin.register(models.AuditLog)
class AuditAdmin(admin.ModelAdmin):
    list_display = ("at", "user", "action", "record", "approved_by")

    def has_change_permission(self, *a):
        return False

    def has_delete_permission(self, *a):
        return False
