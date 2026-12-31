import csv
import io
import json
from datetime import datetime, timedelta

from django import forms
from django.contrib import admin
from django.contrib import messages
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from .models import Job, Holiday, CalendarEvent, PageVisit, OCRSettings, SiteTranslation, AdSnippet


# ── Job Admin ─────────────────────────────────────────────────────────────────

@admin.action(description='Mark selected jobs as failed')
def mark_failed(modeladmin, request, queryset):
    updated = queryset.update(status='failed')
    messages.warning(request, f'{updated} job(s) marked as failed.')

@admin.action(description='Mark selected VIP jobs as PAID (manual KHQR confirmation)')
def mark_paid(modeladmin, request, queryset):
    updated = queryset.filter(is_vip=True).exclude(payment_status='paid').update(payment_status='paid')
    messages.success(request, f'{updated} VIP job(s) marked as paid.')


@admin.action(description='Mark selected jobs as UNPAID')
def mark_unpaid(modeladmin, request, queryset):
    updated = queryset.filter(is_vip=True, payment_status='paid').update(payment_status='unpaid')
    messages.warning(request, f'{updated} job(s) marked as unpaid.')


@admin.action(description='Delete result files and reset to pending')
def reset_jobs(modeladmin, request, queryset):
    import os
    count = 0
    for job in queryset:
        if job.result and job.result.name:
            try:
                if os.path.exists(job.result.path):
                    os.remove(job.result.path)
            except Exception:
                pass
        job.result = None
        job.status = 'pending'
        job.error_message = ''
        job.save()
        count += 1
    messages.success(request, f'{count} job(s) reset to pending.')


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display  = ['short_id', 'tool', 'status_badge', 'vip_badge', 'payment_badge', 'payment_amount', 'file_size_display', 'created_at']
    list_filter   = ['status', 'is_vip', 'payment_status', 'tool', 'created_at']
    search_fields = ['id']
    readonly_fields = ['id', 'created_at']
    actions = [mark_paid, mark_unpaid, mark_failed, reset_jobs]
    ordering = ['-created_at']

    def short_id(self, obj):
        return str(obj.id)[:8] + '…'
    short_id.short_description = 'ID'

    def status_badge(self, obj):
        colors = {
            'done': '#059669', 'processing': '#2563eb',
            'failed': '#dc2626', 'pending': '#92400e',
        }
        color = colors.get(obj.status, '#64748b')
        return format_html(
            '<span style="background:{};color:white;padding:2px 8px;'
            'border-radius:10px;font-size:11px;font-weight:600">{}</span>',
            color, obj.status.upper()
        )
    status_badge.short_description = 'Status'

    def vip_badge(self, obj):
        if obj.is_vip:
            return format_html('<span style="background:#7c3aed;color:white;padding:2px 8px;border-radius:10px;font-size:11px;font-weight:600">VIP</span>')
        return format_html('<span style="color:#64748b;font-size:11px;">Standard</span>')
    vip_badge.short_description = 'Tier'

    def payment_badge(self, obj):
        if not obj.is_vip:
            return '—'
        colors = {'paid': '#059669', 'pending': '#d97706', 'unpaid': '#dc2626'}
        c = colors.get(obj.payment_status, '#64748b')
        return format_html(
            f'<span style="background:{c};color:white;padding:2px 8px;border-radius:10px;font-size:11px;font-weight:600">{obj.payment_status.upper()}</span>'
        )
    payment_badge.short_description = 'Payment'

    def file_size_display(self, obj):
        if obj.file:
            try:
                return f'{obj.file.size / 1024 / 1024:.1f} MB'
            except Exception:
                return '—'
        return '—'
    file_size_display.short_description = 'File Size'


# ── Holiday Admin ─────────────────────────────────────────────────────────────

@admin.action(description='✔ Mark selected as public holiday')
def make_public(modeladmin, request, queryset):
    updated = queryset.update(is_public=True)
    messages.success(request, f'{updated} holiday(s) marked as public.')

@admin.action(description='✖ Mark selected as non-public')
def make_non_public(modeladmin, request, queryset):
    updated = queryset.update(is_public=False)
    messages.success(request, f'{updated} holiday(s) marked as non-public.')

@admin.action(description='📋 Duplicate selected holidays to next year')
def duplicate_to_next_year(modeladmin, request, queryset):
    created = skipped = 0
    for h in queryset:
        try:
            next_start = h.start_date.replace(year=h.start_date.year + 1)
            next_end = h.end_date.replace(year=h.end_date.year + 1) if h.end_date else None
            _, was_created = Holiday.objects.get_or_create(
                start_date=next_start,
                defaults={
                    'name_en': h.name_en,
                    'name_kh': h.name_kh,
                    'end_date': next_end,
                    'is_public': h.is_public,
                    'is_lunar': h.is_lunar,
                }
            )
            if was_created:
                created += 1
            else:
                skipped += 1
        except Exception:
            skipped += 1
    messages.success(request, f'{created} holiday(s) duplicated to next year, {skipped} already existed.')


class HolidayYearFilter(admin.SimpleListFilter):
    """Quick year filter — shows all years that have holidays."""
    title = 'Year'
    parameter_name = 'year'

    def lookups(self, request, model_admin):
        years = Holiday.objects.dates('start_date', 'year').order_by('-start_date')
        return [(str(d.year), str(d.year)) for d in years]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(start_date__year=self.value())
        return queryset


@admin.register(Holiday)
class HolidayAdmin(admin.ModelAdmin):
    # ── List view ──────────────────────────────────────────────────
    list_display       = ['start_date', 'end_date', 'duration_display', 'name_kh', 'name_en', 'public_badge', 'lunar_badge']
    list_display_links = ['start_date']          # click date to open record
    list_editable      = ['name_kh', 'name_en']  # edit names inline, no need to open
    list_filter        = [HolidayYearFilter, 'is_public', 'is_lunar']
    search_fields      = ['name_kh', 'name_en']
    ordering           = ['start_date']
    date_hierarchy     = 'start_date'            # drill Year → Month → Day at top
    list_per_page      = 20
    save_as            = True   # "Save as new" button — clone any holiday

    actions = [make_public, make_non_public, duplicate_to_next_year]

    fieldsets = (
        ('Names', {'fields': ('name_kh', 'name_en')}),
        ('Dates', {'fields': ('start_date', 'end_date')}),
        ('Type', {'fields': ('is_public', 'is_lunar')}),
    )

    def duration_display(self, obj):
        if obj.end_date and obj.end_date != obj.start_date:
            days = (obj.end_date - obj.start_date).days + 1
            return format_html('<span style="color:#2563eb;font-weight:600">{} days</span>', days)
        return '1 day'
    duration_display.short_description = 'Duration'

    def public_badge(self, obj):
        if obj.is_public:
            return format_html('<span style="color:#059669;font-weight:700">✔ Public</span>')
        return format_html('<span style="color:#94a3b8">Private</span>')
    public_badge.short_description = 'Public'

    def lunar_badge(self, obj):
        return '🌙 Lunar' if obj.is_lunar else '☀️ Solar'
    lunar_badge.short_description = 'Calendar'

    # ── CSV Import ────────────────────────────────────────────────

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path('import-csv/', self.admin_site.admin_view(self.import_csv_view), name='pdf_holiday_import_csv'),
        ]
        return custom + urls

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['import_csv_url'] = reverse('admin:pdf_holiday_import_csv')
        return super().changelist_view(request, extra_context=extra_context)

    def import_csv_view(self, request):
        if request.method == 'POST':
            csv_file = request.FILES.get('csv_file')
            if not csv_file:
                messages.error(request, 'No file selected.')
                return HttpResponseRedirect(request.path)
            if not csv_file.name.endswith('.csv'):
                messages.error(request, 'Please upload a .csv file.')
                return HttpResponseRedirect(request.path)

            decoded = csv_file.read().decode('utf-8-sig')
            reader = csv.DictReader(io.StringIO(decoded))
            created = updated = skipped = 0
            errors = []

            for i, row in enumerate(reader, start=2):
                try:
                    start_raw = row.get('start_date', '').strip()
                    if not start_raw:
                        errors.append(f'Row {i}: missing start_date — skipped.')
                        skipped += 1
                        continue
                    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%m/%d/%Y'):
                        try:
                            start_date = datetime.strptime(start_raw, fmt).date()
                            break
                        except ValueError:
                            continue
                    else:
                        errors.append(f'Row {i}: unrecognised date "{start_raw}" — skipped.')
                        skipped += 1
                        continue

                    end_raw = row.get('end_date', '').strip()
                    end_date = None
                    if end_raw:
                        for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%m/%d/%Y'):
                            try:
                                end_date = datetime.strptime(end_raw, fmt).date()
                                break
                            except ValueError:
                                continue

                    def to_bool(val):
                        return str(val).strip().lower() in ('1', 'true', 'yes', 'y')

                    defaults = {
                        'name_en':   row.get('name_en', '').strip(),
                        'name_kh':   row.get('name_kh', '').strip(),
                        'end_date':  end_date,
                        'is_public': to_bool(row.get('is_public', '1')),
                        'is_lunar':  to_bool(row.get('is_lunar', '0')),
                    }
                    _, was_created = Holiday.objects.update_or_create(
                        start_date=start_date, defaults=defaults,
                    )
                    if was_created:
                        created += 1
                    else:
                        updated += 1
                except Exception as e:
                    errors.append(f'Row {i}: {e}')
                    skipped += 1

            summary = f'Import done — {created} created, {updated} updated, {skipped} skipped.'
            if errors:
                messages.warning(request, summary + ' Errors: ' + ' | '.join(errors[:10]))
            else:
                messages.success(request, summary)
            return HttpResponseRedirect(reverse('admin:pdf_holiday_changelist'))

        context = {
            **self.admin_site.each_context(request),
            'title': 'Import Holidays from CSV',
            'opts': self.model._meta,
            'csv_columns': 'name_en, name_kh, start_date, end_date, is_public, is_lunar',
            'example_rows': [
                'New Year,បុណ្យចូលឆ្នាំថ្មី,2027-01-01,,1,0',
                'Khmer New Year,បុណ្យចូលឆ្នាំខ្មែរ,2027-04-14,2027-04-16,1,0',
            ],
        }
        return render(request, 'admin/pdf/holiday/import_csv.html', context)


# ── CalendarEvent Admin ───────────────────────────────────────────────────────

@admin.action(description='✔ Activate selected events')
def activate_events(modeladmin, request, queryset):
    updated = queryset.update(is_active=True)
    messages.success(request, f'{updated} event(s) activated.')

@admin.action(description='✖ Deactivate selected events')
def deactivate_events(modeladmin, request, queryset):
    updated = queryset.update(is_active=False)
    messages.success(request, f'{updated} event(s) deactivated.')


@admin.register(CalendarEvent)
class CalendarEventAdmin(admin.ModelAdmin):
    list_display       = ['solar_date', 'title_kh', 'title_en', 'event_type_badge', 'active_badge']
    list_display_links = ['solar_date']
    list_editable      = ['title_kh', 'title_en']
    list_filter        = ['event_type', 'is_active', 'is_recurring']
    search_fields      = ['title_kh', 'title_en']
    ordering           = ['solar_date']
    date_hierarchy     = 'solar_date'
    list_per_page      = 30
    save_as            = True
    actions            = [activate_events, deactivate_events]

    fieldsets = (
        ('Titles', {'fields': ('title_kh', 'title_en')}),
        ('Descriptions', {'fields': ('description_kh', 'description_en'), 'classes': ('collapse',)}),
        ('Event Type', {'fields': ('event_type', 'is_recurring', 'is_active')}),
        ('Solar Date', {'fields': ('solar_date',)}),
        ('Lunar Date (optional)', {
            'fields': ('lunar_month', 'lunar_day', 'lunar_year'),
            'classes': ('collapse',)
        }),
    )

    def event_type_badge(self, obj):
        colors = {
            'public': '#059669', 'religious': '#d97706',
            'national': '#2563eb', 'festival': '#7c3aed', 'custom': '#64748b',
        }
        color = colors.get(obj.event_type, '#64748b')
        return format_html(
            '<span style="background:{};color:white;padding:2px 8px;'
            'border-radius:10px;font-size:11px;font-weight:600">{}</span>',
            color, obj.get_event_type_display()
        )
    event_type_badge.short_description = 'Type'

    def active_badge(self, obj):
        if obj.is_active:
            return format_html('<span style="color:#059669;font-weight:700">● Active</span>')
        return format_html('<span style="color:#94a3b8">○ Inactive</span>')
    active_badge.short_description = 'Status'


# ── OCR Settings Admin (Claude AI & Google Cloud Vision configuration) ────────

class OCRSettingsForm(forms.ModelForm):
    class Meta:
        model = OCRSettings
        fields = '__all__'
        widgets = {
            'claude_api_key': forms.PasswordInput(render_value=True, attrs={
                'style': 'font-family:monospace;font-size:12px;width:100%;max-width:500px;',
                'placeholder': 'sk-ant-api03-...',
            }),
            'claude_model': forms.TextInput(attrs={
                'style': 'font-family:monospace;font-size:12px;width:100%;max-width:350px;',
                'placeholder': 'claude-3-5-sonnet-20241022',
            }),
            'gemini_api_key': forms.PasswordInput(render_value=True, attrs={
                'style': 'font-family:monospace;font-size:12px;width:100%;max-width:500px;',
                'placeholder': 'AIzaSy...',
            }),
            'gemini_model': forms.TextInput(attrs={
                'style': 'font-family:monospace;font-size:12px;width:100%;max-width:350px;',
                'placeholder': 'gemini-1.5-flash',
            }),
            'google_credentials_json': forms.Textarea(attrs={
                'rows': 12,
                'style': 'font-family:monospace;font-size:12px;width:100%;max-width:700px;',
                'placeholder': '{\n  "type": "service_account",\n  "project_id": "...",\n  ...\n}',
            }),
            'bakong_api_token': forms.PasswordInput(render_value=True, attrs={
                'style': 'font-family:monospace;font-size:12px;width:100%;max-width:500px;',
                'placeholder': 'Bearer token from bakong.nbc.gov.kh',
            }),
            'bakong_account_id': forms.TextInput(attrs={
                'style': 'font-family:monospace;font-size:12px;width:100%;max-width:350px;',
                'placeholder': 'e.g. seyha_dy@aba',
            }),
        }


@admin.register(OCRSettings)
class OCRSettingsAdmin(admin.ModelAdmin):
    form = OCRSettingsForm
    readonly_fields = ['updated_at']
    fieldsets = (
        ('OCR Mode Availability', {
            'fields': ('ocr_mode',),
            'description': 'Choose which OCR modes are enabled for users. '
                           'Select <strong>Standard Only</strong> to disable VIP and completely remove all VIP/AI options from the website, '
                           'or <strong>VIP Only</strong> to disable Standard, or <strong>Both Standard & VIP</strong> to let users choose.'
        }),
        ('Local Offline Engine (Zero-Cost & Offline)', {
            'fields': ('local_engine',),
            'description': 'Select which local engine to use when Cloud/AI APIs are off or unavailable. <strong>KhmerOCR ONNX</strong> is highly recommended for Khmer (trained on 3M lines over 800+ fonts with Moul font detection).'
        }),
        ('Claude AI (Anthropic Vision) — High-Fidelity Cloud AI', {
            'fields': ('use_claude', 'claude_api_key', 'claude_model'),
            'description': 'Uses Anthropic Claude models (Claude 3.5 Sonnet / Haiku) for maximum accuracy on complex Khmer legal layouts and tables.'
        }),
        ('Google Gemini Flash Vision — Ultra Low-Cost AI (Free Tier Available)', {
            'fields': ('use_gemini', 'gemini_api_key', 'gemini_model'),
            'description': 'Fastest, highly affordable AI Vision with outstanding Khmer character recognition. Free tier allows 15 RPM from <a href="https://aistudio.google.com/" target="_blank">Google AI Studio</a>.'
        }),
        ('Google Cloud Vision', {
            'fields': ('use_google_vision', 'google_credentials_json'),
            'description': 'Alternative OCR engine via Google Cloud Vision DOCUMENT_TEXT_DETECTION. Paste your Service Account Key JSON here.'
        }),
        ('Bakong KHQR Automated Paywall (VIP OCR)', {
            'fields': (
                'enable_khqr_paywall',
                'vip_price_khr',
                'bakong_account_id',
                'merchant_name',
                'merchant_city',
                'bakong_api_token'
            ),
            'description': 'Configure automated scan-to-pay via Bakong KHQR. When enabled, users must pay the specified amount (e.g. 2,000 KHR) to download VIP Word (.docx) files. The system checks Bakong in real-time and auto-unlocks downloads.'
        }),
        ('Fallback & System', {
            'fields': ('fallback_to_tesseract', 'updated_at'),
            'description': 'If enabled, a page is passed to the next engine when an external AI engine fails or runs out of quota. English-only files need Gemini, Claude or Google Vision enabled.'
        }),
    )

    def has_add_permission(self, request):
        # Singleton — only ever one row (pk=1), created on first admin visit.
        return not OCRSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        # Skip the list view entirely — jump straight to the (only) row's
        # edit form, same UX as a one-off "Settings" page.
        obj = OCRSettings.load()
        return HttpResponseRedirect(reverse('admin:pdf_ocrsettings_change', args=[obj.pk]))


# ── PageVisit Admin (Visitor Statistics) ──────────────────────────────────────

@admin.register(PageVisit)
class PageVisitAdmin(admin.ModelAdmin):
    list_display   = ['created_at', 'path', 'ip_address', 'short_ua', 'referrer_display', 'bot_badge']
    list_filter    = ['is_bot', 'path', 'created_at']
    search_fields  = ['path', 'ip_address', 'user_agent', 'referrer']
    ordering       = ['-created_at']
    date_hierarchy = 'created_at'
    list_per_page  = 50

    def has_add_permission(self, request):
        return False  # rows are only ever written by the tracking middleware

    def has_change_permission(self, request, obj=None):
        return False  # read-only log

    def short_ua(self, obj):
        return (obj.user_agent[:60] + '…') if len(obj.user_agent) > 60 else obj.user_agent
    short_ua.short_description = 'User Agent'

    def referrer_display(self, obj):
        return obj.referrer[:50] if obj.referrer else '—'
    referrer_display.short_description = 'Referrer'

    def bot_badge(self, obj):
        if obj.is_bot:
            return format_html('<span style="color:#94a3b8">🤖 Bot</span>')
        return format_html('<span style="color:#059669;font-weight:700">● Human</span>')
    bot_badge.short_description = 'Type'

    # ── Stats dashboard ───────────────────────────────────────────

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path('stats/', self.admin_site.admin_view(self.stats_view), name='pdf_pagevisit_stats'),
        ]
        return custom + urls

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['stats_url'] = reverse('admin:pdf_pagevisit_stats')
        return super().changelist_view(request, extra_context=extra_context)

    def stats_view(self, request):
        human = PageVisit.objects.filter(is_bot=False)

        now = timezone.localtime()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = today_start - timedelta(days=today_start.weekday())
        month_start = today_start.replace(day=1)

        def totals(qs):
            return {
                'visits': qs.count(),
                'unique': qs.exclude(ip_address__isnull=True).values('ip_address').distinct().count(),
            }

        stats_today = totals(human.filter(created_at__gte=today_start))
        stats_week = totals(human.filter(created_at__gte=week_start))
        stats_month = totals(human.filter(created_at__gte=month_start))
        stats_all = totals(human)
        bot_count = PageVisit.objects.filter(is_bot=True).count()

        top_pages = list(
            human.values('path').annotate(count=Count('id')).order_by('-count')[:10]
        )

        # Daily visits for the last 30 days, zero-filled.
        window_start = (today_start - timedelta(days=29)).date()
        daily_qs = (
            human.filter(created_at__date__gte=window_start)
            .annotate(day=TruncDate('created_at'))
            .values('day')
            .annotate(count=Count('id'))
        )
        by_day = {row['day']: row['count'] for row in daily_qs}
        chart_labels, chart_values = [], []
        for i in range(30):
            d = window_start + timedelta(days=i)
            chart_labels.append(d.strftime('%b %d'))
            chart_values.append(by_day.get(d, 0))

        top_referrers = list(
            human.exclude(referrer='').values('referrer').annotate(count=Count('id')).order_by('-count')[:10]
        )

        context = {
            **self.admin_site.each_context(request),
            'title': 'Visitor Statistics',
            'opts': self.model._meta,
            'stats_today': stats_today,
            'stats_week': stats_week,
            'stats_month': stats_month,
            'stats_all': stats_all,
            'bot_count': bot_count,
            'top_pages': top_pages,
            'top_referrers': top_referrers,
            'chart_labels': json.dumps(chart_labels),
            'chart_values': json.dumps(chart_values),
        }
        return render(request, 'admin/pdf/pagevisit/stats.html', context)


# ── Translation Admin (English to Khmer) ─────────────────────────────────────

@admin.action(description='⚡ Compile translations to .mo')
def compile_translations_action(modeladmin, request, queryset):
    from .translation_service import compile_translations_to_files
    count = compile_translations_to_files()
    messages.success(request, f'Successfully compiled {count} translations to django.mo!')


@admin.action(description='✔ Mark selected as Active')
def mark_translations_active(modeladmin, request, queryset):
    updated = queryset.update(is_active=True)
    from .translation_service import compile_translations_to_files
    compile_translations_to_files()
    messages.success(request, f'{updated} translation(s) marked as active and recompiled.')


@admin.action(description='✖ Mark selected as Inactive')
def mark_translations_inactive(modeladmin, request, queryset):
    updated = queryset.update(is_active=False)
    from .translation_service import compile_translations_to_files
    compile_translations_to_files()
    messages.warning(request, f'{updated} translation(s) marked as inactive and recompiled.')


@admin.register(SiteTranslation)
class SiteTranslationAdmin(admin.ModelAdmin):
    list_display = ['msgid_display', 'msgstr', 'category', 'is_active', 'updated_at']
    list_editable = ['msgstr', 'category', 'is_active']
    search_fields = ['msgid', 'msgstr']
    list_filter = ['category', 'is_active', 'updated_at']
    list_per_page = 50
    actions = [compile_translations_action, mark_translations_active, mark_translations_inactive]

    def msgid_display(self, obj):
        return format_html('<strong style="color:var(--primary, #2563eb); font-size:13px;">{}</strong>', obj.msgid)
    msgid_display.short_description = 'English (Source Text)'

    def category_badge(self, obj):
        palette = {
            'Organize': '#8b5cf6',
            'Compress': '#3b82f6',
            'Merge': '#10b981',
            'Split': '#f59e0b',
            'Protect': '#ef4444',
            'OCR': '#06b6d4',
            'Tools': '#6366f1',
            'Calendar': '#ec4899',
            'ImageToPdf': '#14b8a6',
            'PdfToImage': '#f97316',
            'General': '#64748b',
        }
        bg = palette.get(obj.category, '#64748b')
        return format_html(
            '<span style="background:{}; color:white; padding:3px 8px; border-radius:12px; font-size:11px; font-weight:600;">{}</span>',
            bg, obj.category
        )
    category_badge.short_description = 'Category'

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path('import-po/', self.admin_site.admin_view(self.import_po_view), name='pdf_sitetranslation_import_po'),
            path('compile-mo/', self.admin_site.admin_view(self.compile_mo_view), name='pdf_sitetranslation_compile_mo'),
        ]
        return custom + urls

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['import_po_url'] = reverse('admin:pdf_sitetranslation_import_po')
        extra_context['compile_mo_url'] = reverse('admin:pdf_sitetranslation_compile_mo')
        return super().changelist_view(request, extra_context=extra_context)

    def import_po_view(self, request):
        from .translation_service import import_translations_from_po
        created, updated, total = import_translations_from_po()
        messages.success(request, f'Imported translations from django.po: {created} new, {updated} updated (total {total} entries).')
        return HttpResponseRedirect(reverse('admin:pdf_sitetranslation_changelist'))

    def compile_mo_view(self, request):
        from .translation_service import compile_translations_to_files
        count = compile_translations_to_files()
        messages.success(request, f'Compiled {count} active translations to django.mo successfully!')
        return HttpResponseRedirect(reverse('admin:pdf_sitetranslation_changelist'))

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        from .translation_service import compile_translations_to_files
        compile_translations_to_files()

    def delete_model(self, request, obj):
        super().delete_model(request, obj)
        from .translation_service import compile_translations_to_files
        compile_translations_to_files()


# ── Ad & Script Manager (Adsterra / Networks) ──────────────────────────────────

@admin.action(description='✔ Activate selected ad snippets')
def activate_ad_snippets(modeladmin, request, queryset):
    updated = queryset.update(is_active=True)
    messages.success(request, f'{updated} ad snippet(s) activated.')


@admin.action(description='✖ Deactivate selected ad snippets')
def deactivate_ad_snippets(modeladmin, request, queryset):
    updated = queryset.update(is_active=False)
    messages.warning(request, f'{updated} ad snippet(s) deactivated.')


class AdSnippetAdminForm(forms.ModelForm):
    name = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={
            'placeholder': 'Optional — auto-generated if left blank (e.g. "Adsterra Top Banner")',
            'style': 'width: 100%; max-width: 600px; padding: 8px 12px; font-size: 14px; border: 1.5px solid #cbd5e1; border-radius: 6px;'
        })
    )
    code = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={
            'rows': 10,
            'style': 'font-family: Consolas, monospace, "Courier New"; font-size: 13px; background: #0f172a; color: #38bdf8; border: 2px solid #38bdf8; padding: 14px; border-radius: 8px; width: 100%; box-sizing: border-box; line-height: 1.5;',
            'placeholder': '<!-- PASTE YOUR ADSTERRA CODE HERE -->\n<script type="text/javascript">\n    // Paste snippet from beta.publishers.adsterra.com\n</script>'
        })
    )
    placement = forms.ChoiceField(
        choices=AdSnippet.PLACEMENT_CHOICES,
        required=False,
        initial='top_banner'
    )
    page_target = forms.ChoiceField(
        choices=AdSnippet.PAGE_TARGET_CHOICES,
        required=False,
        initial='all'
    )
    device_target = forms.ChoiceField(
        choices=AdSnippet.DEVICE_CHOICES,
        required=False,
        initial='all'
    )
    order = forms.IntegerField(
        required=False,
        initial=0,
        widget=forms.NumberInput(attrs={'style': 'width: 120px; padding: 6px 10px;'})
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 2, 'placeholder': 'Optional internal notes (e.g. Ad unit ID, eCPM notes)'})
    )

    class Meta:
        model = AdSnippet
        fields = '__all__'

    def clean(self):
        cleaned_data = super().clean()
        name = (cleaned_data.get('name') or '').strip()
        code = (cleaned_data.get('code') or '').strip()
        notes = (cleaned_data.get('notes') or '').strip()
        placement = cleaned_data.get('placement') or 'top_banner'
        order = cleaned_data.get('order')

        # SMART FALLBACK 1: User pasted the ad code into 'name' field
        if ('<script' in name.lower() or 'adsterra' in name.lower() or len(name) > 80) and not code:
            code = name
            name = ''
            cleaned_data['code'] = code

        # SMART FALLBACK 2: User pasted the ad code into 'notes' field instead of 'code'
        if not code and notes and ('<script' in notes.lower() or 'http' in notes.lower() or '//' in notes or len(notes) > 25):
            code = notes
            notes = ''
            cleaned_data['code'] = code
            cleaned_data['notes'] = notes

        # SMART FALLBACK 3: Auto-generate name if blank or if it was replaced
        if not name or len(name) > 150:
            placement_labels = dict(AdSnippet.PLACEMENT_CHOICES)
            pl_display = placement_labels.get(placement, 'Banner').split(' (')[0]
            name = f"Adsterra ({pl_display})"
        cleaned_data['name'] = name

        # SMART FALLBACK 4: Order defaults to 0 if None
        if order is None:
            cleaned_data['order'] = 0

        # SMART FALLBACK 5: Ensure targeting defaults
        if not cleaned_data.get('placement'):
            cleaned_data['placement'] = 'top_banner'
        if not cleaned_data.get('page_target'):
            cleaned_data['page_target'] = 'all'
        if not cleaned_data.get('device_target'):
            cleaned_data['device_target'] = 'all'

        # STRICT VALIDATION: Require that some code actually exists in either code or notes
        if not code:
            raise forms.ValidationError({
                'code': 'សូមបិទភ្ជាប់ (Paste) កូដពាណិជ្ជកម្ម Adsterra របស់អ្នកនៅក្នុងប្រអប់នេះ / Please paste your Adsterra ad code into the "Ad / Script Code" box.'
            })

        return cleaned_data


@admin.register(AdSnippet)
class AdSnippetAdmin(admin.ModelAdmin):
    form = AdSnippetAdminForm
    save_on_top = True
    list_display = ['name', 'placement_badge', 'page_target_badge', 'device_badge', 'is_active', 'order', 'updated_at']
    list_filter = ['placement', 'page_target', 'device_target', 'is_active']
    search_fields = ['name', 'code', 'notes']
    list_editable = ['is_active', 'order']
    actions = [activate_ad_snippets, deactivate_ad_snippets]
    fieldsets = (
        ('1. Ad / Script Code (Adsterra / Any Network) ⭐ PASTE HERE', {
            'fields': ('code',),
            'description': '👉 <strong>Step 1:</strong> Copy the code snippet from your <a href="https://beta.publishers.adsterra.com/" target="_blank" style="color:#2563eb; font-weight:700; text-decoration:underline;">Adsterra Dashboard</a> and paste it into the dark code box below.'
        }),
        ('2. Placement & Targeting', {
            'fields': ('placement', 'page_target', 'device_target'),
            'description': '👉 <strong>Step 2:</strong> Choose where you want this ad unit to appear (Top Banner, Sidebar, Bottom Banner, or Footer for Popunder/Social Bar).'
        }),
        ('3. Optional Settings & Status', {
            'fields': ('name', 'is_active', 'order', 'notes'),
            'description': 'Optional — you can leave Name blank to auto-name it (e.g., "Adsterra (Top Banner)").'
        }),
    )

    def placement_badge(self, obj):
        colors = {
            'head': '#8b5cf6',
            'top_banner': '#2563eb',
            'sidebar': '#0891b2',
            'bottom_banner': '#059669',
            'footer_script': '#d97706',
        }
        color = colors.get(obj.placement, '#64748b')
        return format_html(
            '<span style="background:{}; color:white; padding:3px 9px; border-radius:12px; font-size:11px; font-weight:600;">{}</span>',
            color, obj.get_placement_display().split(' (')[0]
        )
    placement_badge.short_description = 'Placement'

    def page_target_badge(self, obj):
        colors = {
            'all': '#059669',
            'home_only': '#3b82f6',
            'tools_only': '#d97706',
            'exclude_policy': '#64748b',
        }
        color = colors.get(obj.page_target, '#64748b')
        return format_html(
            '<span style="background:{}; color:white; padding:2px 8px; border-radius:8px; font-size:11px; font-weight:500;">{}</span>',
            color, obj.get_page_target_display()
        )
    page_target_badge.short_description = 'Pages'

    def device_badge(self, obj):
        labels = {
            'all': '📱 Desktop & Mobile',
            'desktop': '💻 Desktop Only',
            'mobile': '📱 Mobile Only',
        }
        return labels.get(obj.device_target, obj.device_target)
    device_badge.short_description = 'Device'

