import os
from datetime import datetime, timedelta, timezone as dt_timezone
from django.utils import timezone
import uuid
from pymongo import MongoClient, UpdateOne
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.views import APIView
from rest_framework.response import Response

import csv
import io
from .models import Domain, Course, SubCourse, Flashcard, MCQQuestion, MCQOption, Enrollment, Banner, LearningTree
from django.db.models import Q
from django.db import transaction
from subscriptions.permissions import HasLearningAccess, has_learning_access
from .serializers import (
    DomainSerializer, CourseSerializer, SubCourseSerializer, FlashcardSerializer,
    MCQQuestionSerializer, MCQOptionSerializer, ShopCourseSerializer, BannerSerializer,
    LearningTreeSerializer
)

# Initialize MongoClient globally for connection pooling across requests
MONGO_URI = os.getenv('MONGO_URI')
mongo_client = MongoClient(MONGO_URI) if MONGO_URI else None

# Select the specific MongoDB database to use
mongo_db = mongo_client['edtech_progress_db'] if mongo_client else None


class BulkDeleteMixin:
    @action(detail=False, methods=['delete'])
    def bulk_delete(self, request):
        ids = request.data.get('ids', [])
        if not ids:
            return Response({"error": "No IDs provided"}, status=status.HTTP_400_BAD_REQUEST)
        
        queryset = self.get_queryset().filter(id__in=ids)
        deleted_count, _ = queryset.delete()
        return Response({"message": f"Successfully deleted {deleted_count} items."}, status=status.HTTP_200_OK)

class AdminDomainViewSet(BulkDeleteMixin, viewsets.ModelViewSet):
    """CRUD operations for Domains in Custom Admin Panel."""
    queryset = Domain.objects.all()
    serializer_class = DomainSerializer
    permission_classes = [permissions.IsAdminUser]


class AdminCourseViewSet(BulkDeleteMixin, viewsets.ModelViewSet):
    """CRUD operations for Courses in Custom Admin Panel."""
    queryset = Course.objects.all().order_by('priority')
    serializer_class = CourseSerializer
    permission_classes = [permissions.IsAdminUser]

    def get_queryset(self):
        queryset = super().get_queryset()
        domain_id = self.request.query_params.get('domain_id')
        if domain_id:
            queryset = queryset.filter(domain_id=domain_id)
        return queryset


class AdminSubCourseViewSet(BulkDeleteMixin, viewsets.ModelViewSet):
    """CRUD operations for SubCourses in Custom Admin Panel."""
    queryset = SubCourse.objects.all().order_by('priority')
    serializer_class = SubCourseSerializer
    permission_classes = [permissions.IsAdminUser]

    def get_queryset(self):
        queryset = super().get_queryset()
        course_id = self.request.query_params.get('course_id')
        if course_id:
            queryset = queryset.filter(course_id=course_id)
        return queryset

from rest_framework.decorators import action


class AdminFlashcardViewSet(BulkDeleteMixin, viewsets.ModelViewSet):
    """CRUD operations for Flashcards. Allows uploading text, image, voice."""
    queryset = Flashcard.objects.all()
    serializer_class = FlashcardSerializer
    permission_classes = [permissions.IsAdminUser]

    def get_queryset(self):
        queryset = super().get_queryset()
        subcourse_id = self.request.query_params.get('subcourse_id')
        if subcourse_id:
            queryset = queryset.filter(subcourse_id=subcourse_id)
        return queryset

    @action(detail=True, methods=['post'], url_path='update-item')
    def update_item(self, request, *args, **kwargs):
        # Handle multipart/form-data updates via POST to avoid Django PATCH data loss issue
        return super().partial_update(request, *args, **kwargs)


class AdminMCQQuestionViewSet(BulkDeleteMixin, viewsets.ModelViewSet):
    """CRUD operations for MCQ Questions."""
    queryset = MCQQuestion.objects.all()
    serializer_class = MCQQuestionSerializer
    permission_classes = [permissions.IsAdminUser]

    def get_queryset(self):
        queryset = super().get_queryset()
        subcourse_id = self.request.query_params.get('subcourse_id')
        if subcourse_id:
            queryset = queryset.filter(subcourse_id=subcourse_id)
        return queryset

    @action(detail=True, methods=['post'], url_path='update-item')
    def update_item(self, request, *args, **kwargs):
        # Handle multipart/form-data updates via POST
        return super().partial_update(request, *args, **kwargs)


class AdminMCQOptionViewSet(viewsets.ModelViewSet):
    """CRUD operations for MCQ Options.
    Admin can create, update, or delete answer rows here."""
    queryset = MCQOption.objects.all()
    serializer_class = MCQOptionSerializer
    permission_classes = [permissions.IsAdminUser]


# --- Standard User (Read-Only) Views ---
# These endpoints allow authenticated users to fetch the curriculum data.

class ReadOnlyDomainViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only operations for Domains."""
    queryset = Domain.objects.filter(is_active=True).order_by('priority')
    serializer_class = DomainSerializer
    permission_classes = [permissions.IsAuthenticated]


class ReadOnlyCourseViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only operations for Courses."""
    queryset = Course.objects.filter(is_active=True).order_by('priority')
    serializer_class = CourseSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        if not has_learning_access(self.request.user):
            queryset = queryset.filter(subcourses__is_free=True, subcourses__is_active=True).distinct()
        domain_id = self.request.query_params.get('domain_id')
        if domain_id:
            queryset = queryset.filter(domain_id=domain_id)
        return queryset


class ReadOnlySubCourseViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only operations for SubCourses."""
    serializer_class = SubCourseSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        # Return all active subcourses so the app can display the curriculum for unpurchased courses
        queryset = SubCourse.objects.filter(is_active=True, course__is_active=True).order_by('priority')
        if not has_learning_access(self.request.user):
            queryset = queryset.filter(is_free=True)
        
        course_id = self.request.query_params.get('course_id')
        if course_id:
            queryset = queryset.filter(course_id=course_id)
        return queryset


class ReadOnlyFlashcardViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = FlashcardSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        from .reward_rules import available_content
        queryset = available_content(Flashcard.objects.filter(subcourse__is_active=True, subcourse__course__is_active=True), self.request.user)
        subcourse_id = self.request.query_params.get('subcourse_id')
        return queryset.filter(subcourse_id=subcourse_id) if subcourse_id else queryset


class ReadOnlyMCQQuestionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = MCQQuestionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        from .reward_rules import available_content
        queryset = available_content(MCQQuestion.objects.filter(subcourse__is_active=True, subcourse__course__is_active=True), self.request.user)
        subcourse_id = self.request.query_params.get('subcourse_id')
        return queryset.filter(subcourse_id=subcourse_id) if subcourse_id else queryset


class ShopCourseViewSet(viewsets.ReadOnlyModelViewSet):
    """Lists all active courses in the shop, with pricing and purchase status."""
    queryset = Course.objects.filter(is_active=True).order_by('priority')
    serializer_class = ShopCourseSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        if not has_learning_access(self.request.user):
            queryset = queryset.filter(subcourses__is_free=True, subcourses__is_active=True).distinct()
        return queryset


class EnrollmentView(APIView):
    """Compatibility endpoint: subscription access, with no course purchase or payment."""
    permission_classes = [permissions.IsAuthenticated, HasLearningAccess]

    def post(self, request, *args, **kwargs):
        course_id = request.data.get('course_id')
        subcourse_id = request.data.get('subcourse_id')
        if bool(course_id) == bool(subcourse_id):
            return Response({'detail': 'Choose exactly one course or lesson.'}, status=400)
        try:
            target = Course.objects.get(pk=course_id, is_active=True) if course_id else SubCourse.objects.get(pk=subcourse_id, is_active=True)
        except (Course.DoesNotExist, SubCourse.DoesNotExist, ValueError, TypeError):
            return Response({'detail': 'This course or lesson is not available.'}, status=404)
        with transaction.atomic():
            User = type(request.user)
            User.objects.select_for_update().get(pk=request.user.pk)
            enrollment, created = Enrollment.objects.get_or_create(user=request.user,
                course=target if course_id else None, subcourse=target if subcourse_id else None,
                defaults={'amount_paid': 0})
        return Response({'message': 'Included in your subscription.', 'amount_paid': '0.00'}, status=201 if created else 200)


class MyEnrollmentsView(APIView):
    """
    Returns a list of all courses and sub-courses the user is enrolled in.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        enrollments = Enrollment.objects.filter(user=request.user)
        
        courses = []
        subcourses = []
        
        for e in enrollments:
            if e.course:
                # We could serialize properly, but returning dicts is fine for this endpoint
                courses.append({
                    "id": e.course.id,
                    "title": e.course.title,
                    "enrolled_at": e.enrolled_at
                })
            if e.subcourse:
                subcourses.append({
                    "id": e.subcourse.id,
                    "title": e.subcourse.title,
                    "enrolled_at": e.enrolled_at
                })
                
        return Response({
            "courses": courses,
            "subcourses": subcourses
        }, status=status.HTTP_200_OK)



class AdminCSVUploadView(APIView):
    """
    API endpoint for Admin to upload a CSV file and bulk create
    Flashcards or MCQs for a specific SubCourse.
    """
    permission_classes = [permissions.IsAdminUser]

    def post(self, request, *args, **kwargs):
        upload_type = request.data.get('type') or request.data.get('model_type')
        subcourse_id = request.data.get('subcourse_id')
        start_row = int(request.data.get('start_row', 1))
        end_row = int(request.data.get('end_row', -1))
        file = request.FILES.get('file')

        if not all([upload_type, subcourse_id, file]):
            return Response({"error": "Missing required fields (type, subcourse_id, file)."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            subcourse = SubCourse.objects.get(id=subcourse_id)
        except SubCourse.DoesNotExist:
            return Response({"error": "SubCourse not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            # Read and decode CSV (utf-8-sig removes BOM if present)
            try:
                decoded_file = file.read().decode('utf-8-sig')
            except UnicodeDecodeError:
                file.seek(0)
                decoded_file = file.read().decode('latin-1')

            io_string = io.StringIO(decoded_file)
            reader = csv.reader(io_string)
            rows = list(reader)

            # Find the header row
            header_idx = -1
            for idx, row in enumerate(rows):
                if row:
                    clean_row = [str(cell).strip().lower().replace(' ', '').replace('_', '') for cell in row]
                    if 'questionid' in clean_row or 'questiontext' in clean_row or 'question' in clean_row:
                        header_idx = idx
                        break
            
            if header_idx == -1:
                return Response({"error": "Could not find header row containing Question Text or Question ID."}, status=status.HTTP_400_BAD_REQUEST)

            headers = [h.strip() for h in rows[header_idx]]
            data_rows = rows[header_idx + 1:]

            if end_row == -1 or end_row > len(data_rows):
                end_row = len(data_rows)
            
            if start_row < 1:
                start_row = 1

            # Slicing the data rows (start_row is 1-based index)
            target_rows = data_rows[start_row - 1 : end_row]

            created_count = 0

            def get_col_val(r_dict, possible_names):
                # Try exact match first
                for n in possible_names:
                    if n in r_dict:
                        return r_dict[n].strip()
                # Try fuzzy match
                for k, v in r_dict.items():
                    clean_k = k.lower().replace(' ', '').replace('_', '')
                    for n in possible_names:
                        if clean_k == n.lower().replace(' ', '').replace('_', ''):
                            return v.strip()
                return ''

            if upload_type == 'flashcard':
                for row_data in target_rows:
                    row_dict = dict(zip(headers, row_data))
                    q_text = get_col_val(row_dict, ['Question_Text', 'Question Text', 'Question'])
                    ans_desc = get_col_val(row_dict, ['Answer_Text', 'Answer Text', 'Correct_Description', 'Correct Description'])
                    ans_text = get_col_val(row_dict, ['Answer'])
                    
                    if not ans_text:
                        # Find the option with 'correct' status
                        for i in range(1, 6):
                            opt_status = get_col_val(row_dict, [f'Status_{i}', f'Status {i}']).lower()
                            if opt_status == 'correct':
                                ans_text = get_col_val(row_dict, [f'Option_{i}', f'Option {i}'])
                                break

                    if q_text and ans_text:
                        Flashcard.objects.create(
                            subcourse=subcourse,
                            question_text=q_text,
                            answer=ans_text,
                            answer_text=ans_desc
                        )
                        created_count += 1
                        
            elif upload_type == 'mcq':
                # Find all option indices available in the headers
                option_indices = []
                for h in headers:
                    clean_h = h.strip().lower().replace(' ', '').replace('_', '')
                    if clean_h.startswith('option'):
                        try:
                            idx = int(clean_h.replace('option', ''))
                            option_indices.append(idx)
                        except ValueError:
                            pass
                
                if not option_indices:
                    # Fallback if headers are weird, try up to 20
                    option_indices = list(range(1, 21))
                else:
                    option_indices = sorted(list(set(option_indices)))

                for row_data in target_rows:
                    row_dict = dict(zip(headers, row_data))
                    q_text = get_col_val(row_dict, ['Question_Text', 'Question Text', 'Question'])
                    if not q_text:
                        continue
                    
                    question = MCQQuestion.objects.create(
                        subcourse=subcourse,
                        text=q_text
                    )
                    
                    for i in option_indices:
                        opt_text = get_col_val(row_dict, [f'Option_{i}', f'Option {i}', f'Option{i}'])
                        opt_status = get_col_val(row_dict, [f'Status_{i}', f'Status {i}', f'Status{i}']).lower()
                        
                        if opt_text:
                            is_correct = (opt_status == 'correct')
                            MCQOption.objects.create(
                                question=question,
                                text=opt_text,
                                is_correct=is_correct
                            )
                    created_count += 1
            else:
                return Response({"error": "Invalid upload type. Must be 'flashcard' or 'mcq'."}, status=status.HTTP_400_BAD_REQUEST)

            return Response({
                "message": f"Successfully created {created_count} {upload_type}(s)."
            }, status=status.HTTP_201_CREATED)

        except UnicodeDecodeError:
             # Try utf-8-sig or latin-1 if utf-8 fails
             return Response({"error": "File encoding not supported. Please save as UTF-8 CSV."}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class BannerViewSet(viewsets.ModelViewSet):
    """CRUD operations for Banners."""
    queryset = Banner.objects.all().order_by('-created_at')
    serializer_class = BannerSerializer
    def get_permissions(self):
        return [permissions.AllowAny()] if self.request.method in permissions.SAFE_METHODS else [permissions.IsAdminUser()]


# --- Question & Teacher Views ---

from .models import Question
from .serializers import QuestionSerializer

class StudentQuestionViewSet(viewsets.ModelViewSet):
    """Students keep their question history and ask about any subscribed subject."""
    from .serializers import StudentQuestionSerializer
    serializer_class = StudentQuestionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        classes = [permissions.IsAuthenticated, HasLearningAccess]
        return [permission() for permission in classes]

    def get_queryset(self):
        return Question.objects.filter(student=self.request.user).order_by('-created_at')

    def perform_create(self, serializer):
        from rest_framework.exceptions import ValidationError
        if not serializer.validated_data['course'].is_active:
            raise ValidationError({'course': 'This subject is not available.'})
        serializer.save(student=self.request.user)


class TeacherDashboardStatsView(APIView):
    """Stats for the teacher dashboard."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user = request.user
        if user.role != 'teacher':
            return Response({"error": "Only teachers can access this."}, status=status.HTTP_403_FORBIDDEN)
        
        courses = Course.objects.filter(teachers=user)
        subcourses = SubCourse.objects.filter(course__in=courses)
        
        # Total paid students for these courses and their subcourses
        enrollments = Enrollment.objects.filter(
            Q(course__in=courses) | Q(subcourse__in=subcourses)
        ).filter(amount_paid__gt=0).distinct('user')

        total_paid_students = enrollments.count()

        return Response({
            "courses_count": courses.count(),
            "subcourses_count": subcourses.count(),
            "total_paid_students": total_paid_students
        })

class TeacherQuestionViewSet(viewsets.ModelViewSet):
    """For teachers to view and answer questions."""
    serializer_class = QuestionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.role != 'teacher':
            return Question.objects.none()
        return Question.objects.filter(course__teachers=user).order_by('-created_at')

    def perform_update(self, serializer):
        # Teacher answers the question
        if 'answer_text' in serializer.validated_data:
            serializer.validated_data['is_answered'] = True
        serializer.save()

class TeacherCourseViewSet(viewsets.ReadOnlyModelViewSet):
    """For teachers to view their courses and subcourses."""
    serializer_class = CourseSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.role != 'teacher':
            return Course.objects.none()
        return Course.objects.filter(teachers=user).order_by('priority')

class LearningTreeViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only operations for Learning Tree."""
    queryset = LearningTree.objects.all()
    serializer_class = LearningTreeSerializer
    permission_classes = [permissions.IsAuthenticated]

class LearningTreeSyncView(APIView):
    """
    API endpoint to sync learning tree progress.
    Saves the user's scored points for a specific tree in MongoDB.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        if mongo_db is None:
            return Response({"error": "MongoDB not configured."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        user_id = str(request.user.id)
        progress_cursor = mongo_db['LearningTreeProgress'].find({'userId': user_id})
        
        progress_list = []
        for doc in progress_cursor:
            progress_list.append({
                'treeName': doc.get('treeName'),
                'treeMonth': doc.get('treeMonth'),
                'scoredPoints': doc.get('scoredPoints', 0),
                'lastUpdated': doc.get('lastUpdated')
            })
            
        return Response(progress_list, status=status.HTTP_200_OK)

    def post(self, request, *args, **kwargs):
        if mongo_db is None:
            return Response({"error": "MongoDB not configured."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        user_id = str(request.user.id)
        
        data = request.data
        if not isinstance(data, list):
            data = [data]
            
        operations = []
        now = timezone.now()
        
        for item in data:
            tree_name = item.get('treeName')
            tree_month = item.get('treeMonth')
            scored_points = item.get('scoredPoints', 0)
            
            if not tree_name or not tree_month:
                continue
                
            update_doc = {
                '$set': {
                    'scoredPoints': scored_points,
                    'lastUpdated': now
                }
            }
            operations.append(
                UpdateOne(
                    {'userId': user_id, 'treeName': tree_name, 'treeMonth': tree_month},
                    update_doc,
                    upsert=True
                )
            )

        if not operations:
            return Response({"error": "No valid tree data provided."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            mongo_db['LearningTreeProgress'].bulk_write(operations, ordered=False)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response({"message": "Learning tree progress synced successfully"}, status=status.HTTP_200_OK)

class UpdateLeaderboardView(APIView):
    """
    Admin-only endpoint to aggregate first attempt quiz scores and update all leaderboards 
    (all-time, weekly, monthly) simultaneously.
    """
    permission_classes = [permissions.IsAdminUser]

    def post(self, request, *args, **kwargs):
        if mongo_db is None:
            return Response({"error": "MongoDB not configured."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        pipeline = [
            {
                '$match': {
                    'attemptNumber': 1,
                    'status': 'completed',
                    'is_added': {'$ne': True}
                }
            },
            {
                '$group': {
                    '_id': '$userId',
                    'totalNewScore': {'$sum': '$totalScore'},
                    'sessionIds': {'$push': '$_id'}
                }
            }
        ]
        
        aggregated_results = list(mongo_db['QuizSessions'].aggregate(pipeline))
        
        if not aggregated_results:
            return Response({"message": "No new first attempts to process."}, status=status.HTTP_200_OK)

        user_ids = [res['_id'] for res in aggregated_results]

        weekly_docs = list(mongo_db['weekly_leaderboard'].find({'userId': {'$in': user_ids}}))
        monthly_docs = list(mongo_db['monthly_leaderboard'].find({'userId': {'$in': user_ids}}))

        weekly_map = {doc['userId']: doc for doc in weekly_docs}
        monthly_map = {doc['userId']: doc for doc in monthly_docs}

        all_time_ops = []
        weekly_ops = []
        monthly_ops = []
        session_ids_to_mark = []
        
        for result in aggregated_results:
            user_id = result['_id']
            new_score = result['totalNewScore']
            session_ids = result['sessionIds']
            
            session_ids_to_mark.extend(session_ids)
            
            # All-time
            all_time_ops.append(
                UpdateOne(
                    {'userId': user_id},
                    {'$inc': {'cumulativeScore': new_score}},
                    upsert=True
                )
            )

            # Weekly (Keep last 7)
            w_doc = weekly_map.get(user_id, {})
            w_scores = w_doc.get('dailyScores', [])
            w_scores.append(new_score)
            w_scores = w_scores[-7:]
            w_total = sum(w_scores)
            weekly_ops.append(
                UpdateOne(
                    {'userId': user_id},
                    {'$set': {'dailyScores': w_scores, 'cumulativeScore': w_total}},
                    upsert=True
                )
            )

            # Monthly (Keep last 30)
            m_doc = monthly_map.get(user_id, {})
            m_scores = m_doc.get('dailyScores', [])
            m_scores.append(new_score)
            m_scores = m_scores[-30:]
            m_total = sum(m_scores)
            monthly_ops.append(
                UpdateOne(
                    {'userId': user_id},
                    {'$set': {'dailyScores': m_scores, 'cumulativeScore': m_total}},
                    upsert=True
                )
            )

        try:
            if all_time_ops:
                mongo_db['all_time_leaderboard'].bulk_write(all_time_ops, ordered=False)
            if weekly_ops:
                mongo_db['weekly_leaderboard'].bulk_write(weekly_ops, ordered=False)
            if monthly_ops:
                mongo_db['monthly_leaderboard'].bulk_write(monthly_ops, ordered=False)
                
            if session_ids_to_mark:
                mongo_db['QuizSessions'].update_many(
                    {'_id': {'$in': session_ids_to_mark}},
                    {'$set': {'is_added': True}}
                )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response({"message": f"All leaderboards updated successfully for {len(aggregated_results)} users."}, status=status.HTTP_200_OK)

class TopLeaderboardView(APIView):
    """
    Endpoint to retrieve the top 10 highest cumulative score users from all_time, monthly, and weekly leaderboards.
    No restrictions (AllowAny).
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        if mongo_db is None:
            return Response({"error": "MongoDB not configured."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        def get_top_10(collection_name):
            cursor = mongo_db[collection_name].find().sort('cumulativeScore', -1).limit(10)
            return list(cursor)

        all_time_top = get_top_10('all_time_leaderboard')
        monthly_top = get_top_10('monthly_leaderboard')
        weekly_top = get_top_10('weekly_leaderboard')
        
        user_ids = set()
        for doc in all_time_top + monthly_top + weekly_top:
            if doc.get('userId'):
                user_ids.add(str(doc['userId']))
                
        user_ids_str = list(user_ids)
        
        from django.contrib.auth import get_user_model
        User = get_user_model()
        
        django_users = User.objects.filter(id__in=user_ids_str)
        user_map = {str(u.id): u.username for u in django_users}
        
        def format_results(docs):
            res = []
            for doc in docs:
                uid = str(doc.get('userId'))
                username = user_map.get(uid, f"User {uid}")
                res.append({
                    'username': username,
                    'score': doc.get('cumulativeScore', 0)
                })
            return res
            
        return Response({
            'allTime': format_results(all_time_top),
            'monthly': format_results(monthly_top),
            'weekly': format_results(weekly_top)
        }, status=status.HTTP_200_OK)
