from ..models import AuditLog


def log(user, action, record="", old="", new="", approved_by=None):
    return AuditLog.objects.create(user=user if getattr(user, "pk", None) else None, action=action,
                                   record=str(record)[:120], old=str(old), new=str(new), approved_by=approved_by)
