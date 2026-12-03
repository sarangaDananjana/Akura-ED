from django.db import models
from django.utils import timezone
import uuid
from django.conf import settings
from users.models import CustomUser


class Domain(models.Model):
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    priority = models.IntegerField(default=0, help_text="Priority for ordering. Lower numbers appear first.")

    class Meta:
        ordering = ['priority']

    def __str__(self):
        return self.title


class Course(models.Model):
    domain = models.ForeignKey(Domain, related_name='courses', on_delete=models.CASCADE, null=True, blank=True)
    title = models.CharField(max_length=255,default="none")
    description = models.TextField(blank=True, default="none")
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Price of the course.")
    icon = models.CharField(max_length=100, blank=True, null=True)
    teachers = models.ManyToManyField(CustomUser, related_name='taught_courses', limit_choices_to={'role': 'teacher'}, blank=True)
    is_active = models.BooleanField(default=True)
    priority = models.IntegerField(default=0, help_text="Priority for ordering. Lower numbers appear first.")

    class Meta:
        ordering = ['priority']

    def __str__(self):
        return self.title


class SubCourse(models.Model):
    course = models.ForeignKey(Course, related_name='subcourses', on_delete=models.CASCADE, null=True, blank=True)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    is_free = models.BooleanField(default=False, help_text="If True, this sub-course is free even if the parent course is paid.")
    icon = models.CharField(max_length=100, blank=True, null=True)
    is_active = models.BooleanField(default=True)
    priority = models.IntegerField(default=0, help_text="Priority for ordering. Lower numbers appear first.")

    class Meta:
        ordering = ['priority']

    def __str__(self):
        return self.title


class Flashcard(models.Model):
    is_streak_exclusive = models.BooleanField(default=False, help_text='Unlocks with a 3-day study streak.')
    subcourse = models.ForeignKey(
        SubCourse, related_name='flashcards', on_delete=models.CASCADE)

    # Question fields (supports multi-media data entry)
    question_text = models.TextField()
    question_image = models.ImageField(
        upload_to='flashcards/images/', blank=True, null=True)
    question_voice = models.FileField(
        upload_to='flashcards/audio/', blank=True, null=True)

    # Answer fields
    answer = models.TextField(blank=True, null=True)
    answer_text = models.TextField(blank=True, null=True)
    answer_image = models.ImageField(
        upload_to='flashcards/images/', blank=True, null=True)
    answer_voice = models.FileField(
        upload_to='flashcards/audio/', blank=True, null=True)

    order = models.IntegerField(default=0, help_text="Order in the sequence")

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f"Flashcard: {self.question_text[:30]}"


class MCQQuestion(models.Model):
    is_streak_exclusive = models.BooleanField(default=False, help_text='Unlocks with a 3-day study streak.')
    """Used for evaluating flashcard knowledge after 5 cards."""
    subcourse = models.ForeignKey(
        SubCourse, related_name='mcqs', on_delete=models.CASCADE)
    text = models.TextField()
    image = models.ImageField(upload_to='mcqs/images/', blank=True, null=True)
    voice = models.FileField(upload_to='mcqs/audio/', blank=True, null=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f"MCQ: {self.text[:30]}"


class MCQOption(models.Model):
    """Dynamic options allowing admin to add/remove rows easily."""
    question = models.ForeignKey(
        MCQQuestion, related_name='options', on_delete=models.CASCADE)
    text = models.CharField(max_length=255, blank=True, null=True)
    image = models.ImageField(upload_to='mcqs/options/', blank=True, null=True)
    is_correct = models.BooleanField(default=False)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f"Option for {self.question.id}"

class Enrollment(models.Model):
    """Tracks which user is enrolled in which course or sub-course."""
    user = models.ForeignKey(CustomUser, related_name='enrollments', on_delete=models.CASCADE)
    course = models.ForeignKey(Course, related_name='enrollments', on_delete=models.CASCADE, null=True, blank=True)
    subcourse = models.ForeignKey(SubCourse, related_name='enrollments', on_delete=models.CASCADE, null=True, blank=True)
    enrolled_at = models.DateTimeField(auto_now_add=True)
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)

    class Meta:
        # User shouldn't be enrolled multiple times in the exact same configuration
        unique_together = ('user', 'course', 'subcourse')

    def __str__(self):
        target = self.course.title if self.course else (self.subcourse.title if self.subcourse else "Unknown")
        return f"{self.user.username} enrolled in {target}"


class Banner(models.Model):
    """Model to store banners for the application."""
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='banners/', blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title


class Question(models.Model):
    course = models.ForeignKey(Course, related_name='questions', on_delete=models.CASCADE)
    student = models.ForeignKey(CustomUser, related_name='asked_questions', on_delete=models.CASCADE)
    text = models.TextField()
    is_answered = models.BooleanField(default=False)
    answer_text = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    def __str__(self):
        return f"Question by {self.student.username} on {self.course.title}"

class LearningTree(models.Model):
    tree_name = models.CharField(max_length=255)
    tree_month = models.CharField(max_length=100)
    tree_file = models.FileField(upload_to='learning_trees/')

    def __str__(self):
        return f"{self.tree_name} - {self.tree_month}"


def study_session_id():
    return 'session_' + uuid.uuid4().hex


class StudySession(models.Model):
    session_id = models.CharField(max_length=96, unique=True, default=study_session_id)
    user = models.ForeignKey(CustomUser, related_name='study_sessions', on_delete=models.CASCADE)
    subcourse = models.ForeignKey(SubCourse, related_name='study_sessions', on_delete=models.CASCADE)
    question_ids = models.JSONField(default=list)
    answers = models.JSONField(default=list)
    total_score = models.PositiveIntegerField(default=0)
    xp = models.PositiveIntegerField(default=0)
    is_official = models.BooleanField(default=False)
    is_offline = models.BooleanField(default=False)
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)
    is_complete_lesson = models.BooleanField(default=False)


class DailyLearningCredit(models.Model):
    user = models.ForeignKey(CustomUser, related_name='learning_credits', on_delete=models.CASCADE)
    activity_type = models.CharField(max_length=16, choices=[('mcq', 'MCQ'), ('flashcard', 'Flashcard')])
    activity_id = models.PositiveBigIntegerField()
    date = models.DateField()
    xp = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'activity_type', 'activity_id', 'date'],
                                               name='one_learning_credit_per_item_per_day')]


class FlashcardReview(models.Model):
    user = models.ForeignKey(CustomUser, related_name='flashcard_reviews', on_delete=models.CASCADE)
    flashcard = models.ForeignKey(Flashcard, related_name='reviews', on_delete=models.CASCADE)
    status = models.CharField(max_length=12, choices=[('hard', 'Hard'), ('normal', 'Normal'), ('easy', 'Easy')])
    last_reviewed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'flashcard'], name='unique_user_flashcard_review')]


class FlashcardReviewBatch(models.Model):
    energy_earned = models.PositiveIntegerField(default=0)
    batch_id = models.CharField(max_length=96, unique=True)
    user = models.ForeignKey(CustomUser, related_name='flashcard_batches', on_delete=models.CASCADE)
    completed_subcourse = models.ForeignKey(SubCourse, null=True, blank=True, on_delete=models.SET_NULL)
    reviewed_count = models.PositiveIntegerField(default=0)
    xp = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)


class LearningGarden(models.Model):
    user = models.ForeignKey(CustomUser, related_name='learning_gardens', on_delete=models.CASCADE)
    month = models.CharField(max_length=7)
    growth_level = models.PositiveSmallIntegerField(default=0)
    legacy_reviews = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'month'], name='unique_user_monthly_garden')]
