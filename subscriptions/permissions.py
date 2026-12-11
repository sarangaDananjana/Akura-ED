from django.core.exceptions import ObjectDoesNotExist
from rest_framework.permissions import BasePermission


def has_learning_access(user):
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_staff or user.role in ('teacher', 'admin'):
        return True
    try:
        return user.subscription.has_access
    except ObjectDoesNotExist:
        return False


class HasLearningAccess(BasePermission):
    message = 'A current Podda + payment is required. Manage your subscription to continue.'
    code = 'subscription_required'

    def has_permission(self, request, view):
        return has_learning_access(request.user)


def has_study_registration(user):
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_staff or user.role in ('teacher', 'admin'):
        return True
    try:
        return user.subscription.carrier_status == 'REGISTERED'
    except ObjectDoesNotExist:
        return False


def has_subcourse_access(user, subcourse):
    return bool(user and user.is_authenticated and user.is_active and subcourse.is_active
                and subcourse.course_id and subcourse.course.is_active and (subcourse.is_free or has_learning_access(user)))
