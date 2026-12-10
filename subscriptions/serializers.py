from rest_framework import serializers


class PhoneLoginRequestSerializer(serializers.Serializer):
    phone_number = serializers.CharField(max_length=24)


class PhoneEntryRequestSerializer(PhoneLoginRequestSerializer):
    device = serializers.CharField(max_length=160, default='Android device')
    os = serializers.CharField(max_length=160, default='Android')
    client = serializers.ChoiceField(choices=['MOBILEAPP', 'DESKTOP', 'WebSite'], default='MOBILEAPP')


class OtpRequestSerializer(PhoneEntryRequestSerializer):
    consent = serializers.BooleanField()
    plan_version = serializers.CharField(max_length=100)

    def validate_consent(self, value):
        if not value:
            raise serializers.ValidationError('Agree to the daily subscription charge before requesting a code.')
        return value


class OtpVerifySerializer(serializers.Serializer):
    challenge_id = serializers.UUIDField()
    otp = serializers.RegexField(r'^\d{6}$')
