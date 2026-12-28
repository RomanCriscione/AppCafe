# reviews/urls.py
from django.urls import path
from . import views
from . import views_claims

app_name = "reviews"

urlpatterns = [
    # Reseñas y cafés
    path('', views.ReviewListView.as_view(), name='review_list'),
    path('cafes/', views.CafeListView.as_view(), name='cafe_list'),
    path('cafes/mi-zona/', views.use_my_zone, name='use_my_zone'),
    path('cafes/nueva/', views.CreateCafeView.as_view(), name='create_cafe'),
    path('cafes/<int:cafe_id>/', views.cafe_detail, name='cafe_detail'),
    path('cafes/<int:cafe_id>/editar/', views.edit_cafe, name='edit_cafe'),
    path('cafes/<int:cafe_id>/eliminar/', views.delete_cafe, name='delete_cafe'),
    path('cafes/<int:cafe_id>/fotos/', views.upload_photos, name='upload_photos'),
    path('cafes/<int:cafe_id>/review/', views.create_review, name='create_review'),
    path("reviews/<int:review_id>/reward-claim/",views.create_reward_claim,name="create_reward_claim",),

    # ✅ endpoint usado por los botones .fav-btn
    path('cafes/<int:cafe_id>/set-status/',views.set_cafe_status,name='set_cafe_status'),
    path("cafes/<int:cafe_id>/check-in/",views.check_in_cafe,name="check_in_cafe"),
    path('cafes/<int:cafe_id>/update-note/',views.update_cafe_note,name='update_cafe_note'),
    path('cafes/<int:cafe_id>/set-second-impression/',views.set_second_impression,name='set_second_impression'),
    path('cafes/<int:cafe_id>/set-collection/',views.set_collection,name='set_collection'),
    path('cafes/<int:cafe_id>/save-whisper/', views.save_whisper, name='save_whisper'),
    path('whispers/<int:whisper_id>/report/', views.report_whisper, name='report_whisper'),

    path('cafes/cercanos/', views.nearby_cafes, name='nearby_cafes'),
    path("owner/analytics/", views.analytics_dashboard, name="analytics_dashboard"),
    path(
    "founder/analytics/", views.founder_analytics, name="founder_analytics",),

    # Favoritos
    path('favoritos/', views.favorite_cafes, name='favorite_cafes'),

    # Gotas y beneficios
    path('mis-gotas/', views.my_gotas, name='my_gotas'),
    path(
        'mis-gotas/desbloqueos/<int:unlock_id>/',
        views.reward_unlock_options,
        name='reward_unlock_options',
    ),

    path(
        'mis-gotas/desbloqueos/<int:unlock_id>/elegir/',
        views.claim_reward_unlock,
        name='claim_reward_unlock',
    ),
    path(
        'mis-gotas/beneficios/<int:coupon_id>/',
        views.coupon_detail,
        name='coupon_detail',
    ),
    path(
        'beneficios/canjear/',
        views.redeem_coupon,
        name='redeem_coupon',
    ),
    path(
        'beneficios/canjear/panel/',
        views.redeem_coupon_page,
        name='redeem_coupon_page',
    ),

    # Panel del dueño
    path('perfil/', views.owner_dashboard, name='owner_dashboard'),
    path('mis-resenas/', views.owner_reviews, name='owner_reviews'),
    path('responder/<int:review_id>/', views.reply_review, name='reply_review'),
    path('owner/replies/<int:review_id>/', views.edit_owner_reply, name='edit_owner_reply'),
    path('owner/cambiar_visibilidad/<int:cafe_id>/', views.cambiar_visibilidad, name='cambiar_visibilidad'),
    path('planes/', views.planes_view, name='planes'),
    path('review/<int:review_id>/editar/', views.edit_review, name='edit_review'),
    path('review/<int:review_id>/eliminar/', views.delete_review, name='delete_review'),

    # Mapa
    path('mapa/', views.mapa_cafes, name='mapa_cafes'),

    # Claim
    path("cafes/<int:cafe_id>/claim/", views_claims.claim_start, name="claim_start"),
    path("cafes/<int:cafe_id>/claim/<int:claim_id>/verify/", views_claims.claim_verify_email, name="claim_verify_email"),
    path("cafes/<int:cafe_id>/claim/<int:claim_id>/evidence/", views_claims.claim_upload_evidence, name="claim_upload_evidence"),

    # Likes / Reportes
    path("reviews/<int:review_id>/like/", views.toggle_review_like, name="toggle_review_like"),
    path("reviews/<int:review_id>/report/", views.report_review, name="report_review"),

    # Checkout plan
    path('planes/checkout/<int:cafe_id>/<int:nivel>/', views.plan_checkout_redirect, name='plan_checkout_redirect'),

    path("admin/descargar-qrs/", views.descargar_todos_qr, name="descargar_qrs"),
]
