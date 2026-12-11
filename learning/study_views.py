import hashlib
import json
import re
import random
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum, Max, Count, Q
from django.utils import timezone
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView
from subscriptions.permissions import has_learning_access, has_study_registration, has_subcourse_access
from subscriptions.services import FlowError
from .models import SubCourse, MCQQuestion, MCQOption, Flashcard, StudySession, DailyLearningCredit, FlashcardReview, FlashcardReviewBatch
from .models import LearningGarden
from .reward_rules import available_content, study_streak, STREAK_UNLOCK_DAYS, BASE_QUESTION_LIMIT, BONUS_CONTENT_LIMIT


def require_study_registration(user):
    if not has_study_registration(user):
        raise FlowError('Flashcards and quizzes require a registered mobile number.',
                        'study_registration_required', 403)


def active_subcourse(subcourse_id, user=None):
    if user is not None:
        require_study_registration(user)
    try:
        subcourse = SubCourse.objects.get(pk=int(subcourse_id), is_active=True, course__is_active=True)
        if user is not None and not has_subcourse_access(user, subcourse):
            raise FlowError('A current Podda + payment is required for this lesson.', 'subscription_required', 403)
        return subcourse
    except (SubCourse.DoesNotExist, TypeError, ValueError):
        raise FlowError('This lesson is not available. Choose another lesson.', 'lesson_unavailable', 404)


class QuizStartView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        quiz_id = str(request.data.get('quizId', ''))
        match = re.fullmatch(r'subcourse_(\d+)', quiz_id)
        if not match:
            raise FlowError('Choose a lesson to start practice.', 'invalid_lesson')
        subcourse = active_subcourse(match.group(1), request.user)
        try:
            limit = max(1, min(int(request.data.get('questionLimit', BASE_QUESTION_LIMIT)), 50))
        except (TypeError, ValueError):
            raise FlowError('The question limit must be a number.', 'invalid_limit')
        allowed = available_content(subcourse.mcqs.all(), request.user)
        question_ids = list(allowed.filter(is_streak_exclusive=False).values_list('id', flat=True))
        bonus_ids = list(allowed.filter(is_streak_exclusive=True).values_list('id', flat=True))
        if not question_ids and not bonus_ids:
            raise FlowError('There are no practice questions in this lesson yet.', 'empty_lesson', 404)
        sample = random.sample(question_ids, min(limit, len(question_ids)))
        sample += random.sample(bonus_ids, min(BONUS_CONTENT_LIMIT, len(bonus_ids)))
        random.shuffle(sample)
        session = StudySession.objects.create(user=request.user, subcourse=subcourse, question_ids=sample,
                                              is_official=not StudySession.objects.filter(user=request.user, subcourse=subcourse).exists())
        return Response({'sessionId': session.session_id, 'isOfficial': session.is_official,
                         'questionIds': sample, 'expiresAt': session.started_at + timedelta(hours=24)})


def grade_answers(answers, subcourse, question_ids):
    if not isinstance(answers, list) or not 1 <= len(answers) <= 500:
        raise FlowError('Submit between 1 and 500 answers.', 'invalid_answers')
    questions = {question.pk for question in MCQQuestion.objects.filter(subcourse=subcourse, pk__in=question_ids)}
    options = list(MCQOption.objects.filter(question_id__in=questions))
    by_id = {option.pk: option for option in options}
    graded = []
    seen = set()
    for answer in answers:
        if not isinstance(answer, dict):
            raise FlowError('One of the submitted answers is invalid.', 'invalid_answers')
        try:
            question_id = int(answer.get('questionId'))
        except (TypeError, ValueError):
            raise FlowError('One of the submitted question IDs is invalid.', 'invalid_answers')
        if question_id not in questions or question_id in seen:
            raise FlowError('An answer does not belong to this session or was submitted twice.', 'invalid_question')
        seen.add(question_id)
        selected_id = answer.get('selectedOptionId')
        if selected_id is not None:
            try:
                option = by_id.get(int(selected_id))
            except (TypeError, ValueError):
                option = None
        else:
            # Existing app versions submitted option text. Verify it against this question.
            option = next((item for item in options if item.question_id == question_id and
                           (item.text == str(answer.get('selectedOption')) or str(item.pk) == str(answer.get('selectedOption')))), None)
        if not option or option.question_id != question_id:
            raise FlowError('The selected option does not belong to this question.', 'invalid_option')
        graded.append({'questionId': str(question_id), 'selectedOptionId': option.pk,
                       'selectedOption': option.text or str(option.pk), 'isCorrect': option.is_correct})
    return graded


def credit_activity(user, activity_type, activity_id, xp):
    credit, created = DailyLearningCredit.objects.get_or_create(user=user, activity_type=activity_type,
                                                               activity_id=activity_id, date=timezone.localdate(), defaults={'xp': xp})
    if created:
        return xp
    credit = DailyLearningCredit.objects.select_for_update().get(pk=credit.pk)
    if xp > credit.xp:
        difference = xp - credit.xp
        credit.xp = xp
        credit.save(update_fields=['xp'])
        return difference
    return 0


class QuizSubmitView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        session_id = str(request.data.get('sessionId', ''))
        if not re.fullmatch(r'(session_|offline_)[a-zA-Z0-9_-]{8,80}', session_id):
            raise FlowError('The practice session is invalid. Start a new lesson.', 'invalid_session')
        with transaction.atomic():
            session = StudySession.objects.select_for_update().filter(session_id=session_id).first()
            if session and session.user_id != request.user.pk:
                raise FlowError('This practice session belongs to another account.', 'invalid_session', 403)
            if session:
                active_subcourse(session.subcourse_id, request.user)
            if session and session.completed_at:
                return Response(self.result(session))
            answers = request.data.get('answers', [])
            if not session:
                if not session_id.startswith('offline_'):
                    raise FlowError('The practice session was not found.', 'invalid_session', 404)
                subcourse = active_subcourse(request.data.get('subcourseId'), request.user)
                if not isinstance(answers, list):
                    raise FlowError('The submitted answers are invalid.', 'invalid_answers')
                question_ids = list(available_content(subcourse.mcqs.all(), request.user).values_list('id', flat=True))
                graded = grade_answers(answers, subcourse, question_ids)
                session = StudySession.objects.create(session_id=session_id, user=request.user, subcourse=subcourse,
                                                       is_offline=True, question_ids=[int(item['questionId']) for item in graded])
            else:
                active_subcourse(session.subcourse_id, request.user)
                allowed_ids = set(available_content(session.subcourse.mcqs.all(), request.user).values_list('id', flat=True))
                if not set(session.question_ids).issubset(allowed_ids):
                    raise FlowError('Your streak reward access has changed. Start a new test.', 'streak_access_changed', 403)
                graded = grade_answers(answers, session.subcourse, session.question_ids)
            session.answers = graded
            session.total_score = sum(item['isCorrect'] for item in graded)
            session.xp = sum(credit_activity(request.user, 'mcq', int(item['questionId']), 10 if item['isCorrect'] else 2) for item in graded)
            session.completed_at = timezone.now()
            required = min(BASE_QUESTION_LIMIT, available_content(session.subcourse.mcqs.all(), request.user).count()) if session.is_offline else len(session.question_ids)
            session.is_complete_lesson = len(graded) >= required
            session.save()
        return Response(self.result(session))

    @staticmethod
    def result(session):
        return {'message': 'Practice saved', 'totalScore': session.total_score, 'xpEarned': session.xp,
                'isOfficial': session.is_official, 'answerResults': session.answers,
                'lessonComplete': session.is_complete_lesson}


class QuizScoresView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get(self, request):
        sessions = StudySession.objects.filter(user=request.user, completed_at__isnull=False)
        if not has_learning_access(request.user):
            sessions = sessions.filter(subcourse__is_free=True)
        scores = sessions.values('subcourse_id').annotate(highest=Max('total_score'))
        official = {item.subcourse_id: item.total_score for item in sessions.filter(is_official=True)}
        return Response([{'subcourseId': item['subcourse_id'], 'highestScore': item['highest'],
                          'officialScore': official.get(item['subcourse_id'], 0)} for item in scores])


class FlashcardSyncView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        reviews = FlashcardReview.objects.filter(user=request.user)
        if not has_learning_access(request.user):
            reviews = reviews.filter(flashcard__subcourse__is_free=True)
        return Response([{'flashcardId': str(item.flashcard_id), 'status': item.status} for item in reviews])

    def post(self, request):
        require_study_registration(request.user)
        reviews = request.data.get('reviews', [])
        if not isinstance(reviews, list) or not 1 <= len(reviews) <= 500:
            raise FlowError('Submit between 1 and 500 card reviews.', 'invalid_reviews')
        normalized = []
        seen = set()
        for review in reviews:
            try:
                card_id = int(review['flashcardId'])
                status = review['status']
            except (TypeError, ValueError, KeyError):
                raise FlowError('One of the card reviews is invalid.', 'invalid_reviews')
            if status not in ('hard', 'normal', 'easy') or card_id in seen:
                raise FlowError('A card review is invalid or duplicated.', 'invalid_reviews')
            seen.add(card_id)
            normalized.append((card_id, status))
        cards = {card.pk: card for card in available_content(Flashcard.objects.filter(pk__in=seen, subcourse__is_active=True, subcourse__course__is_active=True), request.user)}
        if len(cards) != len(seen):
            raise FlowError('One of the reviewed cards is not available with your current access.', 'invalid_card', 403 if not has_learning_access(request.user) else 400)
        batch_id = request.data.get('batchId')
        if not batch_id:
            seed = f'{request.user.pk}:{timezone.localdate()}:' + json.dumps(normalized)
            batch_id = hashlib.sha256(seed.encode()).hexdigest()
        if not isinstance(batch_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{8,96}', batch_id):
            raise FlowError('The review batch ID is invalid.', 'invalid_batch')
        with transaction.atomic():
            batch, created = FlashcardReviewBatch.objects.get_or_create(batch_id=batch_id, defaults={'user': request.user})
            if batch.user_id != request.user.pk:
                raise FlowError('This review batch belongs to another account.', 'invalid_batch', 403)
            if not created:
                return Response({'message': 'Reviews already saved', 'xpEarned': 0, 'energyEarned': batch.energy_earned})
            month = timezone.localdate().strftime('%Y-%m')
            garden, _ = LearningGarden.objects.get_or_create(user=request.user, month=month)
            garden = LearningGarden.objects.select_for_update().get(pk=garden.pk)
            before = garden_snapshot(request.user, garden)['total_reviews'] // 10
            for card_id, status in normalized:
                FlashcardReview.objects.update_or_create(user=request.user, flashcard_id=card_id,
                    defaults={'status': status, 'last_reviewed_at': timezone.now()})
                credit_activity(request.user, 'flashcard', card_id, 0)
            batch.reviewed_count = len(normalized)
            batch.xp = 0
            if request.data.get('completed') is True and request.data.get('subcourseId'):
                subcourse = active_subcourse(request.data['subcourseId'], request.user)
                if all(card.subcourse_id == subcourse.pk for card in cards.values()) and len(cards) >= min(5, available_content(subcourse.flashcards.all(), request.user).count()):
                    batch.completed_subcourse = subcourse
            batch.save()
            snapshot = garden_snapshot(request.user, garden)
            batch.energy_earned = max(0, snapshot['total_reviews'] // 10 - before)
            batch.save(update_fields=['energy_earned'])
        return Response({'message': 'Reviews saved', 'xpEarned': 0, 'energyEarned': batch.energy_earned, 'garden': snapshot})


class DashboardView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        credits = DailyLearningCredit.objects.filter(user=request.user)
        today = timezone.localdate()
        daily = credits.filter(date=today)
        totals = credits.filter(activity_type='mcq').aggregate(xp=Sum('xp'))
        active_dates = sorted(set(credits.values_list('date', flat=True)))
        streak = 0
        cursor = today if today in active_dates else today - timedelta(days=1)
        dates_set = set(active_dates)
        while cursor in dates_set:
            streak += 1
            cursor -= timedelta(days=1)
        longest = current = 0
        previous = None
        for day in active_dates:
            current = current + 1 if previous and (day - previous).days == 1 else 1
            longest = max(longest, current)
            previous = day
        monday = today - timedelta(days=today.weekday())
        weekly = {item['date']: item for item in credits.filter(date__gte=monday).values('date').annotate(done=Count('pk'), xp=Sum('xp', filter=Q(activity_type='mcq')))}
        completed = set(StudySession.objects.filter(user=request.user, is_complete_lesson=True).values_list('subcourse_id', flat=True))
        completed.update(FlashcardReviewBatch.objects.filter(user=request.user, completed_subcourse__isnull=False).values_list('completed_subcourse_id', flat=True))
        return Response({
            'total_xp': totals['xp'] or 0, 'daily_xp': daily.filter(activity_type='mcq').aggregate(xp=Sum('xp'))['xp'] or 0,
            'daily_done': daily.count(), 'daily_goal': request.user.daily_flashcard_limit,
            'streak': streak, 'longest_streak': longest, 'completed_subcourse_ids': sorted(completed),
            'streak_unlock_days': STREAK_UNLOCK_DAYS, 'streak_rewards_unlocked': streak >= STREAK_UNLOCK_DAYS,
            'exclusive_questions': MCQQuestion.objects.filter(is_streak_exclusive=True, subcourse__is_active=True, subcourse__course__is_active=True).count(),
            'exclusive_flashcards': Flashcard.objects.filter(is_streak_exclusive=True, subcourse__is_active=True, subcourse__course__is_active=True).count(),
            'reviewed_cards': FlashcardReview.objects.filter(user=request.user).count(),
            'week': [{'date': monday + timedelta(days=index), 'done': weekly.get(monday + timedelta(days=index), {}).get('done', 0),
                      'xp': weekly.get(monday + timedelta(days=index), {}).get('xp', 0),
                      'is_today': monday + timedelta(days=index) == today} for index in range(7)],
            'server_time': timezone.now(),
        })


class LeaderboardView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        today = timezone.localdate()
        weekly = request.query_params.get('period', 'week') == 'week'
        users = get_user_model().objects.filter(is_active=True, role='student')
        xp_filter = Q(learning_credits__activity_type='mcq')
        if weekly:
            xp_filter &= Q(learning_credits__date__gte=today - timedelta(days=today.weekday()))
        users = users.annotate(xp=Sum('learning_credits__xp', filter=xp_filter)).filter(xp__gt=0).order_by('-xp', 'id')
        entries = []
        for rank, user in enumerate(users[:30], 1):
            entries.append({'rank': rank, 'user_id': user.pk, 'name': user.first_name or user.username,
                            'xp': user.xp, 'is_me': user.pk == request.user.pk,
                            'photo': request.build_absolute_uri(user.profile_photo.url) if user.profile_photo else None})
        own = users.filter(pk=request.user.pk).first()
        own_rank = None
        if own:
            own_rank = 1 + users.filter(xp__gt=own.xp).count() + users.filter(xp=own.xp, pk__lt=own.pk).count()
        return Response({'entries': entries, 'user_rank': own_rank, 'user_xp': own.xp if own else 0,
                         'period': 'week' if weekly else 'all', 'total_learners': users.count()})


def garden_snapshot(user, garden):
    year, month = map(int, garden.month.split('-'))
    reviewed = FlashcardReviewBatch.objects.filter(user=user, created_at__year=year, created_at__month=month).aggregate(total=Sum('reviewed_count'))['total'] or 0
    reviewed += garden.legacy_reviews
    return {'month': garden.month, 'growth_level': garden.growth_level, 'total_reviews': reviewed,
            'energy': max(0, reviewed // 10 - garden.growth_level),
            'available_points': max(0, min(100, reviewed // 10) - garden.growth_level),
            'cards_until_next_point': 10 - reviewed % 10}


class GardenView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get(self, request):
        month = timezone.localdate().strftime('%Y-%m')
        garden, _ = LearningGarden.objects.get_or_create(user=request.user, month=month)
        return Response(garden_snapshot(request.user, garden))

    def post(self, request):
        month = timezone.localdate().strftime('%Y-%m')
        if request.data.get('month', month) != month:
            raise FlowError('Your garden has started a new month. Refresh it to continue.', 'garden_new_month', 409)
        with transaction.atomic():
            garden, _ = LearningGarden.objects.get_or_create(user=request.user, month=month)
            garden = LearningGarden.objects.select_for_update().get(pk=garden.pk)
            data = garden_snapshot(request.user, garden)
            if 'growth_level' in request.data:
                try:
                    desired = int(request.data['growth_level'])
                except (TypeError, ValueError):
                    raise FlowError('The garden growth value is invalid.', 'invalid_growth')
                if not 0 <= desired <= min(100, data['total_reviews'] // 10):
                    raise FlowError('Review more cards to earn this growth.', 'growth_not_earned', 409)
                garden.growth_level = max(garden.growth_level, desired)
            else:
                if data['available_points'] < 1 or garden.growth_level >= 100:
                    raise FlowError('Review ten cards to earn your next Energy.', 'growth_not_earned', 409)
                garden.growth_level += 1
            garden.save(update_fields=['growth_level'])
        return Response(garden_snapshot(request.user, garden))
