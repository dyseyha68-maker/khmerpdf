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
