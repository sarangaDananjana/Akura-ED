from rest_framework import viewsets, generics, permissions, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from django.contrib.auth import get_user_model, authenticate
from django.core.cache import cache
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils.crypto import salted_hmac, constant_time_compare
from django.shortcuts import render
from django.views import View
from rest_framework.decorators import action
from learning.models import Course, Enrollment
from .serializers import CustomTokenObtainPairSerializer, CustomTokenRefreshSerializer, UserSerializer, UserCreateSerializer, AdminUserDetailSerializer
from .utils import generate_otp_code, send_otp_sms
import uuid

User = get_user_model()

# --- Public & Auth Views ---


class CustomTokenObtainPairView(TokenObtainPairView):
    """Login endpoint generating JWT."""
    serializer_class = CustomTokenObtainPairSerializer


class CustomTokenRefreshView(TokenRefreshView):
    """Refresh endpoint preserving custom claims."""
    serializer_class = CustomTokenRefreshSerializer


class RegisterView(generics.CreateAPIView):
    """Endpoint for user registration."""
    queryset = User.objects.all()
    permission_classes = (permissions.AllowAny,)
    serializer_class = UserCreateSerializer


class UserMeView(APIView):
    """Endpoint for retrieving and updating the current user's profile."""
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        serializer = UserSerializer(request.user, context={'request': request})
        return Response(serializer.data)

    def patch(self, request):
        serializer = UserSerializer(request.user, data=request.data, partial=True, context={'request': request})
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request):
        user = request.user
        if hasattr(user, 'subscription'):
            from subscriptions.services import cancel_subscription
            cancel_subscription(user.subscription.pk)
        user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

class ForgotPasswordView(APIView):
    """Generates an OTP and sends it via SMS for password reset."""
    permission_classes = (permissions.AllowAny,)

    def post(self, request):
        username = request.data.get('username')
        phone_number = request.data.get('phone_number')

        if not isinstance(username, str) or not 1 <= len(username) <= 150 or not isinstance(phone_number, str) or not 1 <= len(phone_number) <= 32:
            return Response({"detail": "Username and phone number are required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            user = User.objects.get(username=username, phone_number=phone_number)
        except User.DoesNotExist:
            return Response({'detail': 'If the details match an account, a code has been sent.'})

        if not cache.add(f'password_reset_cooldown_{username}', True, timeout=60):
            return Response({'detail': 'Please wait before requesting another code.'}, status=429, headers={'Retry-After': '60'})

        otp = generate_otp_code()
        # Save OTP in cache for 5 minutes
        digest = salted_hmac('password-reset', f'{username}:{otp}').hexdigest()
        cache.set(f"password_reset_otp_{username}", {'digest': digest}, timeout=300)
        cache.set(f'password_reset_attempts_{digest}', 0, timeout=300)
        
        success = send_otp_sms(phone_number, otp)
        if success:
            return Response({'detail': 'If the details match an account, a code has been sent.'})
        else:
            cache.delete(f'password_reset_otp_{username}')
            return Response({'detail': 'If the details match an account, a code has been sent.'})


class ResetPasswordView(APIView):
    """Verifies OTP and resets the password."""
    permission_classes = (permissions.AllowAny,)

    def post(self, request):
        username = request.data.get('username')
        otp = request.data.get('otp')
        new_password = request.data.get('new_password')

        if not isinstance(username, str) or not 1 <= len(username) <= 150 or not isinstance(otp, str) or not 1 <= len(otp) <= 6 or not isinstance(new_password, str) or not 1 <= len(new_password) <= 128:
            return Response({"detail": "Username, OTP, and new password are required."}, status=status.HTTP_400_BAD_REQUEST)

        cached_otp = cache.get(f"password_reset_otp_{username}")
        # Do not accept old plaintext OTP records after this security update.
        if not isinstance(cached_otp, dict):
            cache.delete(f'password_reset_otp_{username}')
            return Response({"detail": "Invalid or expired OTP."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            attempts = cache.incr(f"password_reset_attempts_{cached_otp['digest']}")
        except ValueError:
            return Response({'detail': 'Invalid or expired OTP.'}, status=400)
        if attempts > 5:
            cache.delete(f'password_reset_otp_{username}')
            return Response({'detail': 'Invalid or expired OTP.'}, status=400)
        if not constant_time_compare(cached_otp.get('digest', ''), salted_hmac('password-reset', f'{username}:{otp}').hexdigest()):
            if attempts >= 5:
                cache.delete(f'password_reset_otp_{username}')
            return Response({'detail': 'Invalid or expired OTP.'}, status=400)

        try:
            user = User.objects.get(username=username)
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            validate_password(new_password, user)
        except ValidationError as error:
            return Response({'detail': error.messages}, status=400)
        if not cache.add(f"password_reset_used_{cached_otp['digest']}", True, timeout=300):
            return Response({'detail': 'Invalid or expired OTP.'}, status=400)
        user.set_password(new_password)
        user.auth_version = uuid.uuid4()
        user.save()
        
        # Clear the OTP from cache
        cache.delete(f"password_reset_otp_{username}")

        return Response({"detail": "Password reset successfully."})


# --- Custom Admin Panel Views ---

class DeleteAccountWebView(View):
    """Web view for users to delete their account by providing credentials."""
    
    def get(self, request):
        return render(request, 'delete_account.html')

    def post(self, request):
        username = request.POST.get('username')
        password = request.POST.get('password')
        
        user = authenticate(request, username=username, password=password)
        
        if user is not None:
            if hasattr(user, 'subscription'):
                from subscriptions.services import cancel_subscription
                cancel_subscription(user.subscription.pk)
            user.delete()
            return render(request, 'delete_account.html', {'success': True})
        else:
            return render(request, 'delete_account.html', {'error': 'Invalid username or password.'})

class AdminUserViewSet(viewsets.ModelViewSet):
    """
    API for the Custom Admin Panel to manage users.
    Requires Admin (is_staff=True) privileges.
    """
    queryset = User.objects.all()
    serializer_class = AdminUserDetailSerializer
    permission_classes = [permissions.IsAdminUser]
    
    @action(detail=False, methods=['post'], url_path='manual-enroll')
    def manual_enroll(self, request):
        code = request.data.get('code')
        if not code:
            return Response({'detail': 'Code is required.'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            user_id, course_id = code.split('-')
            user_id = int(user_id)
            course_id = int(course_id)
        except ValueError:
            return Response({'detail': 'Invalid code format. Expected USERID-COURSEID.'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({'detail': f'User with ID {user_id} not found.'}, status=status.HTTP_404_NOT_FOUND)
            
        try:
            course = Course.objects.get(id=course_id)
        except Course.DoesNotExist:
            return Response({'detail': f'Course with ID {course_id} not found.'}, status=status.HTTP_404_NOT_FOUND)
            
        # Check if already enrolled
        if Enrollment.objects.filter(user=user, course=course).exists():
            return Response({'detail': f'User {user.username} is already enrolled in {course.title}.'}, status=status.HTTP_400_BAD_REQUEST)
            
        # Create enrollment
        Enrollment.objects.create(
            user=user,
            course=course,
            amount_paid=0.00
        )
        
        return Response({'detail': f'Successfully enrolled {user.username} in {course.title}.'}, status=status.HTTP_201_CREATED)
