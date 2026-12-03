from rest_framework.throttling import AnonRateThrottle, UserRateThrottle, ScopedRateThrottle
from .security import client_ip


class TrustedAnonRateThrottle(AnonRateThrottle):
    def get_ident(self, request):
        return client_ip(request)


class TrustedUserRateThrottle(UserRateThrottle):
    def get_ident(self, request):
        return client_ip(request)


class TrustedScopedRateThrottle(ScopedRateThrottle):
    def get_ident(self, request):
        return client_ip(request)
