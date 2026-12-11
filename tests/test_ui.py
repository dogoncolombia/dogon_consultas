"""Offline checks: python -m unittest discover -s tests -p test_ui.py -v"""
from html import unescape
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import httpx
from jinja2 import DictLoader
from PIL import Image
from postgrest.exceptions import APIError
from werkzeug.security import generate_password_hash
from ui_support import Database, Query, make_app, report


class VisibleText(HTMLParser):
    def __init__(self, *, exclude_footer=False):
        super().__init__()
        self.hidden = 0
        self.parts = []
        self.excluded_tags = {'style', 'script', 'footer'} if exclude_footer else {'style', 'script'}

    def handle_starttag(self, tag, attrs):
        if tag in self.excluded_tags:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in self.excluded_tags:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.extend(data.split())


def visible_text(response, *, exclude_footer=False):
    parser = VisibleText(exclude_footer=exclude_footer)
    parser.feed(response.get_data(as_text=True))
    return ' '.join(parser.parts)


class DesignAndReportsTests(unittest.TestCase):
    HOME_ADDITIONS = (
        'Atención al usuario Envía una petición, queja, reclamo, sugerencia o felicitación. '
        'Enviar una PQRSF'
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
        paths = ['/', '/login', '/register', '/dashboard', '/perfil', '/wallet',
                 '/registro/pendiente/test-token', '/wallet/recarga/1/pendiente']
        for path in paths:
            with self.subTest(path=path):
                # Shared navigation and the footer add labels outside the modules.
                current = visible_text(self.client.get(path), exclude_footer=True)
                current = current.removesuffix(' Inicio Consultar Reportar Saldo Pendientes')
                current = current.replace('Solicitudes gratuitas ', '').replace('PQRSF ', '', 1)
                current = current.replace('Dogon Ayuda ', 'Dogon ', 1).replace(' Ayuda Saldo:', ' Saldo:', 1)
                if path == '/':
                    current = current.replace(self.HOME_ADDITIONS, '')
                    current = current.partition(' Chat Estamos en línea Dogon')[0]
                    current = ' '.join(current.split())
                if path in ('/login', '/register'):
                    current = current.replace(' Mostrar ', ' ')
                if path == '/register':
                    current = current.replace('Política de tratamiento de datos (se abre en otra pestaña) ', '', 1)
                    current = re.sub(r' Activación y costos Para hacer efectiva tu cuenta, .*? por consulta de \$400\.', '', current)
                current_env = self.app.jinja_env
                self.app.jinja_env = current_env.overlay(loader=DictLoader(self.original_templates))
                try:
                    original = visible_text(self.client.get(path), exclude_footer=True)
                finally:
                    self.app.jinja_env = current_env
                if path == '/':
                    original = original.partition(' Comunícate con nosotros')[0]
                if path == '/register':
                    original = original.partition(' Información importante antes de continuar DOGON')[0]
                self.assertEqual(current, original)

    def test_public_home_shows_only_the_national_count_and_requires_login_for_details(self):
        rows = self.db.tables['negative_reports']
        rows[0].update(department='Antioquia', city='Ciudad privada', created_at='2099-01-01')
        rows[1].update(department='Bogotá D.C.', city=None, lat=None, lng=None)
        rows[2].update(status='inactivo')
        rows.append(report(3) | {'department': 'Departamento inválido'})

        response = self.guest.get('/')
        html = response.get_data(as_text=True)
        self.assertLess(html.index('class="hero-section'), html.index('id="publicMapTitle"'))
        self.assertIn('3 casos activos en Colombia', visible_text(response))
        self.assertIn('src="/static/img/colombia-contorno.png"', html)
        self.assertIn('Inicia sesión para ver la información por departamento.', html)
        self.assertIn('aria-label="Chat de WhatsApp"', html)
        self.assertIn('aria-label="Escríbenos por WhatsApp"', html)
        self.assertEqual(html.count('<span class="whatsapp-floating-avatar"></span>'), 3)
        self.assertIn('id="whatsappFloatingTyping" aria-hidden="true" hidden', html)
        self.assertIn('aria-controls="whatsappFloatingCard" aria-expanded="false"', html)
        self.assertIn('https://wa.me/573011541975?text=', html)
        self.assertIn('href="/login" class="btn btn-primary" id="publicMapDetailsBtn"', html)
        for private_content in ('id="map"', 'id="rankingList"', 'id="dogonTutorialModal"',
                                'leaflet.js', 'publicDepartmentCounts', '/api/reportes-mapa',
                                'Antioquia', 'Bogotá D.C.', 'Ciudad privada', 'Departamento inválido',
                                '2099-01-01', 'report-000000', '3001234567'):
            self.assertNotIn(private_content, html)

        signed_in = self.client.get('/').get_data(as_text=True)
        self.assertIn('id="map"', signed_in)
        self.assertIn('leaflet.js', signed_in)
        self.assertIn('/api/reportes-mapa', signed_in)
        self.assertNotIn('id="publicMapTitle"', signed_in)

        locked = self.guest.get('/api/reportes-mapa')
        self.assertEqual(locked.status_code, 401)
        self.assertTrue(locked.json['locked'])
        self.assertNotIn('ciudades', locked.json)
        self.assertIn('no-store', locked.headers['Cache-Control'])

        detail = self.client.get('/api/reportes-mapa')
        self.assertEqual(detail.status_code, 200)
        self.assertIn('Ciudad privada', [item['city'] for item in detail.json['ciudades']])

    def test_public_map_counts_reports_beyond_the_first_database_page(self):
        self.db.tables['negative_reports'] = [report(i) for i in range(1001)]
        page = self.guest.get('/')
        self.assertIn('1.001 casos activos en Colombia', visible_text(page))

    def test_free_link_is_in_the_footer_below_pqrsf(self):
        html = self.guest.get('/').get_data(as_text=True)
        self.assertLess(html.index('id="publicMapDetailsBtn"'), html.index('Enviar una PQRSF'))
        footer = html.index('<footer class="site-footer"')
        self.assertLess(html.index('Enviar una PQRSF'), footer)
        link = 'href="/reportados/gratis"'
        self.assertEqual(html.count(link), 1)
        self.assertIn(link, html[footer:html.index('</footer>', footer)])

    def test_legal_footer_previews_and_downloads_the_four_public_pdfs(self):
        html = self.guest.get('/').get_data(as_text=True)
        footer = html[html.index('<footer'):html.index('</footer>')]
        self.assertNotIn('<img', footer)
        self.assertNotIn('↗', footer)
        self.assertRegex(footer, r'© \d{4} Dogon Colombia')
        documents = {
            'manual-tratamiento-datos': 'manual-interno-tratamiento-datos-v1.0.pdf',
            'guia-consumidor': 'guia-consumidor-dogon.pdf',
            'manual-comerciante': 'manual-comerciante-reportante-dogon.pdf',
            'procedimiento-pqr': 'procedimiento-pqr-dogon.pdf',
        }
        self.assertEqual(footer.count('href="/documentos/'), len(documents))
        for slug, filename in documents.items():
            with self.subTest(slug=slug):
                url = f'/documentos/{slug}'
                self.assertIn(f'href="{url}?vista=1" target="_blank"', footer)
                pdf = (Path(self.app.root_path) / 'legal' / filename).read_bytes()
                self.assertTrue(pdf.startswith(b'%PDF-'))
                for path, disposition in ((f'{url}?vista=1', 'inline'), (url, 'attachment')):
                    with self.guest.get(path) as response:
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.mimetype, 'application/pdf')
                        self.assertEqual(response.data, pdf)
                        self.assertEqual(response.headers['Content-Disposition'], f'{disposition}; filename={filename}')

        self.assertEqual(self.guest.get('/documentos/archivo-no-publicado?vista=1').status_code, 404)

    def test_help_center_replaces_automatic_onboarding_notices(self):
        help_page = self.guest.get('/ayuda')
        self.assertEqual(help_page.status_code, 200)
        for section in (b'como-funciona', b'activacion', b'aviso-previo'):
            self.assertIn(b'id="' + section + b'"', help_page.data)
        self.assertIn(b'$8.000', help_page.data)
        self.assertIn(b'data-copy-text="help-protocol-message"', help_page.data)
        self.assertIn(b'id="replay-help-chat"', help_page.data)
        self.assertIn(b'aria-controls="help-chat-demo"', help_page.data)
        self.assertIn('¿mi pedido sí quedó en proceso?'.encode(), help_page.data)

        home = self.client.get('/').data
        self.assertIn(b'href="/ayuda"', home)
        self.assertIn(b'src="/static/favicon.svg"', home)
        self.assertNotIn(b'dogonTutorialModal', home)

        register = self.guest.get('/register').data
        self.assertNotIn(b'dogonRechargeModal', register)
        self.assertIn(b'id="acceptRechargeInfo" name="accept_recharge_info" value="yes" required', register)
        self.assertIn(b'aria-controls="register-password"', register)
        self.assertIn(b'aria-controls="register-password-confirmation"', register)
        self.assertIn(b'aria-controls="login-password"', self.guest.get('/login').data)

        queries = self.client.get('/consultas').data
        self.assertNotIn(b'dogonProtocolModal', queries)
        self.assertIn(b'id="acceptQueryNotice"', queries)
        self.assertIn(b'href="/ayuda#aviso-previo"', queries)

    def test_registration_requires_acknowledgment_before_creating_account(self):
        fields = dict(full_name='Persona ficticia', phone='3001234567', email='nueva@example.test',
                      password='clave-ficticia', confirm_password='clave-ficticia')

        refused = self.guest.post('/register', data=fields)
        self.assertEqual(refused.status_code, 400)
        self.assertIn('Confirma que entiendes la activación y los costos'.encode(), refused.data)
        self.assertIsNone(next((user for user in self.db.tables['users'] if user['email'] == fields['email']), None))
        self.assertEqual(len(self.db.tables['recargas']), 1)

        accepted = self.guest.post('/register', data=fields | {'accept_recharge_info': 'yes'})
        self.assertEqual(accepted.status_code, 302)
        self.assertTrue(accepted.location.startswith('/registro/pendiente/'))
        self.assertEqual(self.db.tables['users'][-1]['email'], fields['email'])
        self.assertEqual(len(self.db.tables['recargas']), 2)

    def test_privacy_link_is_in_the_footer_and_public_forms(self):
        for client, path in ((self.guest, '/'), (self.guest, '/login'), (self.client, '/dashboard')):
            with self.subTest(path=path):
                html = client.get(path).get_data(as_text=True)
                footer = html[html.index('<footer'):html.index('</footer>')]
                self.assertIn('href="/privacidad"', footer)

        for path in ('/register', '/pqrsf', '/reportados/gratis'):
            with self.subTest(path=path):
                html = self.guest.get(path).get_data(as_text=True)
                form = html[html.index('<form'):html.index('</form>')]
                self.assertIn('href="/privacidad" target="_blank"', form)

    def test_public_privacy_page_prefers_approved_policy_over_provisional_manual(self):
        with TemporaryDirectory() as directory:
            policy_path = Path(directory) / 'politica-tratamiento-datos.pdf'
            manual_path = Path(directory) / 'manual-interno-tratamiento-datos-v1.0.pdf'
            with patch.dict(self.app.config, PRIVACY_POLICY_PDF=policy_path,
                            PROVISIONAL_PRIVACY_PDF=manual_path):
                response = self.guest.get('/privacidad')
                self.assertEqual(response.status_code, 200)
                self.assertIn('pendiente de publicación', visible_text(response))
                self.assertIn(b'href="/pqrsf"', response.data)
                self.assertIn(b'href="/reportados/gratis"', response.data)
                self.assertIn(b'href="mailto:dogonpqrsf@gmail.com"', response.data)
                self.assertNotIn(b'href="/privacidad/documento"', response.data)
                self.assertNotIn(b'href="/privacidad/documento?vista=1"', response.data)
                self.assertEqual(self.guest.get('/privacidad/documento').status_code, 404)
                self.assertEqual(self.guest.get('/privacidad/documento?vista=1').status_code, 404)

                manual_pdf = b'%PDF-1.4\n% manual\n%%EOF\n'
                manual_path.write_bytes(manual_pdf)
                manual_page = self.guest.get('/privacidad')
                self.assertIn(b'href="/privacidad/documento?vista=1" target="_blank"', manual_page.data)
                provisional = visible_text(manual_page)
                self.assertNotIn('borrador', provisional)
                self.assertNotIn('provisional', provisional)
                self.assertIn('Descargar manual de tratamiento de datos (PDF)', provisional)
                with self.guest.get('/privacidad/documento?vista=1') as preview:
                    self.assertEqual(preview.status_code, 200)
                    self.assertEqual(preview.mimetype, 'application/pdf')
                    self.assertEqual(preview.data, manual_pdf)
                    self.assertIn(f'inline; filename={manual_path.name}', preview.headers['Content-Disposition'])
                with self.guest.get('/privacidad/documento') as download:
                    self.assertEqual(download.status_code, 200)
                    self.assertEqual(download.mimetype, 'application/pdf')
                    self.assertEqual(download.data, manual_pdf)
                    self.assertIn(f'attachment; filename={manual_path.name}',
                                  download.headers['Content-Disposition'])

                policy_pdf = b'%PDF-1.4\n%%EOF\n'
                policy_path.write_bytes(policy_pdf)
                published = self.guest.get('/privacidad')
                self.assertNotIn('pendiente de publicación', visible_text(published))
                self.assertNotIn('Descargar manual de tratamiento de datos', visible_text(published))
                self.assertIn('Descargar política de tratamiento de datos (PDF)', visible_text(published))
                self.assertIn(b'href="/privacidad/documento"', published.data)
                with self.guest.get('/privacidad/documento?vista=1') as preview:
                    self.assertEqual(preview.status_code, 200)
                    self.assertEqual(preview.data, policy_pdf)
                    self.assertIn('inline; filename=politica-tratamiento-datos-dogon.pdf',
                                  preview.headers['Content-Disposition'])
                with self.guest.get('/privacidad/documento') as download:
                    self.assertEqual(download.status_code, 200)
                    self.assertEqual(download.mimetype, 'application/pdf')
                    self.assertEqual(download.data, policy_pdf)
                    self.assertIn('attachment; filename=politica-tratamiento-datos-dogon.pdf',
                                  download.headers['Content-Disposition'])

    @staticmethod
    def negative_report_fields():
        return dict(target_name='Cliente ficticio', phone='3000000000', address='Dirección de prueba',
                    department='ANTIOQUIA', city='MEDELLÍN', reason='No recibió el pedido',
                    details='Detalle de prueba', lat='6.24', lng='-75.58')

    def test_report_guide_is_saved_and_downloadable_only_by_owner_or_admin(self):
        pdf = b'%PDF-1.4\n%%EOF\n'
        owner = self.db.tables['users'][0]
        self.db.tables['users'] += [owner | {'id': 'other', 'rol': 'usuario'},
                                    owner | {'id': 'admin-user', 'rol': 'admin'}]
        owner['rol'] = 'usuario'
        with self.client.session_transaction() as session:
            session['rol'] = 'usuario'

        response = self.client.post('/negative-reports', data=self.negative_report_fields() | {
            'adjuntar_guia': (BytesIO(pdf), 'original.pdf')
        })
        self.assertEqual(response.status_code, 303)
        saved = self.db.tables['negative_reports'][-1]
        self.assertEqual(saved['guide_file'], '\\x' + pdf.hex())
        self.assertEqual(saved['guide_extension'], 'pdf')
        url = f'/negative-reports/{saved["id"]}/guia'
        page = self.client.get(response.location)
        self.assertIn(b'Reporte registrado correctamente', page.data)
        self.assertIn(url.encode(), page.data)
        self.assertNotIn(pdf.hex().encode(), page.data)
        self.assertEqual(len(self.db.tables['negative_reports']), 4)

        download = self.client.get(url)
        self.assertEqual(download.data, pdf)
        self.assertEqual(download.mimetype, 'application/pdf')
        self.assertIn('attachment; filename=guia-reporte.pdf', download.headers['Content-Disposition'])
        self.assertEqual(download.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.guest.get(url).status_code, 302)

        with self.client.session_transaction() as session:
            session.update(user_id='other', rol='admin')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotIn(url.encode(), self.client.get('/negative-reports').data)
        with self.client.session_transaction() as session:
            session.update(user_id='admin-user', rol='admin')
        self.assertEqual(self.client.get(url).data, pdf)

    def test_report_form_checks_guides_and_allows_reports_without_an_attachment(self):
        initial = self.client.get('/negative-reports')
        content = visible_text(initial)
        for label in ('Datos del cliente', 'Ubicación de la entrega', 'Incidencia y soporte',
                      'Nota importante', 'Mensaje sugerido', 'Últimos reportes', 'Guardar reporte'):
            self.assertIn(label, content)
        self.assertIn(b'id="reportLocationDialog"', initial.data)

        fields = self.negative_report_fields()
        for bad_file, message in [
            (b'<html>', b'PDF, JPG o PNG'),
            (b'x' * (5 * 1024 * 1024 + 1), b'5 MB'),
        ]:
            response = self.client.post('/negative-reports', data=fields | {
                'adjuntar_guia': (BytesIO(bad_file), 'guia.png')
            })
            self.assertIn(message, response.data)
            self.assertIn(b'id="report-guide-error"', response.data)
            self.assertIn(b'Cliente ficticio', response.data)
            self.assertEqual(len(self.db.tables['negative_reports']), 3)
            response.request.input_stream.close()

        response = self.client.post('/negative-reports', data=fields)
        self.assertEqual(response.status_code, 303)
        row = self.db.tables['negative_reports'][-1]
        self.assertIsNone(row['target_document'])
        self.assertNotIn('guide_file', row)
        self.assertEqual(self.client.get(f'/negative-reports/{row["id"]}/guia').status_code, 404)

    def test_report_form_rejects_invalid_document(self):
        response = self.client.post('/negative-reports', data=self.negative_report_fields() | {
            'target_document': '0123-A',
        })
        self.assertIn(b'id="report-document-error"', response.data)
        self.assertIn(b'value="0123-A"', response.data)
        self.assertEqual(len(self.db.tables['negative_reports']), 3)

    def test_report_form_stays_available_before_guide_migration(self):
        select = Query.select
        insert = Query.insert

        def select_legacy(query, columns, **kwargs):
            if query.name == 'negative_reports' and 'guide_extension' in columns:
                raise APIError({'code': '42703', 'message': 'missing column'})
            return select(query, columns, **kwargs)

        def insert_legacy(query, payload, **kwargs):
            if query.name == 'negative_reports' and 'guide_file' in payload:
                raise APIError({'code': 'PGRST204', 'message': 'missing column'})
            return insert(query, payload, **kwargs)

        with patch.object(Query, 'select', select_legacy), patch.object(Query, 'insert', insert_legacy):
            response = self.client.get('/negative-reports')
            self.assertIn('actualizar la base de datos', visible_text(response))
            response = self.client.post('/negative-reports', data=self.negative_report_fields() | {
                'adjuntar_guia': (BytesIO(b'%PDF-1.4\n%%EOF\n'), 'original.pdf')
            })
            self.assertIn('no está habilitada para guardar guías', visible_text(response))
            self.assertEqual(len(self.db.tables['negative_reports']), 3)
            response = self.client.post('/negative-reports', data=self.negative_report_fields())
            self.assertEqual(response.status_code, 303)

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

    def test_free_form_prepares_manual_whatsapp_without_meta(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        settings = dict(WHATSAPP_ACCESS_TOKEN='', DOGON_ADMIN_WHATSAPP='+57 300 000-0000',
                        DOGON_PUBLIC_URL='https://dogon.example/')
        with (patch.dict(self.app.config, settings),
              patch('services.notifications.httpx.post') as send):
            receipt = self.guest.post('/reportados/gratis', data=self.application(token), follow_redirects=True)
            row, = self.db.tables['free_report_requests']
            case = f'/admin/consultas-gratis/{row["id"]}'
            link = urlsplit(re.search(r'href="(https://wa\.me/[^"]+)"', receipt.get_data(as_text=True))[1])
            self.assertEqual((link.netloc, link.path), ('wa.me', '/573000000000'))
            message = parse_qs(link.query)['text'][0]
            self.assertIn('Folio: ' + row['id'], message)
            self.assertIn('https://dogon.example' + case, message)
            for personal_value in ('00123456', 'Persona ficticia', 'persona@example.test', '3001234567'):
                self.assertNotIn(personal_value, message)
            self.assertIn('Avisar por WhatsApp', visible_text(receipt))

            with patch.dict(self.app.config, {'DOGON_PUBLIC_URL': ''}):
                local_receipt = self.guest.post('/reportados/gratis', data=self.application(token), follow_redirects=True)
                local_link = re.search(r'href="(https://wa\.me/[^"]+)"', local_receipt.get_data(as_text=True))[1]
                local_message = parse_qs(urlsplit(local_link).query)['text'][0]
                self.assertIn(row['id'], local_message)
                self.assertNotIn('http', local_message)
            send.assert_not_called()

        lookup = '/admin/consultas-gratis?folio=' + row['id']
        self.assertEqual(self.client.get(lookup).location, case)
        self.assertIn(b'00123456', self.client.get(lookup, follow_redirects=True).data)
        self.assertTrue(self.guest.get(lookup).location.endswith('/login'))
        self.assertIn('Ingresa el folio completo', visible_text(self.client.get('/admin/consultas-gratis?folio=incompleto')))
        self.assertEqual(len(self.db.tables['free_report_requests']), 1)

    def test_free_form_storage_failure_does_not_send_whatsapp(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        with (patch.object(self.db, 'rpc', side_effect=RuntimeError('offline error')),
              patch('services.free_report_requests.send_free_report_receipt') as send,
              patch('services.free_report_requests.send_free_report_admin_notice') as send_admin):
            response = self.guest.post('/reportados/gratis', data=self.application(token))
        self.assertEqual(response.status_code, 503)
        send.assert_not_called()
        send_admin.assert_not_called()

    def test_free_form_recovers_the_original_receipt_after_the_rate_limit(self):
        form_url = '/reportados/gratis'
        first_token = self.token(self.guest.get(form_url))
        with (patch('services.free_report_requests.send_free_report_admin_notice', return_value='sin_configurar') as admin_alert,
              patch('services.free_report_requests.send_free_report_receipt', return_value='sin_configurar') as recipient_alert):
            initial = self.guest.post(form_url, data=self.application(first_token))
            token = self.token(self.guest.get(form_url))
            repeat = self.guest.post(form_url, data=self.application(token) | {'full_name': 'Nombre diferente'})

        row, = self.db.tables['free_report_requests']
        receipt_url = f'{form_url}/comprobante?folio={row["id"]}'
        self.assertEqual(initial.location, receipt_url)
        self.assertEqual(repeat.location, receipt_url)
        self.assertEqual(row['full_name'], 'Persona ficticia')
        admin_alert.assert_called_once_with(row['id'])
        recipient_alert.assert_called_once_with(row['phone'], row['id'])
        for path in (receipt_url, receipt_url, f'{form_url}/comprobante'):
            content = visible_text(self.guest.get(path))
            self.assertIn(row['id'], content)
            self.assertIn('Avisar por WhatsApp', content)
            self.assertNotIn(row['document_number'], content)

        other_browser = self.app.test_client()
        token = self.token(other_browser.get(form_url))
        limited = other_browser.post(form_url, data=self.application(token))
        self.assertEqual(limited.status_code, 429)
        content = visible_text(limited)
        self.assertIn('límite de envíos en 24 horas', content)
        self.assertNotIn('Vuelve a adjuntar las fotos', content)
        self.assertNotIn(row['id'], content)
        self.assertEqual(other_browser.get(receipt_url).status_code, 404)
        self.assertIn('No encontramos un comprobante', visible_text(other_browser.get(
            f'{form_url}/comprobante', follow_redirects=True,
        )))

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
                        WHATSAPP_FREE_REPORT_ADMIN_TEMPLATE='', WHATSAPP_TEMPLATE_LANGUAGE='es')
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

    def test_whatsapp_admin_notice_uses_configured_number_and_case_button_once(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        settings = dict(WHATSAPP_ACCESS_TOKEN='fake-token', WHATSAPP_PHONE_NUMBER_ID='123',
                        DOGON_ADMIN_WHATSAPP='+57 300 000-0000', WHATSAPP_GRAPH_VERSION='v27.0',
                        WHATSAPP_FREE_REPORT_ADMIN_TEMPLATE='consulta_gratis_pendiente',
                        WHATSAPP_FREE_REPORT_TEMPLATE='', WHATSAPP_TEMPLATE_LANGUAGE='es')
        with (patch.dict(self.app.config, settings),
              patch('services.notifications.httpx.post', return_value=httpx.Response(
                  200, json={'messages': [{'id': 'wamid.admin-fake'}]}
              )) as send):
            response = self.guest.post('/reportados/gratis', data=self.application(token))
            replay = self.guest.post('/reportados/gratis', data=self.application(token))
        self.assertEqual(response.status_code, 303)
        self.assertEqual(replay.status_code, 303)
        send.assert_called_once()
        row, = self.db.tables['free_report_requests']
        self.assertEqual(send.call_args.kwargs['json'], {
            'messaging_product': 'whatsapp', 'to': '573000000000', 'type': 'template',
            'template': {'name': 'consulta_gratis_pendiente', 'language': {'code': 'es'}, 'components': [{
                'type': 'button', 'sub_type': 'url', 'index': '0',
                'parameters': [{'type': 'text', 'text': row['id']}],
            }]},
        })

    def test_admin_notice_failure_keeps_case_available_and_sends_applicant_receipt(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        settings = dict(WHATSAPP_ACCESS_TOKEN='fake-token', WHATSAPP_PHONE_NUMBER_ID='123',
                        DOGON_ADMIN_WHATSAPP='573000000000', WHATSAPP_GRAPH_VERSION='v27.0',
                        WHATSAPP_FREE_REPORT_ADMIN_TEMPLATE='consulta_gratis_pendiente',
                        WHATSAPP_FREE_REPORT_TEMPLATE='solicitud_recibida', WHATSAPP_TEMPLATE_LANGUAGE='es')
        with (patch.dict(self.app.config, settings),
              patch('services.notifications.httpx.post', side_effect=[
                  httpx.Response(400, json={'error': {'message': 'Detalle privado'}}),
                  httpx.Response(200, json={'messages': [{'id': 'wamid.receipt-fake'}]}),
              ]) as send,
              self.assertLogs(self.app.logger, level='WARNING') as logged):
            response = self.guest.post('/reportados/gratis', data=self.application(token))
        self.assertEqual(response.status_code, 303)
        self.assertEqual(send.call_count, 2)
        self.assertNotIn('Detalle privado', ' '.join(logged.output))
        row, = self.db.tables['free_report_requests']
        self.assertEqual(row['receipt_status'], 'aceptado')
        self.assertEqual(self.client.get(f'/admin/consultas-gratis/{row["id"]}').status_code, 200)

    def test_free_case_link_returns_to_same_private_case_after_admin_login(self):
        token = self.token(self.guest.get('/reportados/gratis'))
        with patch.dict(self.app.config, {'WHATSAPP_ACCESS_TOKEN': ''}):
            self.guest.post('/reportados/gratis', data=self.application(token))
        row, = self.db.tables['free_report_requests']
        case = f'/admin/consultas-gratis/{row["id"]}'
        response = self.guest.get(case)
        login = f'/login?solicitud_gratis={row["id"]}'
        self.assertEqual(response.location, login)
        self.assertNotIn(b'00123456', response.data)
        self.assertEqual(self.guest.get(login).status_code, 200)

        admin = self.db.tables['users'][0]
        admin['password_hash'] = generate_password_hash('clave-ficticia')
        credentials = {'email': admin['email'], 'password': 'clave-ficticia'}
        self.assertEqual(self.guest.post(login, data=credentials).location, case)
        private = self.guest.get(case)
        self.assertIn(b'00123456', private.data)
        self.assertIn(f'{case}/foto/front'.encode(), private.data)
        self.assertIn(f'{case}/foto/back'.encode(), private.data)
        self.assertEqual(self.guest.post('/login?solicitud_gratis=https://example.test', data=credentials).location, '/')

        admin['rol'] = 'usuario'
        self.assertEqual(self.guest.post(login, data=credentials).location, '/')
        self.assertEqual(self.guest.get(case).status_code, 403)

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

    def test_new_admin_account_can_open_the_private_pending_queue(self):
        created = self.app.test_cli_runner().invoke(
            args=['crear-admin', '--correo', 'admin@example.test'],
            input='clave-ficticia\nclave-ficticia\n',
        )
        self.assertEqual(created.exit_code, 0, created.output)
        self.assertNotIn('clave-ficticia', created.output)
        admin = self.db.tables['users'][-1]
        self.assertEqual(admin['rol'], 'admin')
        self.assertTrue(admin['activo'])
        self.assertTrue(admin['is_active'])
        self.assertEqual(admin['estado_cuenta'], 'activo')
        self.assertEqual(len(self.db.tables['recargas']), 1)

        login = self.guest.post('/login', data={'email': 'admin@example.test', 'password': 'clave-ficticia'})
        self.assertEqual(login.status_code, 302)
        self.assertIn(b'<span>Pendientes</span>', self.guest.get('/').data)
        queue = '/admin/consultas-gratis'
        self.assertEqual(self.guest.get(queue).status_code, 200)

        admin['activo'] = False
        self.assertNotIn(b'<span>Pendientes</span>', self.guest.get('/').data)
        self.assertEqual(self.guest.get(queue).status_code, 403)
        admin.update(activo=True, rol='usuario')
        self.assertNotIn(queue.encode(), self.guest.get('/').data)
        self.assertEqual(self.guest.get(queue).status_code, 403)

    def test_recharge_management_is_exclusive_and_approval_requires_the_form_token(self):
        listing = '/admin/recargas/pendientes'
        approve = '/admin/recargas/1/aprobar'
        reject = '/admin/recargas/1/rechazar'
        queue = '/admin/consultas-gratis'
        with patch.object(self.db, 'rpc') as resolver:
            self.assertEqual(self.guest.get(listing).status_code, 302)
            self.assertEqual(self.guest.post(approve).status_code, 302)
            self.assertEqual(self.client.get(listing).status_code, 403)
            self.assertEqual(self.client.post(reject).status_code, 403)
            self.assertNotIn(listing.encode(), self.client.get(queue).data)
            self.assertNotIn(listing.encode(), self.client.get('/wallet').data)
            self.assertEqual(self.client.post('/saldo/recarga-demo', data={'amount': '8000'}).status_code, 404)
            resolver.assert_not_called()

            operator = self.db.tables['users'][0]
            operator.update(email='dogoncolombia@gmail.com', rol='usuario')
            self.assertEqual(self.client.get(listing).status_code, 403)
            operator.update(rol='admin', activo=False)
            self.assertEqual(self.client.post(approve).status_code, 403)
            operator.update(activo=True)
            self.assertIn(listing.encode(), self.client.get(queue).data)
            self.assertIn(b'Gestionar recargas', self.client.get('/wallet').data)
            page = self.client.get(listing)
            self.assertIn(b'Aprobar recarga', page.data)
            self.assertEqual(page.headers['Cache-Control'], 'no-store')
            self.assertEqual(self.client.post(approve).status_code, 400)
            self.assertEqual(self.client.post(reject, data={'token': 'incorrecto'}).status_code, 400)
            resolver.assert_not_called()

            resolver.return_value.execute.return_value.data = 'aprobada'
            result = self.client.post(approve, data={'token': self.token(page)}, follow_redirects=True)
            self.assertIn('El saldo fue abonado', visible_text(result))
            resolver.assert_called_once_with('resolver_recarga_dogon', {
                'p_recarga_id': 1, 'p_admin_id': 'test-user', 'p_decision': 'aprobar',
            })

    def test_paid_consultation_matches_the_entire_document(self):
        self.db.tables['negative_reports'] = [
            report(2, name='Documento más largo', document='001234567'),
            report(3, name='Documento distinto sin ceros', document='123456'),
        ]
        initial = self.client.get('/negative-reports')
        self.assertIn(b'name="target_document" id="report-document"', initial.data)
        registered = self.client.post('/negative-reports', data=self.negative_report_fields() | {
            'target_name': 'Documento exacto',
            'target_document': '00123456',
        })
        self.assertEqual(registered.status_code, 303)
        self.assertEqual(self.db.tables['negative_reports'][-1]['target_document'], '00123456')

        response = self.client.post('/consultas', data={'document': ' 00123456 '})
        content = visible_text(response)
        self.assertIn('Documento exacto', content)
        self.assertNotIn('Documento más largo', content)
        self.assertNotIn('Documento distinto sin ceros', content)
        self.assertEqual(self.db.tables['query_history'][-1]['result_count'], 1)

    def test_paid_consultation_matches_phone_with_formatting_and_combines_filters(self):
        self.db.tables['negative_reports'] = [
            report(1, name='Carlos Pérez', document='00123456', phone='+57 (300) 111-2233')
            | {'reason': 'Coinciden los tres filtros'},
            report(2, name='Carlos Pérez', document='00123456', phone='3001112234')
            | {'reason': 'Otro teléfono'},
            report(3, name='Carlos Pérez', document='00987654', phone='3001112233')
            | {'reason': 'Otra cédula'},
            report(4, name='Carolina Díaz', document='00123456', phone='300 111 2233')
            | {'reason': 'Otro nombre'},
            report(5, name='Otro cliente', document=None, phone='9903001112233')
            | {'reason': 'Teléfono más largo'},
            report(6, name='Cliente sin cédula', document=None, phone='0057 300 111 2233')
            | {'reason': 'Otro formato del mismo número'},
        ]
        content = visible_text(self.client.post('/consultas', data={'phone': '3001112233'}))
        self.assertIn('Otra cédula', content)
        self.assertIn('Otro formato del mismo número', content)
        self.assertNotIn('Teléfono más largo', content)
        self.assertNotIn('Otro teléfono', content)

        content = visible_text(self.client.post('/consultas', data={
            'document': '00123456', 'phone': '300-111-2233', 'full_name': 'carlos  perez',
        }))
        self.assertIn('Coinciden los tres filtros', content)
        for excluded in ('Otro teléfono', 'Otra cédula', 'Otro nombre'):
            self.assertNotIn(excluded, content)

        content = visible_text(self.client.post('/consultas', data={
            'phone': '+573001112233', 'full_name': 'cliente sin cedula',
        }))
        self.assertIn('Otro formato del mismo número', content)
        self.assertNotIn('Coinciden los tres filtros', content)
        self.assertEqual(self.db.tables['users'][0]['saldo'], 6800)

    def test_invalid_consultation_filters_show_an_alert_without_charging(self):
        scenarios = (
            ({'full_name': 'Carlos'}, 'Por seguridad y exactitud, se debe ingresar mínimo la cédula.'),
            ({'term': 'Carlos'}, 'Por seguridad y exactitud, se debe ingresar mínimo la cédula.'),
            ({'document': '123%', 'full_name': 'Carlos'}, 'Ingresa la cédula completa, usando solo números.'),
            ({'phone': '+ -'}, 'Ingresa un número de teléfono válido.'),
        )
        for fields, message in scenarios:
            with self.subTest(fields=fields):
                response = self.client.post('/consultas', data=fields)
                self.assertIn(message, visible_text(response))
                self.assertIn(b'id="queryFilterAlert" role="alert" tabindex="-1">', response.data)
        self.assertEqual(self.db.tables['users'][0]['saldo'], 8000)
        self.assertEqual(len(self.db.tables['balance_transactions']), 1)
        self.assertEqual(self.db.tables['query_history'], [])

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
            denied_replay = self.guest.post('/pqrsf', data=data | {'consent': ''})
            self.assertEqual(denied_replay.status_code, 400)
            self.assertIn(b'pqrsf-consent-error', denied_replay.data)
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
            self.assertIn(b'Preparar correo', failed.data)
            manual = self.guest.post('/pqrsf', data=data | {'delivery': 'manual'})
            self.assertIn(b'Correo preparado', manual.data)
            self.assertNotIn(b'Solicitud enviada', manual.data)
            send.return_value = True
            retry = self.guest.post('/pqrsf', data=data, follow_redirects=True)
        self.assertEqual(send.call_args_list[0].args[0], send.call_args_list[1].args[0])
        self.assertIn(b'Solicitud enviada', retry.data)

    def test_pqrsf_prepares_manual_email_when_brevo_is_unconfigured(self):
        with (patch.dict(self.app.config, BREVO_API_KEY='', PQRSF_SENDER_EMAIL=''),
              patch('services.pqrsf.send_pqrsf_email') as send):
            page = self.guest.get('/pqrsf')
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'Preparar correo', page.data)
            self.assertNotIn(b'type="submit" disabled', page.data)
            self.assertIn(b'mailto:dogonpqrsf@gmail.com', page.data)
            self.assertNotIn(b'BREVO_API_KEY', page.data)
            data = dict(token=self.token(page), name='Persona de prueba', email='persona@example.test',
                        category='queja', subject='Duda sobre mi solicitud', consent='yes',
                        description='Quiero confirmar la información de mi solicitud.', to='otro@example.test')
            invalid = self.guest.post('/pqrsf', data=data | {'consent': ''})
            self.assertEqual(invalid.status_code, 400)
            self.assertIn(b'pqrsf-consent-error', invalid.data)
            post = self.guest.post('/pqrsf', data=data)
            self.assertEqual(post.status_code, 200)
            self.assertIn(b'Correo preparado', post.data)
            self.assertNotIn(b'Solicitud enviada', post.data)
            href = re.search(r'href="(mailto:[^"]+)"', post.get_data(as_text=True))[1]
            draft = urlsplit(unescape(href))
            self.assertEqual(draft.path, 'dogonpqrsf@gmail.com')
            query = parse_qs(draft.query)
            self.assertIn(data['subject'], query['subject'][0])
            self.assertIn(data['description'], query['body'][0])
            self.assertIn(data['email'], query['body'][0])
            self.assertNotIn('otro@example.test', query['body'][0])

            full_description = 'Texto largo sobre mi solicitud. ' * 100
            long_draft = self.guest.post('/pqrsf', data=data | {'description': full_description})
            self.assertIn(full_description.strip(), long_draft.get_data(as_text=True))
            self.assertNotIn(b'&amp;body=', long_draft.data)
            self.assertIn(b'Copiar mensaje', long_draft.data)
            send.assert_not_called()
        csp = page.headers['Content-Security-Policy']
        self.assertIn("connect-src 'self'", csp)
        self.assertIn('/bootstrap.min.css.map', csp)
        self.assertIn('/bootstrap.bundle.min.js.map', csp)
        self.assertNotIn('api.brevo.com', csp)

    def test_pqrsf_manual_draft_works_without_a_secret_key_and_validates_input(self):
        for secret in (None, 'dev-secret-change-me'):
            with (
                self.subTest(secret=secret),
                patch.dict(self.app.config, SECRET_KEY=secret, BREVO_API_KEY='fake-key',
                           PQRSF_SENDER_EMAIL='verified@example.test'),
                patch('services.pqrsf.send_pqrsf_email') as send,
            ):
                page = self.guest.get('/pqrsf')
                self.assertEqual(page.status_code, 200)
                self.assertIn(b'Preparar correo', page.data)
                self.assertNotIn(b' disabled', page.data)
                self.assertNotIn('Set-Cookie', page.headers)

                fields = dict(name='Persona de prueba', category='queja', email='e',
                              subject='ee', description='ee', consent='yes')
                invalid = self.guest.post('/pqrsf', data=fields)
                self.assertEqual(invalid.status_code, 400)
                for field in ('email', 'subject', 'description'):
                    self.assertIn(f'pqrsf-{field}-error'.encode(), invalid.data)
                self.assertIn(b'Preparar correo', invalid.data)

                draft = self.guest.post('/pqrsf', data=fields | {
                    'email': 'persona@example.test', 'subject': 'Estado del caso',
                    'description': 'Quiero confirmar el estado de mi solicitud.',
                })
                self.assertEqual(draft.status_code, 200)
                self.assertIn(b'Correo preparado', draft.data)
                self.assertNotIn(b'Solicitud enviada', draft.data)
                self.assertNotIn('Set-Cookie', draft.headers)
                send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
