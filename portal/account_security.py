from django.contrib import messages
from django.contrib.auth import logout, password_validation, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from .models import User
from .services import audit


class OwnPasswordChangeForm(PasswordChangeForm):
    error_messages = {
        **PasswordChangeForm.error_messages,
        "password_incorrect": "旧密码不正确，请重新输入。",
        "password_mismatch": "两次输入的新密码不一致，请重新确认。",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, label in (("old_password", "旧密码"), ("new_password1", "新密码"), ("new_password2", "确认新密码")):
            field = self.fields[name]
            field.label = label
            field.help_text = ""
            field.error_messages["required"] = f"请输入{label}。"
            field.error_messages["null_characters_not_allowed"] = f"{label}含有无效字符，请重新输入。"
        self.fields["new_password1"].widget.attrs["aria-describedby"] = "password-checklist"

    @sensitive_variables("value")
    def clean_new_password1(self):
        value = self.cleaned_data["new_password1"]
        if self.user.check_password(value):
            raise ValidationError("新密码不能与当前密码相同，请设置你本人使用的新密码。", code="password_unchanged")
        try:
            password_validation.validate_password(value, self.user)
        except ValidationError as exc:
            errors = []
            for error in exc.error_list:
                if error.code == "password_too_short":
                    message = f"新密码至少需要 {error.params['min_length']} 个字符。"
                elif error.code == "password_too_few_character_types":
                    message = error.message
                else:
                    message = {
                        "password_too_similar": "新密码与账号资料太相似，请换一个。",
                        "password_too_common": "这个密码过于常用，请换一个。",
                        "password_entirely_numeric": "新密码不能只包含数字。",
                    }.get(error.code, "新密码未通过安全校验，请更换后重试。")
                errors.append(ValidationError(message, code=error.code))
            raise ValidationError(errors) from exc
        return value

    def clean(self):
        self.validate_passwords("new_password1", "new_password2")
        return self.cleaned_data


@login_required
@require_POST
@sensitive_post_parameters("candidate")
@sensitive_variables("candidate")
def password_rules(request):
    candidate = request.POST.get("candidate", "")
    if not candidate or len(candidate) > 1024:
        return JsonResponse({"error": "请在保存时检查密码条件。"}, status=400)
    try:
        password_validation.validate_password(candidate, request.user)
    except ValidationError as exc:
        failed = [error.code for error in exc.error_list]
    else:
        failed = []
    return JsonResponse({"failed": failed})


@login_required
@sensitive_post_parameters('old_password', 'new_password1', 'new_password2')
@require_http_methods(['GET', 'POST'])
def password_change(request):
    changed = None
    with transaction.atomic():
        item = get_object_or_404(User.objects.select_for_update(), pk=request.user.pk, is_active=True, is_archived=False)
        force_relogin = item.password_change_required
        form = OwnPasswordChangeForm(item, request.POST if request.method == 'POST' else None)
        if request.method == 'POST':
            if item.password != request.user.password or item.session_revision != request.user.session_revision:
                form.add_error(None, '账号状态已变化，请重新登录后修改密码。')
            elif form.is_valid():
                changed = form.save(commit=False)
                changed.password_change_required = False
                changed.session_revision += 1
                changed.save(update_fields=['password', 'password_change_required', 'session_revision'])
                audit(changed, '本人修改登录密码', changed)
    if changed:
        if force_relogin:
            logout(request)
            messages.success(request, "密码已修改成功，请使用新密码重新登录。")
            return redirect("login")
        request.user = changed
        update_session_auth_hash(request, changed)
        messages.success(request, '密码已修改，其他登录会话已失效。')
        return redirect('password_change_done')
    minimum = max((validator.min_length for validator in password_validation.get_default_password_validators()
                   if isinstance(validator, password_validation.MinimumLengthValidator)), default=0)
    return render(request, "registration/password_change.html", {"form": form, "password_min_length": minimum})
