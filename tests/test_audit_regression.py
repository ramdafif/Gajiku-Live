import ast
import csv
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import mock_open, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["START_INLINE_WORKER"] = "0"
os.environ["EXPORT_CSV_ENABLED"] = "0"
from app import create_app
from app.db import get_db
from app.routes import web
from app.services import email_service
from app.services.security_service import business_today, token_serializer, credential_version
from app.utils.cache import _cache
from app.utils.spreadsheets import SPREADSHEET_MIMETYPES, build_spreadsheet_bytes
from openpyxl import Workbook, load_workbook
from werkzeug.security import generate_password_hash, check_password_hash

PASSWORD = "FixturePassword123"
HASH = generate_password_hash(PASSWORD)
TODAY = business_today().isoformat()
PERIOD = TODAY[:7]
CONFIG = {"TESTING": True, "DB_TYPE": "sqlite", "APP_SECRET": "isolated-fixture-secret-not-for-production",
          "SESSION_COOKIE_SECURE": False, "PUBLIC_BASE_URL": "https://fixture.example",
          "ADMIN_PASSWORD": "", "SUPERADMIN_PASSWORD": "", "SEED_DEMO_DATA": False,
          "ALLOW_DATE_OVERRIDE": False, "ALLOW_DESTRUCTIVE_RESET": False, "ENABLE_TEST_ENDPOINTS": False}

class AuditRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="gajiku-audit-")
        cls.base = Path(cls.directory.name) / "base.db"
        app = create_app({**CONFIG, "DB_PATH": str(cls.base)})
        with app.app_context():
            db = get_db()
            for name in ("Fixture PT One", "Fixture PT Two"):
                db.execute("INSERT INTO clients (name,name_key,allow_projects,created_at,updated_at) VALUES (?,?,1,?,?)", (name,name.lower(),TODAY,TODAY))
            for client_id in (1,2):
                db.execute("INSERT INTO client_projects (client_id,name,name_key,created_at,updated_at) VALUES (?,?,?,?,?)", (client_id,f"Project {client_id}",f"project {client_id}",TODAY,TODAY))
            for admin_id,name,email,company,role,active in [(1,"Fixture Super","super@fixture.test",None,"superadmin",1),(2,"Fixture Admin One","admin@example.com","Fixture PT One","admin",1),(3,"Fixture Admin Two","admin2@fixture.test","Fixture PT Two","admin",1),(4,"Fixture Disabled","disabled@fixture.test","Fixture PT One","admin",0),(5,"Fixture Unassigned","empty@fixture.test",None,"admin",1)]:
                db.execute("INSERT INTO admins (id,name,email,password_hash,company,role,status_aktif,hak_approval,created_at) VALUES (?,?,?,?,?,?,?,1,?)",(admin_id,name,email,HASH,company,role,active,TODAY))
            for employee_id in (1,2,3):
                company = f"Fixture PT {'One' if employee_id != 2 else 'Two'}"
                project = f"Project {1 if employee_id != 2 else 2}"
                email = f"employee{employee_id}@fixture.test"
                db.execute("INSERT INTO pegawai (id,id_pegawai,nama,email,jabatan,gaji,status_aktif,perusahaan,perusahaan_induk,no_rekening,no_telp,siklus_gaji,created_at) VALUES (?,?,?,?,?,6000000,1,?,?,?,'0800','A',?)",(employee_id,f"E{employee_id}",f"Employee Fixture {employee_id}",email,"Fixture",project,company,"1234",TODAY))
                if employee_id != 3:
                    db.execute("INSERT INTO user_accounts (pegawai_id,name,email,password_hash,status_aktif,created_at) VALUES (?,?,?,?,1,?)",(employee_id,f"Employee Fixture {employee_id}",email,HASH,TODAY))
                    db.execute("INSERT INTO users (id,name,email,gaji,created_at) VALUES (?,?,?,6000000,?)",(employee_id,f"Employee Fixture {employee_id}",email,TODAY))
                    for offset,product in ((0,"reg"),(10,"urg")):
                        db.execute("INSERT INTO transactions (id,user_id,tanggal,periode,nominal,admin_fee,status,created_at,product,cancel_until) VALUES (?,?,?,?,10000,15000,'on-proses',?,?,?)",(employee_id+offset,employee_id,TODAY,PERIOD,TODAY+'T09:00:00',product,(datetime.now()+timedelta(seconds=25)).isoformat()))
            db.commit()
    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()
    def setUp(self):
        _cache.clear()
        self.path = Path(self.directory.name) / (self._testMethodName + ".db")
        shutil.copyfile(self.base,self.path)
        self.app = create_app({**CONFIG,"DB_PATH":str(self.path)})
        self.client = self.app.test_client()
    def query(self, sql, params=()):
        with self.app.app_context():
            db = get_db()
            cursor = db.execute(sql,params)
            rows = cursor.fetchall() if cursor.description else []
            db.commit()
            return [dict(row) for row in rows]
    def csrf(self, path="/login", client=None):
        response = (client or self.client).get(path)
        match = re.search(r'name="csrf_token" value="([^"]+)"', response.get_data(as_text=True))
        self.assertIsNotNone(match, (path,response.status_code))
        return match.group(1)
    def login(self, email="admin@example.com", client=None):
        target = client or self.client
        response = target.post("/login",data={"email":email,"password":PASSWORD,"csrf_token":self.csrf(client=target)})
        self.assertEqual(response.status_code,302)
        target.get(response.location)
        return response
    def post(self,path,data=None,client=None):
        target = client or self.client
        with target.session_transaction() as session:
            token = session.get("_csrf_token")
        return target.post(path,data={**(data or {}),"csrf_token":token})
    def test_all_admin_get_pages_and_warm_cache(self):
        self.login()
        for repeat in range(2):
            for path in ("/admin/dashboard","/admin/settings","/admin/pegawai","/admin/riwayat","/admin/export","/admin/pegawai/import/template","/admin/projects","/health","/metrics"):
                response=self.client.get(path)
                self.assertEqual(response.status_code,200,(path,repeat))
        html=self.client.get('/admin/dashboard').get_data(as_text=True)
        self.assertLess(html.index('Permintaan Reg On-Proses'),html.index('Total Pegawai (master)'))
        self.assertLess(html.index('Permintaan Urg On-Proses'),html.index('Total Pegawai (master)'))
        self.assertEqual(self.client.get('/').location,'/admin/dashboard')
    def test_admin_tenant_isolation_all_reads(self):
        self.login()
        for path in ('/admin/dashboard','/admin/riwayat','/admin/export','/admin/pegawai'):
            html=self.client.get(path).get_data(as_text=True)
            self.assertIn('Employee Fixture 1',html,path)
            self.assertNotIn('Employee Fixture 2',html,path)
        self.assertEqual(self.client.get('/superadmin/clients').status_code,403)
    def test_no_company_admin_does_not_crash_or_leak(self):
        self.login('empty@fixture.test')
        for repeat in range(2):
            for path in ('/admin/dashboard','/admin/riwayat','/admin/export','/admin/pegawai'):
                response=self.client.get(path)
                self.assertEqual(response.status_code,200,path)
                self.assertNotIn('Employee Fixture 1',response.get_data(as_text=True),path)
    def test_superadmin_pages_and_cache(self):
        self.login('super@fixture.test')
        for repeat in range(2):
            for path in ('/superadmin/dashboard','/superadmin/settings','/superadmin/admins','/superadmin/clients','/superadmin/clients/1','/superadmin/riwayat','/admin/pegawai','/admin/dashboard','/superadmin/export_range?start='+TODAY+'&end='+TODAY):
                self.assertEqual(self.client.get(path).status_code,200,(path,repeat))
    def test_inactive_admin_login_and_existing_session_revoked(self):
        response=self.client.post('/login',data={'email':'disabled@fixture.test','password':PASSWORD,'csrf_token':self.csrf()})
        self.assertEqual(response.status_code,200)
        with self.client.session_transaction() as session:
            self.assertFalse(session.get('is_admin'))
        self.login()
        self.query('UPDATE admins SET status_aktif=0 WHERE id=2')
        self.assertEqual(self.client.get('/admin/dashboard').location,'/login')
    def test_admin_scope_and_permission_updates_take_effect(self):
        self.login()
        self.query('UPDATE admins SET company=?,hak_approval=0 WHERE id=2',('Fixture PT Two',))
        html=self.client.get('/admin/dashboard').get_data(as_text=True)
        self.assertIn('Employee Fixture 2',html)
        self.assertNotIn('Employee Fixture 1',html)
        self.assertNotIn('>Approve</button>',html)
        self.post('/admin/tx/2/approve')
        self.assertIsNone(self.query('SELECT admin_approved_at FROM transactions WHERE id=2')[0]['admin_approved_at'])
    def test_destructive_and_global_settings_denied(self):
        self.login()
        before=self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total']
        for path in ('/reset','/admin/reset','/admin/reset_all','/superadmin/reset','/superadmin/reset_all'):
            self.assertEqual(self.post(path).status_code,403,path)
        self.post('/admin/products',{'products':'reg'})
        self.assertEqual(self.query("SELECT value FROM app_settings WHERE key='enabled_products'")[0]['value'],'reg,urg')
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total'],before)
        self.assertEqual(self.post('/txn/test').status_code,404)
    def test_csrf_login_and_mutations(self):
        self.assertEqual(self.client.post('/login',data={'email':'admin@example.com','password':PASSWORD}).status_code,400)
        self.assertEqual(self.client.post('/register',data={}).status_code,400)
        self.assertEqual(self.client.post('/forgot',data={}).status_code,400)
        self.login()
        self.assertEqual(self.client.post('/admin/tx/1/approve').status_code,400)
    def test_employee_pages_and_status_idor(self):
        self.login('employee1@fixture.test')
        for path in ('/dashboard','/settings','/tarik-gaji','/riwayat'):
            self.assertEqual(self.client.get(path).status_code,200,path)
        response=self.client.get('/api/tx_status?ids=1,2,11,12')
        self.assertEqual({row['id'] for row in response.json['items']},{1,11})
        self.assertEqual(self.client.get('/api/tx_status?ids='+','.join(str(value) for value in range(101))).status_code,400)
    def test_cancel_deadline_ownership_and_approval(self):
        self.login('employee1@fixture.test')
        self.query('UPDATE transactions SET cancel_until=? WHERE id=1',((datetime.now()-timedelta(seconds=1)).isoformat(),))
        self.post('/tx/1/cancel')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=1')[0]['status'],'on-proses')
        self.query('UPDATE transactions SET cancel_until=?,admin_approved_at=? WHERE id=1',((datetime.now()+timedelta(seconds=30)).isoformat(),TODAY))
        self.post('/tx/1/cancel')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=1')[0]['status'],'on-proses')
        self.post('/tx/2/cancel')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=2')[0]['status'],'on-proses')
        self.query('UPDATE transactions SET admin_approved_at=NULL WHERE id=1')
        self.post('/tx/1/cancel')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=1')[0]['status'],'dibatalkan')
    def test_approval_layers_and_repeated_final(self):
        self.login('super@fixture.test')
        self.post('/superadmin/tx/1/approve')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=1')[0]['status'],'on-proses')
        self.post('/superadmin/logout')
        self.login()
        self.post('/admin/tx/2/approve')
        self.assertIsNone(self.query('SELECT admin_approved_at FROM transactions WHERE id=2')[0]['admin_approved_at'])
        self.post('/admin/tx/1/approve')
        self.assertIsNotNone(self.query('SELECT admin_approved_at FROM transactions WHERE id=1')[0]['admin_approved_at'])
        self.post('/admin/tx/1/reject')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=1')[0]['status'],'on-proses')
        self.post('/admin/logout')
        self.login('super@fixture.test')
        self.post('/superadmin/tx/1/approve')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=1')[0]['status'],'sukses')
        timestamp=self.query('SELECT final_approved_at FROM transactions WHERE id=1')[0]['final_approved_at']
        self.post('/superadmin/tx/1/approve')
        self.post('/superadmin/tx/1/reject')
        self.assertEqual(self.query('SELECT final_approved_at,status FROM transactions WHERE id=1')[0],{'final_approved_at':timestamp,'status':'sukses'})
    def withdrawal_data(self,client=None):
        html=(client or self.client).get('/tarik-gaji').get_data(as_text=True)
        token=re.search(r'name="request_token" value="([^"]+)"',html).group(1)
        return {'request_token':token,'produk':'reg','nominal':'100.000','rekening_tujuan_key':'bank_utama','tanggal':'31'}
    def test_withdrawal_date_amount_and_idempotency(self):
        self.login('employee1@fixture.test')
        data=self.withdrawal_data()
        before=self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total']
        with patch.object(web,'enqueue_email'):
            self.post('/tarik-gaji',data)
            self.post('/tarik-gaji',data)
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total'],before+1)
        self.assertEqual(self.query('SELECT tanggal FROM transactions WHERE request_key IS NOT NULL')[0]['tanggal'],TODAY)
        data=self.withdrawal_data()
        data['nominal']='-100000'
        self.post('/tarik-gaji',data)
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total'],before+1)
    def test_concurrent_withdrawal_limit(self):
        self.query('DELETE FROM transactions')
        clients=[self.app.test_client(),self.app.test_client()]
        requests=[]
        for client in clients:
            self.login('employee1@fixture.test',client)
            data=self.withdrawal_data(client)
            data.update(produk='urg',nominal='3000000')
            requests.append(data)
        barrier=threading.Barrier(2)
        def submit(index):
            barrier.wait()
            return self.post('/tarik-gaji',requests[index],clients[index]).status_code
        with patch.object(web,'enqueue_email'), ThreadPoolExecutor(max_workers=2) as pool:
            statuses=list(pool.map(submit,range(2)))
        self.assertTrue(all(status in (200,302) for status in statuses),statuses)
        self.assertEqual(self.query('SELECT COUNT(*) AS total,SUM(nominal) AS amount FROM transactions')[0],{'total':1,'amount':3000000})
    def test_account_and_master_inactive_blocks_withdrawal(self):
        self.login('employee1@fixture.test')
        data=self.withdrawal_data()
        self.query('UPDATE pegawai SET status_aktif=0 WHERE id=1')
        self.assertEqual(self.post('/tarik-gaji',data).status_code,302)
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions WHERE request_key IS NOT NULL')[0]['total'],0)
    def test_forgot_password_requires_email_proof_and_single_use(self):
        old=self.query('SELECT password_hash FROM user_accounts WHERE pegawai_id=1')[0]['password_hash']
        with patch.object(email_service,'send_email',return_value=True) as send:
            self.client.post('/forgot',data={'email':'employee1@fixture.test','csrf_token':self.csrf('/forgot')})
            body=send.call_args.args[1]
        self.assertEqual(self.query('SELECT password_hash FROM user_accounts WHERE pegawai_id=1')[0]['password_hash'],old)
        url=re.search(r'https://fixture.example(/reset-password/[^\s]+)',body).group(1)
        csrf=self.csrf(url)
        response=self.client.post(url,data={'csrf_token':csrf,'new_password':'NewFixture123','new_password2':'NewFixture123'})
        self.assertEqual(response.status_code,302)
        self.assertTrue(check_password_hash(self.query('SELECT password_hash FROM user_accounts WHERE pegawai_id=1')[0]['password_hash'],'NewFixture123'))
        self.assertEqual(self.client.get(url).location,'/forgot')
    def test_registration_requires_email_verification(self):
        with patch.object(email_service,'send_email',return_value=True) as send:
            response=self.client.post('/register',data={'csrf_token':self.csrf('/register'),'name':'New Fixture','email':'employee3@fixture.test','password':PASSWORD,'password2':PASSWORD})
            self.assertEqual(response.status_code,302)
            body=send.call_args.args[1]
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM user_accounts WHERE pegawai_id=3')[0]['total'],0)
        url=re.search(r'https://fixture.example(/verify-registration/[^\s]+)',body).group(1)
        token=self.csrf(url)
        self.client.post(url,data={'csrf_token':token})
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM user_accounts WHERE pegawai_id=3')[0]['total'],1)
        self.assertEqual(self.client.get(url).location,'/register')
    def test_rate_limit_is_persistent(self):
        csrf=self.csrf()
        for index in range(20):
            self.assertNotEqual(self.client.post('/login',data={'csrf_token':csrf,'email':'unknown@fixture.test','password':'wrong'}).status_code,429)
        self.assertEqual(self.client.post('/login',data={'csrf_token':csrf,'email':'unknown@fixture.test','password':'wrong'}).status_code,429)
    def test_csv_formula_injection(self):
        self.query("UPDATE users SET name='=1+1' WHERE id=1")
        self.login()
        rows=list(csv.reader(io.StringIO(self.client.get('/admin/export').get_data(as_text=True).lstrip('\ufeff'))))
        self.assertTrue(any("'=1+1" in row for row in rows))

    def export_rows(self, response, file_format):
        self.assertEqual(response.status_code, 200)
        if file_format == 'csv':
            return list(csv.DictReader(io.StringIO(response.data.decode('utf-8-sig'))))
        workbook = load_workbook(io.BytesIO(response.data))
        rows = list(workbook.active.values)
        workbook.close()
        return [dict(zip(rows[0], row)) for row in rows[1:]]

    def test_export_forms_prefer_excel(self):
        for email, paths in (
            ('admin@example.com', ('/admin/dashboard', '/admin/riwayat')),
            ('super@fixture.test', ('/superadmin/dashboard', '/superadmin/riwayat')),
        ):
            self.login(email)
            for path in paths:
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn('name="format"', html)
                self.assertIn('<option value="xlsx" selected>', html)
                self.assertIn('<option value="csv">', html)

    def test_admin_excel_export_layout_types_and_tenant_isolation(self):
        self.query("UPDATE users SET name='=1+1' WHERE id=1")
        self.query("UPDATE pegawai SET id_pegawai='0000123' WHERE id=1")
        self.query("UPDATE transactions SET rekening_tujuan=?, keterangan=? WHERE user_id=1",
                   ('000012345678901234567', 'Keterangan transaksi panjang ' * 12))
        self.login()
        response = self.client.get('/admin/export?format=xlsx&periode=all')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, SPREADSHEET_MIMETYPES['xlsx'])
        self.assertIn('.xlsx', response.headers['Content-Disposition'])
        workbook = load_workbook(io.BytesIO(response.data))
        sheet = workbook.active
        self.assertEqual(sheet.freeze_panes, 'A2')
        self.assertFalse(sheet.sheet_view.showGridLines)
        self.assertIsNone(sheet.auto_filter.ref)
        self.assertEqual(sheet.tables['TransaksiExport'].ref, 'A1:R3')
        self.assertEqual(sheet.tables['TransaksiExport'].autoFilter.ref, 'A1:R3')
        self.assertTrue(sheet['A1'].font.bold)
        columns = {cell.value: cell.column for cell in sheet[1]}
        rows = list(sheet.values)[1:]
        self.assertEqual({row[0] for row in rows}, {1, 11})
        self.assertEqual(sum(row[columns['Nominal'] - 1] for row in rows), 20000)
        for row_index in range(2, sheet.max_row + 1):
            employee = sheet.cell(row_index, columns['Pegawai'])
            account = sheet.cell(row_index, columns['No_Rek Bank'])
            self.assertEqual(employee.value, '=1+1')
            self.assertEqual(employee.data_type, 's')
            self.assertEqual(account.value, '000012345678901234567')
            self.assertEqual(account.number_format, '@')
            self.assertEqual(sheet.cell(row_index, columns['ID Pegawai']).value, '0000123')
            self.assertIsInstance(sheet.cell(row_index, columns['Tanggal']).value, datetime)
            self.assertIsInstance(sheet.cell(row_index, columns['Dibuat']).value, datetime)
            self.assertEqual(sheet.cell(row_index, columns['Nominal']).data_type, 'n')
            self.assertIn('Rp', sheet.cell(row_index, columns['Nominal']).number_format)
            self.assertTrue(sheet.cell(row_index, columns['Keterangan']).alignment.wrap_text)
            self.assertGreater(sheet.row_dimensions[row_index].height, 22)
        self.assertGreaterEqual(sheet.column_dimensions['K'].width, 23)
        self.assertLessEqual(sheet.column_dimensions['Q'].width, 60)
        self.assertFalse(any(cell.data_type == 'f' for row in sheet for cell in row))
        workbook.close()

    def test_superadmin_exports_do_not_duplicate_transactions(self):
        self.query("UPDATE clients SET cutoff_mingguan_aktif=1, cutoff_hari=2 WHERE name=?",
                   ('Fixture PT One',))
        self.query("UPDATE transactions SET product='reg' WHERE id=11")
        self.login('super@fixture.test')
        for file_format in ('csv', 'xlsx'):
            for cycle, expected in (('all', {1, 2, 11, 12}), ('A', {2, 12}), ('W2', {1, 11})):
                with self.subTest(file_format=file_format, cycle=cycle):
                    response = self.client.get('/superadmin/export_range', query_string={
                        'start': TODAY, 'end': TODAY, 'format': file_format, 'siklus': cycle,
                    })
                    rows = self.export_rows(response, file_format)
                    self.assertEqual(len(rows), len(expected))
                    self.assertEqual({int(row['ID']) for row in rows}, expected)
                    self.assertEqual(sum(int(row['Nominal']) for row in rows), 10000 * len(expected))

    def test_admin_excel_export_filters_product_and_status(self):
        self.query("UPDATE transactions SET status='sukses' WHERE product='urg'")
        self.login()
        for product, expected in (('urg', {11}), ('reg', set())):
            response = self.client.get('/admin/export', query_string={
                'format': 'xlsx', 'periode': 'all', 'product': product, 'status': 'sukses',
            })
            rows = self.export_rows(response, 'xlsx')
            self.assertEqual({row['ID'] for row in rows}, expected)

    def test_superadmin_export_company_filter_uses_parent(self):
        self.login('super@fixture.test')
        for file_format in ('csv', 'xlsx'):
            for company, expected in (('  fixture pt ONE  ', {1, 11}), ('Fixture PT Two', {2, 12}),
                                      ('Unknown PT', set())):
                response = self.client.get('/superadmin/export_range', query_string={
                    'start': TODAY, 'end': TODAY, 'format': file_format, 'company': company,
                })
                rows = self.export_rows(response, file_format)
                self.assertEqual({int(row['ID']) for row in rows}, expected)
                self.assertEqual(len(rows), len(expected))

    def test_weekly_cutoff_counts_each_employee_once(self):
        self.query("UPDATE clients SET cutoff_mingguan_aktif=1, cutoff_hari=2 WHERE name=?",
                   ('Fixture PT One',))
        with self.app.app_context():
            self.assertEqual(web.get_weekly_cutoff_counts(get_db()), {2: 2})
        self.query('UPDATE admins SET cutoff_hari=6 WHERE id=4')
        self.query('UPDATE clients SET cutoff_hari=4 WHERE id=1')
        with self.app.app_context():
            self.assertEqual(web.get_weekly_cutoff_counts(get_db()), {4: 2})
            self.assertEqual(web.get_weekly_cutoff_config('Fixture PT One')['cutoff_hari'], 4)
            self.assertEqual(web.get_weekly_cutoff_counts(
                get_db(), 'p.perusahaan_induk=?', ['Fixture PT Two']), {})
        self.login('super@fixture.test')
        for cycle, expected in (('W2', set()), ('W4', {1, 11})):
            response = self.client.get('/superadmin/export_range', query_string={
                'start': TODAY, 'end': TODAY, 'format': 'xlsx', 'siklus': cycle,
            })
            self.assertEqual({row['ID'] for row in self.export_rows(response, 'xlsx')}, expected)

    def test_unassigned_admin_excel_export_is_empty(self):
        self.login('empty@fixture.test')
        response = self.client.get('/admin/export?format=xlsx&periode=all')
        self.assertEqual(self.export_rows(response, 'xlsx'), [])
        workbook = load_workbook(io.BytesIO(response.data))
        self.assertEqual(workbook.active.max_row, 1)
        self.assertEqual(workbook.active.auto_filter.ref, 'A1:R1')
        self.assertEqual(len(workbook.active.tables), 0)
        workbook.close()

    def test_excel_text_cannot_become_formulas(self):
        payloads = ['=1+1', '+123', '-123', '@SUM(A1)', '\t=1+1', 'Nama\x00Aman']
        data = build_spreadsheet_bytes(['Pegawai', 'No_Rek Bank', 'Nominal'],
                                       ([payload, '001234567890123456789', 0] for payload in payloads))
        workbook = load_workbook(io.BytesIO(data))
        for row, payload in zip(workbook.active.iter_rows(min_row=2), payloads):
            self.assertEqual(row[0].value, payload.replace('\x00', ''))
            self.assertEqual(row[0].data_type, 's')
            self.assertEqual(row[1].value, '001234567890123456789')
            self.assertEqual(row[1].data_type, 's')
            self.assertEqual(row[2].value, 0)
            self.assertEqual(row[2].data_type, 'n')
        workbook.close()

    def test_automatic_export_sends_formatted_excel_once(self):
        from app.tasks import export_scheduler
        file_writer = mock_open()
        with patch.object(export_scheduler, 'open', file_writer, create=True), \
             patch.object(export_scheduler.os, 'makedirs'), \
             patch.object(export_scheduler, 'send_email', return_value=True) as send:
            export_scheduler._run_export_job(self.app)
            export_scheduler._run_export_job(self.app)
        self.assertEqual(send.call_count, 1)
        attachment = send.call_args.kwargs['attachments'][0]
        self.assertTrue(attachment['filename'].endswith('.xlsx'))
        self.assertEqual(attachment['mimetype'], SPREADSHEET_MIMETYPES['xlsx'])
        self.assertEqual(file_writer().write.call_args.args[0], attachment['content'])
        workbook = load_workbook(io.BytesIO(attachment['content']))
        sheet = workbook.active
        self.assertEqual(sheet.freeze_panes, 'A2')
        self.assertEqual({row[0] for row in list(sheet.values)[1:]}, {1, 2, 11, 12})
        self.assertEqual(sheet.max_row, 5)
        columns = {cell.value: cell.column for cell in sheet[1]}
        self.assertEqual(sheet.cell(2, columns['Nominal']).data_type, 'n')
        for row in list(sheet.values)[1:]:
            company = 'Fixture PT One' if row[0] in (1, 11) else 'Fixture PT Two'
            project = 'Project 1' if row[0] in (1, 11) else 'Project 2'
            self.assertEqual(row[columns['Perusahaan'] - 1], company)
            self.assertEqual(row[columns['Projects'] - 1], project)
        workbook.close()
        self.assertEqual(len(self.query('SELECT value FROM app_settings WHERE key=?',
                                        (export_scheduler.LAST_RUN_KEY,))), 1)

    def test_automatic_excel_export_retries_failed_email(self):
        from app.tasks import export_scheduler
        with patch.object(export_scheduler, 'open', mock_open(), create=True), \
             patch.object(export_scheduler.os, 'makedirs'), \
             patch.object(export_scheduler, 'send_email', side_effect=[False, True]) as send:
            export_scheduler._run_export_job(self.app)
            self.assertEqual(self.query('SELECT value FROM app_settings WHERE key=?',
                                         (export_scheduler.LAST_RUN_KEY,)), [])
            export_scheduler._run_export_job(self.app)
            export_scheduler._run_export_job(self.app)
        self.assertEqual(send.call_count, 2)
    def test_employee_financial_history_cannot_be_deleted(self):
        self.login()
        self.post('/admin/pegawai/1/delete')
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM pegawai WHERE id=1')[0]['total'],1)
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions WHERE user_id=1')[0]['total'],2)
    def test_settings_password_change_revokes_other_sessions(self):
        second=self.app.test_client()
        self.login(client=second)
        self.login()
        self.csrf('/admin/settings')
        self.post('/admin/settings',{'old_password':PASSWORD,'new_password':'ChangedFixture123','new_password2':'ChangedFixture123'})
        self.assertEqual(self.client.get('/admin/dashboard').status_code,200)
        self.assertEqual(second.get('/admin/dashboard').location,'/login')
    def test_env_super_settings_does_not_edit_first_admin(self):
        self.app.config.update(SUPERADMIN_USERNAME='envsuper@fixture.test',SUPERADMIN_PASSWORD=PASSWORD)
        self.login('envsuper@fixture.test')
        old=self.query('SELECT password_hash FROM admins WHERE id=1')[0]['password_hash']
        self.assertIn('Akun Superadmin ENV',self.client.get('/superadmin/settings').get_data(as_text=True))
        self.post('/superadmin/settings',{'old_password':PASSWORD,'new_password':'OtherFixture123','new_password2':'OtherFixture123'})
        self.assertEqual(self.query('SELECT password_hash FROM admins WHERE id=1')[0]['password_hash'],old)
    def test_ppn_products_and_admin_status_create(self):
        self.login('super@fixture.test')
        self.post('/superadmin/system-settings',{'section':'ppn','ppn_enabled':'0','settings_version':'1'})
        self.assertEqual(self.query("SELECT value FROM app_settings WHERE key='ppn_enabled'")[0]['value'],'0')
        self.post('/superadmin/admins/add',{'nama':'New Admin','email':'newadmin@fixture.test','password':PASSWORD,'perusahaan':'Fixture PT One','status':'0','cutoff_hari':'2','produk_reg_aktif':'1'})
        self.assertEqual(self.query("SELECT status_aktif FROM admins WHERE email='newadmin@fixture.test'")[0]['status_aktif'],0)
    def test_clients_projects_scope_and_used_project_protection(self):
        self.login()
        self.post('/admin/projects/2/delete')
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM client_projects WHERE id=2')[0]['total'],1)
        self.post('/admin/projects/1/delete')
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM client_projects WHERE id=1')[0]['total'],1)
        self.post('/admin/projects/add',{'name':'Fleminh'})
        self.assertEqual(self.query("SELECT name FROM client_projects WHERE client_id=1 AND name_key='fleming'")[0]['name'],'Fleming')
    def test_avatar_validation_and_internal_redirect(self):
        self.login()
        response=self.post('/avatar/upload',{'avatar':(io.BytesIO(b'not-an-image'),'payload.png')})
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.query('SELECT avatar_path FROM admins WHERE id=2')[0]['avatar_path'],'')
    def test_template_excel_and_import(self):
        self.login()
        response=self.client.get('/admin/pegawai/import/template')
        workbook=load_workbook(io.BytesIO(response.data))
        self.assertEqual(workbook.active.max_column,15)
        workbook.close()
        workbook=Workbook()
        workbook.active.append(['ID','Nama','Email','Jabatan','Project','Rek','Rek2','EW','Telp','Gaji','Status','Siklus','Fee','Perusahaan'])
        workbook.active.append(['NEW1','Imported Fixture','new@fixture.test','Staff','Project 1','1234','','','0800',4000000,'Aktif','A',15000,'Fixture PT One'])
        output=io.BytesIO()
        workbook.save(output)
        output.seek(0)
        self.post('/admin/pegawai/import',{'file':(output,'fixture.xlsx')})
        self.assertEqual(self.query("SELECT perusahaan_induk FROM pegawai WHERE id_pegawai='NEW1'")[0]['perusahaan_induk'],'Fixture PT One')
    def test_windu_cannot_bypass_admin_layer(self):
        self.query("UPDATE pegawai SET perusahaan_induk='Windu Karya' WHERE id=1")
        self.query("UPDATE admins SET company='Windu Karya',hak_approval=0 WHERE id=2")
        self.login('super@fixture.test')
        self.post('/superadmin/tx/1/approve')
        self.assertEqual(self.query('SELECT status FROM transactions WHERE id=1')[0]['status'],'on-proses')
    def test_cross_company_employee_edit_denied(self):
        self.login()
        self.post('/admin/pegawai/2/update',{'id_pegawai':'E2','nama':'Changed','email':'employee2@fixture.test','gaji':'1','status':'1','perusahaan_induk':'Fixture PT One','perusahaan':'Project 1'})
        self.assertEqual(self.query('SELECT gaji FROM pegawai WHERE id=2')[0]['gaji'],6000000)
    def test_legacy_blanks_preserved_on_edit(self):
        self.query("UPDATE pegawai SET perusahaan_induk='',perusahaan='' WHERE id=3")
        self.login('super@fixture.test')
        self.post('/admin/pegawai/3/update',{'id_pegawai':'E3','nama':'Updated Fixture','email':'employee3@fixture.test','gaji':'5000000','status':'1','siklus_gaji':'A','perusahaan_induk':'','perusahaan':''})
        row=self.query('SELECT nama,perusahaan_induk,perusahaan FROM pegawai WHERE id=3')[0]
        self.assertEqual(row,{'nama':'Updated Fixture','perusahaan_induk':'','perusahaan':''})
    def test_client_mou_and_disallow_validation(self):
        self.login('super@fixture.test')
        self.post('/superadmin/clients',{'name':'Invalid MoU','mou_start':'2026-12-31','mou_end':'2026-01-01'})
        self.assertEqual(self.query("SELECT COUNT(*) AS total FROM clients WHERE name='Invalid MoU'")[0]['total'],0)
        self.post('/superadmin/clients/1',{'name':'Fixture PT One','allow_projects':'0'})
        self.assertEqual(self.query('SELECT allow_projects FROM clients WHERE id=1')[0]['allow_projects'],1)
    def test_company_regular_limit_create_and_form(self):
        self.login('super@fixture.test')
        html = self.client.get('/superadmin/clients').get_data(as_text=True)
        self.assertRegex(html, r'name="reg_withdrawal_max"[^>]*value="1000000"')
        for name, limit in (('Default Limit PT', None), ('Lower Limit PT', '500000'),
                            ('Higher Limit PT', '2000000'), ('Minimum Limit PT', '1'),
                            ('Maximum Limit PT', '2147483647')):
            with self.subTest(name=name):
                data = {'name': name}
                if limit is not None:
                    data['reg_withdrawal_max'] = limit
                response = self.post('/superadmin/clients', data)
                self.assertEqual(response.status_code, 302)
                saved = self.query('SELECT reg_withdrawal_max FROM clients WHERE name=?', (name,))[0]
                self.assertEqual(saved['reg_withdrawal_max'], int(limit or '1000000'))
                html = self.client.get(response.location).get_data(as_text=True)
                self.assertIn('Maksimal penarikan reguler per transaksi', html)
                self.assertRegex(html, rf'name="reg_withdrawal_max"[^>]*value="{limit or "1000000"}"')

    def test_company_regular_limit_update_preserve_and_reset(self):
        self.login('super@fixture.test')
        transactions = self.query('SELECT * FROM transactions ORDER BY id')
        self.assertEqual(self.post('/superadmin/clients/1', {'section': 'reg_limit', 'policy_version': '1',
                                                           'reg_withdrawal_max': '2000000'}).status_code, 302)
        self.assertEqual(self.query('SELECT reg_withdrawal_max FROM clients ORDER BY id'),
                         [{'reg_withdrawal_max': 2000000}, {'reg_withdrawal_max': 1000000}])
        self.post('/superadmin/clients/1', {'name': 'Fixture PT One', 'allow_projects': '1', 'policy_version': '2'})
        self.assertEqual(self.query('SELECT reg_withdrawal_max FROM clients WHERE id=1')[0]['reg_withdrawal_max'], 2000000)
        self.post('/superadmin/clients/1', {'section': 'reg_limit', 'policy_version': '3', 'reg_withdrawal_max': '1000000'})
        self.assertEqual(self.query('SELECT reg_withdrawal_max FROM clients WHERE id=1')[0]['reg_withdrawal_max'], 1000000)
        self.assertEqual(self.query('SELECT * FROM transactions ORDER BY id'), transactions)

    def test_company_regular_limit_invalid_input_rejected(self):
        self.login('super@fixture.test')
        self.query('UPDATE clients SET reg_withdrawal_max=2000000 WHERE id=1')
        for raw in ('', '0', '-1', '1.5', '1000000.0', '1.000.000', '1,000,000',
                    'abc', '1e6', '2147483648', '9' * 100, '\u0661'):
            with self.subTest(raw=raw):
                self.post('/superadmin/clients/1', {'name': 'Fixture PT One', 'allow_projects': '1',
                                                  'reg_withdrawal_max': raw, 'section': 'reg_limit', 'policy_version': '1'})
                self.assertEqual(self.query('SELECT reg_withdrawal_max FROM clients WHERE id=1')[0]['reg_withdrawal_max'], 2000000)
                self.post('/superadmin/clients', {'name': 'Invalid Limit PT', 'reg_withdrawal_max': raw})
                self.assertEqual(self.query("SELECT COUNT(*) AS total FROM clients WHERE name='Invalid Limit PT'")[0]['total'], 0)

    def test_company_regular_limit_permissions_and_csrf(self):
        for email, status in (('admin@example.com', 403), ('employee1@fixture.test', 302)):
            client = self.app.test_client()
            self.login(email, client)
            for path in ('/superadmin/clients', '/superadmin/clients/1'):
                with self.subTest(email=email, path=path):
                    response = self.post(path, {'name': 'Fixture PT One', 'reg_withdrawal_max': '500000'}, client)
                    self.assertEqual(response.status_code, status)
        self.login('super@fixture.test')
        self.assertEqual(self.client.post('/superadmin/clients/1', data={
            'name': 'Fixture PT One', 'reg_withdrawal_max': '500000'}).status_code, 400)
        self.assertEqual(self.query('SELECT reg_withdrawal_max FROM clients ORDER BY id'),
                         [{'reg_withdrawal_max': 1000000}, {'reg_withdrawal_max': 1000000}])

    def prepare_company_limit_withdrawal(self, limit=None):
        at_date = datetime.fromisoformat(TODAY).date().replace(day=25)
        self.enterContext(patch.object(web, 'current_sim_date', return_value=at_date))
        self.enterContext(patch.object(web, 'enqueue_email'))
        self.query('DELETE FROM transactions')
        if limit is not None:
            self.query('UPDATE clients SET reg_withdrawal_max=? WHERE id=1', (limit,))
        self.login('employee1@fixture.test')

    def company_withdrawal_config(self, response=None):
        response = response or self.client.get('/tarik-gaji')
        self.assertEqual(response.status_code, 200)
        config = re.search(r'<script[^>]*id="withdrawal-config"[^>]*>(.*?)</script>',
                           response.get_data(as_text=True)).group(1)
        return json.loads(config)

    def test_withdrawal_regular_limit_company_scope_and_fallback(self):
        self.prepare_company_limit_withdrawal(2000000)
        self.assertEqual(self.company_withdrawal_config()['regMax'], 2000000)
        self.query("UPDATE pegawai SET perusahaan='Fixture PT Two', perusahaan_induk='  FIXTURE PT ONE  ' WHERE id=1")
        self.assertEqual(self.company_withdrawal_config()['regMax'], 2000000)
        with self.client.session_transaction() as session:
            session['company'] = 'Fixture PT One'
        for company in ('Fixture PT Two', '', 'Unregistered PT'):
            with self.subTest(company=company):
                self.query('UPDATE pegawai SET perusahaan_induk=? WHERE id=1', (company,))
                self.assertEqual(self.company_withdrawal_config()['regMax'], 1000000)
        other = self.app.test_client()
        self.login('employee2@fixture.test', other)
        self.assertEqual(self.company_withdrawal_config(other.get('/tarik-gaji'))['regMax'], 1000000)
        self.query("UPDATE pegawai SET perusahaan_induk='Fixture PT One' WHERE id=2")
        self.assertEqual(self.company_withdrawal_config(other.get('/tarik-gaji'))['regMax'], 2000000)

    def test_withdrawal_regular_limit_boundaries_and_server_validation(self):
        self.prepare_company_limit_withdrawal()
        for limit in (1000000, 500000, 2000000):
            with self.subTest(limit=limit):
                self.query('DELETE FROM transactions')
                self.query('UPDATE clients SET reg_withdrawal_max=? WHERE id=1', (limit,))
                data = self.withdrawal_data()
                data.update(nominal=str(limit + 1), reg_withdrawal_max='999999999',
                            perusahaan_induk='Fixture PT Two')
                response = self.post('/tarik-gaji', data)
                self.assertEqual(self.company_withdrawal_config(response)['regMax'], limit)
                self.assertIn('Nominal REG maksimal', response.get_data(as_text=True))
                self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total'], 0)
                data['nominal'] = str(limit)
                self.assertEqual(self.post('/tarik-gaji', data).status_code, 302)
                self.assertEqual(self.query('SELECT nominal,product FROM transactions'),
                                 [{'nominal': limit, 'product': 'reg'}])

    def test_withdrawal_regular_limit_still_enforces_available_balance(self):
        self.prepare_company_limit_withdrawal(3000000)
        config = self.company_withdrawal_config()
        self.assertEqual(config['saldo'], 2500000)
        html = self.client.get('/tarik-gaji').get_data(as_text=True)
        label = re.search(r'data-limit-label>(.*?)</strong>', html).group(1)
        self.assertEqual(label, web.rupiah_format(config['saldo']))
        data = self.withdrawal_data()
        data['nominal'] = str(config['saldo'] + 1)
        response = self.post('/tarik-gaji', data)
        self.assertIn('Permintaan melebihi limit plafon harian', response.get_data(as_text=True))
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total'], 0)
        data['nominal'] = str(config['saldo'])
        self.assertEqual(self.post('/tarik-gaji', data).status_code, 302)
        self.assertEqual(self.query('SELECT nominal FROM transactions')[0]['nominal'], config['saldo'])

    def test_withdrawal_regular_limit_refreshes_on_stale_form(self):
        self.prepare_company_limit_withdrawal(2000000)
        data = self.withdrawal_data()
        superadmin = self.app.test_client()
        self.login('super@fixture.test', superadmin)
        company_data = {'section': 'reg_limit', 'policy_version': '1', 'reg_withdrawal_max': '500000'}
        self.post('/superadmin/clients/1', company_data, superadmin)
        data['nominal'] = '1000000'
        response = self.post('/tarik-gaji', data)
        self.assertEqual(self.company_withdrawal_config(response)['regMax'], 500000)
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions')[0]['total'], 0)
        data = self.withdrawal_data()
        company_data['reg_withdrawal_max'] = '2000000'
        company_data['policy_version'] = '2'
        self.post('/superadmin/clients/1', company_data, superadmin)
        data['nominal'] = '1500000'
        self.assertEqual(self.post('/tarik-gaji', data).status_code, 302)
        self.assertEqual(self.query('SELECT nominal FROM transactions')[0]['nominal'], 1500000)

    def test_withdrawal_urgent_ignores_company_regular_limit(self):
        self.prepare_company_limit_withdrawal(500000)
        self.enterContext(patch.object(web, 'get_ppn_enabled', return_value=False))
        data = self.withdrawal_data()
        data.update(produk='urg', nominal='1500000')
        self.assertEqual(self.post('/tarik-gaji', data).status_code, 302)
        self.assertEqual(self.query('SELECT nominal,product,admin_fee FROM transactions'),
                         [{'nominal': 1500000, 'product': 'urg', 'admin_fee': 225000}])

    def test_withdrawal_precise_fee(self):
        self.prepare_company_limit_withdrawal()
        self.query("UPDATE pegawai SET admin_fee_flat=17000 WHERE id=1")
        for day, product, nominal, salary, expected in [
            (3, 'urg', 300000, 6000000, 51000),
            (3, 'urg', 1700000, 6000000, 289000),
            (3, 'reg', 300000, 6000000, 17000),
            (30, 'urg', 3000000, 6000000, 510000),
            (3, 'urg', 1900000, 3800000, 510000),
            (3, 'urg', 63334, 3800000, 34000),
        ]:
            with self.subTest(day=day, product=product, nominal=nominal), \
                    patch.object(web, 'current_sim_date', return_value=datetime(2026, 12, day).date()), \
                    patch.object(web, 'get_ppn_enabled', return_value=False):
                self.query("DELETE FROM transactions")
                self.query("UPDATE users SET gaji=? WHERE id=1", (salary,))
                self.query("UPDATE pegawai SET gaji=? WHERE id=1", (salary,))
                self.assertEqual(self.company_withdrawal_config()['periodDays'], 30)
                data = self.withdrawal_data()
                data.update(produk=product, nominal=str(nominal), tanggal=str(day))
                self.assertEqual(self.post('/tarik-gaji', data).status_code, 302)
                self.assertEqual(self.query("SELECT admin_fee FROM transactions"), [{'admin_fee': expected}])

    def test_withdrawal_weekly_precise_fee_and_ppn(self):
        self.prepare_company_limit_withdrawal()
        self.query("UPDATE clients SET cutoff_mingguan_aktif=1 WHERE id=1")
        self.query("UPDATE pegawai SET admin_fee_flat=17000 WHERE id=1")
        self.enterContext(patch.object(web, 'get_ppn_enabled', return_value=True))
        self.assertEqual(self.company_withdrawal_config()['periodDays'], 7)
        data = self.withdrawal_data()
        data.update(produk='urg', nominal='750000')
        self.assertEqual(self.post('/tarik-gaji', data).status_code, 302)
        self.assertEqual(self.query("SELECT admin_fee FROM transactions"), [{'admin_fee': 132090}])

    def test_withdrawal_cycle_b_historical_balance(self):
        self.prepare_company_limit_withdrawal()
        self.query("UPDATE pegawai SET siklus_gaji='B',admin_fee_flat=17000 WHERE id=1")
        for day, amount, fee in [('2026-11-21', 2000000, 255000), ('2026-12-15', 1000000, 17000)]:
            self.query("INSERT INTO transactions(user_id,tanggal,periode,nominal,admin_fee,status,created_at,product) "
                       "VALUES(1,?,'2026-11',?,?,'sukses',?,'urg')", (day, amount, fee, day))
        for day, remaining in [(15, 0), (16, 3000000), (17, 3000000)]:
            with patch.object(web, 'current_sim_date', return_value=datetime(2026, 12, day).date()):
                self.assertEqual(self.company_withdrawal_config()['sisaPlafon'], remaining)

    def test_inactive_admin_env_cannot_bypass(self):
        self.app.config.update(ADMIN_EMAIL='disabled@fixture.test',ADMIN_PASSWORD=PASSWORD)
        response=self.client.post('/login',data={'csrf_token':self.csrf(),'email':'disabled@fixture.test','password':PASSWORD})
        self.assertEqual(response.status_code,200)
        with self.client.session_transaction() as session:
            self.assertFalse(session.get('is_admin'))
    def test_valid_avatar_is_reencoded_to_temporary_directory(self):
        from PIL import Image
        self.app.static_folder=str(Path(self.directory.name)/'static')
        self.login()
        image=io.BytesIO()
        Image.new('RGB',(12,12),'red').save(image,format='PNG')
        image.seek(0)
        self.post('/avatar/upload',{'avatar':(image,'avatar.png')})
        path=self.query('SELECT avatar_path FROM admins WHERE id=2')[0]['avatar_path']
        self.assertTrue((Path(self.app.static_folder)/path).exists())
        self.assertIn(path,self.client.get('/admin/dashboard').get_data(as_text=True))
    def test_approved_transaction_cannot_be_cancelled_in_polling(self):
        self.login('employee1@fixture.test')
        self.query('UPDATE transactions SET admin_approved_at=? WHERE id=1',(TODAY,))
        item=self.client.get('/api/tx_status?ids=1').json['items'][0]
        self.assertFalse(item['can_cancel'])
        self.assertEqual(item['remaining'],0)
    def test_superadmin_password_does_not_accept_env_admin_password(self):
        self.app.config['ADMIN_PASSWORD']='WrongEnvPassword'
        self.login('super@fixture.test')
        self.post('/superadmin/settings',{'old_password':'WrongEnvPassword','new_password':'ShouldNotChange123','new_password2':'ShouldNotChange123'})
        self.assertTrue(check_password_hash(self.query('SELECT password_hash FROM admins WHERE id=1')[0]['password_hash'],PASSWORD))
    def test_login_sql_injection_is_not_authentication(self):
        response=self.client.post('/login',data={'csrf_token':self.csrf(),'email':"' OR 1=1 --",'password':'invalid'})
        self.assertEqual(response.status_code,200)
        with self.client.session_transaction() as session:
            self.assertFalse(session.get('is_admin'))
    def test_duplicate_employee_returns_conflict_not_internal_error(self):
        from app.db import get_db
        @self.app.post('/fixture-duplicate')
        def duplicate():
            get_db().execute('INSERT INTO clients (name,name_key,created_at,updated_at) VALUES (?,?,?,?)',('Duplicate','fixture pt one',TODAY,TODAY))
            return 'unexpected'
        self.csrf()
        self.assertEqual(self.post('/fixture-duplicate').status_code,409)
    def test_last_active_superadmin_cannot_be_deleted(self):
        self.login('super@fixture.test')
        self.post('/superadmin/admins/delete/1')
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM admins WHERE id=1')[0]['total'],1)
    def test_last_windu_approver_with_pending_requests_is_protected(self):
        self.query("UPDATE pegawai SET perusahaan_induk='Windu Karya' WHERE id=1")
        self.query("UPDATE admins SET company='Windu Karya' WHERE id=2")
        self.login('super@fixture.test')
        self.post('/superadmin/admins/delete/2')
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM admins WHERE id=2')[0]['total'],1)
    def test_future_legacy_transactions_still_reserve_plafond(self):
        self.query('UPDATE transactions SET tanggal=? WHERE user_id=1',('2099-12-31',))
        with self.app.test_request_context('/dashboard'):
            from datetime import date
            limits=web.compute_limits(6000000,date.fromisoformat(TODAY),1)
        self.assertEqual(limits['total_sukses'],20000)
    def test_legacy_migration_is_disabled_by_default(self):
        import subprocess
        environment={**os.environ,'ALLOW_LEGACY_DB_REPLACE':'0'}
        response=subprocess.run([sys.executable,'-m','app.migrasi_local'],cwd=ROOT,env=environment,capture_output=True,text=True)
        self.assertNotEqual(response.returncode,0)
        self.assertIn('Dinonaktifkan secara default',response.stderr)
    def test_deployment_entrypoint_exists(self):
        import json
        config=json.loads((ROOT/'vercel.json').read_text())
        for build in config['builds']:
            self.assertTrue((ROOT/build['src']).is_file())
        self.assertEqual((ROOT/'requirements_vercel.txt').read_text().strip(),'-r requirements.txt')
    def test_queue_backend_reads_environment_after_import(self):
        from app.tasks import queue
        with patch.dict(os.environ,{'REDIS_URL':'redis://fixture.invalid/0'}):
            self.assertEqual(queue.get_mode(),'rq')
        with patch.dict(os.environ,{'REDIS_URL':''}):
            self.assertEqual(queue.get_mode(),'inline')
    def test_queue_restarts_safely_after_fork(self):
        from app.tasks import queue
        queue._reset_after_fork()
        with patch.dict(os.environ,{'REDIS_URL':''}),patch.object(queue.threading,'Thread') as thread:
            queue.start_worker(self.app)
            queue.start_worker(self.app)
            self.assertEqual(thread.call_count,1)
            queue._reset_after_fork()
            queue.start_worker(self.app)
            self.assertEqual(thread.call_count,2)
        queue._reset_after_fork()
    def test_all_templates_compile_and_static_endpoints_exist(self):
        from jinja2 import nodes
        for path in (ROOT/'templates').rglob('*.html'):
            text=path.read_text(encoding='utf-8')
            template=self.app.jinja_env.parse(text)
            for call in template.find_all(nodes.Call):
                if isinstance(call.node,nodes.Name) and call.node.name=='url_for' and call.args and isinstance(call.args[0],nodes.Const):
                    self.assertIn(call.args[0].value,self.app.view_functions,path.name)
    def test_security_headers_and_secret_guard(self):
        response=self.client.get('/login')
        self.assertEqual(response.headers['X-Content-Type-Options'],'nosniff')
        self.assertIn('no-store',response.headers['Cache-Control'])
        with self.assertRaises(RuntimeError):
            create_app({**CONFIG,'DB_PATH':str(self.path),'APP_SECRET':'dev-secret-change-me'})

    def test_ppn_uses_exact_integer_rounding(self):
        with patch.object(web, 'get_ppn_enabled', return_value=True):
            for amount in (*range(10001), 15000, 50000, 100000, 30_000_000):
                self.assertEqual(web.apply_ppn(amount), amount + (amount * 11 + 99) // 100, amount)
        with patch.object(web, 'get_ppn_enabled', return_value=False):
            self.assertEqual(web.apply_ppn(10000), 10000)

    def test_withdrawal_persists_exact_fee(self):
        self.query('UPDATE pegawai SET admin_fee_flat=10000 WHERE id=1')
        self.login('employee1@fixture.test')
        data = self.withdrawal_data()
        with patch.object(web, 'enqueue_email'):
            self.assertEqual(self.post('/tarik-gaji', data).status_code, 302)
        self.assertEqual(self.query('SELECT admin_fee FROM transactions WHERE request_key IS NOT NULL')[0]['admin_fee'], 11100)

    def test_ppn_lookup_failure_cannot_silently_remove_tax(self):
        self.login('employee1@fixture.test')
        data = self.withdrawal_data()
        original = web.get_ppn_enabled
        calls = []

        def lookup():
            calls.append(True)
            if len(calls) == 1:
                return original()
            raise sqlite3.OperationalError('Simulated settings lookup failure')

        with patch.object(web, 'get_ppn_enabled', side_effect=lookup):
            with self.assertRaises(sqlite3.OperationalError):
                self.post('/tarik-gaji', data)
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM transactions WHERE request_key IS NOT NULL')[0]['total'], 0)

    def test_export_period_follows_jakarta_at_month_boundary(self):
        from datetime import date
        from app.tasks import export_scheduler

        class HostDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 10, 31)

        for today, expected in ((date(2026, 11, 1), (date(2026, 11, 1), date(2026, 12, 1))),
                                (date(2027, 1, 1), (date(2027, 1, 1), date(2027, 2, 1)))):
            with patch.object(export_scheduler, 'date', HostDate), patch.object(export_scheduler, 'business_today', return_value=today):
                self.assertEqual(export_scheduler._current_period_range(), expected)

    def test_token_pages_never_cache_or_forward_token_in_referrer(self):
        for path in ('/verify-registration/invalid', '/reset-password/invalid'):
            response = self.client.get(path)
            self.assertIn('no-store', response.headers['Cache-Control'])
            self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')

    def test_explicit_test_database_overrides_environment(self):
        unused = Path(self.directory.name) / 'must-not-open-from-environment.db'
        with patch.dict(os.environ, {'DB_PATH': str(unused)}):
            app = create_app({**CONFIG, 'DB_PATH': str(self.path)})
            self.assertEqual(app.config['DB_PATH'], str(self.path))
        self.assertFalse(unused.exists())

    def test_stale_password_changes_cannot_overwrite_new_credentials(self):
        cases = (('employee1@fixture.test', '/settings', 'user_accounts', 1),
                 ('admin@example.com', '/admin/settings', 'admins', 2),
                 ('super@fixture.test', '/superadmin/settings', 'admins', 1))
        replacement = generate_password_hash('ChangedByAnotherRequest123')
        for email, path, table, account_id in cases:
            with self.subTest(path=path):
                self.client = self.app.test_client()
                self.login(email)

                def simultaneous_change(password):
                    self.query(f'UPDATE {table} SET password_hash=? WHERE id=?', (replacement, account_id))
                    return generate_password_hash(password)

                with patch.object(web, 'generate_password_hash', side_effect=simultaneous_change):
                    response = self.post(path, {'old_password': PASSWORD, 'new_password': 'StaleRequest123', 'new_password2': 'StaleRequest123'})
                self.assertEqual(response.location, '/login')
                self.assertEqual(self.query(f'SELECT password_hash FROM {table} WHERE id=?', (account_id,))[0]['password_hash'], replacement)
                with self.client.session_transaction() as session:
                    self.assertNotIn('auth_version', session)

    def test_superseded_verification_cannot_create_stale_account(self):
        import hashlib
        with patch.object(email_service, 'send_email', return_value=True) as send:
            self.client.post('/register', data={'csrf_token': self.csrf('/register'), 'name': 'New Fixture',
                'email': 'employee3@fixture.test', 'password': PASSWORD, 'password2': PASSWORD})
        path = re.search(r'https://fixture.example(/verify-registration/[^\s]+)', send.call_args.args[1]).group(1)
        self.csrf(path)

        def supersede(*args, **kwargs):
            self.query('UPDATE pending_registrations SET token_hash=? WHERE email=?',
                       (hashlib.sha256(b'replaced-token').hexdigest(), 'employee3@fixture.test'))
            return None

        with patch.object(web, 'rate_limit', side_effect=supersede):
            response = self.post(path)
        self.assertEqual(response.location, '/register')
        self.assertEqual(self.query('SELECT COUNT(*) AS total FROM user_accounts WHERE pegawai_id=3')[0]['total'], 0)

    def test_excel_entity_payload_is_rejected_without_importing(self):
        import zipfile
        import openpyxl.xml
        self.assertTrue(openpyxl.xml.DEFUSEDXML)
        self.login()
        workbook = Workbook()
        workbook.active.append(['ID', 'Nama', 'Email', 'Jabatan', 'Project', 'Rek', 'Rek2', 'EW', 'Telp', 'Gaji', 'Status', 'Siklus', 'Fee', 'Perusahaan'])
        workbook.active.append(['XML1', 'XML Fixture', 'xml@fixture.test', 'Staff', 'Project 1', '1234', '', '', '0800', 4000000, 'Aktif', 'A', 15000, 'Fixture PT One'])
        original = io.BytesIO()
        workbook.save(original)
        original.seek(0)
        malicious = io.BytesIO()
        with zipfile.ZipFile(original) as source, zipfile.ZipFile(malicious, 'w', zipfile.ZIP_DEFLATED) as target:
            for entry in source.infolist():
                content = source.read(entry.filename)
                if entry.filename == 'xl/workbook.xml':
                    content = b'<!DOCTYPE workbook [<!ENTITY fixture "unsafe">]>\n' + content.replace(b'<workbookPr/>', b'<workbookPr codeName="&fixture;"/>')
                target.writestr(entry, content)
        malicious.seek(0)
        response = self.post('/admin/pegawai/import', {'file': (malicious, 'entities.xlsx')})
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertTrue(any('File tidak bisa dibaca' in message for category, message in session['_flashes']))
        self.assertEqual(self.query("SELECT COUNT(*) AS total FROM pegawai WHERE id_pegawai='XML1'")[0]['total'], 0)

    def test_shared_theme_toggle_for_every_role(self):
        cases = (
            ('super@fixture.test', ('/superadmin/dashboard', '/superadmin/settings', '/superadmin/admins', '/superadmin/clients', '/superadmin/clients/1', '/superadmin/riwayat')),
            ('admin@example.com', ('/admin/dashboard', '/admin/settings', '/admin/pegawai', '/admin/riwayat', '/admin/projects')),
            ('employee1@fixture.test', ('/dashboard', '/settings', '/tarik-gaji', '/riwayat')),
        )
        for email, paths in cases:
            client = self.app.test_client()
            self.login(email, client=client)
            for path in paths:
                with self.subTest(role=email, path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    html = response.get_data(as_text=True)
                    header = re.search(r'<header class="topbar">(.*?)</header>', html, re.S).group(1)
                    self.assertEqual(header.count('data-theme-toggle'), 1)
                    self.assertNotIn('data-dialog="help-dialog"', header)
                    self.assertIn('data-dialog="help-dialog"', html)
                    self.assertIn('id="help-dialog"', html)
                    self.assertIn('id="i-sun"', html)
                    self.assertIn('id="i-moon"', html)
                    self.assertLess(html.index('/static/theme.js'), html.index('rel="stylesheet"'))
                    theme_script = re.search(r'<script[^>]*src="[^"]*/static/theme\.js[^>]*>', html).group(0)
                    self.assertNotRegex(theme_script, r'\b(?:async|defer)\b')

    def test_auth_pages_share_theme_without_new_controls(self):
        for path in ('/login', '/register', '/forgot'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertEqual(html.count('/static/theme.js'), 1)
                self.assertLess(html.index('/static/theme.js'), html.index('rel="stylesheet"'))
                self.assertNotIn('data-theme-toggle', html)
                self.assertIn('name="color-scheme" content="light dark"', html)
                self.assertIn('media="(prefers-color-scheme: dark)"', html)
        for filename in ('theme.js', 'style.css', 'pages.css', 'responsive.css', 'app.js'):
            self.assertEqual(self.client.get('/static/' + filename).status_code, 200, filename)

if __name__ == '__main__':
    unittest.main(verbosity=2)
