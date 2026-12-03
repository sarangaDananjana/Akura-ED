import os
from datetime import datetime, timezone as datetime_timezone
from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from pymongo import MongoClient
from learning.models import StudySession, SubCourse, MCQQuestion, DailyLearningCredit, FlashcardReview, Flashcard, LearningGarden


def date_value(value):
    if isinstance(value, str):
        try: value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError: return timezone.now()
    if not isinstance(value, datetime): return timezone.now()
    return value.replace(tzinfo=datetime_timezone.utc) if value.tzinfo is None else value


class Command(BaseCommand):
    help = 'Idempotently import existing Mongo quiz/review/garden history into Django. Does not grant billing access.'

    def handle(self, *args, **options):
        uri = os.environ.get('MONGO_URI')
        if not uri: raise CommandError('Set MONGO_URI for the existing progress database.')
        client = MongoClient(uri, serverSelectionTimeoutMS=3000)
        try:
            database = client['edtech_progress_db']
            client.admin.command('ping')
        except Exception:
            client.close(); raise CommandError('Could not connect to the existing progress database.')
        imported = {'quizzes': 0, 'reviews': 0, 'gardens': 0}
        try:
            for data in database['QuizSessions'].find({'status': 'completed'}):
                user = get_user_model().objects.filter(pk=data.get('userId')).first()
                quiz_id = str(data.get('quizId', ''))
                if not user or not quiz_id.startswith('subcourse_'): continue
                lesson = SubCourse.objects.filter(pk=quiz_id.removeprefix('subcourse_')).first()
                if not lesson: continue
                timestamp = date_value(data.get('startTime'))
                answers = data.get('answers', [])
                with transaction.atomic():
                    session, created = StudySession.objects.get_or_create(session_id=str(data['_id']), defaults={
                        'user': user, 'subcourse': lesson, 'started_at': timestamp, 'completed_at': timestamp,
                        'answers': answers, 'total_score': max(0, int(data.get('totalScore', 0))),
                        'is_official': data.get('attemptNumber') == 1, 'is_complete_lesson': len(answers) >= min(5, lesson.mcqs.count()),
                    })
                    if not created: continue
                    for answer in answers:
                        try: question_id = int(answer['questionId'])
                        except (KeyError, ValueError, TypeError): continue
                        if not MCQQuestion.objects.filter(pk=question_id, subcourse=lesson).exists(): continue
                        xp = 10 if answer.get('isCorrect') else 2
                        credit, created_credit = DailyLearningCredit.objects.get_or_create(user=user, activity_type='mcq', activity_id=question_id,
                            date=timezone.localdate(timestamp), defaults={'xp': xp})
                        if not created_credit and xp > credit.xp: credit.xp = xp; credit.save(update_fields=['xp'])
                    imported['quizzes'] += 1
            for data in database['FlashcardProgress'].find({}):
                user = get_user_model().objects.filter(pk=data.get('userId')).first()
                card = Flashcard.objects.filter(pk=data.get('flashcardId')).first()
                status = data.get('status')
                if user and card and status in ('hard', 'normal', 'easy'):
                    _, created = FlashcardReview.objects.get_or_create(user=user, flashcard=card,
                        defaults={'status': status, 'last_reviewed_at': date_value(data.get('lastReviewed', data.get('lastUpdated')))})
                    imported['reviews'] += int(created)
            for data in database['LearningTreeProgress'].find({}):
                user = get_user_model().objects.filter(pk=data.get('userId')).first()
                if not user: continue
                month = None
                for format in ('%Y-%m', '%B %Y', '%B%Y', '%Y-%m-%d'):
                    try: month = datetime.strptime(str(data.get('treeMonth')), format).strftime('%Y-%m'); break
                    except ValueError: pass
                if not month: continue
                level = max(0, min(100, int(data.get('scoredPoints', 0))))
                garden, created = LearningGarden.objects.get_or_create(user=user, month=month,
                    defaults={'growth_level': level, 'legacy_reviews': level * 10})
                if not created and level > garden.growth_level:
                    garden.growth_level = level; garden.legacy_reviews = max(garden.legacy_reviews, level * 10); garden.save()
                imported['gardens'] += int(created)
        finally:
            client.close()
        self.stdout.write(f'Imported history: {imported}. Existing enrollments and subscription billing were not changed.')
