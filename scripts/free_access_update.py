from pathlib import Path
root = Path(__file__).resolve().parents[1]
path = root / 'learning/views.py'
text = path.read_text(encoding='utf-8')
text = text.replace("queryset = SubCourse.objects.filter(is_active=True).order_by('priority')", "queryset = SubCourse.objects.filter(is_active=True, course__is_active=True).order_by('priority')\n        if not has_learning_access(self.request.user):\n            queryset = queryset.filter(is_free=True)")
start = text.index('class ReadOnlyFlashcardViewSet')
end = text.index('class EnrollmentView')
section = text[start:end].replace('permission_classes = [permissions.IsAuthenticated, HasLearningAccess]', 'permission_classes = [permissions.IsAuthenticated]')
text = text[:start] + section + text[end:]
start = text.index('class ReadOnlyCourseViewSet')
end = text.index('class ReadOnlySubCourseViewSet')
section = text[start:end].replace('queryset = super().get_queryset()', "queryset = super().get_queryset()\n        if not has_learning_access(self.request.user):\n            queryset = queryset.filter(subcourses__is_free=True, subcourses__is_active=True).distinct()")
text = text[:start] + section + text[end:]
path.write_text(text, encoding='utf-8')

path = root / 'learning/study_views.py'
text = path.read_text(encoding='utf-8')
text = text.replace('from subscriptions.permissions import HasLearningAccess', 'from subscriptions.permissions import has_learning_access, has_subcourse_access')
text = text.replace('permission_classes = [permissions.IsAuthenticated, HasLearningAccess]', 'permission_classes = [permissions.IsAuthenticated]')
text = text.replace('def active_subcourse(subcourse_id):', 'def active_subcourse(subcourse_id, user=None):')
text = text.replace('return SubCourse.objects.get(pk=int(subcourse_id), is_active=True, course__is_active=True)', '''subcourse = SubCourse.objects.get(pk=int(subcourse_id), is_active=True, course__is_active=True)
        if user is not None and not has_subcourse_access(user, subcourse):
            raise FlowError('A current Podda + payment is required for this lesson.', 'subscription_required', 403)
        return subcourse''')
text = text.replace('active_subcourse(match.group(1))', 'active_subcourse(match.group(1), request.user)')
text = text.replace("active_subcourse(request.data.get('subcourseId'))", "active_subcourse(request.data.get('subcourseId'), request.user)")
text = text.replace('active_subcourse(session.subcourse_id)', 'active_subcourse(session.subcourse_id, request.user)')
text = text.replace("active_subcourse(request.data['subcourseId'])", "active_subcourse(request.data['subcourseId'], request.user)")
text = text.replace('if session and session.completed_at:', 'if session:\n                active_subcourse(session.subcourse_id, request.user)\n            if session and session.completed_at:')
text = text.replace("scores = StudySession.objects.filter(user=request.user, completed_at__isnull=False).values('subcourse_id').annotate(highest=Max('total_score'))", "sessions = StudySession.objects.filter(user=request.user, completed_at__isnull=False)\n        if not has_learning_access(request.user):\n            sessions = sessions.filter(subcourse__is_free=True)\n        scores = sessions.values('subcourse_id').annotate(highest=Max('total_score'))")
text = text.replace('for item in StudySession.objects.filter(user=request.user, is_official=True, completed_at__isnull=False)', 'for item in sessions.filter(is_official=True)')
text = text.replace("return Response([{'flashcardId': str(item.flashcard_id), 'status': item.status}\n                         for item in FlashcardReview.objects.filter(user=request.user)])", "reviews = FlashcardReview.objects.filter(user=request.user)\n        if not has_learning_access(request.user):\n            reviews = reviews.filter(flashcard__subcourse__is_free=True)\n        return Response([{'flashcardId': str(item.flashcard_id), 'status': item.status} for item in reviews])")
text = text.replace("raise FlowError('One of the reviewed cards is no longer available.', 'invalid_card')", "raise FlowError('One of the reviewed cards is not available with your current access.', 'invalid_card', 403)")
path.write_text(text, encoding='utf-8')
