from django.urls import path
from . import views

urlpatterns = [
    path('plan/', views.PlanView.as_view(), name='subscription-plan'),
    path('otp/request/', views.OtpRequestView.as_view(), name='subscription-otp-request'),
    path('otp/entry/request/', views.PhoneEntryRequestView.as_view(), name='phone-entry-request'),
    path('otp/verify/', views.OtpVerifyView.as_view(), name='subscription-otp-verify'),
    path('otp/login/request/', views.PhoneLoginRequestView.as_view(), name='phone-login-request'),
    path('otp/login/verify/', views.PhoneLoginVerifyView.as_view(), name='phone-login-verify'),
    path('me/', views.SubscriptionView.as_view(), name='subscription-me'),
    path('check-registration/', views.CheckRegistrationView.as_view(), name='subscription-check-registration'),
    path('check-payment/', views.CheckPaymentView.as_view(), name='subscription-check-payment'),
    path('cancel/', views.CancelView.as_view(), name='subscription-cancel'),
    path('retry-payment/', views.RetryPaymentView.as_view(), name='subscription-retry'),
    path('history/', views.HistoryView.as_view(), name='subscription-history'),
    path('provider/notifications/<str:callback_token>/', views.ProviderNotificationView.as_view(), name='ideamart-notification'),
]
