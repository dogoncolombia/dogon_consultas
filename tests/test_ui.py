"""Offline checks: python -m unittest discover -s tests -p test_ui.py -v"""
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from jinja2 import DictLoader
from PIL import Image
from postgrest.exceptions import APIError
from ui_support import Database, make_app, report


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ('style', 'script'):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ('style', 'script'):
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.extend(data.split())


def visible_text(response):
    parser = VisibleText()
    parser.feed(response.get_data(as_text=True))
    return ' '.join(parser.parts)


class DesignAndReportsTests(unittest.TestCase):
    HOME_ADDITIONS = (
        'Atención al usuario Envía una petición, queja, reclamo, sugerencia o felicitación. '
        'Enviar una PQRSF Consultar reportados gratis'
    )
    @classmethod
    def setUpClass(cls):
        cls.db = Database()
        cls.app = make_app(cls.db)
        with ZipFile(Path(__file__).parent / 'fixtures' / 'ui_original_templates.zip') as archive:
            cls.original_templates = {name: archive.read(name).decode('utf-8-sig') for name in archive.namelist()}

    def setUp(self):
        self.db.tables = Database().tables
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session.update(user_id='test-user', rol='admin')
        self.guest = self.app.test_client()

    def test_original_module_texts_are_preserved(self):
        paths = ['/', '/login', '/register', '/dashboard', '/perfil', '/wallet', '/consultas',
                 '/negative-reports', '/admin/recargas/pendientes',
                 '/registro/pendiente/test-token', '/wallet/recarga/1/pendiente']
        for path in paths:
            with self.subTest(path=path):
                # The requested bottom navigation adds labels outside the modules.
                current = visible_text(self.client.get(path)).removesuffix(' Inicio Consultar Reportar Saldo')
                current = current.replace('Solicitudes gratuitas ', '').replace('PQRSF ', '', 1)
                if path == '/':
                    current = current.replace(self.HOME_ADDITIONS, '').strip()
                    current = ' '.join(current.split())
                current_env = self.app.jinja_env
                self.app.jinja_env = current_env.overlay(loader=DictLoader(self.original_templates))
                try:
                    original = visible_text(self.client.get(path))
                finally:
                    self.app.jinja_env = current_env
                self.assertEqual(current, original)

    def test_public_home_texts_are_preserved(self):
        current = (visible_text(self.guest.get('/')).replace('PQRSF ', '', 1)
                   .replace(self.HOME_ADDITIONS, ''))
        current_env = self.app.jinja_env
        self.app.jinja_env = current_env.overlay(loader=DictLoader(self.original_templates))
        try:
            original = visible_text(self.guest.get('/'))
        finally:
            self.app.jinja_env = current_env
        self.assertEqual(' '.join(current.split()), original)

    def test_free_link_is_in_the_secondary_footer_below_pqrsf(self):
        html = self.guest.get('/').get_data(as_text=True)
        self.assertLess(html.index('id="rankingList"'), html.index('Enviar una PQRSF'))
        self.assertLess(html.index('Enviar una PQRSF'), html.index('Consultar reportados gratis'))
        self.assertIn('<footer class="home-secondary-links"', html)
        self.assertEqual(html.count('Consultar reportados gratis'), 1)
        self.assertIn('/reportados/gratis', html)

    @staticmethod
    def token(response):
        return re.search(rb'name="token" value="([^"]+)"', response.data)[1].decode()

    @staticmethod
    def application(token):
        def photo(color):
            image = BytesIO()
            Image.new('RGB', (400, 300), color=color).save(image, format='PNG')
            image.seek(0)
            return image, 'test.png'

        return dict(token=token, full_name='Persona ficticia', document_number='00123456',
                    phone='+57 300 123 4567', email='persona@example.test', consent='yes',
                    front=photo('blue'), back=photo('red'))

    def test_free_form_is_private_and_works_without_registration_or_charge(self):
        form = self.guest.get('/reportados/gratis')
        self.assertEqual(form.status_code, 200)
        self.assertIn(b'multipart/form-data', form.data)
        self.assertNotIn(b'traffic-light--', form.data)
        token = self.token(form)
        with patch('services.free_report_requests.send_free_report_receipt', return_value='aceptado') as send:
            response = self.guest.post('/reportados/gratis', data=self.application(token), follow_redirects=True)
            replay = self.guest.post('/reportados/gratis', data=self.application(token), follow_redirects=True)
        rows = self.db.tables['free_report_requests']
        self.assertEqual(len(rows), 1)
        send.assert_called_once_with('573001234567', rows[0]['id'])
        self.assertEqual(rows[0]['receipt_status'], 'aceptado')
        for page in (response, replay):
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.headers['Cache-Control'], 'no-store')
            self.assertIn(b'Solicitud recibida', page.data)
            self.assertIn(b'24 horas', page.data)
            self.assertNotIn(b'traffic-light--', page.data)
            self.assertNotIn(b'00123456', page.data)
        self.assertEqual(self.db.tables['users'][0]['saldo'], 8000)
        self.assertEqual(len(self.db.tables['balance_transactions']), 1)
        self.assertEqual(self.db.tables['query_history'], [])

    def test_free_form_rejects_invalid_details_and_incomplete_documents(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        for changes in ({'document_number': '%'}, {'phone': '12345'},
                        {'consent': ''}, {'back': ''}, {'front': (BytesIO(b'not a photo'), 'fake.jpg')}):
            with self.subTest(fields=list(changes)):
                response = self.guest.post('/reportados/gratis', data=self.application(token) | changes)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(b'traffic-light--', response.data)
        old = self.guest.post('/reportados/gratis', data={'lookup_type': 'phone', 'lookup_value': '3001234567'})
        self.assertEqual(old.status_code, 303)
        self.assertEqual(self.db.tables['free_report_requests'], [])

    def test_free_form_storage_failure_does_not_send_whatsapp(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        with (patch.object(self.db, 'rpc', side_effect=RuntimeError('offline error')),
              patch('services.free_report_requests.send_free_report_receipt') as send):
            response = self.guest.post('/reportados/gratis', data=self.application(token))
        self.assertEqual(response.status_code, 503)
        send.assert_not_called()

    def test_missing_supabase_migration_has_an_actionable_private_log(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        error = APIError({'code': 'PGRST202', 'message': 'Internal database details'})
        with (patch.object(self.db, 'rpc', side_effect=error),
              self.assertLogs(self.app.logger, level='ERROR') as logged):
            response = self.guest.post('/reportados/gratis', data=self.application(token))
        self.assertEqual(response.status_code, 503)
        self.assertIn(b'no est\xc3\xa1 disponible', response.data)
        self.assertNotIn(b'migrar_consultas_gratuitas.sql', response.data)
        self.assertIn('migrar_consultas_gratuitas.sql', logged.output[0])
        self.assertNotIn('Internal database details', logged.output[0])

    def test_whatsapp_receipt_uses_only_the_reference_and_contact_number(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        settings = dict(WHATSAPP_ACCESS_TOKEN='fake-token', WHATSAPP_PHONE_NUMBER_ID='123',
                        WHATSAPP_GRAPH_VERSION='v27.0', WHATSAPP_FREE_REPORT_TEMPLATE='solicitud_recibida',
                        WHATSAPP_TEMPLATE_LANGUAGE='es')
        with (patch.dict(self.app.config, settings),
              patch('services.notifications.httpx.post', return_value=httpx.Response(
                  200, json={'messages': [{'id': 'wamid.fake'}]}
              )) as send):
            response = self.guest.post('/reportados/gratis', data=self.application(token))
        self.assertEqual(response.status_code, 303)
        send.assert_called_once()
        row, = self.db.tables['free_report_requests']
        self.assertEqual(row['receipt_status'], 'aceptado')
        self.assertEqual(send.call_args.args[0], 'https://graph.facebook.com/v27.0/123/messages')
        self.assertEqual(send.call_args.kwargs['json'], {
            'messaging_product': 'whatsapp', 'to': '573001234567', 'type': 'template',
            'template': {'name': 'solicitud_recibida', 'language': {'code': 'es'}, 'components': [{
                'type': 'body', 'parameters': [{'type': 'text', 'text': row['id']}],
            }]},
        })

    def test_only_active_admin_can_review_and_close_case(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        with patch('services.free_report_requests.send_free_report_receipt', return_value='sin_confirmar'):
            self.guest.post('/reportados/gratis', data=self.application(token))
        row, = self.db.tables['free_report_requests']
        queue = '/admin/consultas-gratis'
        case = f'{queue}/{row["id"]}'
        photo = f'{case}/foto/front'
        self.assertEqual(self.guest.get(photo).status_code, 302)
        self.db.tables['users'][0]['rol'] = 'usuario'
        self.assertEqual(self.client.get(photo).status_code, 403)
        self.db.tables['users'][0]['rol'] = 'admin'
        self.assertIn(b'Persona ficticia', self.client.get(queue).data)
        record = self.client.get(case)
        self.assertIn(b'00123456', record.data)
        self.assertIn(b'Plazo de revisi', record.data)
        self.assertNotIn(b'https://wa.me/', record.data)
        image = self.client.get(photo)
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.mimetype, 'image/jpeg')
        self.assertEqual(image.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.client.post(case, data={'result': 'reportada'}).status_code, 400)
        data = dict(token=self.token(record), result='sin_reportes')
        with patch('services.free_report_requests.send_free_report_receipt') as send:
            closed = self.client.post(case, data=data, follow_redirects=True)
            send.assert_not_called()
        self.assertIn(b'https://wa.me/573001234567?', closed.data)
        self.assertIn(b'Sin reportes', closed.data)
        self.assertEqual(self.client.get(photo).status_code, 404)
        self.assertIsNone(row['photo_back'])
        self.client.post(case, data=data | {'result': 'reportada'})
        self.assertEqual(row['result'], 'sin_reportes')
        self.assertIn(b'Persona ficticia', self.client.get(queue + '?estado=revisadas').data)
        self.assertNotIn(b'Persona ficticia', self.client.get(queue).data)

    def test_paid_consultation_keeps_original_text_and_cost(self):
        for count, color in [(0, 'green'), (1, 'yellow'), (2, 'yellow'), (3, 'red')]:
            with self.subTest(count=count):
                self.db.tables['negative_reports'] = [report(i) for i in range(count)]
                self.db.tables['users'][0].update(balance=8000, saldo=8000)
                before = len(self.db.tables['balance_transactions'])
                response = self.client.post('/consultas', data={'document': '123456'})
                self.assertIn(f'traffic-light--{color}'.encode(), response.data)
                self.assertIn('M\u00f3dulo de consultas'.encode(), response.data)
                self.assertEqual(self.db.tables['users'][0]['saldo'], 7600)
                self.assertEqual(len(self.db.tables['balance_transactions']), before + 1)

    def test_paid_consultation_still_requires_login_and_balance(self):
        response = self.guest.post('/consultas', data={'document': '123456'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/login'))
        self.db.tables['users'][0].update(balance=100, saldo=100)
        response = self.client.post('/consultas', data={'document': '123456'})
        self.assertTrue(response.location.endswith('/wallet'))
        self.assertEqual(self.db.tables['users'][0]['saldo'], 100)

    def test_no_traffic_light_legend_in_existing_pages(self):
        for path in ['/', '/consultas']:
            response = self.client.get(path)
            for phrase in ['1–2 reportes', '3 o más reportes', 'Cómo leer el semáforo', 'Un semáforo.']:
                self.assertNotIn(phrase.encode(), response.data)

    def test_pqrsf_posts_to_fixed_inbox_with_attachment_and_reply_address(self):
        page = self.guest.get('/pqrsf')
        token = self.token(page)
        for category in ('peticion', 'queja', 'reclamo', 'sugerencia', 'felicitacion'):
            self.assertIn(f'value="{category}"'.encode(), page.data)
        data = dict(token=token, name='Persona de prueba', email='contacto@example.test',
                    phone='', category='peticion', subject='Información sobre mi cuenta',
                    description='Quiero conocer el estado de mi cuenta.', consent='yes',
                    to='another@example.test')
        attachment = b'%PDF-1.4\n%%EOF\n'
        settings = dict(BREVO_API_KEY='fake-key', PQRSF_SENDER_EMAIL='verified@example.test')
        with (patch.dict(self.app.config, settings),
              patch('services.notifications.httpx.post', return_value=httpx.Response(
                  201, json={'messageId': '<fake@brevo>'}
              )) as send):
            result = self.guest.post('/pqrsf', data=data | {
                'attachment': (BytesIO(attachment), 'soporte.pdf')
            }, follow_redirects=True)
            self.guest.post('/pqrsf', data=data)
        send.assert_called_once()
        payload = send.call_args.kwargs['json']
        self.assertEqual(payload['to'], [{'email': 'dogonpqrsf@gmail.com'}])
        self.assertEqual(payload['replyTo'], {'email': 'contacto@example.test'})
        self.assertEqual(payload['attachment'][0]['name'], 'soporte-pqrsf.pdf')
        self.assertIn('Información sobre mi cuenta', payload['subject'])
        self.assertIn(payload['headers']['idempotencyKey'].encode(), result.data)
        self.assertIn(b'Solicitud enviada', result.data)
        self.assertEqual(result.headers['Cache-Control'], 'no-store')

    def test_pqrsf_rejects_invalid_form_and_can_retry_failed_delivery(self):
        token = self.token(self.guest.get('/pqrsf'))
        data = dict(token=token, name='Persona de prueba', email='contacto@example.test',
                    phone='', category='sugerencia', subject='Mejora de la página',
                    description='Me gustaría tener una opción más clara.', consent='yes')
        with (patch.dict(self.app.config, BREVO_API_KEY='fake-key', PQRSF_SENDER_EMAIL='verified@example.test'),
              patch('services.pqrsf.send_pqrsf_email', return_value=False) as send):
            invalid = self.guest.post('/pqrsf', data=data | {
                'attachment': (BytesIO(b'<script>'), 'fake.png'), 'consent': ''
            })
            self.assertEqual(invalid.status_code, 400)
            self.assertIn(b'pqrsf-attachment-error', invalid.data)
            self.assertIn(b'pqrsf-consent-error', invalid.data)
            send.assert_not_called()
            failed = self.guest.post('/pqrsf', data=data)
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(self.token(failed), token)
            self.assertIn(data['description'].encode(), failed.data)
            self.assertNotIn(b'Solicitud enviada', failed.data)
            send.return_value = True
            retry = self.guest.post('/pqrsf', data=data, follow_redirects=True)
        self.assertEqual(send.call_args_list[0].args[0], send.call_args_list[1].args[0])
        self.assertIn(b'Solicitud enviada', retry.data)

    def test_pqrsf_shows_contact_before_post_when_email_is_unconfigured(self):
        with (patch.dict(self.app.config, BREVO_API_KEY='', PQRSF_SENDER_EMAIL=''),
              patch('services.pqrsf.send_pqrsf_email') as send):
            page = self.guest.get('/pqrsf')
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'type="submit" disabled', page.data)
            self.assertIn(b'mailto:dogonpqrsf@gmail.com', page.data)
            self.assertNotIn(b'BREVO_API_KEY', page.data)
            post = self.guest.post('/pqrsf', data=dict(token=self.token(page), name='Texto de prueba'))
            self.assertEqual(post.status_code, 503)
            self.assertIn(b'Texto de prueba', post.data)
            self.assertIn(b'mailto:dogonpqrsf@gmail.com', post.data)
            send.assert_not_called()
        csp = page.headers['Content-Security-Policy']
        self.assertIn("connect-src 'self'", csp)
        self.assertIn('/bootstrap.min.css.map', csp)
        self.assertIn('/bootstrap.bundle.min.js.map', csp)
        self.assertNotIn('api.brevo.com', csp)


if __name__ == '__main__':
    unittest.main()
