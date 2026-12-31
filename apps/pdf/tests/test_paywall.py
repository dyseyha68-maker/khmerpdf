from django.test import TestCase, override_settings

from apps.pdf.models import Job


class DemoPayBypassTests(TestCase):
    def _job(self):
        return Job.objects.create(tool='ocr', is_vip=True, payment_status='unpaid')

    @override_settings(DEBUG=False)
    def test_demo_pay_does_not_unlock_in_production(self):
        job = self._job()
        r = self.client.get(f'/api/job/{job.id}/check-payment/?demo_pay=1')
        job.refresh_from_db()
        self.assertNotEqual(job.payment_status, 'paid')
        self.assertNotEqual(r.json().get('status'), 'paid')

    @override_settings(DEBUG=True)
    def test_demo_pay_still_works_in_debug(self):
        job = self._job()
        self.client.get(f'/api/job/{job.id}/check-payment/?demo_pay=1')
        job.refresh_from_db()
        self.assertEqual(job.payment_status, 'paid')


class AdminMarkPaidTests(TestCase):
    def test_mark_paid_action_unlocks_only_vip_jobs(self):
        from django.contrib import admin as dj_admin
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser('boss', 'b@example.com', 'pw')
        self.client.force_login(user)
        vip = Job.objects.create(tool='ocr', is_vip=True, payment_status='unpaid')
        std = Job.objects.create(tool='ocr', is_vip=False, payment_status='unpaid')
        r = self.client.post('/admin/pdf/job/', {
            'action': 'mark_paid', '_selected_action': [str(vip.id), str(std.id)],
        }, follow=True)
        self.assertEqual(r.status_code, 200)
        vip.refresh_from_db(); std.refresh_from_db()
        self.assertEqual(vip.payment_status, 'paid')
        self.assertEqual(std.payment_status, 'unpaid')

    def test_job_can_be_found_by_the_short_code_customers_see(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser('boss', 'b@example.com', 'pw')
        self.client.force_login(user)
        job = Job.objects.create(tool='ocr', is_vip=True, payment_status='unpaid')
        r = self.client.get('/admin/pdf/job/', {'q': str(job.id)[:8]})
        self.assertContains(r, str(job.id)[:8])
