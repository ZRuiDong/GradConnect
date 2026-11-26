from django import forms


class ApplicationDateInput(forms.DateTimeInput):
    template_name = "widgets/application_date.html"

    def __init__(self, *, with_time=True):
        self.with_time = with_time
        super().__init__(
            format="%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d",
            attrs={"placeholder": "YYYY-MM-DD HH:mm" if with_time else "YYYY-MM-DD"},
        )

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        context["native_type"] = "datetime-local" if self.with_time else "date"
        context["picker_label"] = "选择时间" if self.with_time else "选择日期"
        return context


class DropdownCheckboxSelect(forms.CheckboxSelectMultiple):
    template_name = "widgets/dropdown_checkbox_select.html"
    option_template_name = "widgets/dropdown_checkbox_option.html"

    def __init__(self, *args, label="", placeholder="不限", **kwargs):
        self.filter_label = label
        self.placeholder = placeholder
        super().__init__(*args, **kwargs)

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        selected = [str(option["label"]) for _, options, _ in context["widget"]["optgroups"]
                    for option in options if option["selected"]]
        context.update(filter_label=self.filter_label, placeholder=self.placeholder, selection_count=len(selected),
                       selection_text=(selected[0] + (f" 等{len(selected)}项" if len(selected) > 1 else "")) if selected else self.placeholder)
        return context
