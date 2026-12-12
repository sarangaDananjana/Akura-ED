from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from subscriptions.models import Subscription, Charge
from .models import Course, SubCourse, MCQQuestion, MCQOption, Flashcard


class FreeAccessTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='free-student')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.sub = Subscription.objects.create(user=self.user, phone_number='94771234567',
                                               provider_registered=True, provider_subscription_status='REGISTERED')
        course = Course.objects.create(title='Science')
        self.free = SubCourse.objects.create(course=course, title='Free lesson', is_free=True)
        self.paid = SubCourse.objects.create(course=course, title='Paid lesson', is_free=False)
        for unit in (self.free, self.paid):
            question = MCQQuestion.objects.create(subcourse=unit, text=unit.title)
            MCQOption.objects.create(question=question, text='Correct', is_correct=True)
            Flashcard.objects.create(subcourse=unit, question_text=unit.title, answer='Answer')

    def test_free_users_get_the_full_active_roadmap_without_paid_content(self):
        paid_only = Course.objects.create(title='History')
        paid_unit = SubCourse.objects.create(course=paid_only, title='Paid-only lesson')
        inactive_course = Course.objects.create(title='Draft course', is_active=False)
        SubCourse.objects.create(course=inactive_course, title='Draft lesson', is_free=True)
        SubCourse.objects.create(course=self.free.course, title='Hidden lesson', is_active=False)

        for route in ('courses', 'shop/courses'):
            response = self.client.get(f'/api/learning/{route}/')
            self.assertEqual(response.status_code, 200)
            self.assertCountEqual([item['id'] for item in response.data], [self.free.course_id, paid_only.pk])
        response = self.client.get('/api/learning/subcourses/')
        self.assertCountEqual([item['id'] for item in response.data], [self.free.pk, self.paid.pk, paid_unit.pk])
        detail = self.client.get(f'/api/learning/subcourses/{self.paid.pk}/')
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.data['is_free'])
        for endpoint, item in (('flashcards', self.paid.flashcards.first()), ('mcqs', self.paid.mcqs.first())):
            response = self.client.get(f'/api/learning/{endpoint}/')
            self.assertEqual([item['subcourse'] for item in response.data], [self.free.pk])
            response = self.client.get(f'/api/learning/{endpoint}/?subcourse_id={self.paid.pk}')
            self.assertEqual(response.data, [])
            self.assertEqual(self.client.get(f'/api/learning/{endpoint}/{item.pk}/').status_code, 404)

    def test_free_quiz_works_and_paid_quiz_cannot_be_started_or_submitted_offline(self):
        response = self.client.post('/api/learning/api/quiz/start', {'quizId': f'subcourse_{self.free.pk}'}, format='json')
        self.assertEqual(response.status_code, 200)
        question = self.free.mcqs.first()
        answer = {'questionId': question.pk, 'selectedOptionId': question.options.first().pk}
        self.assertEqual(self.client.post('/api/learning/api/quiz/submit', {'sessionId': response.data['sessionId'], 'answers': [answer]}, format='json').status_code, 200)
        self.assertEqual(self.client.post('/api/learning/api/quiz/start', {'quizId': f'subcourse_{self.paid.pk}'}, format='json').status_code, 403)
        self.assertEqual(self.client.post('/api/learning/api/quiz/submit', {'sessionId': 'offline_paid_attempt_123', 'subcourseId': self.paid.pk, 'answers': [answer]}, format='json').status_code, 403)

    def test_free_reviews_are_saved_but_paid_review_injection_is_denied(self):
        def review(unit, batch):
            return self.client.post('/api/learning/api/flashcards/sync', {
                'reviews': [{'flashcardId': unit.flashcards.first().pk, 'status': 'hard'}], 'batchId': batch}, format='json')
        self.assertEqual(review(self.free, 'free_batch_1234').status_code, 200)
        self.assertEqual(review(self.paid, 'paid_batch_1234').status_code, 403)

    def test_payment_unlocks_content_and_expiry_leaves_the_roadmap_visible(self):
        sub = self.sub
        sub.paid_through = timezone.now() + timedelta(hours=12)
        sub.renewal_enabled = True
        sub.save()
        self.assertEqual(len(self.client.get('/api/learning/flashcards/').data), 2)
        sub.paid_through = timezone.now() - timedelta(seconds=1)
        sub.save()
        self.user.refresh_from_db()
        self.assertEqual(len(self.client.get('/api/learning/subcourses/').data), 2)
        content = self.client.get('/api/learning/flashcards/').data
        self.assertEqual([row['subcourse'] for row in content], [self.free.pk])

    def test_registered_insufficient_balance_is_reported_without_granting_access(self):
        sub = self.sub
        sub.renewal_enabled = True
        sub.save()
        Charge.objects.create(subscription=sub, amount='6.00', period_start=timezone.now(), status='failed', provider_status_code='E1378')
        self.user.refresh_from_db()
        response = self.client.get('/api/subscriptions/me/')
        self.assertTrue(response.data['provider_registered'])
        self.assertFalse(response.data['has_access'])
        self.assertEqual(response.data['payment_issue'], 'insufficient_balance')

    def test_nonregistered_student_can_browse_but_cannot_download_or_study_even_if_paid(self):
        self.sub.paid_through = timezone.now() + timedelta(hours=12)
        question = self.free.mcqs.first()
        for status in ('TEMPORARY BLOCKED', 'PENDING CHARGE', 'UNREGISTERED', 'PENDING'):
            with self.subTest(status=status):
                self.sub.record_provider_status(status)
                self.sub.save()
                self.user.refresh_from_db()
                self.assertEqual(len(self.client.get('/api/learning/subcourses/').data), 2)
                for route in ('flashcards', 'mcqs'):
                    self.assertEqual(self.client.get(f'/api/learning/{route}/').data, [])
                attempts = (
                    ('quiz/start', {'quizId': f'subcourse_{self.free.pk}'}),
                    ('quiz/submit', {
                        'sessionId': 'offline_registration_test',
                        'subcourseId': self.free.pk,
                        'answers': [{'questionId': question.pk, 'selectedOptionId': question.options.first().pk}],
                    }),
                    ('flashcards/sync', {
                        'reviews': [{'flashcardId': self.free.flashcards.first().pk, 'status': 'easy'}],
                    }),
                )
                for route, payload in attempts:
                    response = self.client.post(f'/api/learning/api/{route}', payload, format='json')
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.data['code'], 'study_registration_required')
