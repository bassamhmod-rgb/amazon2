from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm

from stores.models import Store
from .manager_passwords import validate_manager_password

class SignUpForm(UserCreationForm):
    email = forms.EmailField(required=True)

    def clean_password2(self):
        password = super().clean_password2()
        if password:
            validate_manager_password(password)
        return password

    class Meta:
        model = User
        fields = ("username", "email", "password1", "password2")


class StoreLoginChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, store):
        return store.slug


class StoreAwareLoginForm(forms.Form):
    store = StoreLoginChoiceField(
        queryset=Store.objects.filter(is_active=True).order_by("slug"),
        label="المتجر",
        empty_label="اختر المتجر",
    )
    username = forms.CharField(label="اسم المستخدم / المعرف")
    password = forms.CharField(label="كلمة المرور", widget=forms.PasswordInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
