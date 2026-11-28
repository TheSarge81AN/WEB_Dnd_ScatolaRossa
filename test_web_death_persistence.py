import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dnd_fork as game
import regole_sessione


class TestDeathPersistence(unittest.TestCase):
	def test_dead_heroes_stay_dead_after_rest_and_restart(self):
		with tempfile.TemporaryDirectory() as directory:
			path = str(Path(directory) / 'death.db')
			database = game.DnDDatabase(path)
			party = [game.normalizza_personaggio_json(name, {})[1] for name in ('Thorin', 'Elara', 'Kael')]
			for hero in party:
				if hero['nome'] != 'Elara':
					hero.update(pf_attuali=0, deceduto=True, avventura_morte='La Cripta')
				else:
					hero['pf_attuali'] = 1
				database.salva_personaggio(hero)
			adventure = {'id': 'test', 'titolo': 'La Cripta', 'eroe': 'Thorin',
						 'party': [hero['nome'] for hero in party], 'stato_dungeon': {}}
			database.salva_metadati_avventura(adventure)
			with patch('builtins.input', return_value='2'), patch('dnd_fork.random.randint', return_value=2):
				game.gestisci_comando_riposo(database, party, adventure)
			reloaded = database.carica_tutti_personaggi()
			for name in ('Thorin', 'Kael'):
				self.assertTrue(reloaded[name]['deceduto'])
				self.assertEqual(reloaded[name]['pf_attuali'], 0)
				self.assertEqual(reloaded[name]['avventura_morte'], 'La Cripta')
			self.assertEqual(reloaded['Elara']['pf_attuali'], 3)
			reloaded['Thorin']['pf_attuali'] = 3
			database.salva_personaggio(reloaded['Thorin'])
			database.chiudi()
			database = game.DnDDatabase(path)
			reloaded = database.carica_tutti_personaggi()
			self.assertTrue(reloaded['Thorin']['deceduto'])
			self.assertEqual(reloaded['Thorin']['avventura_morte'], 'La Cripta')
			self.assertTrue(reloaded['Kael']['deceduto'])
			self.assertFalse(reloaded['Elara']['deceduto'])
			database.chiudi()

	def test_party_status_boxes_do_not_revive_previous_dead_hero(self):
		party = [game.normalizza_personaggio_json(name, {})[1] for name in ('Thorin', 'Elara', 'Kael')]
		party[0].update(pf_attuali=0, pf_max=9, deceduto=True, avventura_morte='La Cripta')
		text = ('[Thorin | PF: 3/9 | CA: 2 | Stato: Incosciente | MO: 40 | PE: 0]\n'
				'[Elara | PF: 4/4 | CA: 8 | MO: 35 | PE: 0]\n'
				'[Kael | PF: 0/7 | CA: 5 | Stato: Incosciente | MO: 25 | PE: 0]')
		with patch('dnd_fork.suona'):
			game.aggiorna_party_da_riquadro(party, text, {'stato_dungeon': {}})
		self.assertTrue(party[0]['deceduto'])
		self.assertEqual(party[0]['pf_attuali'], 0)
		self.assertEqual(party[1]['pf_attuali'], 4)
		self.assertEqual(party[2]['pf_attuali'], 0)
		with tempfile.TemporaryDirectory() as directory:
			database = game.DnDDatabase(str(Path(directory) / 'party.db'))
			for hero in party:
				database.salva_personaggio(hero)
			reloaded = database.carica_tutti_personaggi()
			self.assertEqual({name for name, hero in reloaded.items() if hero['deceduto']}, {'Thorin', 'Kael'})
			database.chiudi()

	def test_dm_revives_two_heroes_from_status_boxes_and_persists(self):
		party = [game.normalizza_personaggio_json(name, {})[1] for name in ('Thorin', 'Elara', 'Kael')]
		party[0].update(pf_attuali=0, pf_max=9, deceduto=True, avventura_morte='Emanuele_3PG')
		party[1].update(pf_attuali=4, pf_max=4)
		party[2].update(pf_attuali=0, pf_max=7, deceduto=True, avventura_morte='Emanuele_3PG')
		adventure = {'stato_dungeon': {'stato_regole_deterministiche': {
			'tiri_salvezza_morte': {'Thorin': {'morto': True}, 'Kael': {'morto': True}}
		}}}
		response = ('Thorin e Kael riprendono conoscenza.\n'
					'[Thorin | PF: 1/9 | CA: 2 | Stato: Cosciente | MO: 40 | PE: 0]\n'
					'[Elara | PF: 4/4 | CA: 8 | MO: 35 | PE: 16]\n'
					'[Kael | PF: 1/7 | CA: 5 | Stato: Cosciente | MO: 25 | PE: 0]')
		self.assertEqual(game.applica_decisioni_resurrezione_dm(response, party, adventure), response)
		self.assertEqual([(h['deceduto'], h['pf_attuali']) for h in (party[0], party[2])], [(False, 1), (False, 1)])
		self.assertEqual(adventure['stato_dungeon']['stato_regole_deterministiche']['tiri_salvezza_morte'], {})
		with tempfile.TemporaryDirectory() as directory:
			database = game.DnDDatabase(str(Path(directory) / 'revival.db'))
			for hero in party:
				database.salva_personaggio(hero)
			database.chiudi()
			database = game.DnDDatabase(str(Path(directory) / 'revival.db'))
			reloaded = database.carica_tutti_personaggi()
			for name in ('Thorin', 'Kael'):
				self.assertFalse(reloaded[name]['deceduto'])
				self.assertEqual(reloaded[name]['pf_attuali'], 1)
				self.assertEqual(reloaded[name]['avventura_morte'], '')
			database.chiudi()

	def test_invalid_or_ambiguous_boxes_do_not_revive(self):
		for text in ('[Thorin | PF: 10/9 | CA: 2]', '[Thorin | PF: 1/99 | CA: 2]',
					 '[Thorin | PF: 1/9 | Stato: Incosciente]',
					 '[Thorin | PF: 1/9 | CA: 2] [Thorin | PF: 0/9 | CA: 2]',
					 'Thorin torna in vita.'):
			hero = {'nome': 'Thorin', 'pf_attuali': 0, 'pf_max': 9, 'deceduto': True}
			game.applica_decisioni_resurrezione_dm(text, [hero], {'stato_dungeon': {}})
			self.assertTrue(hero['deceduto'], text)
			self.assertEqual(hero['pf_attuali'], 0)

	def test_dm_updates_previously_authoritative_pf(self):
		hero = game.normalizza_personaggio_json('Thorin', {})[1]
		hero.update(pf_attuali=3, pf_max=9)
		adventure = {'stato_dungeon': {}}
		regole_sessione.segna_pf_autorevoli(adventure, hero)
		with patch('dnd_fork.suona'):
			game.aggiorna_party_da_riquadro([hero], '[Thorin | PF: 0/9 | CA: 2 | MO: 40 | PE: 0]', adventure)
		self.assertEqual(hero['pf_attuali'], 0)

	def test_marker_remains_supported(self):
		hero = {'nome': 'Thorin', 'pf_attuali': 0, 'pf_max': 9, 'deceduto': True, 'avventura_morte': 'Cripta'}
		adventure = {'stato_dungeon': {}}
		response = game.applica_decisioni_resurrezione_dm('[ESITO DM: RESURREZIONE|Thorin|2] Ritorna.', [hero], adventure)
		self.assertEqual(response, 'Ritorna.')
		self.assertEqual((hero['deceduto'], hero['pf_attuali'], hero['avventura_morte']), (False, 2, ''))

	def test_deterministic_rest_rejects_dead_target(self):
		adventure = {'stato_dungeon': {'regole_aggiuntive': ['riposo_5e']}}
		hero = {'nome': 'Thorin', 'deceduto': True, 'pf_attuali': 0, 'pf_max': 9}
		with self.assertRaisesRegex(ValueError, 'deceduto'):
			regole_sessione.esegui_comando(adventure, [hero], '/regola riposo lungo Thorin', game.trova_dati_classe)
		self.assertEqual(hero['pf_attuali'], 0)


if __name__ == '__main__':
	unittest.main()
