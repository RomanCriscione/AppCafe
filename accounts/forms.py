from django import forms
from django.contrib.auth.forms import UserCreationForm
from .models import EMAIL_LIKE, CustomUser
from allauth.account.forms import SignupForm


# Formulario personalizado para el registro desde el admin
class CustomUserCreationForm(UserCreationForm):
    class Meta:
        model = CustomUser
        fields = ('email', 'username', 'first_name', 'last_name', 'avatar')


# Formulario personalizado para el registro con django-allauth
class CustomSignupForm(SignupForm):
    first_name = forms.CharField(
        max_length=30,
        label="Nombre",
        widget=forms.TextInput(attrs={
            "placeholder": "Cómo querés que te vean",
            "autocomplete": "given-name",
        }),
    )
    field_order = ["first_name", "email", "password1", "password2"]

    def clean_first_name(self):
        first_name = self.cleaned_data["first_name"].strip()
        if EMAIL_LIKE.search(first_name):
            raise forms.ValidationError(
                "Usá un nombre, no un mail: lo ven otras personas."
            )
        return first_name

    def save(self, request):
        user = super().save(request)
        user.first_name = self.cleaned_data['first_name']
        user.save()
        return user

# Formulario para modificar el avatar del usuario

class CustomUserChangeForm(forms.ModelForm):
    class Meta:
        model = CustomUser
        fields = ['username', 'email', 'first_name', 'last_name', 'avatar']

        # Formulario específico para dueños de café
class OwnerSignupForm(UserCreationForm):
    class Meta:
        model = CustomUser
        fields = ('email', 'username', 'first_name', 'last_name', 'avatar', 'password1', 'password2')

    def save(self, commit=True):
        user = super().save(commit=False)
        user.is_owner = True  # Marca como dueño automáticamente
        if commit:
            user.save()
        return user
