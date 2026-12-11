from datetime import timedelta

from django.utils import timezone

from .models import DailyLearningCredit
from subscriptions.permissions import has_learning_access, has_study_registration


STREAK_UNLOCK_DAYS = 3
BASE_QUESTION_LIMIT = 7
BONUS_CONTENT_LIMIT = 3


def study_streak(user):
    dates = set(DailyLearningCredit.objects.filter(user=user).values_list('date', flat=True))
    today = timezone.localdate()
    cursor = today if today in dates else today - timedelta(days=1)
    streak = 0
    while cursor in dates:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def available_content(queryset, user):
    if not has_study_registration(user):
        return queryset.none()
    if not has_learning_access(user):
        queryset = queryset.filter(subcourse__is_free=True)
    if study_streak(user) < STREAK_UNLOCK_DAYS:
        return queryset.filter(is_streak_exclusive=False)
    return queryset
