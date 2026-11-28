from django.shortcuts import render, get_object_or_404, redirect
from django.views import View
from django.views.generic.edit import CreateView
from django.views.generic.base import TemplateView
from django.urls import reverse_lazy
from django.http import HttpRequest
from django.contrib.auth import login
from datetime import datetime, timedelta
from django.utils import timezone
from django.contrib.auth import views as auth_views
from django.contrib.auth.mixins import UserPassesTestMixin
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth import update_session_auth_hash
from django.conf import settings
from . import forms, models, services

# Create your views here.
class SignUpView(UserPassesTestMixin, CreateView):
    form_class = forms.SignUpForm
    template_name = 'accounts/sign_up_page.html'
    success_url = reverse_lazy('email_activation_page') # todo: reverse to home

    def test_func(self):
        return not self.request.user.is_authenticated
    
    def handle_no_permission(self):
        return redirect('home')

    def form_valid(self, form):
        response = super().form_valid(form)
        user = self.object
        self.request.session['pending_verification_user_id'] = user.id
        services.create_and_send_email_activation_code(user, generate_code=False)
        return response

class EmailActivationView(View):
    """
    Email activation contract:
    - If user is authenticated: redirect home.
    - Requires `pending_verification_user_id` in session; otherwise redirect to login.
    - On valid code: mark email verified, log user in, clear pending session key, redirect home.
    """
    
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect('home')
        if request.session.get('pending_verification_user_id') is None:
            return redirect('login')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        user = models.User.objects.filter(id = request.session.get('pending_verification_user_id')).first()
        activation, _ = models.EmailActivation.objects.get_or_create(user = user)
        remain_time = (activation.email_send_available_at - timezone.now()).total_seconds()
        form = forms.EmailActivationForm(initial={'resend_cooldown': int(remain_time)})
        if user is None:
            return redirect('login')
        user_email = user.email

        context_data = {'form': form,
                        'user_email': user_email,
                        'USE_FIXED_EMAIL_ACTIVATION_CODE': settings.USE_FIXED_EMAIL_ACTIVATION_CODE,
                        'FIXED_EMAIL_ACTIVATION_CODE': settings.FIXED_EMAIL_ACTIVATION_CODE}
        
        return render(request, 'accounts/email_activation_page.html', context_data)
    
    def post(self, request:HttpRequest):
        user = models.User.objects.filter(id = request.session.get('pending_verification_user_id')).first()
        user_email = user.email
        activation, _ = models.EmailActivation.objects.get_or_create(user = user)
        now = datetime.now()

        form = forms.EmailActivationForm(request.POST)
        form_valid = form.is_valid()
        
        if user is None:
            return redirect('login')

        context_data = {'form': form,
                        'user_email': user_email,
                        'USE_FIXED_EMAIL_ACTIVATION_CODE': settings.USE_FIXED_EMAIL_ACTIVATION_CODE,
                        'FIXED_EMAIL_ACTIVATION_CODE': settings.FIXED_EMAIL_ACTIVATION_CODE}

        if request.POST.get('action') == 'resend-email':
            remain_time = services.create_and_send_email_activation_code(user = user)
            context_data['form'] = forms.EmailActivationForm(initial={'resend_cooldown': int(remain_time)})
            return render(request, 'accounts/email_activation_page.html', context_data)
        
        if not form_valid:
            return render(request, 'accounts/email_activation_page.html', context_data)
        
        verification_code = form.cleaned_data.get('verification_code')

        # Check for existing session data for the activation code retry delay.
        retry_ts = request.session.get('retry_available_at')
        failed_attempts = request.session.get('email_activation_failed_attempts')
        if retry_ts is not None and failed_attempts is not None:
            retry_available_at = datetime.fromtimestamp(retry_ts)
            
        else:
            self.request.session['email_activation_failed_attempts'] = 0
            self.request.session['retry_available_at'] = (now - timedelta(minutes=1)).timestamp() # minutes
            retry_available_at = now - timedelta(minutes=1)

        if retry_available_at < now: # Check if the user can activate their email.
            retry_available_at = services.calculate_retry_available_at(request.session.get('email_activation_failed_attempts'))

            # If the activation code is valid, activate the user's email, log them in, and redirect to the home page.
            is_code_valid = activation.expires_at > timezone.now()
            if settings.USE_FIXED_EMAIL_ACTIVATION_CODE:
                is_code_valid = True
            if user.email_active_code == verification_code and is_code_valid:
                request.session.pop('pending_verification_user_id', None)
                request.session.pop('retry_available_at', None)
                request.session.pop('email_activation_failed_attempts', None)

                user.is_email_active = True
                activation.expires_at = timezone.now() - timedelta(minutes=10)
                user.save(update_fields = ['is_email_active'])
                activation.save(update_fields=['expires_at'])

                login(request, user)
                return redirect('home')
                
            elif retry_available_at > now: # If the retry delay changes, it will be stored in the session and the user cannot retry for a while.
                self.request.session['retry_available_at'] = retry_available_at.timestamp()
                form.add_error('verification_code', 'Too many attempts.')
                self.request.session['email_activation_failed_attempts'] += 1
            else:
                form.add_error('verification_code', 'The verification code is incorrect')
                self.request.session['email_activation_failed_attempts'] += 1
        else: # Return an error if the user has exceeded the retry limit. 
            minutes = int((retry_available_at - now).total_seconds() / 60) + 1
            form.add_error('verification_code', f'Too many attempts. Please try again in {minutes} minutes.')
        return render(request, 'accounts/email_activation_page.html', context_data)

class UserLoginView(UserPassesTestMixin ,auth_views.LoginView):
    template_name = 'accounts/login_page.html'
    form_class = forms.UserLoginForm
    next_page = 'home'

    def form_valid(self, form):
        user = form.get_user()
        if user.is_email_active:
            login(self.request, form.get_user())
            return redirect(self.get_success_url())
        self.request.session['pending_verification_user_id'] = user.id
        return redirect('email_activation_page')
    
    def test_func(self):
        return not self.request.user.is_authenticated
    
    def handle_no_permission(self):
        return redirect('home')

class PasswordResetView(UserPassesTestMixin, auth_views.PasswordResetView):
    # todo: user login
    template_name = 'accounts/password_reset.html'
    email_template_name = "registration/password_reset_email.text"
    subject_template_name = 'registration/password_reset_subject.txt'
    html_email_template_name = 'registration/password_reset_email_template.html'
    form_class = forms.PasswordResetForm

    def test_func(self):
        return not self.request.user.is_authenticated

    def handle_no_permission(self):
        return redirect('home')

class PasswordResetDoneView(auth_views.PasswordResetDoneView):
    template_name = 'accounts/password_reset_done.html'

class PasswordResetConfirmView(UserPassesTestMixin, auth_views.PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    form_class = forms.PasswordResetConfirmForm

    def test_func(self):
        return not self.request.user.is_authenticated
    
    def handle_no_permission(self):
        return redirect('home')

class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "accounts/password_reset_complete.html"

class ProfileView(LoginRequiredMixin, TemplateView):
    template_name = 'accounts/profile.html'

class ProfileUpdateView(LoginRequiredMixin, View):
    template_name = 'accounts/profile_update.html'
    def get(self, request:HttpRequest):
        form = forms.ProfileUpdateForm()
        form.initial['first_name'] = request.user.first_name
        form.initial['email'] = request.user.email
        return render(request, self.template_name, {'form': form})
    
    def post(self, request:HttpRequest):
        user = request.user
        activation, _ = models.EmailActivation.objects.get_or_create(user = user)
        remain_time = (activation.email_send_available_at - timezone.now()).total_seconds()
        form = forms.ProfileUpdateForm(request.POST, user_email=user.email, email_resend_remaining_time = remain_time, pending_email = activation.pending_email)
        if form.is_valid():
            user.first_name = form.data.get('first_name')
            user.save()
            new_email = form.data.get('email')
            if user.email == new_email:
                return redirect('profile')
            request.session['email_update_information'] = new_email
            services.create_and_send_email_activation_code(user=user, target_email=new_email)
            return redirect('email_update')
        return render(request, self.template_name, {'form': form})
    
class UserEmailUpdateView(LoginRequiredMixin, View):
    template_name = 'accounts/edit_email.html'
    def get(self, request:HttpRequest):
        new_email = request.session.get('email_update_information')
        if new_email:
            activation, _ = models.EmailActivation.objects.get_or_create(user = request.user)
            remain_time = (activation.email_send_available_at - timezone.now()).total_seconds()
            context = {
                'form': forms.EmailActivationForm(initial={'resend_cooldown': int(remain_time)}),
                'new_email': new_email,
                'USE_FIXED_EMAIL_ACTIVATION_CODE': settings.USE_FIXED_EMAIL_ACTIVATION_CODE,
                'FIXED_EMAIL_ACTIVATION_CODE': settings.FIXED_EMAIL_ACTIVATION_CODE
            }
            return render(request, self.template_name, context=context)
        return redirect('home')
    
    def post(self, request:HttpRequest):
        user = self.request.user
        activation, _ = models.EmailActivation.objects.get_or_create(user = user)
        new_email = request.session.get('email_update_information')

        form = forms.EmailActivationForm(request.POST)
        form_valid = form.is_valid()

        context = {
                'form': form,
                'new_email': new_email,
                'USE_FIXED_EMAIL_ACTIVATION_CODE': settings.USE_FIXED_EMAIL_ACTIVATION_CODE,
                'FIXED_EMAIL_ACTIVATION_CODE': settings.FIXED_EMAIL_ACTIVATION_CODE
            }
        
        
        if request.POST.get('action') == 'resend-email':
            remain_time = services.create_and_send_email_activation_code(user = user, target_email = new_email)
            context['form'] = forms.EmailActivationForm(initial={'resend_cooldown': int(remain_time)})
            return render(request, self.template_name, context=context)
        

        if not form_valid:
            return render(request, self.template_name, context=context)
        
        now = datetime.now()
        verification_code = form.data.get('verification_code')

        # Check for existing session data for the activation code retry delay.
        retry_ts = request.session.get('retry_available_at')
        failed_attempts = request.session.get('email_activation_failed_attempts')
        if retry_ts is not None and failed_attempts is not None:
            retry_available_at = datetime.fromtimestamp(retry_ts)

        else:
            self.request.session['email_activation_failed_attempts'] = 0
            self.request.session['retry_available_at'] = (now - timedelta(minutes=1)).timestamp() # minutes
            retry_available_at = now - timedelta(minutes=1)

        if retry_available_at < now: # Check if the user can activate their email.
            retry_available_at = services.calculate_retry_available_at(request.session.get('email_activation_failed_attempts'))

        # If the activation code is valid, activate the user's email, log them in, and redirect to the home page.
            is_code_valid = activation.expires_at > timezone.now()
            if settings.USE_FIXED_EMAIL_ACTIVATION_CODE:
                is_code_valid = True
            if user.email_active_code == verification_code and is_code_valid:
                request.session.pop('email_update_information', None)
                request.session.pop('retry_available_at', None)
                request.session.pop('email_activation_failed_attempts', None)

                if activation.pending_email:
                    user.email = activation.pending_email
                activation.expires_at = timezone.now() - timedelta(minutes=10)
                user.save(update_fields=['email'])
                activation.save(update_fields=['expires_at'])

                return redirect('profile')
                
            elif retry_available_at > now: # If the retry delay changes, it will be stored in the session and the user cannot retry for a while.
                self.request.session['retry_available_at'] = retry_available_at.timestamp()
                form.add_error('verification_code', 'Too many attempts.')
                self.request.session['email_activation_failed_attempts'] += 1
            else:
                form.add_error('verification_code', 'The verification code is incorrect')
                self.request.session['email_activation_failed_attempts'] += 1
        else: # Return an error if the user has exceeded the retry limit. 
            minutes = int((retry_available_at - now).total_seconds() / 60) + 1
            form.add_error('verification_code', f'Too many attempts. Please try again in {minutes} minutes.')
        return render(request, self.template_name, context=context)

class UserPasswordChangeView(LoginRequiredMixin, View):
    template_name = 'accounts/change_password.html'
    def get(self, request):
        form = forms.UserPasswordChangeForm(request.user)
        return render(request, self.template_name, {'form': form})
    
    def post(self, request:HttpRequest):
        form = forms.UserPasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            return redirect('password_changed_successfully')
        return render(request, self.template_name, {'form': form})

class PasswordChangedSuccessfullyView(TemplateView):
    template_name = 'accounts/password_changed_successfully.html'

# users = models.User.objects.all()
# for user in users:
#     print(user.first_name)
#     print(user.email_active_code)
#     print(user.is_email_active)
#     # user.delete()
#     print('------------------')