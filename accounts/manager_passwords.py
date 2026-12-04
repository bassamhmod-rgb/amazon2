from django.core.exceptions import ValidationError


def validate_manager_password(password):
    """Apply to newly supplied manager passwords, never existing login hashes."""
    if len(password.strip()) < 5:
        raise ValidationError("كلمة مرور المدير يجب ألا تقل عن 5 خانات.")
