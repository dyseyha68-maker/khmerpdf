import mimetypes
import os
import threading
import time
import uuid
from django.conf import settings
from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse, FileResponse, Http404
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response
from rest_framework import status

from django.utils import timezone
from .models import Job, Holiday, OCRSettings

STALE_JOB_SECONDS = 3 * 3600
from django.db import models
from .tasks import compress_pdf, merge_pdf, split_pdf, organize_pdf, protect_pdf

# Minimal container base images often ship without a system mime.types
# database, so Python's mimetypes.guess_type() silently returns (None, None)
# for common Office formats and download_file() below falls back to a wrong
# 'application/pdf' content type. Register the types this app actually
# produces explicitly so the guess never depends on the host OS.
mimetypes.add_type('application/vnd.openxmlformats-officedocument.wordprocessingml.document', '.docx')
mimetypes.add_type('application/zip', '.zip')
mimetypes.add_type('application/pdf', '.pdf')


def cleanup_old_files():
    """Delete files older than 24 hours - runs automatically when any job is created"""
    try:
        cutoff = time.time() - (24 * 3600)
        deleted_count = 0
        
        for folder in ['uploads', 'processed']:
            folder_path = os.path.join(settings.MEDIA_ROOT, folder)
            if not os.path.exists(folder_path):
                continue
            
            for root, dirs, files in os.walk(folder_path):
                for file in files:
                    file_path = os.path.join(root, file)
                    try:
                        if os.path.getmtime(file_path) < cutoff:
                            os.remove(file_path)
                            deleted_count += 1
                    except:
                        pass
        
        if deleted_count > 0:
            print(f'Cleaned up {deleted_count} old files')
    except Exception as e:
        print(f'Cleanup error: {e}')


from datetime import datetime

def index(request):
    now = datetime.now()
    months = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']
    return render(request, 'upload.html', {
        'current_month': months[now.month - 1],
        'current_month_num': now.month,
        'current_day': now.day,
    })


def split_page(request):
    return render(request, 'split.html')


def merge_page(request):
    return render(request, 'merge.html')


def compress_page(request):
    return render(request, 'compress.html')


def organize_page(request):
    return render(request, 'organize.html')


def protect_page(request):
    return render(request, 'protect.html')


def calendar_page(request):
    from .models import Holiday, CalendarEvent
    from datetime import datetime, timedelta

    year = request.GET.get('year')
    month = request.GET.get('month')
    
    if not year:
        year = datetime.now().year
    else:
        try:
            year = int(year)
        except:
            year = datetime.now().year
    
    if not month:
        month = datetime.now().month
    else:
        try:
            month = int(month)
        except:
            month = datetime.now().month
    
    # Get holidays from database
    holidays = []
    try:
        holiday_objs = Holiday.objects.filter(start_date__year=year)
        for h in holiday_objs:
            try:
                start = getattr(h, 'start_date', None)
                end = getattr(h, 'end_date', None)
                if start:
                    if end:
                        current = start
                        while current <= end:
                            holidays.append({
                                'day': current.day, 
                                'month': current.month, 
                                'name_en': h.name_en or '', 
                                'name_kh': h.name_kh or '',
                                'is_public': h.is_public
                            })
                            current += timedelta(days=1)
                    else:
                        holidays.append({
                            'day': start.day, 
                            'month': start.month, 
                            'name_en': h.name_en or '', 
                            'name_kh': h.name_kh or '',
                            'is_public': h.is_public
                        })
            except:
                continue
    except:
        pass
    
    # Get events
    events = []
    try:
        event_objs = CalendarEvent.objects.filter(is_active=True)
        for e in event_objs:
            events.append({
                'title_en': e.title_en or '',
                'title_kh': e.title_kh or '',
                'type': e.event_type,
                'solar_date': str(e.solar_date) if e.solar_date else None,
            })
    except:
        pass
    
    return render(request, 'calendar.html', {
        'current_year': year,
        'current_month': month,
        'holidays': holidays,
        'events': events
    })


def ocr_page(request):
    ocr_settings = OCRSettings.load()
    return render(request, 'ocr.html', {
        'ocr_settings': ocr_settings,
        'ocr_mode': ocr_settings.ocr_mode,
        'vip_price_khr': ocr_settings.vip_price_khr or 2000,
        'enable_khqr_paywall': ocr_settings.enable_khqr_paywall,
    })


def pdf_to_image_page(request):
    return render(request, 'pdftoimage.html')


def image_to_pdf_page(request):
    return render(request, 'imagetopdf.html')


def download_file(request):
    """Serve a processed media file with the original filename as Content-Disposition."""
    rel_path = request.GET.get('path', '')   # e.g. processed/processed_xxx.pdf
    filename  = request.GET.get('filename', 'download.pdf')
    job_id = request.GET.get('job_id', '')

    # Security: only allow files inside MEDIA_ROOT/processed/
    safe_path = os.path.normpath(os.path.join(settings.MEDIA_ROOT, rel_path))
    allowed_root = os.path.normpath(os.path.join(settings.MEDIA_ROOT, 'processed'))
    if not safe_path.startswith(allowed_root):
        raise Http404

    if not os.path.exists(safe_path):
        raise Http404

    # Paywall verification: if job is VIP and paywall is enabled, must be paid
    if job_id:
        try:
            target_job = Job.objects.filter(id=job_id).first()
            if target_job and target_job.is_vip:
                ocr_settings = OCRSettings.load()
                if ocr_settings.enable_khqr_paywall and target_job.payment_status != 'paid':
                    from django.core.exceptions import PermissionDenied
                    raise PermissionDenied('Payment required via Bakong KHQR to download this VIP document.')
        except Exception:
            pass

    # Sanitize filename (no path traversal in the suggested name)
    filename = os.path.basename(filename) or 'download.pdf'

    content_type = (
        mimetypes.guess_type(safe_path)[0]
        or mimetypes.guess_type(filename)[0]
        or 'application/pdf'
    )

    response = FileResponse(
        open(safe_path, 'rb'),
        as_attachment=True,
        filename=filename,
        content_type=content_type,
    )
    return response


def khqr(request):
    download_url = request.GET.get('download', '')
    filename = request.GET.get('filename', '')
    job_id = request.GET.get('job_id', '')

    ocr_settings = OCRSettings.load()
    job = None
    requires_payment = False
    qr_data_url = None
    amount = ocr_settings.vip_price_khr or 2000

    if job_id:
        try:
            job = Job.objects.filter(id=job_id).first()
            if job:
                # If this is an OCR job, ensure the download filename is Word (.docx)
                if job.tool == 'ocr':
                    orig_name = job.original_filename or 'document'
                    base_name = os.path.splitext(orig_name)[0]
                    if base_name.endswith('_selected'):
                        base_name = base_name[:-9]
                    filename = f"{base_name}.docx"

                # If download_url was masked or empty, recover from job.result
                if (not download_url or download_url in ('', 'null', 'None')) and job.result:
                    download_url = job.result.url

                if job.is_vip and ocr_settings.enable_khqr_paywall and job.payment_status != 'paid':
                    requires_payment = True
                    amount = job.payment_amount or amount
                    from apps.pdf.ocr.khqr import generate_bakong_khqr
                    khqr_str, md5_hash, qr_data_url = generate_bakong_khqr(
                        bakong_account_id=ocr_settings.bakong_account_id,
                        merchant_name=ocr_settings.merchant_name,
                        merchant_city=ocr_settings.merchant_city,
                        amount=amount,
                        currency='KHR',
                        bill_no=str(job.id)[:8]
                    )
                    job.khqr_string = khqr_str
                    job.khqr_md5 = md5_hash
                    job.save(update_fields=['khqr_string', 'khqr_md5'])
        except Exception as e:
            logger.error(f"khqr view error: {e}")

    if not filename:
        filename = 'document.docx' if (job and job.tool == 'ocr') else 'download.pdf'

    media_url = settings.MEDIA_URL
    if download_url and download_url.startswith(media_url):
        rel_path = download_url[len(media_url):]
        import urllib.parse
        forced_url = '/download/?path=' + urllib.parse.quote(rel_path) + '&filename=' + urllib.parse.quote(filename)
        if job_id:
            forced_url += '&job_id=' + str(job_id)
    else:
        forced_url = download_url

    is_docx = filename.lower().endswith('.docx')
    return render(request, 'khqr.html', {
        'download_url': forced_url,
        'filename': filename,
        'job_id': str(job.id) if job else job_id,
        'requires_payment': requires_payment,
        'payment_status': job.payment_status if job else 'paid',
        'amount': amount,
        'qr_data_url': qr_data_url,
        'merchant_name': ocr_settings.merchant_name,
        'bakong_account': ocr_settings.bakong_account_id,
        'is_docx': is_docx,
        'job_tool': job.tool if job else '',
    })


def contact_page(request):
    return render(request, 'contact.html')


def privacy_page(request):
    return render(request, 'privacy.html')


def terms_page(request):
    return render(request, 'terms.html')


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def compress_api(request):
    import logging
    logger = logging.getLogger(__name__)
    
    # Cleanup old files every time a job is created
    cleanup_old_files()
    
    files = request.FILES.getlist('files')
    compression_level = request.data.get('compression_level', 'extreme')
    
    logger.info(f'Compress API called, files count: {len(files)}')
    
    if not files:
        return Response({'error': 'No file provided'}, status=status.HTTP_400_BAD_REQUEST)
    
    for f in files:
        if not f.name.lower().endswith('.pdf'):
            return Response({'error': 'Only PDF files are allowed'}, status=status.HTTP_400_BAD_REQUEST)
        if f.size > settings.MAX_UPLOAD_SIZE:
            return Response({'error': f'File {f.name} too large. Max 350MB'}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        if len(files) == 1:
            job = Job.objects.create(file=files[0], tool='compress', compression_level=compression_level)
        else:
            file_ids = []
            for f in files:
                job = Job.objects.create(file=f, tool='upload')
                file_ids.append(str(job.id))
            job = Job.objects.create(files=file_ids, tool='compress', compression_level=compression_level)
        
        logger.info(f'Job created: {job.id}')

        from apps.pdf.tasks import compress_pdf
        if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
            # Local dev: run inline (no worker needed)
            try:
                compress_pdf(str(job.id))
            except Exception as task_err:
                logger.error(f'Task error: {task_err}', exc_info=True)

            job.refresh_from_db()

            if job.status == 'failed':
                return Response({
                    'error': job.error_message or 'Compression failed',
                    'job_id': str(job.id),
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            return Response({
                'job_id': str(job.id),
                'status': job.status,
                'result_url': job.result.url if job.result else None,
            }, status=status.HTTP_201_CREATED)

        # Production: queue it; the page polls /api/job/<id>/ until it is done
        compress_pdf.delay(str(job.id))
        return Response({
            'job_id': str(job.id),
            'status': 'pending',
            'message': 'Job created successfully'
        }, status=status.HTTP_201_CREATED)

    except Exception as e:
        logger.error(f'Compress API error: {e}', exc_info=True)
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def merge_api(request):
    # Cleanup old files every time a job is created
    cleanup_old_files()
    
    files = request.FILES.getlist('files')
    
    if not files:
        return Response({'error': 'No files provided'}, status=status.HTTP_400_BAD_REQUEST)
    
    for f in files:
        if not f.name.lower().endswith('.pdf'):
            return Response({'error': 'Only PDF files are allowed'}, status=status.HTTP_400_BAD_REQUEST)
    
    file_ids = []
    for f in files:
        if f.size > settings.MAX_UPLOAD_SIZE:
            return Response({'error': f'File {f.name} too large. Max 350MB'}, status=status.HTTP_400_BAD_REQUEST)
        job = Job.objects.create(file=f, tool='upload')
        file_ids.append(str(job.id))

    job = Job.objects.create(files=file_ids, tool='merge')
    
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        merge_pdf(str(job.id))
        job.refresh_from_db()
        
        return Response({
            'job_id': str(job.id),
            'status': job.status,
            'result_url': job.result.url if job.result else None,
            'message': 'Files merged successfully'
        }, status=status.HTTP_201_CREATED)
    else:
        merge_pdf.delay(str(job.id))

        return Response({
            'job_id': str(job.id),
            'status': 'pending',
            'message': 'Job created successfully'
        }, status=status.HTTP_201_CREATED)


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def split_api(request):
    # Cleanup old files every time a job is created
    cleanup_old_files()
    
    file = request.FILES.get('file')
    page_range = request.data.get('page_range', '1')
    split_mode = request.data.get('split_mode', 'range')
    
    if not file:
        return Response({'error': 'No file provided'}, status=status.HTTP_400_BAD_REQUEST)
    
    if not file.name.lower().endswith('.pdf'):
        return Response({'error': 'Only PDF files are allowed'}, status=status.HTTP_400_BAD_REQUEST)
    
    if file.size > settings.MAX_UPLOAD_SIZE:
        return Response({'error': 'File too large. Max 350MB'}, status=status.HTTP_400_BAD_REQUEST)
    
    job = Job.objects.create(file=file, tool='split', page_range=page_range, compression_level=split_mode)
    
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        split_pdf(str(job.id))
        job.refresh_from_db()
        
        return Response({
            'job_id': str(job.id),
            'status': job.status,
            'result_url': job.result.url if job.result else None,
            'message': 'File split successfully'
        }, status=status.HTTP_201_CREATED)
    else:
        split_pdf.delay(str(job.id))
        
        return Response({
            'job_id': str(job.id),
            'status': 'pending',
            'message': 'Job created successfully'
        }, status=status.HTTP_201_CREATED)


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def protect_api(request):
    # Cleanup old files every time a job is created
    cleanup_old_files()

    files = request.FILES.getlist('files')
    password = request.data.get('password', '')

    if not files:
        return Response({'error': 'No file provided'}, status=status.HTTP_400_BAD_REQUEST)

    if not password or len(password) < 4:
        return Response({'error': 'Password must be at least 4 characters'}, status=status.HTTP_400_BAD_REQUEST)

    for f in files:
        if not f.name.lower().endswith('.pdf'):
            return Response({'error': 'Only PDF files are allowed'}, status=status.HTTP_400_BAD_REQUEST)
        if f.size > settings.MAX_UPLOAD_SIZE:
            return Response({'error': f'File {f.name} too large. Max 350MB'}, status=status.HTTP_400_BAD_REQUEST)

    if len(files) == 1:
        job = Job.objects.create(file=files[0], tool='protect')
    else:
        file_ids = []
        for f in files:
            up_job = Job.objects.create(file=f, tool='upload')
            file_ids.append(str(up_job.id))
        job = Job.objects.create(files=file_ids, tool='protect')

    # `password` is passed only as a task argument — never saved onto the
    # Job row, so it's never written to the database.
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        protect_pdf(str(job.id), password)
        job.refresh_from_db()

        if job.status == 'failed':
            return Response({
                'error': job.error_message or 'Protection failed',
                'job_id': str(job.id),
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response({
            'job_id': str(job.id),
            'status': job.status,
            'result_url': job.result.url if job.result else None,
            'message': 'File protected successfully'
        }, status=status.HTTP_201_CREATED)
    else:
        protect_pdf.delay(str(job.id), password)

        return Response({
            'job_id': str(job.id),
            'status': 'pending',
            'message': 'Job created successfully'
        }, status=status.HTTP_201_CREATED)


@api_view(['GET'])
def job_status(request, job_id):
    job = get_object_or_404(Job, id=job_id)

    # A worker killed mid-job (restart, out of memory) leaves the row 'processing' forever.
    # Past this age no job can still be running, so report it as failed instead of polling for ever.
    if job.status in ('pending', 'processing') and \
            (timezone.now() - job.created_at).total_seconds() > STALE_JOB_SECONDS:
        job.status = 'failed'
        job.error_message = 'The job did not finish (the server may have restarted). Please try again.'
        job.save(update_fields=['status', 'error_message'])
    
    ocr_settings = OCRSettings.load()
    requires_payment = bool(ocr_settings.enable_khqr_paywall and job.is_vip and job.payment_status != 'paid')
    
    data = {
        'job_id': str(job.id),
        'status': job.status,
        'tool': job.tool,
        'is_vip': job.is_vip,
        'requires_payment': requires_payment,
        'payment_status': job.payment_status,
        'payment_amount': job.payment_amount,
        'created_at': job.created_at.isoformat(),
    }
    
    if job.status == 'done' and job.result:
        if requires_payment:
            data['result_url'] = None
            data['payment_qr_url'] = f'/api/job/{job.id}/payment-qr/'
            data['check_payment_url'] = f'/api/job/{job.id}/check-payment/'
        else:
            data['result_url'] = job.result.url
            data['result_size'] = job.result.size
        if getattr(job, 'original_filename', None):
            data['original_filename'] = job.original_filename

    if isinstance(job.files, dict):
        data['current_page'] = job.files.get('current_page', 0)
        data['total_pages'] = job.files.get('total_pages', 0)
        if job.files.get('failed_pages'):
            data['failed_pages'] = job.files['failed_pages']

    if job.status == 'failed':
        data['error'] = job.error_message
    
    return Response(data)


def _save_replace_files(replace_files):
    """Uploaded files can't go through the Celery queue (JSON): save them and pass their paths."""
    uploads_dir = os.path.join(settings.MEDIA_ROOT, 'uploads')
    os.makedirs(uploads_dir, exist_ok=True)
    paths = {}
    for idx, f in replace_files.items():
        path = os.path.join(uploads_dir, f'{uuid.uuid4().hex}_{os.path.basename(f.name)}')
        with open(path, 'wb') as dest:
            for chunk in f.chunks():
                dest.write(chunk)
        paths[str(idx)] = path
    return paths


PREVIEW_MAX_ITEMS = 400


@api_view(['GET'])
def job_preview(request, job_id):
    """Paragraphs of a finished OCR Word file with their formatting, for the result preview."""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    job = get_object_or_404(Job, id=job_id)
    if job.tool != 'ocr' or job.status != 'done' or not job.result:
        raise Http404('No preview available')

    doc = Document(job.result.path)
    items, truncated = [], False
    for child in doc.element.body.iterchildren():
        if len(items) >= PREVIEW_MAX_ITEMS:
            truncated = True
            break
        if child.tag == qn('w:p'):
            para = Paragraph(child, doc)
            page_break = bool(child.xpath('.//w:br[@w:type="page"]'))
            if not para.text.strip() and not page_break:
                continue
            runs = [r for r in para.runs if r.text.strip()]
            pf = para.paragraph_format
            pitch = getattr(pf.line_spacing, 'pt', None)
            mult = pf.line_spacing if isinstance(pf.line_spacing, float) else None
            items.append({
                'type': 'page_break' if page_break and not para.text.strip() else 'p',
                'text': para.text,
                'align': {0: 'left', 1: 'center', 2: 'right', 3: 'justify'}.get(
                    int(para.alignment) if para.alignment is not None else 0, 'left'),
                'bold': bool(runs) and all(r.bold for r in runs),
                'size': next((r.font.size.pt for r in runs if r.font.size), None),
                'before': pf.space_before.pt if pf.space_before is not None else None,
                'pitch': pitch,
                'mult': mult,
                'indent': pf.first_line_indent.pt if pf.first_line_indent is not None else None,
            })
        elif child.tag == qn('w:tbl'):
            table = Table(child, doc)
            items.append({'type': 'table', 'rows': [[c.text for c in row.cells] for row in table.rows]})
    return Response({'items': items, 'truncated': truncated})


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def organize_api(request):
    import logging
    logger = logging.getLogger(__name__)
    
    # Cleanup old files every time a job is created
    cleanup_old_files()
    
    file = request.FILES.get('file')
    page_order_json = request.data.get('page_order', '[]')
    
    replace_files = {}
    for key in request.FILES:
        if key.startswith(('replace_file_', 'extra_file_', 'insert_file_')):
            try:
                idx = int(key.rsplit('_', 1)[-1])
                replace_files[idx] = request.FILES[key]
            except Exception:
                pass
    
    logger.info(f'organize_api called, file: {file}, page_order length: {len(page_order_json)}, replace_files: {list(replace_files.keys())}')
    
    if not file:
        return Response({'error': 'No file provided'}, status=status.HTTP_400_BAD_REQUEST)
    
    if not file.name.lower().endswith('.pdf'):
        return Response({'error': 'Only PDF files are allowed'}, status=status.HTTP_400_BAD_REQUEST)
    
    if file.size > settings.MAX_UPLOAD_SIZE:
        return Response({'error': 'File too large. Max 350MB'}, status=status.HTTP_400_BAD_REQUEST)
    
    import json
    try:
        page_order = json.loads(page_order_json)
    except Exception as e:
        logger.error(f'Error parsing page_order: {e}')
        page_order = []
    
    orig_name = getattr(file, 'name', '') or 'organized.pdf'
    job = Job.objects.create(
        file=file,
        original_filename=orig_name,
        tool='split',
        page_range=json.dumps(page_order),
        compression_level='organize',
    )
    
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        try:
            organize_pdf(str(job.id), replace_files)
            job.refresh_from_db()
        except Exception as e:
            logger.error(f'Error in organize_pdf: {e}')
            job.status = 'failed'
            job.error_message = str(e)
            job.save()
        
        return Response({
            'job_id': str(job.id),
            'status': job.status,
            'result_url': job.result.url if job.result else None,
            'message': 'File organized successfully'
        }, status=status.HTTP_201_CREATED)
    else:
        organize_pdf.delay(str(job.id), _save_replace_files(replace_files))
        
        return Response({
            'job_id': str(job.id),
            'status': 'pending',
            'message': 'Job created successfully'
        }, status=status.HTTP_201_CREATED)


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def ocr_api(request):
    import logging
    logger = logging.getLogger(__name__)
    
    # Cleanup old files every time a job is created
    cleanup_old_files()
    
    file = request.FILES.get('file')
    ocr_lang = request.data.get('ocr_lang', 'eng')
    
    logger.info(f'ocr_api called, file: {file}, lang: {ocr_lang}')
    
    if not file:
        return Response({'error': 'No file provided'}, status=status.HTTP_400_BAD_REQUEST)
    
    valid_exts = ('.pdf', '.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff')
    if not any(file.name.lower().endswith(e) for e in valid_exts):
        return Response({'error': 'Only PDF and image files (PNG, JPG, WEBP, BMP) are allowed'}, status=status.HTTP_400_BAD_REQUEST)
    
    if file.size > settings.MAX_UPLOAD_SIZE:
        return Response({'error': 'File too large. Max 350MB'}, status=status.HTTP_400_BAD_REQUEST)
    
    orig_name = getattr(file, 'name', '') or 'document.pdf'
    page_range = (request.data.get('page_range') or '').strip()
    ocr_settings = OCRSettings.load()
    if ocr_settings.ocr_mode == 'standard_only':
        is_vip = False
    elif ocr_settings.ocr_mode == 'vip_only':
        is_vip = True
    else:
        is_vip = str(request.data.get('is_vip', 'false')).lower() in ('true', '1')
    vip_price = ocr_settings.vip_price_khr or 2000

    job = Job.objects.create(
        file=file,
        original_filename=orig_name,
        tool='ocr',
        compression_level=ocr_lang,
        page_range=page_range or None,
        files={'current_page': 0, 'total_pages': 0},
        is_vip=is_vip,
        payment_amount=vip_price,
        payment_status='paid' if (not ocr_settings.enable_khqr_paywall or not is_vip) else 'unpaid'
    )
    
    logger.info(f'Created job {job.id}')
    
    from .tasks import ocr_pdf

    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        # Local dev (no worker): run in a background thread so the request returns at once
        def run_ocr():
            try:
                ocr_pdf(str(job.id))
            except Exception as e:
                logger.error(f'OCR background error: {e}')
                try:
                    job.refresh_from_db()
                    job.status = 'failed'
                    job.error_message = str(e)
                    job.save()
                except Exception:
                    pass

        threading.Thread(target=run_ocr, daemon=True).start()
    else:
        # Production: the 'ocr' queue is served by the dedicated Netra worker (see settings routes)
        ocr_pdf.delay(str(job.id))
    
    return Response({
        'job_id': str(job.id),
        'status': 'processing',
        'message': 'OCR started'
    }, status=status.HTTP_201_CREATED)


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def pdf_to_image_api(request):
    import logging
    logger = logging.getLogger(__name__)
    
    # Cleanup old files every time a job is created
    cleanup_old_files()
    
    file = request.FILES.get('file')
    image_format = request.data.get('format', 'png')
    dpi = request.data.get('dpi', '300')
    
    logger.info(f'pdf_to_image_api called, file: {file}, format: {image_format}, dpi: {dpi}')
    
    if not file:
        return Response({'error': 'No file provided'}, status=status.HTTP_400_BAD_REQUEST)
    
    if not file.name.lower().endswith('.pdf'):
        return Response({'error': 'Only PDF files are allowed'}, status=status.HTTP_400_BAD_REQUEST)
    
    if file.size > settings.MAX_UPLOAD_SIZE:
        return Response({'error': 'File too large. Max 350MB'}, status=status.HTTP_400_BAD_REQUEST)
    
    job = Job.objects.create(
        file=file,
        tool='pdf_to_image',
        page_range=image_format,
        compression_level=dpi
    )
    
    from .tasks import pdf_to_image_task
    
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        pdf_to_image_task(str(job.id))
        job.refresh_from_db()
        
        return Response({
            'job_id': str(job.id),
            'status': job.status,
            'result_url': job.result.url if job.result else None,
            'message': 'PDF converted to images successfully'
        }, status=status.HTTP_201_CREATED)
    else:
        pdf_to_image_task.delay(str(job.id))
        
        return Response({
            'job_id': str(job.id),
            'status': 'pending',
            'message': 'Job created successfully'
        }, status=status.HTTP_201_CREATED)


@csrf_exempt
@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def image_to_pdf_api(request):
    import logging
    logger = logging.getLogger(__name__)
    
    files = request.FILES.getlist('files')
    
    logger.info(f'image_to_pdf_api called, files count: {len(files)}')
    
    if not files:
        return Response({'error': 'No files provided'}, status=status.HTTP_400_BAD_REQUEST)
    
    for f in files:
        content_type = f.content_type or ''
        if not ('image' in content_type or f.type.startswith('image/')):
            return Response({'error': 'Only image files are allowed'}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        uploads_dir = os.path.join(settings.MEDIA_ROOT, 'uploads')
        os.makedirs(uploads_dir, exist_ok=True)
        
        file_paths = []
        for f in files:
            safe_name = f'{uuid.uuid4().hex}_{f.name}'
            temp_path = os.path.join(uploads_dir, safe_name)
            with open(temp_path, 'wb') as dest:
                for chunk in f.chunks():
                    dest.write(chunk)
            file_paths.append(temp_path)
        
        logger.info(f'Saved {len(file_paths)} files')
        
        job = Job.objects.create(tool='image_to_pdf')
        
        from .tasks import image_to_pdf_task
        
        if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
            try:
                result = image_to_pdf_task(file_paths, str(job.id))
            except Exception as e:
                logger.error(f'Task error: {e}')
                job.status = 'failed'
                job.error_message = str(e)
                job.save()
            
            job.refresh_from_db()
            
            if job.status == 'failed':
                return Response({'error': job.error_message or 'Processing failed'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            
            return Response({
                'job_id': str(job.id),
                'status': job.status,
                'result_url': job.result.url if job.result else None,
                'message': 'Images converted to PDF successfully'
            }, status=status.HTTP_201_CREATED)
        else:
            image_to_pdf_task.delay(file_paths, str(job.id))
            
            return Response({
                'job_id': str(job.id),
                'status': 'pending',
                'message': 'Job created successfully'
            }, status=status.HTTP_201_CREATED)
            
    except Exception as e:
        logger.error(f'Image to PDF API error: {e}', exc_info=True)
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
def api_job_payment_qr(request, job_id):
    """Generate dynamic Bakong KHQR for unlocking a VIP OCR document."""
    job = get_object_or_404(Job, id=job_id)
    ocr_settings = OCRSettings.load()

    amount = job.payment_amount or ocr_settings.vip_price_khr or 2000
    bakong_id = ocr_settings.bakong_account_id or 'khmerpdf@aba'
    m_name = ocr_settings.merchant_name or 'KhmerPDF'
    m_city = ocr_settings.merchant_city or 'Phnom Penh'
    short_id = str(job.id)[:8]

    from apps.pdf.ocr.khqr import generate_bakong_khqr
    khqr_str, md5_hash, qr_data_url = generate_bakong_khqr(
        bakong_account_id=bakong_id,
        merchant_name=m_name,
        merchant_city=m_city,
        amount=amount,
        currency='KHR',
        bill_no=short_id,
        store_label='KhmerPDF'
    )
    job.khqr_string = khqr_str
    job.khqr_md5 = md5_hash
    job.payment_amount = amount
    job.save(update_fields=['khqr_string', 'khqr_md5', 'payment_amount'])

    return Response({
        'status': 'ok',
        'job_id': str(job.id),
        'payment_status': job.payment_status,
        'amount': amount,
        'currency': 'KHR',
        'bakong_account': bakong_id,
        'merchant_name': m_name,
        'md5': md5_hash,
        'qr_data_url': qr_data_url,
        'khqr_string': khqr_str
    })


@api_view(['GET', 'POST'])
def api_job_check_payment(request, job_id):
    """Check Bakong OpenAPI transaction status in real-time."""
    job = get_object_or_404(Job, id=job_id)
    ocr_settings = OCRSettings.load()

    # If already paid, return immediately
    if job.payment_status == 'paid':
        return Response({
            'status': 'paid',
            'job_id': str(job.id),
            'result_url': job.result.url if job.result else None
        })

    # Demo bypass for local development only. It must never work in production (it skips the paywall).
    if settings.DEBUG and request.GET.get('demo_pay') == '1':
        job.payment_status = 'paid'
        job.save(update_fields=['payment_status'])
        return Response({
            'status': 'paid',
            'demo': True,
            'job_id': str(job.id),
            'result_url': job.result.url if job.result else None
        })

    if not job.khqr_md5:
        return Response({'status': 'unpaid', 'error': 'No KHQR generated yet'}, status=400)

    from apps.pdf.ocr.khqr import verify_bakong_transaction
    is_paid, raw_data = verify_bakong_transaction(job.khqr_md5, ocr_settings.bakong_api_token)

    if is_paid:
        job.payment_status = 'paid'
        job.save(update_fields=['payment_status'])
        return Response({
            'status': 'paid',
            'job_id': str(job.id),
            'result_url': job.result.url if job.result else None
        })

    return Response({
        'status': job.payment_status,
        'job_id': str(job.id),
        'raw': raw_data
    })
