"""Student presence and daily aggregates; no raw navigation or playback log."""
import calendar
import logging
from collections import Counter
from datetime import date, timedelta
from django import forms
from django.db import DatabaseError, transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from .models import ContentVisitDaily, StudentDailyActivity, User


logger = logging.getLogger(__name__)
ONLINE_WINDOW = timedelta(minutes=5)
WRITE_INTERVAL = timedelta(seconds=60)


def eligible_student(user):
    return user.is_authenticated and user.is_active and not user.is_staff and not user.is_superuser and not user.is_archived


def speculative_request(request):
    purpose = request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")
    return any(word in purpose.lower() for word in ["prefetch", "prerender"])


def touch_activity(user, now=None):
    if not eligible_student(user):
        return
    now = now or timezone.now()
    today = timezone.localdate(now)
    if (user.last_seen_at and now-WRITE_INTERVAL < user.last_seen_at <= now
            and timezone.localdate(user.last_seen_at) == today and user.online_until and user.online_until > now):
        return
    try:
        with transaction.atomic():
            # Conditional writes throttle across tabs and server workers, not just this process.
            changed = User.objects.filter(pk=user.pk, is_active=True, is_archived=False, is_staff=False, is_superuser=False).filter(
                Q(last_seen_at__isnull=True) | Q(last_seen_at__lte=now-WRITE_INTERVAL) | Q(last_seen_at__date__lt=today)
                | Q(online_until__isnull=True) | Q(online_until__lte=now)
            ).update(last_seen_at=now, online_until=now+ONLINE_WINDOW)
            if changed:
                entry, created = StudentDailyActivity.objects.get_or_create(student=user, day=today,
                    defaults={"first_seen_at": now, "last_seen_at": now})
                if not created:
                    StudentDailyActivity.objects.filter(pk=entry.pk, last_seen_at__lt=now).update(last_seen_at=now)
    except DatabaseError:
        logger.exception("记录学生活跃状态失败")


def record_content_click(request, kind, object_id):
    if request.method != "GET" or speculative_request(request) or not eligible_student(request.user):
        return
    now = timezone.now()
    try:
        with transaction.atomic():
            row, _ = ContentVisitDaily.objects.get_or_create(student=request.user, kind=kind,
                object_id=object_id, day=timezone.localdate(now))
            ContentVisitDaily.objects.filter(pk=row.pk).update(views=F("views")+1, last_visited_at=now)
    except DatabaseError:
        logger.exception("记录内容点击量失败")


def aggregate_metrics(queryset, today=None):
    today = today or timezone.localdate()
    values = queryset.filter(day__lte=today).aggregate(total=Sum("views"),
        month=Sum("views", filter=Q(day__gte=today.replace(day=1))), today=Sum("views", filter=Q(day=today)))
    return {key: value or 0 for key, value in values.items()}


def detail_metrics(request, kind, item):
    record_content_click(request, kind, item.pk)
    return {"content_metrics": aggregate_metrics(ContentVisitDaily.objects.filter(kind=kind, object_id=item.pk))}


def attach_content_metrics(page, kind):
    if kind not in ContentVisitDaily.Kind.values:
        return
    ids = [item.pk for item in page]
    today = timezone.localdate()
    values = ContentVisitDaily.objects.filter(kind=kind, object_id__in=ids, day__lte=today).order_by().values("object_id").annotate(
        total=Sum("views"), month=Sum("views", filter=Q(day__gte=today.replace(day=1))), today=Sum("views", filter=Q(day=today)))
    metrics = {row["object_id"]: {key: row[key] or 0 for key in ["total", "month", "today"]} for row in values}
    for item in page:
        item.content_metrics = metrics.get(item.pk, {"total": 0, "month": 0, "today": 0})


class ActivityMonthForm(forms.Form):
    month = forms.DateField(label="活跃月份", input_formats=["%Y-%m"],
        error_messages={"invalid": "请选择有效的年份和月份。"})

    def clean_month(self):
        value = self.cleaned_data["month"].replace(day=1)
        if value.year < 1900 or value > timezone.localdate().replace(day=1):
            raise forms.ValidationError("请选择1900年至本月之间的月份。")
        return value


def activity_heatmap(year, selected_month, today, active_days, clicks_by_day):
    first = date(year, 1, 1)
    last = date(year, 12, 31)
    start = first - timedelta(days=first.weekday())
    weeks = (last - start).days // 7 + 1
    cells = []
    for index in range(weeks * 7):
        day = start + timedelta(days=index)
        if day.year != year:
            cells.append(None)
            continue
        clicks = clicks_by_day[day]
        active = day in active_days or clicks > 0
        level = 3 if clicks >= 5 else 2 if clicks else int(active)
        cells.append({"date": day, "active": active, "future": day > today, "level": level,
                      "clicks": clicks, "selected": day.month == selected_month})
    labels = [{"month": month, "column": (date(year, month, 1) - start).days // 7 + 1}
              for month in range(1, 13, 2)]
    return {"weeks": weeks, "cells": cells, "labels": labels}


def student_activity_context(request, student):
    today = timezone.localdate()
    selection = request.GET.get("month", today.strftime("%Y-%m"))
    if "year" in request.GET or "month_number" in request.GET:
        selection = f'{request.GET.get("year", "")}-{request.GET.get("month_number", "")}'
    form = ActivityMonthForm({"month": selection})
    valid = form.is_valid()
    month = form.cleaned_data["month"] if valid else today.replace(day=1)
    length = calendar.monthrange(month.year, month.month)[1]
    end = min(today, month.replace(day=length))
    active_days = set()
    clicks_by_day, kinds = Counter(), Counter()
    if valid:
        start, year_end = date(month.year, 1, 1), min(today, date(month.year, 12, 31))
        active_days = set(student.activity_days.filter(day__range=(start, year_end)).values_list("day", flat=True))
        visits = student.content_visits.filter(day__range=(start, year_end)).order_by().values("day", "kind").annotate(n=Sum("views"))
        for row in visits:
            day = row["day"]
            clicks_by_day[day] += row["n"]
            if month <= day <= end:
                kinds[row["kind"]] += row["n"]
    days = {day for day in active_days if month <= day <= end}
    ratio = len(days)/end.day*100 if valid else 0
    rate = round(ratio, 1)
    label = "高活跃" if ratio >= 60 else "中等活跃" if ratio >= 30 else "低活跃" if days else "暂无活跃"
    calendar_days = [{"day": day, "active": date(month.year, month.month, day) in days,
        "future": day > end.day} for day in range(1, length+1)]
    return {"activity_form": form, "activity_years": range(today.year, 1899, -1), "activity_months": range(1, 13),
        "activity_today": today, "student_activity": {"valid": valid, "month": month, "days": len(days),
            "elapsed": end.day, "rate": rate, "label": label, "clicks": sum(kinds.values()),
            "kinds": [{"label": text, "count": kinds[key]} for key, text in ContentVisitDaily.Kind.choices],
            "calendar": calendar_days,
            "heatmap": activity_heatmap(month.year, month.month, today, active_days, clicks_by_day) if valid else None}}
