from rest_framework import serializers
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import AuthenticationFailed
from rest_framework_simplejwt.settings import api_settings
from django.utils.translation import gettext_lazy as _
import uuid
from subscriptions.permissions import has_learning_access

User = get_user_model()


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Custom JWT Serializer to include extra user data in the token payload."""
    @classmethod
    def get_token(cls, user):
        if user.role == 'student' and not (user.is_staff or user.is_superuser):
            raise AuthenticationFailed(_('Sign in with your mobile number.'), code='phone_sign_in_required')
        return cls.issue_token(user)

    @classmethod
    def issue_token(cls, user):
        # Rotate auth_version on login to invalidate old sessions
        user.auth_version = uuid.uuid4()
        user.save(update_fields=['auth_version'])

        token = super().get_token(user)
        # Add custom claims
        token['auth_version'] = str(user.auth_version)
        token['is_staff'] = user.is_staff
        token['is_premium'] = has_learning_access(user)
        token['role'] = user.role
        return token


class CustomTokenRefreshSerializer(TokenRefreshSerializer):
    """Custom Refresh Serializer to check auth_version and inject claims."""
    def validate(self, attrs):
        data = super().validate(attrs)
        
        refresh = RefreshToken(attrs['refresh'])
        user_id = refresh.payload.get('user_id')
        user = User.objects.get(id=user_id)
        
        # Check if the session was invalidated by another login
        if refresh.payload.get('auth_version') != str(user.auth_version):
            raise AuthenticationFailed(
                _('User logged in from another device. Session invalidated.'),
                code='user_logged_in_elsewhere',
            )

        # Inject custom claims into the new access token
        access = refresh.access_token
        access['auth_version'] = str(user.auth_version)
        access['is_staff'] = user.is_staff
        access['is_premium'] = has_learning_access(user)
        access['role'] = user.role
        data['access'] = str(access)
        
        # If rotation is enabled, also inject into the new refresh token
        if api_settings.ROTATE_REFRESH_TOKENS:
            if api_settings.BLACKLIST_AFTER_ROTATION:
                try:
                    refresh.blacklist()
                except AttributeError:
                    pass
            refresh.set_jti()
            refresh.set_exp()
            refresh.set_iat()
            
            refresh['auth_version'] = str(user.auth_version)
            refresh['is_staff'] = user.is_staff
            refresh['is_premium'] = has_learning_access(user)
            refresh['role'] = user.role
            data['refresh'] = str(refresh)
            
        return data


class UserSerializer(serializers.ModelSerializer):
    is_premium = serializers.SerializerMethodField()

    def get_is_premium(self, user):
        return has_learning_access(user)

    def validate_daily_flashcard_limit(self, value):
        if not 1 <= value <= 100:
            raise serializers.ValidationError('Choose a daily goal between 1 and 100 activities.')
        return value

    def validate_phone_number(self, value):
        if self.instance and hasattr(self.instance, 'subscription'):
            from subscriptions.services import normalize_phone
            if normalize_phone(value) != self.instance.subscription.phone_number:
                raise serializers.ValidationError('Your subscription number must be changed through verified account recovery.')
        return value

    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'first_name', 'last_name', 'phone_number', 'is_premium',
                  'daily_flashcard_limit', 'is_staff', 'is_active', 'profile_photo', 'role')
        read_only_fields = ('id', 'username', 'email', 'is_premium', 'is_staff', 'is_active', 'role')


class UserCreateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ('username', 'email', 'password', 'first_name', 'phone_number')

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data['username'],
            email=validated_data.get('email', ''),
            password=validated_data['password'],
            first_name=validated_data.get('first_name', '')
        )
        user.phone_number = validated_data.get('phone_number', '')
        user.save()
        return user


class AdminUserDetailSerializer(serializers.ModelSerializer):
    enrolled_courses = serializers.SerializerMethodField()
    taught_courses = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'first_name', 'last_name', 'phone_number', 'is_premium',
                  'daily_flashcard_limit', 'is_staff', 'is_active', 'profile_photo', 'role',
                  'enrolled_courses', 'taught_courses')
        read_only_fields = ('id',)

    def get_enrolled_courses(self, obj):
        return [
            {
                'id': e.course.id if e.course else (e.subcourse.id if e.subcourse else None),
                'title': e.course.title if e.course else (e.subcourse.title if e.subcourse else 'Unknown'),
                'type': 'course' if e.course else 'subcourse'
            } for e in obj.enrollments.all() if e.course or e.subcourse
        ]

    def get_taught_courses(self, obj):
        return [
            {
                'id': c.id,
                'title': c.title
            } for c in obj.taught_courses.all()
        ]
