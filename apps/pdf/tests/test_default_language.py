from django.test import TestCase, override_settings


class DefaultKhmerTests(TestCase):
    def test_english_browser_still_gets_khmer_on_first_visit(self):
        r = self.client.get('/privacy/', HTTP_ACCEPT_LANGUAGE='en-US,en;q=0.9')
        self.assertEqual(r.headers.get('Content-Language'), 'km')

    def test_chosen_language_cookie_wins(self):
        self.client.cookies['django_language'] = 'en'
        r = self.client.get('/privacy/', HTTP_ACCEPT_LANGUAGE='km')
        self.assertEqual(r.headers.get('Content-Language'), 'en')
