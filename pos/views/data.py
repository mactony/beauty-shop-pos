"""Data section (owner only): import, undo, export, backup / restore and clearing data."""
import os
from django.contrib import messages
from django.contrib.auth import logout
from django.http import HttpResponse, FileResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_POST
from ..models import ImportBatch
from ..services import data, rights, audit
from .common import need


def owner_only(fn):
    @need("settings")
    def wrapper(request, *a, **kw):
        if rights.role(request.user) != "owner":
            return render(request, "pos/denied.html", {"action": "Manage the shop's data (owner only)"}, status=403)
        return fn(request, *a, **kw)
    wrapper.__name__ = fn.__name__
    return wrapper


def _confirm(request, word):
    """Owner PIN + typed word, so data is never deleted by a slip."""
    if request.POST.get("confirm", "").strip().upper() != word:
        messages.error(request, f'Type {word} in the box to confirm')
        return False
    if not rights.verify_pin(request.user, request.POST.get("pin", "")):
        messages.error(request, "Wrong owner PIN")
        return False
    return True


@owner_only
def home(request):
    return render(request, "pos/data.html", {"kinds": [(k, v["label"]) for k, v in data.KINDS.items()],
                                             "batches": ImportBatch.objects.select_related("user")[:30],
                                             "backups": data.list_backups(), "levels": data.LEVELS.items(), "counts": data.counts(),
                                             "tab": request.GET.get("tab", "import")})


@owner_only
@require_POST
def upload(request):
    f = request.FILES.get("file")
    if not f:
        messages.error(request, "Choose a file")
        return redirect("/data/")
    try:
        token = data.save_upload(f)
    except data.DataError as e:
        messages.error(request, str(e))
        return redirect("/data/")
    request.session["upload_name"] = f.name[:120]
    if token.endswith(".json"):
        return redirect(f"/data/restore/?f={token}")
    return redirect(f"/data/map/?f={token}")


@owner_only
def mapping(request):
    token = request.GET.get("f") or request.POST.get("f")
    try:
        srcs = data.sources(token)
        source = request.POST.get("source") or request.GET.get("source") or data.default_source(token, srcs)
        headers, rows = data.read_rows(token, source)
    except data.DataError as e:
        messages.error(request, str(e))
        return redirect("/data/")
    except Exception as e:
        messages.error(request, f"Could not read this file: {e}"[:200])
        return redirect("/data/")
    kind = request.POST.get("kind") or request.GET.get("kind") or data.guess_kind(headers)
    if kind not in data.KINDS:
        kind = "products"
    guessed = data.guess_mapping(kind, headers)
    changed_kind = request.POST.get("kind_changed") == "1"
    m = {}
    for field, _, _ in data.KINDS[kind]["fields"]:
        v = request.POST.get(f"m_{field}") if (request.method == "POST" and not changed_kind) else guessed.get(field)
        if v and v in headers:
            m[field] = v
    n = {data.norm(h) for h in headers}
    headings_default = kind == "products" and not m.get("category") and ("item" in n or "bp" in n)
    headings = (request.POST.get("headings") == "on") if (request.method == "POST" and not changed_kind) else headings_default
    mode = request.POST.get("mode", "both")
    result = None
    act = request.POST.get("action")
    if act in ("preview", "import"):
        try:
            if act == "preview":
                result = data.preview(kind, headers, rows, m, headings=headings)
            else:
                res = data.run_import(request.user, kind, rows, m, headings=headings, mode=mode,
                                      filename=request.session.get("upload_name", ""))
                messages.success(request, f"Imported: {res['created']} added, {res['updated']} updated, {res['skipped']} skipped")
                return redirect(f"/data/batch/{res['batch'].id}/")
        except data.DataError as e:
            messages.error(request, str(e))
    return render(request, "pos/data_map.html", {
        "f": token, "srcs": srcs, "source": source, "headers": headers, "rows": rows[:8], "total": len(rows),
        "kind": kind, "kinds": [(k, v["label"]) for k, v in data.KINDS.items()], "fields": data.KINDS[kind]["fields"],
        "m": m, "headings": headings, "mode": mode, "result": result, "name": request.session.get("upload_name", "")})


@owner_only
def batch(request, bid):
    b = get_object_or_404(ImportBatch, id=bid)
    if request.method == "POST" and request.POST.get("undo"):
        try:
            removed, kept = data.undo_import(b, request.user)
            messages.success(request, f"Undone: {removed} records removed" + (f", {kept} kept because they have been used since" if kept else ""))
        except data.DataError as e:
            messages.error(request, str(e))
        return redirect(f"/data/batch/{b.id}/")
    return render(request, "pos/data_batch.html", {"b": b, "products": b.products.all()[:200], "customers": b.customers.all()[:200],
                                                   "suppliers": b.suppliers.all()[:200]})


@owner_only
def template(request, kind):
    if kind not in data.KINDS:
        return redirect("/data/")
    r = HttpResponse(data.template_xlsx(kind), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    r["Content-Disposition"] = f'attachment; filename="template-{kind}.xlsx"'
    return r


@owner_only
def export(request):
    r = HttpResponse(data.export_xlsx(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    r["Content-Disposition"] = f'attachment; filename="shop-data-{timezone.localdate():%Y%m%d}.xlsx"'
    audit.log(request.user, "Data exported to Excel", "")
    return r


@owner_only
def backup(request):
    name = data.save_backup("manual")
    audit.log(request.user, "Backup made", name)
    return FileResponse(open(data.backup_path(name), "rb"), as_attachment=True, filename=name, content_type="application/json")


@owner_only
def backup_file(request, name):
    try:
        p = data.backup_path(name)
    except data.DataError as e:
        messages.error(request, str(e))
        return redirect("/data/?tab=backup")
    return FileResponse(open(p, "rb"), as_attachment=True, filename=name, content_type="application/json")


@owner_only
def restore(request):
    token = request.GET.get("f") or request.POST.get("f")
    saved = request.GET.get("saved") or request.POST.get("saved")
    try:
        path = data.path_for(token) if token else data.backup_path(saved)
    except data.DataError as e:
        messages.error(request, str(e))
        return redirect("/data/?tab=backup")
    if request.method == "POST":
        if not _confirm(request, "RESTORE"):
            return redirect(request.get_full_path())
        safety = data.save_backup("before-restore")
        try:
            n = data.restore(path, request.user)
        except data.DataError as e:
            messages.error(request, str(e))
            return redirect("/data/?tab=backup")
        except Exception as e:
            messages.error(request, f"Restore failed and nothing was changed: {e}"[:220])
            return redirect("/data/?tab=backup")
        logout(request)
        messages.success(request, f"Backup restored ({n} records). Sign in with a user and PIN from that backup. "
                                  f"The data from before is saved as {safety}.")
        return redirect("/login/")
    return render(request, "pos/data_restore.html", {"name": request.session.get("upload_name", "") if token else saved,
                                                     "f": token, "saved": saved, "counts": data.counts()})


@owner_only
@require_POST
def clear(request):
    level = request.POST.get("level")
    if level not in data.LEVELS:
        messages.error(request, "Choose what to delete")
        return redirect("/data/?tab=clear")
    if not _confirm(request, "DELETE"):
        return redirect("/data/?tab=clear")
    safety = data.save_backup(f"before-{level}") if level != "sample" else None
    try:
        data.clear(level, request.user)
    except Exception as e:
        messages.error(request, f"Nothing was deleted: {e}"[:220])
        return redirect("/data/?tab=clear")
    messages.success(request, f"Done – {data.LEVELS[level][0].lower()} deleted." +
                     (f" A backup of everything before was saved as {safety} (Backup tab)." if safety else ""))
    return redirect("/data/?tab=clear")
