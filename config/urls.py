from django.contrib import admin
from django.urls import path
from pos.views import auth, till, ops, manage, public, extra, data as dataviews

urlpatterns = [
    path("", auth.home),
    path("login/", auth.login_view), path("lock/", auth.lock_view), path("logout/", auth.logout_view),
    # till
    path("till/", till.till),
    path("api/search/", till.search), path("api/price/", till.price), path("api/customer/", till.customer),
    path("api/customer/join/", till.customer_join), path("api/mpesa/incoming/", till.incoming),
    path("api/mpesa/simulate/", till.simulate), path("api/approve/", till.approve), path("api/complete/", till.complete),
    path("api/hold/", till.hold), path("api/held/", till.held), path("api/held/<int:sid>/recall/", till.recall),
    path("api/void/", till.void),
    path("receipt/<str:number>/", till.receipt),
    path("shift/open/", ops.shift_open), path("shift/close/", ops.shift_close), path("shift/cash/", ops.cash),
    path("refund/", ops.refund),
    # back office
    path("dashboard/", manage.dashboard), path("documents/", manage.documents), path("documents/<str:number>/", manage.document),
    path("products/", manage.products), path("products/new/", manage.product_edit), path("products/<int:pid>/", manage.product_edit),
    path("products/import/", manage.product_import),
    path("stock/", manage.stock_levels), path("stock/receive/", manage.stock_receive), path("stock/adjust/", manage.stock_adjust),
    path("stock/<int:pid>/", manage.stock_product),
    path("customers/", manage.customers), path("customers/new/", manage.customer_new), path("customers/<int:cid>/", manage.customer_detail),
    path("points/", manage.points_owner), path("promotions/", manage.promotions),
    path("users/", manage.users), path("rights/", manage.user_rights), path("settings/", manage.settings_view),
    path("mpesa/", manage.mpesa_page), path("messages/", manage.outbox), path("audit/", manage.audit_page),
    path("reports/", manage.reports),
    # customers
    path("my/", public.my_login), path("my/points/", public.my_points), path("my/promotions/", public.my_promotions),
    path("my/logout/", public.my_logout),
    # M-Pesa callbacks (Daraja)
    path("mpesa/cb/<str:token>/c2b/validate/", public.c2b_validate), path("mpesa/cb/<str:token>/c2b/confirm/", public.c2b_confirm),
    path("mpesa/cb/<str:token>/stk/", public.stk_callback),
    path("health/", public.health),
    # stage 2
    path("suppliers/", extra.suppliers),
    path("purchasing/", extra.po_list), path("purchasing/new/", extra.po_new), path("purchasing/<int:pid>/", extra.po_detail),
    path("purchasing/<int:pid>/print/", extra.po_print),
    path("stock/docs/", extra.stock_docs), path("stock/docs/<int:did>/", extra.stock_doc_detail),
    path("coupons/", extra.coupon_list),
    path("customers/<int:cid>/credit/", extra.credit_page), path("customers/<int:cid>/optout/", extra.opt_out_view),
    path("campaigns/", extra.campaign_list), path("campaigns/<int:cid>/", extra.campaign_detail),
    path("products/<int:pid>/bundle/", extra.bundle_edit), path("labels/", extra.labels),
    path("reports/<str:key>/", extra.report_view),
    path("display/", extra.display), path("api/mpesa/stk/", extra.stk),
    path("sms/cb/<str:token>/inbound/", extra.sms_inbound),
    path("data/", dataviews.home), path("data/upload/", dataviews.upload), path("data/map/", dataviews.mapping),
    path("data/batch/<int:bid>/", dataviews.batch), path("data/template/<str:kind>/", dataviews.template),
    path("data/export/", dataviews.export), path("data/backup/", dataviews.backup), path("data/backups/<str:name>", dataviews.backup_file),
    path("data/restore/", dataviews.restore), path("data/clear/", dataviews.clear),
    path("admin/", admin.site.urls),
]
