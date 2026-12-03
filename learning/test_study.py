from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from subscriptions.models import Subscription
from .models import Course, SubCourse, MCQQuestion, MCQOption, Flashcard, DailyLearningCredit, FlashcardReviewBatch, Question


class StudyFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='learner')
        Subscription.objects.create(user=self.user, phone_number='94771234567', paid_through=timezone.now() + timedelta(hours=24),
                                    provider_registered=True, renewal_enabled=True, status='active')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.course = Course.objects.create(title='Science', price='500.00')
        self.lesson = SubCourse.objects.create(course=self.course, title='Cells')
        self.answers = []
        for index in range(3):
            question = MCQQuestion.objects.create(subcourse=self.lesson, text=f'Question {index}')
            correct = MCQOption.objects.create(question=question, text='Correct', is_correct=True)
            wrong = MCQOption.objects.create(question=question, text='Wrong', is_correct=False)
            self.answers.append((question, correct, wrong))
        self.cards = [Flashcard.objects.create(subcourse=self.lesson, question_text=f'Card {i}', answer='Answer') for i in range(3)]

    def start(self):
        return self.client.post('/api/learning/api/quiz/start', {'quizId': f'subcourse_{self.lesson.pk}'}, format='json').data['sessionId']

    def submit(self, session, correct=True, **extra):
        return self.client.post('/api/learning/api/quiz/submit', {'sessionId': session,
            'answers': [{'questionId': question.pk, 'selectedOptionId': right.pk if correct else wrong.pk, 'isCorrect': True}
                        for question, right, wrong in self.answers], **extra}, format='json')

    def test_server_grades_answers_instead_of_trusting_client_correctness(self):
        result = self.submit(self.start(), correct=False)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['totalScore'], 0)
        self.assertEqual(result.data['xpEarned'], 6)

    def test_repeat_submission_is_idempotent(self):
        session = self.start()
        first = self.submit(session)
        second = self.submit(session)
        self.assertEqual(first.data, second.data)
        self.assertEqual(DailyLearningCredit.objects.count(), 3)

    def test_repeating_correct_questions_cannot_farm_extra_xp_on_same_day(self):
        self.assertEqual(self.submit(self.start()).data['xpEarned'], 30)
        self.assertEqual(self.submit(self.start()).data['xpEarned'], 0)
        self.assertEqual(self.client.get('/api/learning/dashboard/').data['total_xp'], 30)

    def test_another_user_cannot_submit_someone_elses_session(self):
        session = self.start()
        other = get_user_model().objects.create_user(username='other')
        Subscription.objects.create(user=other, phone_number='94771234568', paid_through=timezone.now() + timedelta(days=1))
        self.client.force_authenticate(other)
        self.assertEqual(self.submit(session).status_code, 403)

    def test_offline_answers_are_graded_and_idempotent(self):
        result = self.submit('offline_test_session_1234', subcourseId=self.lesson.pk)
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.data['isOfficial'])
        self.assertEqual(self.submit('offline_test_session_1234', subcourseId=self.lesson.pk).data, result.data)

    def test_repeated_question_id_is_rejected(self):
        session = self.start()
        question, right, _ = self.answers[0]
        answer = {'questionId': question.pk, 'selectedOptionId': right.pk}
        result = self.client.post('/api/learning/api/quiz/submit', {'sessionId': session, 'answers': [answer, answer]}, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertEqual(DailyLearningCredit.objects.count(), 0)

    def test_option_from_another_question_is_rejected(self):
        session = self.start()
        result = self.client.post('/api/learning/api/quiz/submit', {'sessionId': session,
            'answers': [{'questionId': self.answers[0][0].pk, 'selectedOptionId': self.answers[1][1].pk}]}, format='json')
        self.assertEqual(result.status_code, 400)

    def test_flashcard_batch_deduplicates_and_updates_real_progress(self):
        payload = {'batchId': 'test_card_batch_123', 'subcourseId': self.lesson.pk, 'completed': True,
                   'reviews': [{'flashcardId': card.pk, 'status': 'easy'} for card in self.cards]}
        first = self.client.post('/api/learning/api/flashcards/sync', payload, format='json')
        self.client.post('/api/learning/api/flashcards/sync', payload, format='json')
        self.assertEqual(first.data['xpEarned'], 0)
        self.assertEqual(FlashcardReviewBatch.objects.count(), 1)
        data = self.client.get('/api/learning/dashboard/').data
        self.assertEqual(data['daily_done'], 3)
        self.assertEqual(data['streak'], 1)
        self.assertIn(self.lesson.pk, data['completed_subcourse_ids'])

    def test_expired_subscription_cannot_download_content_or_start_lesson(self):
        self.user.subscription.paid_through = timezone.now() - timedelta(seconds=1)
        self.user.subscription.save()
        response = self.client.get('/api/learning/mcqs/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])
        self.assertEqual(self.client.post('/api/learning/api/quiz/start', {'quizId': f'subcourse_{self.lesson.pk}'}).status_code, 403)

    def test_subscription_unlocks_all_subjects_without_purchase_records(self):
        self.assertEqual(self.client.get('/api/learning/mcqs/').status_code, 200)
        response = self.client.post('/api/learning/enroll/', {'course_id': self.course.pk})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.user.enrollments.get().amount_paid, 0)

    def test_subscriber_can_ask_teacher_without_course_enrollment(self):
        response = self.client.post('/api/learning/student-questions/', {'course': self.course.pk, 'text': 'Please explain this question.',
                                   'is_answered': True, 'answer_text': 'Fake answer'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        question = Question.objects.get()
        self.assertEqual(question.student_id, self.user.pk)
        self.assertFalse(question.is_answered)
        self.assertFalse(question.answer_text)

    def test_empty_leaderboard_does_not_invent_learners(self):
        self.assertEqual(self.client.get('/api/learning/leaderboard/').data['entries'], [])

    def test_leaderboard_uses_server_credited_xp(self):
        self.submit(self.start())
        data = self.client.get('/api/learning/leaderboard/').data
        self.assertEqual(data['user_rank'], 1)
        self.assertEqual(data['entries'][0]['xp'], 30)

    def test_garden_growth_requires_completed_review_credit(self):
        self.assertEqual(self.client.post('/api/learning/garden/', {}, format='json').status_code, 409)
        for index in range(4):
            self.client.post('/api/learning/api/flashcards/sync', {'batchId': f'garden_batch_{index}',
                'reviews': [{'flashcardId': card.pk, 'status': 'easy'} for card in self.cards]}, format='json')
        self.assertEqual(self.client.get('/api/learning/garden/').data['available_points'], 1)
        response = self.client.post('/api/learning/garden/', {}, format='json')
        self.assertEqual(response.data['growth_level'], 1)
        self.assertEqual(response.data['available_points'], 0)

    def test_offline_garden_sync_cannot_claim_unearned_levels(self):
        self.assertEqual(self.client.post('/api/learning/garden/', {'growth_level': 50}, format='json').status_code, 409)

    def unlock_streak(self):
        today = timezone.localdate()
        for offset in range(3):
            DailyLearningCredit.objects.create(user=self.user, activity_type='flashcard', activity_id=10000 + offset,
                                              date=today - timedelta(days=offset), xp=0)

    def exclusive_content(self):
        question = MCQQuestion.objects.create(subcourse=self.lesson, text='Exclusive question', is_streak_exclusive=True)
        option = MCQOption.objects.create(question=question, text='Exclusive answer', is_correct=True)
        card = Flashcard.objects.create(subcourse=self.lesson, question_text='Exclusive card', is_streak_exclusive=True)
        return question, option, card

    def test_flashcards_earn_energy_without_leaderboard_xp_including_legacy_credits(self):
        DailyLearningCredit.objects.create(user=self.user, activity_type='flashcard', activity_id=999, date=timezone.localdate(), xp=5)
        dashboard = self.client.get('/api/learning/dashboard/').data
        self.assertEqual(dashboard['total_xp'], 0)
        self.assertEqual(dashboard['daily_xp'], 0)
        self.assertEqual(self.client.get('/api/learning/leaderboard/').data['entries'], [])
        self.assertEqual(dashboard['daily_done'], 1)

    def test_energy_crossing_and_replayed_batch_are_idempotent(self):
        cards = [Flashcard.objects.create(subcourse=self.lesson, question_text=f'Energy {index}') for index in range(10)]
        payload = {'batchId': 'energy_crossing_1234', 'reviews': [{'flashcardId': card.pk, 'status': 'easy'} for card in cards]}
        first = self.client.post('/api/learning/api/flashcards/sync', payload, format='json')
        second = self.client.post('/api/learning/api/flashcards/sync', payload, format='json')
        self.assertEqual(first.data['energyEarned'], 1)
        self.assertEqual(second.data['energyEarned'], 1)
        self.assertEqual(first.data['xpEarned'], 0)
        self.assertEqual(self.client.get('/api/learning/garden/').data['energy'], 1)
        grown = self.client.post('/api/learning/garden/', {}, format='json').data
        self.assertEqual(grown['energy'], 0)
        self.assertEqual(grown['growth_level'], 1)

    def test_exclusive_content_is_hidden_before_three_days_and_unlocked_after(self):
        question, _, card = self.exclusive_content()
        self.assertNotIn(question.pk, [item['id'] for item in self.client.get('/api/learning/mcqs/').data])
        self.assertNotIn(card.pk, [item['id'] for item in self.client.get('/api/learning/flashcards/').data])
        self.assertFalse(self.client.get('/api/learning/dashboard/').data['streak_rewards_unlocked'])
        self.unlock_streak()
        self.assertIn(question.pk, [item['id'] for item in self.client.get('/api/learning/mcqs/').data])
        self.assertIn(card.pk, [item['id'] for item in self.client.get('/api/learning/flashcards/').data])
        self.assertTrue(self.client.get('/api/learning/dashboard/').data['streak_rewards_unlocked'])

    def test_offline_submissions_cannot_bypass_the_streak_content_lock(self):
        question, option, card = self.exclusive_content()
        result = self.client.post('/api/learning/api/quiz/submit', {'sessionId': 'offline_exclusive_1234', 'subcourseId': self.lesson.pk,
            'answers': [{'questionId': question.pk, 'selectedOptionId': option.pk}]}, format='json')
        self.assertEqual(result.status_code, 400)
        result = self.client.post('/api/learning/api/flashcards/sync', {'batchId': 'locked_review_1234',
            'reviews': [{'flashcardId': card.pk, 'status': 'easy'}]}, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertEqual(FlashcardReviewBatch.objects.count(), 0)

    def test_unlock_adds_exclusive_questions_to_the_normal_test(self):
        question, _, _ = self.exclusive_content()
        self.unlock_streak()
        response = self.client.post('/api/learning/api/quiz/start', {'quizId': f'subcourse_{self.lesson.pk}'}, format='json')
        self.assertIn(question.pk, response.data['questionIds'])
        self.assertEqual(len(response.data['questionIds']), 4)

    def test_streak_expiry_removes_reward_access(self):
        self.unlock_streak()
        DailyLearningCredit.objects.filter(user=self.user).update(date=timezone.localdate() - timedelta(days=4))
        self.exclusive_content()
        dashboard = self.client.get('/api/learning/dashboard/').data
        self.assertEqual(dashboard['streak'], 0)
        self.assertFalse(dashboard['streak_rewards_unlocked'])
        self.assertEqual(len(self.client.get('/api/learning/mcqs/').data), 3)

    def test_weekly_leaderboard_excludes_older_xp_and_flashcard_xp(self):
        today = timezone.localdate()
        monday = today - timedelta(days=today.weekday())
        DailyLearningCredit.objects.create(user=self.user, activity_type='mcq', activity_id=999, date=monday-timedelta(days=1), xp=10)
        DailyLearningCredit.objects.create(user=self.user, activity_type='flashcard', activity_id=999, date=today, xp=5)
        self.assertEqual(self.client.get('/api/learning/leaderboard/').data['user_xp'], 0)
        self.assertEqual(self.client.get('/api/learning/leaderboard/?period=all').data['user_xp'], 10)
