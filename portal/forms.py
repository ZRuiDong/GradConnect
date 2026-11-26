from pathlib import Path
import re
from datetime import date
from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from .models import User, CadreTenure, PolicyRevision, Leave, FAQ, Video, Notification, ServiceGuide, GuideAttachment, InquiryCategory, Registration, StudentImportBatch
from .regions import CITIES_BY_PROVINCE, OVERSEAS
from .uploads import (MAX_ATTACHMENTS, MAX_ATTACHMENT_BYTES, NOTIFICATION_FILE_TYPES, REGISTRATION_FILE_TYPES,
                      validate_application_file_size, validate_guide_upload, validate_notification_upload,
                      validate_previewable_upload, validate_registration_upload)
from .widgets import ApplicationDateInput, DropdownCheckboxSelect


VIDEO_MAX_FILE_BYTES = 500 * 1024 * 1024
ATTENDANCE_MAX_FILE_BYTES = 2 * 1024 * 1024


PHONE_SEPARATOR = r"[ \-]?"
CHINA_COUNTRY_CODE = rf"(?:\+86|0086){PHONE_SEPARATOR}"
MOBILE_PHONE = rf"(?:{CHINA_COUNTRY_CODE})?1[3-9][0-9](?:{PHONE_SEPARATOR}[0-9]{{4}}){{2}}"
CHINA_AREA_CODE = r"(?:10|2[0-9]|[3-9][0-9]{2})"
LANDLINE_AREA = rf"(?:0{CHINA_AREA_CODE}|\(0{CHINA_AREA_CODE}\)){PHONE_SEPARATOR}"
CHINA_INTERNATIONAL_AREA = rf"{CHINA_COUNTRY_CODE}(?:0?{CHINA_AREA_CODE}|\(0?{CHINA_AREA_CODE}\)){PHONE_SEPARATOR}"
LANDLINE_PHONE = rf"(?:{LANDLINE_AREA}|{CHINA_INTERNATIONAL_AREA})?[1-9][0-9]{{6,7}}(?: *(?:转|[xX#\-]) *[0-9]{{1,6}})?"
SERVICE_PHONE = rf"[48]00{PHONE_SEPARATOR}[0-9]{{3}}{PHONE_SEPARATOR}[0-9]{{4}}"
INTERNATIONAL_PHONE = rf"(?:\+|00)(?!86)[1-9](?:{PHONE_SEPARATOR}[0-9]){{6,14}}"
PHONE_PATTERN = rf"(?:{MOBILE_PHONE}|{LANDLINE_PHONE}|{SERVICE_PHONE}|{INTERNATIONAL_PHONE})"
PHONE_HINT = "例如 13800138000、0571-12345678 或 +86 13800138000。境外号码请带国家或地区代码。"
validate_phone_number = RegexValidator(rf"\A{PHONE_PATTERN}\Z",
    "联系电话格式有误。" + PHONE_HINT, code="invalid_phone")


class PhoneField(forms.CharField):
    default_validators = [validate_phone_number]
    widget = forms.TextInput(attrs={"type": "tel", "pattern": rf" *{PHONE_PATTERN} *", "title": PHONE_HINT})

    def __init__(self, **kwargs):
        kwargs.setdefault("help_text", PHONE_HINT)
        super().__init__(**kwargs)


class LoginForm(AuthenticationForm):
    username = forms.CharField(label="学号 / 管理员账号", max_length=150,
                               widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "username"}))
    password = forms.CharField(label="密码", strip=False,
                               widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    error_messages = {"invalid_login": "账号或密码不正确，请重新输入。", "inactive": "账号已停用，请联系管理员。"}


class StudentProfileMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in User.REQUIRED_STUDENT_FIELDS:
            self.fields[name].required = True
        self.fields["id_number"].help_text = "填写18位居民身份证号，末位 X 不区分大小写。"
        self.fields["party_branch"].label = "所在党支部（选填）"
        self.fields["student_class"].label = "所在班级（选填）"
        self.fields["party_branch"].help_text = "没有所属党支部时可留空，也可填写“无”。"
        self.fields["department"].label = "院系（选填）"

    def clean_id_number(self):
        value = self.cleaned_data["id_number"].upper()
        if not re.fullmatch(r"[1-9][0-9]{16}[0-9X]", value):
            raise ValidationError("请填写18位身份证号，末位可为 X。")
        try:
            birthday = date(int(value[6:10]), int(value[10:12]), int(value[12:14]))
        except ValueError:
            raise ValidationError("身份证号中的出生日期无效。")
        from django.utils import timezone
        if birthday > timezone.localdate():
            raise ValidationError("身份证号中的出生日期不能晚于今天。")
        return value

STUDENT_PROFILE_FIELDS = ["username", "full_name", "id_number", "enrollment_status", "party_branch", "student_class", "political_status", "department"]


class StudentCreationForm(StudentProfileMixin, UserCreationForm):
    def save(self, commit=True):
        item = super().save(commit=False)
        item.password_change_required = True
        if commit:
            item.save()
        return item

    class Meta:
        model = User
        fields = STUDENT_PROFILE_FIELDS
        labels = {"username": "学号"}


class AccountForm(StudentProfileMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = [*STUDENT_PROFILE_FIELDS, "is_active"]
        labels = {"username": "学号", "is_active": "允许登录"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].disabled = True

    def clean_is_active(self):
        value = self.cleaned_data["is_active"]
        if value and self.instance.is_archived:
            raise ValidationError("已归档学生须先恢复到信息列表，再允许登录。")
        return value


class CadreTenureDatesMixin:
    def clean_ends_on(self):
        return self.cleaned_data.get("ends_on") or date(2999, 12, 31)

    def clean(self):
        data = super().clean()
        if data.get("starts_on") and data.get("ends_on") and data["ends_on"] < data["starts_on"]:
            self.add_error("ends_on", "结束日期不能早于开始日期。")
        return data


class CadreTenureForm(CadreTenureDatesMixin, forms.ModelForm):
    class Meta:
        model = CadreTenure
        fields = ["position", "starts_on", "ends_on"]
        widgets = {name: forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}) for name in ["starts_on", "ends_on"]}
        help_texts = {"ends_on": "未填写时默认2999-12-31，可修改为实际结束日期。"}

class CadreTenureImportForm(CadreTenureDatesMixin, forms.Form):
    # 批量校验不逐行执行模型约束查询；共用日期校验，确认时仍由数据库约束兜底。
    position = forms.CharField(label="任职职务", max_length=100)
    starts_on = forms.DateField(label="开始日期")
    ends_on = forms.DateField(label="结束日期", required=False)


CadreTenureFormSet = forms.inlineformset_factory(User, CadreTenure, form=CadreTenureForm, extra=0,
    can_delete=True, max_num=100, validate_max=True, absolute_max=200)


class StudentFilterForm(forms.Form):
    q = forms.CharField(label="综合搜索", max_length=200, required=False,
        widget=forms.TextInput(attrs={"placeholder": "姓名、学号、班级、党支部或当前职务", "autocomplete": "off"}))
    student_class = forms.MultipleChoiceField(label="所在班级", required=False,
        widget=DropdownCheckboxSelect(label="所在班级", placeholder="不限班级"))
    party_branch = forms.MultipleChoiceField(label="所在党支部", required=False,
        widget=DropdownCheckboxSelect(label="所在党支部", placeholder="不限党支部"))
    political_status = forms.MultipleChoiceField(label="政治面貌", required=False,
        widget=DropdownCheckboxSelect(label="政治面貌", placeholder="不限政治面貌"),
        choices=[*User.Politics.choices, ("__empty__", "未填写")])
    enrollment_status = forms.ChoiceField(label="在校状态", required=False, choices=[("", "全部"), *User.EnrollmentStatus.choices])
    current_position = forms.MultipleChoiceField(label="当前履职职务", required=False,
        widget=DropdownCheckboxSelect(label="当前履职职务", placeholder="不限职务"))
    cadre = forms.ChoiceField(label="干部履职记录", required=False, choices=[("", "全部"), ("yes", "有履职记录"), ("no", "无履职记录")])
    is_active = forms.ChoiceField(label="登录状态", required=False, choices=[("", "全部"), ("1", "允许登录"), ("0", "已停用")])
    completeness = forms.ChoiceField(label="资料完整性", required=False, choices=[("", "全部"), ("complete", "已补全"), ("incomplete", "待补全")])
    archive = forms.ChoiceField(label="学生范围", choices=[("current", "当前学生"), ("archived", "已归档学生"), ("all", "全部学生")])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        students = User.objects.filter(is_staff=False, is_superuser=False)
        for name in ["student_class", "party_branch"]:
            values = students.exclude(**{name: ""}).order_by(name).values_list(name, flat=True).distinct()
            self.fields[name].choices = [(value, value) for value in values]
        self.fields["party_branch"].choices = [*self.fields["party_branch"].choices, ("__empty__", "未填写")]
        from .student_services import current_tenures
        titles = current_tenures().filter(student__is_staff=False, student__is_superuser=False).order_by("position").values_list("position", flat=True).distinct()
        self.fields["current_position"].choices = [(title, title) for title in titles]


class StudentDeleteConfirmForm(forms.Form):
    confirmed = forms.BooleanField(label="我已核对名单，确认按上述规则删除或归档这些学生。")


STUDENT_IMPORT_MAX_ROWS = 2000
STUDENT_IMPORT_MAX_BYTES = 5 * 1024 * 1024
STUDENT_IMPORT_HEADERS = ["学号", "姓名", "身份证号", "在校状态", "所在党支部", "所在班级", "政治面貌", "院系", "初始密码"]
STUDENT_IMPORT_COLUMNS = dict(zip(STUDENT_IMPORT_HEADERS[:-1], STUDENT_PROFILE_FIELDS))
STUDENT_POLITICS_UPDATE_HEADERS = ["学号", "政治面貌"]


class StudentImportRowForm(StudentCreationForm):
    """复用字段和密码校验；唯一性由整批查重及确认事务统一保证。"""

    def __init__(self, *args, import_mode="create", **kwargs):
        super().__init__(*args, **kwargs)
        if import_mode == "update":
            self.fields["password1"].required = self.fields["password2"].required = False

    def clean_username(self):
        return self.cleaned_data.get("username")

    def validate_unique(self):
        # 服务层已用一次查询检查全部现有账号，确认时仍会重新检查。
        pass


class StudentUpdateRowForm(StudentProfileMixin, forms.ModelForm):
    """只校验 CSV 中选定的字段，允许历史账号逐项补充资料。"""
    class Meta:
        model = User
        fields = STUDENT_PROFILE_FIELDS
        labels = {"username": "学号"}

    def __init__(self, *args, update_fields, **kwargs):
        super().__init__(*args, **kwargs)
        included = {"username", *update_fields}
        for name in list(self.fields):
            if name not in included:
                self.fields.pop(name)

    def validate_unique(self):
        # 学号只用于精确定位，权限和预览后的冲突由服务层重新检查。
        pass


class StudentImportForm(forms.Form):
    mode = forms.ChoiceField(required=False, initial=StudentImportBatch.Mode.MERGE,
        choices=StudentImportBatch.Mode.choices, widget=forms.HiddenInput)
    file = forms.FileField(
        label="学生信息 CSV",
        widget=forms.FileInput(attrs={"accept": ".csv", "data-max-bytes": STUDENT_IMPORT_MAX_BYTES}),
        help_text=f"UTF-8 CSV，单次最多 {STUDENT_IMPORT_MAX_ROWS} 人、5 MB。学号须填写，匹配已有学生时只更新有填写的资料。",
    )

    def clean_file(self):
        value = self.cleaned_data["file"]
        if Path(value.name).suffix.lower() != ".csv" or value.size > STUDENT_IMPORT_MAX_BYTES:
            raise ValidationError("请上传不超过 5 MB 的 CSV 文件。")
        return value

    def clean_mode(self):
        return self.cleaned_data.get("mode") or StudentImportBatch.Mode.MERGE


class StudentRosterUploadForm(forms.Form):
    file = forms.FileField(label="Excel名单", widget=forms.FileInput(attrs={"accept": ".xlsx,.xls", "data-max-bytes": STUDENT_IMPORT_MAX_BYTES}),
        help_text="支持.xlsx和.xls，单次最多2000行、5 MB；学号列建议使用文本格式，姓名必须与账号一致。")

    def clean_file(self):
        value = self.cleaned_data["file"]
        if Path(value.name).suffix.lower() not in {".xlsx", ".xls"} or value.size > STUDENT_IMPORT_MAX_BYTES:
            raise ValidationError("请上传不超过5 MB的Excel文件（.xlsx或.xls）。")
        return value


class MultipleFileInput(forms.FileInput):
    allow_multiple_selected = True


class AttachmentsField(forms.FileField):
    widget = MultipleFileInput
    default_error_messages = {"required": "请至少上传一份申请附件。"}

    def __init__(self, *, accept="", **kwargs):
        super().__init__(**kwargs)
        self.widget.attrs.update({
            "data-max-bytes": MAX_ATTACHMENT_BYTES,
            "data-max-files": MAX_ATTACHMENTS,
            "data-required-message": self.error_messages["required"],
        })
        if accept:
            self.widget.attrs["accept"] = accept

    def clean(self, data, initial=None):
        values = data if isinstance(data, (tuple, list)) else ([data] if data else [])
        if not values and self.required:
            raise ValidationError(self.error_messages["required"], code="required")
        if len(values) > MAX_ATTACHMENTS:
            raise ValidationError(f"最多上传 {MAX_ATTACHMENTS} 个附件。")
        valid_files, errors = [], []
        clean_file = super().clean
        for value in values:
            try:
                valid_files.append(clean_file(value, initial))
            except ValidationError as exc:
                errors.extend(f"“{value.name}”：{message}" for message in exc.messages)
        if errors:
            raise ValidationError(errors)
        return valid_files


class EditableAttachmentsForm(forms.ModelForm):
    remove_attachments = forms.ModelMultipleChoiceField(label="移除已有附件", required=False,
        queryset=GuideAttachment.objects.none(), widget=forms.CheckboxSelectMultiple)
    content_field = None

    def __init__(self, *args, attachment_owner=None, **kwargs):
        super().__init__(*args, **kwargs)
        owner = attachment_owner if attachment_owner is not None else self.instance
        self.existing_attachments = owner.attachments.all() if owner.pk else self.fields["remove_attachments"].queryset
        count = len(self.existing_attachments)
        self.fields["attachments"].widget.attrs["data-existing-files"] = count
        if count:
            self.fields["remove_attachments"].queryset = self.existing_attachments
            self.fields["remove_attachments"].widget.attrs["data-remove-file"] = "true"
        else:
            self.fields.pop("remove_attachments")

    def clean(self):
        data = super().clean()
        retained = len(self.existing_attachments) - len(data.get("remove_attachments", []))
        if "attachments" in data:
            count = retained + len(data["attachments"])
            if count > MAX_ATTACHMENTS:
                self.add_error("attachments", f"保留与新增附件合计最多 {MAX_ATTACHMENTS} 份，可先勾选移除旧附件。")
            if self.content_field and not count and not data.get("body"):
                raise ValidationError(f"请填写{self.content_field}正文或上传附件。")
        return data


class NotificationForm(EditableAttachmentsForm):
    content_field = "通知"
    attachments = AttachmentsField(label="通知附件", required=False, validators=[validate_notification_upload],
        accept=",".join(NOTIFICATION_FILE_TYPES),
        help_text="支持 Word、Excel、PDF、常见图片、PPT、TXT、CSV、ZIP。附件合计最多 10 份，每份最多 20 MB。")

    class Meta:
        model = Notification
        fields = ["title", "category", "summary", "body"]
        widgets = {"body": forms.Textarea(attrs={"rows": 12})}


class NotificationFilterForm(forms.Form):
    q = forms.CharField(label="搜索通知", max_length=200, required=False,
                        widget=forms.TextInput(attrs={"placeholder": "搜索通知标题、摘要或正文"}))
    category = forms.ChoiceField(label="通知类别", required=False,
                                  choices=[("", "全部类别"), *Notification.Category.choices])
    status = forms.ChoiceField(label="发布状态", required=False,
                               choices=[("", "全部状态"), *Notification.Status.choices])

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is None or not user.is_staff:
            self.fields.pop("status")


class PolicyForm(EditableAttachmentsForm):
    content_field = "制度"
    attachments = AttachmentsField(label="制度附件", required=False, validators=[validate_previewable_upload],
        help_text="文件格式不限。附件合计最多 10 份，每份最多 20 MB。PDF 和常见图片可在线查看，其余文件可下载。")
    category = forms.ChoiceField(label="制度类别", choices=[("", "请选择制度类别"), *PolicyRevision.Category.choices])

    class Meta:
        model = PolicyRevision
        fields = ["title", "category", "summary", "body"]
        widgets = {"body": forms.Textarea(attrs={"rows": 10})}


class StudentIdentityForm(forms.ModelForm):
    account_name = forms.CharField(label="姓名", disabled=True, max_length=80, help_text="从登录账号带入；如有错误，请联系管理员更正账号资料。")
    account_number = forms.CharField(label="学号", disabled=True, max_length=150)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.update(account_name=user.full_name, account_number=user.username)
        self.order_fields(["account_name", "account_number", *self.fields])


class ApplicationRegionForm(StudentIdentityForm):
    province = forms.ChoiceField(label="省份 / 地区",
        choices=[("", "请选择省份 / 地区"), *((name, name) for name in CITIES_BY_PROVINCE)],
        widget=forms.Select(attrs={"data-application-province": ""}))
    city = forms.ChoiceField(label="城市",
        choices=[("", "请选择城市"), *((name, [(city, city) for city in cities]) for name, cities in CITIES_BY_PROVINCE.items())],
        widget=forms.Select(attrs={"data-application-city": ""}))

    def clean(self):
        data = super().clean()
        province, city = data.get("province"), data.get("city")
        if province and city and city not in CITIES_BY_PROVINCE[province]:
            self.add_error("city", "请选择该省份或地区下的城市。")
        return data


APPLICATION_TIME_ERROR = {"invalid": "请输入有效的日期和时间，格式为 YYYY-MM-DD HH:mm。"}


class LeaveForm(ApplicationRegionForm):
    destination_detail = forms.CharField(label="境外目的地", max_length=100, required=False,
        help_text="选择境外时，请填写国家或地区及城市。",
        widget=forms.TextInput(attrs={"data-overseas-destination": OVERSEAS}))
    tutor_signature = forms.ChoiceField(label="是否导师本人线下签字", choices=Leave._meta.get_field("tutor_signature").choices,
        widget=forms.RadioSelect)
    contact = PhoneField(label="联系电话", max_length=40)
    attachments = AttachmentsField(label="请假附件（请假单）", validators=[validate_application_file_size],
        error_messages={"required": "请假必须要上传请假单"},
        help_text="请上传请假单，可一并上传其他佐证材料。文件格式不限，合计最多 10 份，每份最多 20 MB。")

    class Meta:
        model = Leave
        fields = ["kind", "reason", "starts_at", "ends_at", "province", "city", "contact", "tutor_signature"]
        widgets = {"starts_at": ApplicationDateInput(), "ends_at": ApplicationDateInput(),
                   "reason": forms.Textarea(attrs={"rows": 5})}
        error_messages = {"starts_at": APPLICATION_TIME_ERROR, "ends_at": APPLICATION_TIME_ERROR}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["province"].label = "去往省份 / 地区"
        self.fields["city"].label = "去往城市"
        self.fields["starts_at"].help_text = "补请假可选择今天以前的开始时间。"
        self.order_fields(["account_name", "account_number", "kind", "reason", "starts_at", "ends_at", "province", "city",
                           "destination_detail", "contact", "tutor_signature", "attachments"])

    def clean(self):
        data = super().clean()
        if data.get("starts_at") and data.get("ends_at") and data["ends_at"] <= data["starts_at"]:
            self.add_error("ends_at", "结束时间必须晚于开始时间。")
        if data.get("province") == OVERSEAS and data.get("destination_detail") == "":
            self.add_error("destination_detail", "请填写境外目的地的国家或地区及城市。")
        return data


class LeaveFilterForm(forms.Form):
    q = forms.CharField(label="关键词", max_length=200, required=False,
                        widget=forms.TextInput(attrs={"placeholder": "姓名、学号或请假原因"}))
    status = forms.ChoiceField(label="办理状态", required=False,
                               choices=[("", "全部状态"), *Leave.Status.choices])
    start_date = forms.DateField(label="开始日期", required=False, input_formats=["%Y-%m-%d"],
                                 widget=ApplicationDateInput(with_time=False),
                                 error_messages={"invalid": "请输入有效的开始日期（YYYY-MM-DD）。"})
    end_date = forms.DateField(label="结束日期", required=False, input_formats=["%Y-%m-%d"],
                               widget=ApplicationDateInput(with_time=False),
                               error_messages={"invalid": "请输入有效的结束日期（YYYY-MM-DD）。"})

    def clean(self):
        data = super().clean()
        if data.get("start_date") and data.get("end_date") and data["start_date"] > data["end_date"]:
            self.add_error("end_date", "结束日期不能早于开始日期。")
        return data


class MessageForm(forms.Form):
    body = forms.CharField(label="留言内容", max_length=5000, widget=forms.Textarea(attrs={"rows": 5}))
    attachments = AttachmentsField(label="图片和文件", required=False, validators=[validate_previewable_upload],
        help_text="每条消息最多 10 份附件，每份最多 20 MB。")


class ConversationForm(MessageForm):
    category = forms.ChoiceField(label="咨询类别", choices=[("", "请选择咨询类别"), *InquiryCategory.choices])
    subject = forms.CharField(label="咨询主题", max_length=200)
    field_order = ["category", "subject", "body"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["body"].label = "问题详情"
        self.fields["body"].widget.attrs["placeholder"] = "请完整说明问题背景、事情经过、已尝试的处理方式，以及希望解决的具体问题。"


class InquiryFilterForm(forms.Form):
    q = forms.CharField(label="搜索关键词", max_length=200, required=False,
                        widget=forms.TextInput(attrs={"placeholder": "输入关键词搜索"}))
    category = forms.ChoiceField(label="咨询类别", required=False,
                                  choices=[("", "全部类别"), *InquiryCategory.choices])


class FAQFilterForm(InquiryFilterForm):
    status = forms.ChoiceField(label="发布状态", required=False,
        choices=[("published", "已发布"), ("draft", "草稿"), ("withdrawn", "已撤回")])

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is None or not user.is_staff:
            self.fields.pop("status")


class ConsultationFilterForm(InquiryFilterForm):
    waiting = forms.ChoiceField(label="回复状态", required=False,
        choices=[("", "全部咨询"), ("1", "等待回复"), ("0", "已回复")])


class FAQForm(forms.ModelForm):
    class Meta:
        model = FAQ
        fields = ["question", "category", "answer"]
        widgets = {"answer": forms.Textarea(attrs={"rows": 10})}


class VideoMetadataForm(forms.ModelForm):
    category = forms.ChoiceField(label="视频类别", choices=[("", "请选择视频类别"), *Video.Category.choices])

    class Meta:
        model = Video
        fields = ["title", "category", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 5})}


class VideoForm(VideoMetadataForm):
    class Meta(VideoMetadataForm.Meta):
        fields = ["title", "category", "description", "file"]
        widgets = {**VideoMetadataForm.Meta.widgets, "file": forms.FileInput(attrs={
            "accept": ".mp4,video/mp4",
            "data-max-bytes": VIDEO_MAX_FILE_BYTES,
            "data-oversize-message": "视频超过 500 MB 上限，请压缩视频或选择较小的文件。",
        })}
        error_messages = {"file": {"required": "请选择要上传的 MP4 视频。", "empty": "视频文件为空，请重新选择。"}}

    def clean_file(self):
        value = self.cleaned_data["file"]
        if value.size > VIDEO_MAX_FILE_BYTES:
            raise ValidationError(f"“{value.name}”超过 500 MB 上限，请压缩视频或选择较小的文件。", code="file_too_large")
        if Path(value.name).suffix.lower() != ".mp4":
            raise ValidationError("请上传 MP4 格式文件。")
        head = value.read(16)
        value.seek(0)
        if head[4:8] != b"ftyp":
            raise ValidationError("文件内容不是有效的 MP4 容器。")
        return value


class PolicyFilterForm(forms.Form):
    q = forms.CharField(label="搜索制度", required=False, max_length=200,
        widget=forms.TextInput(attrs={"placeholder": "搜索制度标题、摘要或正文"}))
    category = forms.ChoiceField(label="制度类别", required=False, choices=[("", "全部类别"), *PolicyRevision.Category.choices])


class VideoFilterForm(forms.Form):
    q = forms.CharField(label="搜索视频", required=False, max_length=200,
        widget=forms.TextInput(attrs={"placeholder": "搜索视频标题或内容介绍"}))
    category = forms.ChoiceField(label="视频类别", required=False, choices=[("", "全部类别"), *Video.Category.choices])


class RegistrationForm(ApplicationRegionForm):
    attachments = AttachmentsField(label="申请附件", validators=[validate_registration_upload],
        accept=",".join(REGISTRATION_FILE_TYPES),
        help_text='可去<a href="/guides/">办事指南（业务流程）模块</a>寻找申请模板。至少上传 1 份，最多 10 份；支持 JPG/PNG、Word、Excel、PDF，每份最多 20 MB。')
    has_dorm = forms.TypedChoiceField(label="是否有校内宿舍", choices=[("", "请选择"), ("yes", "是"), ("no", "否")],
        coerce=lambda value: value == "yes", empty_value=None, widget=forms.RadioSelect)
    contact = PhoneField(label="本人联系电话", max_length=100)
    emergency_contact = PhoneField(label="紧急联系人电话", max_length=100)

    class Meta:
        model = Registration
        fields = ["starts_at", "ends_at", "employer", "position", "province", "city", "address", "contact", "emergency_name", "emergency_contact",
                  "rental_reason", "reason_detail", "has_dorm", "dorm_number"]
        widgets = {"starts_at": ApplicationDateInput(), "ends_at": ApplicationDateInput(),
                   "reason_detail": forms.Textarea(attrs={"rows": 4})}
        error_messages = {"starts_at": APPLICATION_TIME_ERROR, "ends_at": APPLICATION_TIME_ERROR}

    def __init__(self, *args, kind, source=None, **kwargs):
        self.kind = kind
        self.source = source
        super().__init__(*args, **kwargs)
        if source is not None:
            attachments = list(source.attachments.all())
            self.fields['retain_attachments'] = forms.MultipleChoiceField(label='保留原申请附件', required=False,
                choices=[(str(item.pk), item.original_name) for item in attachments],
                widget=forms.CheckboxSelectMultiple(attrs={"data-retain-file": "true"}),
                initial=[str(item.pk) for item in attachments], help_text='勾选的附件会沿用到新申请；取消勾选仅影响本次重提，原申请附件仍保留。')
            self.fields['attachments'].required = False
            self.fields['attachments'].help_text = '可保留原附件或上传新附件；合计至少1份、最多10份，每份最多20 MB。'
        if kind == Registration.Kind.INTERNSHIP:
            for name in ["rental_reason", "reason_detail", "has_dorm", "dorm_number"]:
                self.fields.pop(name)
            self.fields["employer"].required = self.fields["position"].required = True
            self.fields["address"].label = "实习详细地址"
            self.fields["address"].help_text = "填写区县、街道及门牌号。境外请一并填写国家或地区及城市。"
            self.fields["attachments"].label = "实习申请附件"
        else:
            for name in ["employer", "position"]:
                self.fields.pop(name)
            self.fields["rental_reason"].required = True
            self.fields["reason_detail"].help_text = "租房原因选择“其他”时必填。"
            self.fields["address"].label = "租房详细地址（精确到户）"
            self.fields["address"].help_text = "填写区县、街道、小区、楼栋及房间号。境外请一并填写国家或地区及城市。"
            self.fields["dorm_number"].help_text = "选择有校内宿舍时必填，例如：东区 3 栋 201。"
            self.fields["attachments"].label = "校外租房申请附件"
            self.order_fields(["account_name", "account_number", "rental_reason", "reason_detail", "starts_at", "ends_at",
                "province", "city", "address", "contact", "emergency_name", "emergency_contact", "has_dorm", "dorm_number", "attachments"])

    def clean(self):
        data = super().clean()
        if self.source is not None:
            retained = data.get('retain_attachments', [])
            uploaded = data.get('attachments', [])
            if not retained and not uploaded:
                self.add_error('attachments', '请保留或上传至少一份申请附件。')
            if len(retained) + len(uploaded) > MAX_ATTACHMENTS:
                self.add_error('attachments', '保留与新增附件合计最多10份。')
        if data.get("starts_at") and data.get("ends_at") and data["ends_at"] <= data["starts_at"]:
            self.add_error("ends_at", "结束时间必须晚于开始时间。")
        if self.kind == Registration.Kind.RENTAL:
            if data.get("rental_reason") == "other" and not data.get("reason_detail"):
                self.add_error("reason_detail", "租房原因选择“其他”时，请说明具体理由。")
            if data.get("has_dorm") is True and not data.get("dorm_number"):
                self.add_error("dorm_number", "有校内宿舍时，请填写校内宿舍号。")
            if data.get("has_dorm") is False:
                data["dorm_number"] = ""
        return data


class RegistrationFilterForm(LeaveFilterForm):
    q = forms.CharField(label="关键词", max_length=200, required=False,
        widget=forms.TextInput(attrs={"placeholder": "姓名、学号、单位或地址"}))
    status = forms.ChoiceField(label="审核状态", required=False, choices=[("", "全部状态"), *Registration.Status.choices])


class RegistrationReviewForm(forms.Form):
    action = forms.ChoiceField(choices=[("approve", "通过"), ("reject", "驳回")])
    note = forms.CharField(label="审核意见", max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 4}))

    def clean(self):
        data = super().clean()
        if data.get("action") == "reject" and not data.get("note"):
            self.add_error("note", "驳回时必须填写驳回原因。")
        return data


class ServiceGuideForm(EditableAttachmentsForm):
    attachments = AttachmentsField(label="上传附件", required=False, validators=[validate_guide_upload],
        accept=".xls,.xlsx,.doc,.docx,.pdf",
        help_text="支持 Excel、Word 或 PDF，附件合计最多 10 份，每份最多 20 MB。")

    class Meta:
        model = ServiceGuide
        fields = ["title", "category", "owner", "contact", "office", "process"]
        widgets = {"process": forms.Textarea(attrs={"rows": 14})}
        help_texts = {"contact": "填写电话、邮箱或联系说明。填写多项时可用分号隔开。" + PHONE_HINT}

    def clean_contact(self):
        contact = self.cleaned_data["contact"]
        if self.instance.pk and contact == self.instance.contact.strip():
            return contact
        for entry in re.split(r"[、，,；;\n]|\s+/\s+", contact):
            entry = entry.strip()
            labelled_phone = re.search(r"(?:电话|手机(?:号)?|座机)\s*[:：]\s*(.*)$", entry)
            if labelled_phone:
                validate_phone_number(labelled_phone[1].strip())
            elif re.match(r"[+0-9]|\([0-9]", entry) and "@" not in entry:
                validate_phone_number(entry)
        return contact


class ServiceGuideFilterForm(forms.Form):
    q = forms.CharField(label="搜索办事指南", max_length=200, required=False,
        widget=forms.TextInput(attrs={"placeholder": "搜索指南标题、负责人或办理流程"}))
    category = forms.ChoiceField(label="指南类别", required=False,
        choices=[("", "全部类别"), *ServiceGuide.Category.choices])
    status = forms.ChoiceField(label="发布状态", required=False,
        choices=[("", "全部状态"), *ServiceGuide.Status.choices])

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is None or not user.is_staff:
            self.fields.pop("status")


class AttendanceUploadForm(forms.Form):
    file = forms.FileField(label="月度打卡 CSV", widget=forms.FileInput(attrs={"accept": ".csv", "data-max-bytes": ATTENDANCE_MAX_FILE_BYTES}),
                          help_text="UTF-8 CSV，表头：学号、姓名、月份、打卡记录、请假天数。月份为 YYYY-MM，打卡记录填写当月打卡天数，两种天数均填写非负整数。单次最多 5000 行、2 MB，可包含多个月份。")

    def clean_file(self):
        value = self.cleaned_data["file"]
        if Path(value.name).suffix.lower() != ".csv" or value.size > ATTENDANCE_MAX_FILE_BYTES:
            raise ValidationError("请上传不超过 2 MB 的 CSV 文件。")
        return value


ATTENDANCE_DAY_CHOICES = [("clock_days", "打卡天数"), ("leave_days", "请假天数"), ("total_days", "总天数")]
ATTENDANCE_SORT_CHOICES = [("student_number", "学号"), ("student_name", "姓名"), ("month", "月份"), *ATTENDANCE_DAY_CHOICES]


class AttendanceMonthForm(forms.Form):
    year = forms.IntegerField(label="年份", min_value=1900, max_value=9999)
    month = forms.ChoiceField(label="月份", required=False, choices=[("", "全年"), *[(str(i), f"{i} 月") for i in range(1, 13)]])


class AttendanceFilterForm(AttendanceMonthForm):
    month_from = forms.DateField(label="起始年月", required=False, input_formats=["%Y-%m"],
        widget=forms.DateInput(format="%Y-%m", attrs={"type": "month", "min": "1900-01", "max": "9999-12"}))
    month_to = forms.DateField(label="结束年月", required=False, input_formats=["%Y-%m"],
        widget=forms.DateInput(format="%Y-%m", attrs={"type": "month", "min": "1900-01", "max": "9999-12"}))
    q = forms.CharField(label="学生姓名 / 学号", required=False, max_length=200,
                        widget=forms.TextInput(attrs={"placeholder": "输入姓名或学号"}))
    day_kind = forms.ChoiceField(label="天数类别", required=False, choices=ATTENDANCE_DAY_CHOICES)
    days_min = forms.IntegerField(label="最少天数", required=False, min_value=0, max_value=31,
        widget=forms.NumberInput(attrs={"placeholder": "不限", "step": "1"}))
    days_max = forms.IntegerField(label="最多天数", required=False, min_value=0, max_value=31,
        widget=forms.NumberInput(attrs={"placeholder": "不限", "step": "1"}))
    sort = forms.ChoiceField(label="排序字段", choices=ATTENDANCE_SORT_CHOICES, widget=forms.HiddenInput)
    direction = forms.ChoiceField(label="排序方向", choices=[("asc", "升序"), ("desc", "降序")], widget=forms.HiddenInput)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        excluded = ["year", "month"] if user.is_staff else ["q", "month_from", "month_to", "day_kind", "days_min", "days_max"]
        for name in excluded:
            self.fields.pop(name)

    def clean(self):
        data = super().clean()
        for name in ["month_from", "month_to"]:
            if data.get(name) and data[name].year < 1900:
                self.add_error(name, "年月的年份不能早于1900年。")
        if data.get("month_from") and data.get("month_to") and data["month_to"] < data["month_from"]:
            self.add_error("month_to", "结束年月不能早于起始年月。")
        if data.get("days_min") is not None and data.get("days_max") is not None and data["days_max"] < data["days_min"]:
            self.add_error("days_max", "最多天数不能小于最少天数。")
        if "day_kind" in self.fields:
            data["day_kind"] = data.get("day_kind") or "clock_days"
        return data
