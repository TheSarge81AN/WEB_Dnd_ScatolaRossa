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
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch
import dnd_web as web

web.AUTH_STORE.configure_admin('tester', 'Password-test-123')
gemini_calls = []
prompts = []
pdf_paths = []
authorize_resurrection = False
def fake_gemini(history, *args, **kwargs):
	gemini_calls.append(copy.deepcopy(history))
	prompts.append(args[1])
	pdf_paths.append(kwargs.get('pdf_path'))
	maximum = web.DB.carica_tutti_personaggi()['Dorian']['pf_max']
	response = f'[Dorian | PF: 0/{maximum} | CA: 3 | Torce: 5 | Razioni: 7 | Frecce: 0 | MO: 15 | PE: 0] La scena prosegue.'
	if authorize_resurrection:
		response = f'[Dorian | PF: 1/{maximum} | CA: 3 | Stato: Cosciente | MO: 15 | PE: 0] La scena prosegue.'
	return response

with patch.object(web.game, 'chiama_gemini', fake_gemini), patch.object(web.game, 'suona'), web.ThreadingHTTPServer(('127.0.0.1', 0), web.WebHandler) as server:
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	cookie = ''
	def post(path, payload):
		global cookie
		request = Request(f'http://127.0.0.1:{server.server_port}{path}', json.dumps(payload).encode(),
						  {'Content-Type': 'application/json', 'Cookie': cookie})
		try:
			with urlopen(request, timeout=5) as response:
				cookie = response.headers.get('Set-Cookie', '').split(';')[0] or cookie
				return json.load(response)
		except HTTPError as error:
			return json.load(error)
	try:
		post('/api/login', {'username': 'tester', 'password': 'Password-test-123'})
		classes = {value['classe'].casefold(): key for key, value in web.game.CLASSI_BASE.items()}
		post('/api/character', {'nome': 'Elara', 'classe': classes['mago'], 'razza': 'Umano'})
		post('/api/character', {'nome': 'Dorian', 'classe': classes['guerriero'], 'razza': 'Umano'})
		adventure = post('/api/adventure', {
			'titolo': 'Test selezione attore', 'party': ['Dorian', 'Elara'],
			'modalita': 'interattiva', 'regole_aggiuntive': []
		})['adventure']
		dorian = web.DB.carica_tutti_personaggi()['Dorian']
		dorian['pf_attuali'] = 0
		dorian['deceduto'] = True
		dorian['avventura_morte'] = adventure['titolo']
		web.DB.salva_personaggio(dorian)
		invalid_decision = web.game.applica_decisioni_resurrezione_dm(
			'[ESITO DM: RESURREZIONE|Dorian|99]', [dorian], adventure
		)
		assert invalid_decision == ''
		assert dorian['deceduto'] is True and dorian['pf_attuali'] == 0, dorian
		adventure_record = web.DB.carica_tutte_avventure()[adventure['id']]
		adventure_record['modulo_pdf'] = 'modulo-prova.pdf'
		adventure_record['modulo_testo'] = 'APPUNTO RISERVATO: porta segreta a est della sala.'
		web.DB.salva_metadati_avventura(adventure_record)
		action_calls_before = len(gemini_calls)
		result = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: esamino la porta.'
		})
		submitted = gemini_calls[-1][-1]['parts'][0]['text']
		assert '[Elara] esamino la porta.' in submitted, submitted
		assert '[Dorian] Elara:' not in submitted, submitted
		assert len(gemini_calls) == action_calls_before + 1
		assert 'decisione narrativa del DM' in prompts[-1], prompts[-1]
		assert 'hai l\'ultima parola narrativa' in prompts[-1], prompts[-1]
		assert 'Risolvi le azioni solo dei personaggi vivi e coscienti' in prompts[-1], prompts[-1]
		assert 'porta segreta a est della sala' in prompts[-1], prompts[-1]
		assert '<riferimento_modulo_riservato>' in prompts[-1], prompts[-1]
		assert 'RIFERIMENTO RISERVATO AL DM' in prompts[-1], prompts[-1]
		assert 'rivela il segreto solo dopo un esito riuscito' in prompts[-1], prompts[-1]
		assert pdf_paths[-1] is None, pdf_paths[-1]
		assert 'porta segreta a est della sala' not in ''.join(item['text'] for item in result['adventure']['storia']), result
		dorian_after = web.DB.carica_tutti_personaggi()['Dorian']
		assert dorian_after['deceduto'] is True and dorian_after['pf_attuali'] == 0, dorian_after
		assert '[ESITO DM:' not in ''.join(item['text'] for item in result['adventure']['storia']), result
		adventure_record['modulo_testo'] = ''
		web.DB.salva_metadati_avventura(adventure_record)
		authorize_resurrection = True
		with patch.object(web, 'execute_slash', return_value=(True, 'Esito deterministico')):
			rule_turn = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /regola prova'})
		assert rule_turn.get('ok'), rule_turn
		assert web.DB.carica_tutti_personaggi()['Dorian']['deceduto'] is True
		resurrection = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: chiedo al DM il destino di Dorian.'
		})
		assert pdf_paths[-1] is None, pdf_paths[-1]
		dorian_after = web.DB.carica_tutti_personaggi()['Dorian']
		assert dorian_after['deceduto'] is False and dorian_after['pf_attuali'] == 1, dorian_after
		assert dorian_after['avventura_morte'] == '', dorian_after
		state_request = Request(f'http://127.0.0.1:{server.server_port}/api/state', headers={'Cookie': cookie})
		with urlopen(state_request, timeout=5) as state_response:
			revived_state = json.load(state_response)
		assert any(c['nome'] == 'Dorian' for c in revived_state['my_characters'])
		assert not any(c['nome'] == 'Dorian' for c in revived_state['cemetery'])
		assert '[ESITO DM:' not in ''.join(item['text'] for item in resurrection['adventure']['storia']), resurrection
		latest_message = web.DB.conn.execute(
			"SELECT testo FROM messaggi_storia WHERE avventura_id = ? AND ruolo = 'model' ORDER BY id DESC LIMIT 1",
			(adventure['id'],)
		).fetchone()['testo']
		assert '[ESITO DM:' not in latest_message, latest_message
		assert '| Torce:' not in prompts[-1], prompts[-1]
		authorize_resurrection = False
		post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: continuo.'})
		dorian_after = web.DB.carica_tutti_personaggi()['Dorian']
		assert dorian_after['deceduto'] and dorian_after['pf_attuali'] == 0, dorian_after
		assert dorian_after['avventura_morte'] == adventure['titolo'], dorian_after
		authorize_resurrection = True
		post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: chiedo un ritorno.'})
		assert web.DB.carica_tutti_personaggi()['Dorian']['pf_attuali'] == 1
		before_multi_action = len(gemini_calls)
		multi_result = post('/api/action', {
			'adventure_id': adventure['id'],
			'action': 'Elara: controllo il corridoio.\nDorian: proteggo l\'ingresso.'
		})
		multi_action = gemini_calls[-1][-1]['parts'][0]['text']
		assert '[Elara] controllo il corridoio.' in multi_action, multi_action
		assert '[Dorian] proteggo l\'ingresso.' in multi_action, multi_action
		assert multi_action.count('[Elara]') == 1, multi_action
		assert 'nello stesso round e nella stessa risposta' in prompts[-1], prompts[-1]
		assert len(gemini_calls) == before_multi_action + 1
		invalid_multi = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: avanzo.\nazione senza nome.'
		})
		assert 'Ogni riga deve iniziare' in invalid_multi.get('error', ''), invalid_multi
		assert len(gemini_calls) == before_multi_action + 1
		adventure_record = web.DB.carica_tutte_avventure()[adventure['id']]
		adventure_record['stato_dungeon']['torcia_turni'] = 2
		adventure_record['stato_dungeon']['torcia_attiva'] = True
		adventure_record['stato_dungeon']['luce_ambientale'] = False
		web.DB.salva_metadati_avventura(adventure_record)
		warning_result = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: resto in guardia.'})
		torch_warning = gemini_calls[-1][-1]['parts'][0]['text']
		assert chr(27) not in torch_warning, repr(torch_warning)
		assert chr(27) not in json.dumps(warning_result), repr(warning_result)
		assert 'La torcia sta tremolando e sta per spegnersi (1 turno rimasto)!' in json.dumps(warning_result), warning_result
		with patch.object(web, 'execute_slash', return_value=(True, '\x1b[93mOutput comando\x1b[0m')):
			ansi_result = post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /test'})
		assert ansi_result['output'] == 'Output comando', ansi_result
		assert chr(27) not in json.dumps(ansi_result), repr(ansi_result)
		for name in ('Dorian', 'Elara'):
			hero = web.DB.carica_tutti_personaggi()[name]
			hero['equip'] = [item for item in hero['equip'] if 'torc' not in item.casefold()] + ['6 Torce']
			web.DB.salva_personaggio(hero)
		adventure_record = web.DB.carica_tutte_avventure()[adventure['id']]
		adventure_record['stato_dungeon']['torcia_turni'] = 0
		adventure_record['stato_dungeon']['torcia_attiva'] = False
		web.DB.salva_metadati_avventura(adventure_record)
		torch_result = post('/api/action', {
			'adventure_id': adventure['id'], 'action': 'Elara: /torcia on'
		})
		assert torch_result.get('slash') is True, torch_result
		characters_after = web.DB.carica_tutti_personaggi()
		assert '5 Torce' in characters_after['Elara']['equip'], characters_after['Elara']['equip']
		assert '6 Torce' in characters_after['Dorian']['equip'], characters_after['Dorian']['equip']
		post('/api/action', {'adventure_id': adventure['id'], 'action': 'Elara: /torcia on'})
		characters_after = web.DB.carica_tutti_personaggi()
		assert '5 Torce' in characters_after['Elara']['equip'], characters_after['Elara']['equip']
		assert '6 Torce' in characters_after['Dorian']['equip'], characters_after['Dorian']['equip']
		user_id = web.AUTH_STORE.get_user(cookie.split('=', 1)[1])['id']
		assert web.AUTH_STORE.member_character(user_id, adventure['id']) == 'Dorian'
		_, thorin = web.game.normalizza_personaggio_json('Thorin', {})
		web.DB.salva_personaggio(thorin)
		web.AUTH_STORE.claim_character(user_id, 'Thorin')
		adventure_record = web.DB.carica_tutte_avventure()[adventure['id']]
		adventure_record['party'].append('Thorin')
		web.DB.salva_metadati_avventura(adventure_record)
		web.DB.conn.execute(
			"UPDATE personaggi SET pf_attuali = 1, deceduto = 1, avventura_morte = ? WHERE nome = ?",
			(adventure['titolo'], 'Thorin')
		)
		web.DB.conn.commit()
		reconciler = web.game.DnDDatabase(web.DB.db_path)
		reconciler.chiudi()
		state_request = Request(f'http://127.0.0.1:{server.server_port}/api/state', headers={'Cookie': cookie})
		with urlopen(state_request, timeout=5) as response:
			state = json.load(response)
		thorin_view = next(character for character in state['cemetery'] if character['nome'] == 'Thorin')
		assert thorin_view['pf_attuali'] == 1 and thorin_view['deceduto'] is True, thorin_view
		assert not any(character['nome'] == 'Thorin' for character in state['my_characters'])
		print('ACTOR_RESULT=' + json.dumps({'slash': result.get('slash'), 'actor': 'Elara', 'active_character_unchanged': True, 'death_preserved': True}))
	finally:
		server.shutdown()
		thread.join()
		web.DB.chiudi()
"""


class TestWebActorSelection(unittest.TestCase):
	def test_prefixed_action_uses_named_party_character(self):
		with tempfile.TemporaryDirectory() as directory:
			env = os.environ.copy()
			env.pop('RENDER', None)
			env.pop('RENDER_SERVICE_ID', None)
			env.update(
				DND_DATA_DIR=directory,
				DB_LOCATION='local',
				GEMINI_API_KEY='fake-for-test',
				WEB_USERNAME='tester',
				DnD_USER_PASSWORD='Password-test-123',
			)
			run = subprocess.run(
				[sys.executable, '-B', '-c', SCENARIO],
				cwd=Path(__file__).resolve().parent,
				env=env,
				capture_output=True,
				text=True,
				timeout=30,
			)
		self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
		result_line = next(line for line in run.stdout.splitlines() if line.startswith('ACTOR_RESULT='))
		result = json.loads(result_line.split('=', 1)[1])
		self.assertEqual(result, {'slash': None, 'actor': 'Elara', 'active_character_unchanged': True, 'death_preserved': True})


if __name__ == '__main__':
	unittest.main()
