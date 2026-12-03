from django.urls import path
from .webhooks import SmsMoWebhookView, ChargingWebhookView, SubscriptionWebhookView

urlpatterns = []
for route, view in [('sms-mo', SmsMoWebhookView), ('charging', ChargingWebhookView), ('subscription', SubscriptionWebhookView)]:
    urlpatterns += [path(route, view.as_view(), name=f'ideamart-{route}'), path(f'{route}/', view.as_view())]
