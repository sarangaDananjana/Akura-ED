from django.utils.translation import get_language

SINHALA = {
    'invalid_phone': '077 123 4567 වැනි වලංගු ශ්‍රී ලංකාවේ ජංගම අංකයක් ඇතුළත් කරන්න.',
    'plan_changed': 'දායකත්ව ගාස්තුව වෙනස් වී ඇත. නව දින ගාස්තුව පරීක්ෂා කර නැවත එකඟ වන්න.',
    'otp_cooldown': 'නව කේතයක් ඉල්ලීමට පෙර විනාඩියක් රැඳී සිටින්න.',
    'otp_delivery_failed': 'ජංගම ජාලයෙන් කේතය යැවිය නොහැකි විය. අංකය පරීක්ෂා කර නැවත උත්සාහ කරන්න.',
    'invalid_otp': 'කේතය වැරදියි. SMS පණිවිඩය පරීක්ෂා කර නැවත උත්සාහ කරන්න.',
    'otp_expired': 'කේතයේ කාලය අවසන්. නව කේතයක් ඉල්ලන්න.',
    'otp_attempts_exceeded': 'උත්සාහ තුනම අවසන්. නව කේතයක් ඉල්ලන්න.',
    'otp_used': 'මෙම කේතය දැනටමත් භාවිත කර ඇත. නව කේතයක් ඉල්ලන්න.',
    'invalid_challenge': 'මෙම කේත ඉල්ලීම හමු නොවුණි. නව කේතයක් ඉල්ලන්න.',
    'verification_unavailable': 'කේතය තහවුරු කළ නොහැකි විය. පසුව නැවත උත්සාහ කරන්න.',
    'registration_check_unavailable': 'Ideamart ලියාපදිංචිය පරීක්ෂා කළ නොහැකි විය. පසුව නැවත උත්සාහ කරන්න.',
    'registration_pending': 'Ideamart ඔබගේ ලියාපදිංචිය තහවුරු කරමින් සිටී. තහවුරු කිරීමේ SMS පණිවිඩය ලැබුණු පසු නැවත උත්සාහ කරන්න.',
    'account_unavailable': 'මෙම ගිණුම භාවිත කළ නොහැක. සහාය ලබාගන්න.',
    'number_linked': 'මෙම අංකය වෙනත් ගිණුමකට සම්බන්ධයි. පිටවී ජංගම අංකයෙන් ඇතුළු වන්න.',
    'account_linked': 'ඔබේ ගිණුමට දැනටමත් අංකයක් සම්බන්ධයි. වෙනස් කිරීමට සහාය ලබාගන්න.',
    'registered_number_needs_recovery': 'ඔබේ Ideamart ලියාපදිංචිය ගිණුමට සම්බන්ධ කිරීමට සහාය ලබාගන්න.',
    'already_registered_sign_in': 'මෙම අංකය දැනටමත් ලියාපදිංචියි. ආපසු ගොස් ජංගම අංකයෙන් ඇතුළු වන්න.',
    'no_subscription': 'ඔබේ ජංගම අංකය තහවුරු කර දායකත්වය අරඹන්න.',
    'consent_required': 'දිනපතා ගාස්තු නැවත අය කිරීමට නව දායකත්ව කේතයක් තහවුරු කරන්න.',
    'growth_not_earned': 'ඊළඟ වැඩීමේ ලකුණට තවත් මතක කාඩ්පත් බලන්න.',
}


def local_message(code, fallback):
    return SINHALA.get(code, fallback) if (get_language() or '').startswith('si') else fallback
