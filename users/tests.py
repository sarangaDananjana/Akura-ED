from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from users.serializers import UserCreateSerializer

User = get_user_model()

class UserCreateSerializerTest(TestCase):
    def test_create_user_with_first_name(self):
        data = {
            'username': 'testuser',
            'email': 'test@example.com',
            'password': 'testpassword123',
            'first_name': 'Test User'
        }
        serializer = UserCreateSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        user = serializer.save()

        self.assertEqual(user.username, 'testuser')
        self.assertEqual(user.email, 'test@example.com')
        self.assertEqual(user.first_name, 'Test User')
        self.assertTrue(user.check_password('testpassword123'))
        self.assertIsNotNone(user.auth_version)


class PasswordSignInTests(TestCase):
    def test_student_password_cannot_issue_tokens(self):
        user = User.objects.create_user(username='student', password='test-password')
        version = user.auth_version
        response = APIClient().post('/api/users/auth/login/', {
            'username': user.username, 'password': 'test-password',
        }, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('access', response.data)
        user.refresh_from_db()
        self.assertEqual(user.auth_version, version)

    def test_teacher_can_still_sign_into_web_panel(self):
        user = User.objects.create_user(username='teacher', password='test-password', role='teacher')
        response = APIClient().post('/api/users/auth/login/', {
            'username': user.username, 'password': 'test-password',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['access'])

