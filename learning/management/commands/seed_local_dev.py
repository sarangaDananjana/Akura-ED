"""Create repeatable sample accounts and lessons only in the local database."""

from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from learning.models import Course, Domain, Flashcard, MCQOption, MCQQuestion, SubCourse
from subscriptions.models import Subscription


class Command(BaseCommand):
    help = 'Seed local test accounts and arithmetic lessons; refuses other databases.'

    def handle(self, *args, **options):
        database = settings.DATABASES['default']
        expected_database = settings.BASE_DIR / '.local' / 'development.sqlite3'
        if (
            settings.SETTINGS_MODULE != 'backend.local_settings'
            or not settings.DEBUG
            or settings.IDEAMART_ENABLED
            or database['ENGINE'] != 'django.db.backends.sqlite3'
            or Path(database['NAME']).resolve() != expected_database.resolve()
        ):
            raise CommandError('Use --settings=backend.local_settings with the local SQLite database.')

        with transaction.atomic():
            user_model = get_user_model()
            accounts = {}
            for username, is_admin in (('localstudent', False), ('localadmin', True)):
                user, created = user_model.objects.get_or_create(
                    username=username,
                    defaults={
                        'email': f'{username}@example.test',
                        'first_name': 'Local Admin' if is_admin else 'Local Student',
                        'is_staff': is_admin,
                        'is_superuser': is_admin,
                        'role': 'admin' if is_admin else 'student',
                    },
                )
                if user.email != f'{username}@example.test':
                    raise CommandError(f'{username} already belongs to another account; nothing was changed.')
                if created:
                    user.set_password('AkuraLocal123!')
                    user.save(update_fields=['password'])
                accounts[username] = user

            # A local access grant for testing lessons, without a provider identity or charge.
            subscription, _ = Subscription.objects.get_or_create(
                user=accounts['localstudent'],
                defaults={'phone_number': '94000000000'},
            )
            subscription.status = Subscription.Status.ACTIVE
            subscription.paid_through = timezone.now() + timedelta(days=30)
            subscription.provider_registered = False
            subscription.renewal_enabled = False
            subscription.next_billing_at = None
            subscription.save()

            domain, _ = Domain.objects.get_or_create(
                title='[LOCAL TEST] School subjects',
                defaults={'description': 'Sample content for testing on this PC.'},
            )
            course, _ = Course.objects.get_or_create(
                domain=domain,
                title='[LOCAL TEST] Mathematics',
                defaults={'description': 'A sample arithmetic course.', 'icon': 'calculate'},
            )
            lesson, _ = SubCourse.objects.get_or_create(
                course=course,
                title='Basic arithmetic (local test)',
                defaults={'description': 'Seven questions, review cards, and three streak rewards.', 'is_free': True, 'icon': 'calculate'},
            )
            questions = (
                ('What is 2 + 3?', '5', ('4', '6', '7')),
                ('What is 9 - 4?', '5', ('3', '4', '6')),
                ('What is 3 x 4?', '12', ('7', '9', '16')),
                ('What is 12 divided by 3?', '4', ('2', '3', '6')),
                ('What is 10 + 15?', '25', ('15', '20', '30')),
                ('What is half of 20?', '10', ('5', '15', '40')),
                ('What is 7 x 3?', '21', ('10', '18', '24')),
            )
            for index, (text, answer, wrong_answers) in enumerate(questions):
                Flashcard.objects.get_or_create(
                    subcourse=lesson,
                    question_text=text,
                    defaults={'answer': answer, 'answer_text': answer, 'order': index},
                )
                question, _ = MCQQuestion.objects.get_or_create(subcourse=lesson, text=text)
                for option in (answer, *wrong_answers):
                    MCQOption.objects.get_or_create(
                        question=question,
                        text=option,
                        defaults={'is_correct': option == answer},
                    )

            for index, (text, answer, wrong_answers) in enumerate((
                ('[STREAK REWARD] What is 25% of 80?', '20', ('10', '25', '40')),
                ('[STREAK REWARD] What is 3 squared?', '9', ('3', '6', '12')),
                ('[STREAK REWARD] What is 1/4 + 1/4?', '1/2', ('1/4', '1/8', '1')),
            ), 7):
                Flashcard.objects.get_or_create(subcourse=lesson, question_text=text,
                    defaults={'answer': answer, 'answer_text': answer, 'order': index, 'is_streak_exclusive': True})
                question, _ = MCQQuestion.objects.get_or_create(subcourse=lesson, text=text, defaults={'is_streak_exclusive': True})
                for option in (answer, *wrong_answers):
                    MCQOption.objects.get_or_create(question=question, text=option, defaults={'is_correct': option == answer})

        self.stdout.write(self.style.SUCCESS('Local sample accounts and lesson are ready. Existing progress is kept.'))
        self.stdout.write('Student: localstudent | Admin: localadmin | Initial password: AkuraLocal123!')
        self.stdout.write('In the app, select "Use my existing username". SMS and billing are disabled locally.')
