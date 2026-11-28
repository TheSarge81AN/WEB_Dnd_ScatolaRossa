import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCENARIO = r"""
import copy
import json
import threading
from urllib.request import Request, urlopen
from unittest.mock import patch
import dnd_web as web

web.AUTH_STORE.configure_admin('tester', 'Password-test-123')
calls = []

def gemini(history, *args, **kwargs):
    calls.append(copy.deepcopy(history))
    if len(calls) < 3:
        return 'La scena prosegue.'
    return '[Eroe | PF: 1/8 | CA: 3 | MO: 15 | PE: 0]'

with patch.object(web.game, 'chiama_gemini', gemini), web.ThreadingHTTPServer(('127.0.0.1', 0), web.WebHandler) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cookie = ''
    def post(path, payload):
        global cookie
        request = Request(f'http://127.0.0.1:{server.server_port}{path}',
                          json.dumps(payload).encode(),
                          {'Content-Type': 'application/json', 'Cookie': cookie})
        with urlopen(request, timeout=5) as response:
            cookie = response.headers.get('Set-Cookie', '').split(';')[0] or cookie
            return json.load(response)
    def hp():
        hero = web.DB.carica_tutti_personaggi()['Eroe']
        return [hero['pf_attuali'], hero['pf_max']]
    try:
        post('/api/login', {'username': 'tester', 'password': 'Password-test-123'})
        post('/api/character', {'nome': 'Eroe', 'classe': '1'})
        hero = web.DB.carica_tutti_personaggi()['Eroe']
        hero['pf_attuali'] = 2
        web.DB.salva_personaggio(hero)
        maximum = hp()[1]
        adventure = post('/api/adventure', {'titolo': 'Test PF', 'party': ['Eroe'],
            'modalita': 'classica', 'regole_aggiuntive': ['riposo_5e']})['adventure']
        def action(text):
            return post('/api/action', {'adventure_id': adventure['id'], 'action': text})
        rest = action('/regola riposo lungo Eroe')
        after_rest = hp()
        action('Osservo la stanza senza compiere azioni rischiose.')
        print('PF_RESULT=' + json.dumps({'max': maximum, 'rest': after_rest,
            'next': hp(), 'has_result': bool(rest.get('rule_result')),
            'blocks': calls[1][-1]['parts'][0]['text'].count('[TIRI REALI - ESITO DETERMINISTICO AUTOREVOLE]'),
            'calls': len(calls)}))
    finally:
        server.shutdown()
        thread.join()
        web.DB.chiudi()
"""


class TestPersistenzaPF(unittest.TestCase):
    def test_riposo_poi_riquadro_discordante(self):
        with tempfile.TemporaryDirectory() as directory:
            env = os.environ.copy()
            env.pop('RENDER', None)
            env.pop('RENDER_SERVICE_ID', None)
            env.update(DND_DATA_DIR=directory, DB_LOCATION='local',
                       GEMINI_API_KEY='fake-for-test', WEB_USERNAME='tester',
                       DnD_USER_PASSWORD='Password-test-123')
            run = subprocess.run([sys.executable, '-B', '-c', SCENARIO],
                                 cwd=Path(__file__).resolve().parent, env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        line = next(x for x in run.stdout.splitlines() if 'PF_RESULT=' in x)
        result = json.loads(line.split('PF_RESULT=', 1)[1])
        expected = [result['max']] * 2
        self.assertTrue(result['has_result'])
        self.assertEqual((result['calls'], result['blocks']), (3, 1))
        self.assertEqual(result['rest'], expected)
        self.assertEqual(result['next'], [1, 8],
                         'Il riquadro del DM deve prevalere nel turno narrativo successivo')
