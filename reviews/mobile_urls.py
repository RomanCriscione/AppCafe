from django.urls import path
from .mobile_api import (
    CafeDetailAPIView,
    RelatedCafesAPIView,
    MeAPIView,
    MyMapAPIView,
    MyGotasAPIView,
    RedeemCouponAPIView,
    PlanSearchAPIView,
    OwnerReviewsAPIView,
    ReplyReviewAPIView,
    SetCafeStatusAPIView,
    CafeCheckInAPIView,
    SetCafeCollectionAPIView,
    CreateCafeAPIView,
    MyCafesAPIView,
    UpdateCafeAPIView,
    BecomeOwnerAPIView,
    CreateReviewAPIView,
    CreateRewardClaimAPIView,
    ReviewTagsAPIView,
    UpdateReviewAPIView,
    ReportReviewAPIView,
    CafeWhispersAPIView,
    BlockUserAPIView,
    ReportWhisperAPIView,
    RewardUnlockOptionsAPIView,
    ClaimRewardUnlockAPIView,
    RewardUnlockLocationOptionsAPIView,
    RewardUnlockLocationsAPIView,
)

from notifications.api import DeviceAPIView, InboxAPIView, UsageAPIView

from .auth_api import (
    MobileLoginAPIView,
    MobileGoogleLoginAPIView,
    MobileAppleLoginAPIView,
    MobileRegisterAPIView,
    MobileLogoutAPIView,
    MobileDeleteAccountAPIView,
    MobileChangePasswordAPIView,
    MobilePasswordResetAPIView,
)


urlpatterns = [
    path(
        "devices/",
        DeviceAPIView.as_view(),
        name="mobile-devices",
    ),

    path(
        "inbox/",
        InboxAPIView.as_view(),
        name="mobile-inbox",
    ),

    path(
        "usage/",
        UsageAPIView.as_view(),
        name="mobile-usage",
    ),

    path(
        "my-map/",
        MyMapAPIView.as_view(),
        name="mobile-my-map",
    ),

    path(
        "my-gotas/",
        MyGotasAPIView.as_view(),
        name="mobile-my-gotas",
    ),

    path(
        "reward-unlocks/<int:unlock_id>/options/",
        RewardUnlockOptionsAPIView.as_view(),
        name="mobile-reward-unlock-options",
    ),

    path(
        "reward-unlocks/<int:unlock_id>/options/location/",
        RewardUnlockLocationOptionsAPIView.as_view(),
        name="mobile-reward-unlock-location-options",
    ),

    path(
        "reward-unlocks/<int:unlock_id>/claim/",
        ClaimRewardUnlockAPIView.as_view(),
        name="mobile-claim-reward-unlock",
    ),

    path(
        "plan-search/",
        PlanSearchAPIView.as_view(),
        name="mobile-plan-search",
    ),
    path(
        "reward-unlocks/<int:unlock_id>/locations/",
        RewardUnlockLocationsAPIView.as_view(),
        name="mobile-reward-unlock-locations",
    ),

    path(
        "coupons/redeem/",
        RedeemCouponAPIView.as_view(),
        name="mobile-redeem-coupon",
    ),

    path(
        "me/",
        MeAPIView.as_view(),
        name="mobile-me",
    ),
    path(
        "become-owner/",
        BecomeOwnerAPIView.as_view(),
        name="mobile-become-owner",
    ),

    path(
        "login/",
        MobileLoginAPIView.as_view(),
        name="mobile-login",
    ),

    path(
        "google-login/",
        MobileGoogleLoginAPIView.as_view(),
        name="mobile-google-login",
    ),

    path(
        "apple-login/",
        MobileAppleLoginAPIView.as_view(),
        name="mobile-apple-login",
    ),

    path(
        "register/",
        MobileRegisterAPIView.as_view(),
        name="mobile-register",
    ),

    path(
        "password-reset/",
        MobilePasswordResetAPIView.as_view(),
        name="mobile-password-reset",
    ),

    path(
        "change-password/",
        MobileChangePasswordAPIView.as_view(),
        name="mobile-change-password",
    ),

    path(
        "logout/",
        MobileLogoutAPIView.as_view(),
        name="mobile-logout",
    ),

    path(
        "delete-account/",
        MobileDeleteAccountAPIView.as_view(),
        name="mobile-delete-account",
    ),

    path(
        "cafes/create/",
        CreateCafeAPIView.as_view(),
        name="mobile-create-cafe",
    ),

    path(
        "cafes/<int:cafe_id>/update/",
        UpdateCafeAPIView.as_view(),
        name="mobile-update-cafe",
    ),

    path(
        "cafes/mine/",
        MyCafesAPIView.as_view(),
        name="mobile-my-cafes",
    ),

    path(
        "cafes/<int:cafe_id>/",
        CafeDetailAPIView.as_view(),
        name="mobile-cafe-detail",
    ),

    path(
        "cafes/<int:cafe_id>/reviews/create/",
        CreateReviewAPIView.as_view(),
        name="mobile-create-review",
    ),

    path(
        "cafes/<int:cafe_id>/reviews/",
        OwnerReviewsAPIView.as_view(),
        name="mobile-owner-reviews",
    ),

    path(
        "reviews/<int:review_id>/reply/",
        ReplyReviewAPIView.as_view(),
        name="mobile-reply-review",
    ),

    path(
        "reviews/<int:review_id>/reward-claim/",
        CreateRewardClaimAPIView.as_view(),
        name="mobile-create-reward-claim",
    ),

    path(
        "reviews/<int:review_id>/",
        UpdateReviewAPIView.as_view(),
        name="mobile-update-review",
    ),

    path(
        "reviews/<int:review_id>/report/",
        ReportReviewAPIView.as_view(),
        name="mobile-report-review",
    ),

    path(
        "review-tags/",
        ReviewTagsAPIView.as_view(),
        name="mobile-review-tags",
    ),

    path(
        "cafes/<int:cafe_id>/whispers/",
        CafeWhispersAPIView.as_view(),
        name="mobile-cafe-whispers",
    ),

    path(
        "cafes/<int:cafe_id>/related/",
        RelatedCafesAPIView.as_view(),
        name="mobile-related-cafes",
    ),

    path(
        "cafes/<int:cafe_id>/set-status/",
        SetCafeStatusAPIView.as_view(),
        name="mobile-set-cafe-status",
    ),
    path(
        "cafes/<int:cafe_id>/check-in/",
        CafeCheckInAPIView.as_view(),
        name="mobile-cafe-check-in",
    ),
    path(
        "cafes/<int:cafe_id>/set-collection/",
        SetCafeCollectionAPIView.as_view(),
        name="mobile-set-cafe-collection",
    ),
    path(
        "users/<int:user_id>/block/",
        BlockUserAPIView.as_view(),
        name="mobile-block-user",
    ),
    path(
        "whispers/<int:whisper_id>/report/",
        ReportWhisperAPIView.as_view(),
        name="mobile-report-whisper",
    ),
]