"""Test deterministici per motore_regole.py.

Esecuzione:

    python -m unittest test_motore_regole.py
"""

import importlib.util
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import regole_sessione
from motore_regole import (
    EsitoTiro,
    StatoTiriSalvezzaMorte,
    abilita_ladro_basic_fantasy,
    applica_condizione,
    attacco_5e,
    danno_5e,
    iniziativa_5e,
    lancia_dadi,
    prova_abilita_5e,
    riposo_breve,
    riposo_lungo,
    rimuovi_condizione,
    salvezza_5e,
    sorpresa_iniziativa_basic_fantasy,
)


class TestMotoreRegole(unittest.TestCase):
    def test_lancia_dadi(self):
        rng = random.Random(42)
        esito = lancia_dadi("2d6+3", rng)

        self.assertEqual(len(esito.dadi), 2)
        self.assertEqual(esito.totale, sum(esito.dadi) + 3)
        self.assertTrue(all(1 <= dado <= 6 for dado in esito.dadi))

    def test_iniziativa_5e(self):
        rng = random.Random(42)
        partecipanti = [
            {"nome": "Eroe", "iniziativa": 2},
            {"nome": "Mostro", "iniziativa": 0},
        ]

        esiti = iniziativa_5e(partecipanti, rng)

        self.assertEqual(len(esiti), 2)
        self.assertIn(esiti[0]["nome"], {"Eroe", "Mostro"})
        self.assertGreaterEqual(esiti[0]["totale"], esiti[1]["totale"])

    def test_attacco_5e_critico_e_fallimento(self):
        rng = random.Random(1)
        critico = False
        fallimento = False

        for _ in range(500):
            esito = attacco_5e(5, 15, rng=rng)
            critico = critico or esito.metadati["critico"]
            fallimento = fallimento or esito.metadati["fallimento_critico"]

            if esito.metadati["critico"]:
                self.assertTrue(esito.successo)
            if esito.metadati["fallimento_critico"]:
                self.assertFalse(esito.successo)

        self.assertTrue(critico)
        self.assertTrue(fallimento)

    def test_danno_5e_resistenze(self):
        rng = random.Random(42)
        esito = danno_5e(
            "4d6+2",
            tipo_danno="fuoco",
            resistenze=("fuoco",),
            rng=rng,
        )

        self.assertEqual(esito.totale, esito.metadati["danno_base"] // 2)

    def test_danno_critico_raddoppia_i_dadi_non_il_modificatore(self):
        normale = danno_5e("1d6+3", rng=random.Random(42))
        critico = danno_5e("1d6+3", rng=random.Random(42), critico=True)

        self.assertEqual(len(critico.dadi), 2)
        self.assertEqual(critico.dadi[0], normale.dadi[0])
        self.assertEqual(critico.modificatore, 3)
        self.assertEqual(critico.totale, sum(critico.dadi) + 3)
        self.assertTrue(critico.metadati["critico"])

    def test_salvezza_e_abilita(self):
        rng = random.Random(42)
        salvezza = salvezza_5e(3, 12, rng=rng)
        abilita = prova_abilita_5e(2, 10, rng=rng)

        self.assertEqual(salvezza.successo, salvezza.totale >= 12)
        self.assertEqual(abilita.successo, abilita.totale >= 10)

    def test_tiri_salvezza_morte(self):
        rng = random.Random(42)
        stato = StatoTiriSalvezzaMorte()

        for _ in range(20):
            if stato.morto or stato.rialzato or stato.stabile:
                break
            stato.tiro_salvezza_morte(rng)

        self.assertTrue(stato.morto or stato.rialzato or stato.stabile)
        if stato.stabile:
            with self.assertRaises(ValueError):
                stato.tiro_salvezza_morte(rng)

    def test_danno_a_zero_pf_interrompe_stabilizzazione_e_puo_uccidere(self):
        stato = StatoTiriSalvezzaMorte(successi=0, fallimenti=0, stabile=True)
        stato.subisci_danno(critico=True)

        self.assertFalse(stato.stabile)
        self.assertEqual(stato.successi, 0)
        self.assertEqual(stato.fallimenti, 2)
        self.assertFalse(stato.morto)

        stato = StatoTiriSalvezzaMorte(fallimenti=2)
        stato.subisci_danno(critico=True)
        self.assertEqual(stato.fallimenti, 3)
        self.assertTrue(stato.morto)

    def test_condizioni(self):
        stato = {"condizioni": []}
        stato = applica_condizione(stato, "prono")
        self.assertIn("prono", stato["condizioni"])

        stato = rimuovi_condizione(stato, "prono")
        self.assertNotIn("prono", stato["condizioni"])
        with self.assertRaisesRegex(ValueError, "Condizione non supportata"):
            applica_condizione(stato, "bruciato")
        with self.assertRaisesRegex(ValueError, "Condizione non supportata"):
            rimuovi_condizione(stato, "bruciato")
        self.assertIn("avvelenato", applica_condizione(stato, "avvelenato")["condizioni"])

    def test_riposo_breve_e_lungo(self):
        rng = random.Random(42)
        personaggio = {
            "pf": 10,
            "pf_massimi": 30,
            "dadi_vita": 4,
            "dadi_per_livello": "1d8",
            "modificatore_costituzione": 2,
            "livello": 4,
        }

        aggiornato, esito = riposo_breve(personaggio, 2, rng)
        self.assertGreater(aggiornato["pf"], 10)
        self.assertEqual(aggiornato["dadi_vita"], 2)

        aggiornato, esito = riposo_lungo(aggiornato)
        self.assertEqual(aggiornato["pf"], 30)
        self.assertEqual(aggiornato["dadi_vita"], 4)

    def test_riposo_lungo_non_supera_il_massimo_dadi_vita(self):
        personaggio = {"pf": 1, "pf_massimi": 10, "dadi_vita": 8, "livello": 2}
        aggiornato, _ = riposo_lungo(personaggio)

        self.assertEqual(aggiornato["dadi_vita"], 2)
        aggiornato, _ = riposo_lungo(aggiornato)
        self.assertEqual(aggiornato["dadi_vita"], 2)

    def test_regole_basic_fantasy_homebrew(self):
        rng = random.Random(42)
        esito = abilita_ladro_basic_fantasy(50, rng)
        self.assertEqual(esito.successo, esito.totale <= 50)

        risultato = sorpresa_iniziativa_basic_fantasy(rng)
        self.assertIn(risultato["iniziativa"]["prima_mossa"], {"eroi", "nemici", "simultanea"})

    def test_iniziativa_e_sorpresa_solo_su_comando_esplicito(self):
        adventure = {"stato_dungeon": {"regole_aggiuntive": ["iniziativa_5e", "sorpresa_iniziativa"]}}
        party = [{"nome": "Eroe", "destrezza": 14}]

        iniziativa = regole_sessione.esegui_comando(
            adventure, party, "/regola iniziativa", lambda _: {"dado_vita": 8}
        )
        sorpresa = regole_sessione.esegui_comando(
            adventure, party, "/regola sorpresa", lambda _: {"dado_vita": 8}
        )

        self.assertIn("Iniziativa D&D 5e", iniziativa)
        self.assertIn("Sorpresa 1d6", sorpresa)

    def test_comando_regola_richiede_opzione_abilitata(self):
        adventure = {"stato_dungeon": {"regole_aggiuntive": []}}
        with self.assertRaisesRegex(ValueError, "non è attiva"):
            regole_sessione.esegui_comando(adventure, [], "/regola iniziativa", lambda _: {})

    def test_comandi_regola_persistono_condizioni_e_riposi(self):
        adventure = {"titolo": "Prova", "stato_dungeon": {"regole_aggiuntive": ["condizioni_5e", "riposo_5e"]}}
        hero = {
            "nome": "Eroe",
            "classe": "Mago",
            "livello": 2,
            "pf_attuali": 5,
            "pf_max": 20,
            "costituzione": 14,
        }

        hero["slot_usati"] = {"1": 1}
        condition_result = regole_sessione.esegui_comando(
            adventure, [hero], '/regola condizione "eroe" prono', lambda _: {"dado_vita": 8}
        )
        self.assertIn("prono", condition_result)
        self.assertEqual(adventure["stato_dungeon"]["stato_regole_deterministiche"]["condizioni"]["Eroe"], ["prono"])

        rest_result = regole_sessione.esegui_comando(
            adventure, [hero], '/regola riposo lungo "eroe"', lambda _: {"dado_vita": 8},
            lambda _classe, _livello, _immortale: {1: 1},
        )
        self.assertIn("PF", rest_result)
        self.assertEqual(hero["pf_attuali"], 20)
        self.assertEqual(hero["slot_usati"], {})
        self.assertEqual(adventure["stato_dungeon"]["stato_regole_deterministiche"]["condizioni"].keys(), {"Eroe"})
        self.assertIn("Eroe", regole_sessione.nomi_con_pf_autorevoli(adventure))
        self.assertIn("Eroe: 20/20 PF", regole_sessione.istruzioni_pf_autorevoli(adventure, [hero]))

    def test_danno_e_cura_deterministici_aggiornano_pf_autorevoli(self):
        adventure = {"stato_dungeon": {"regole_aggiuntive": ["attacco_danno_5e"]}}
        hero = {"nome": "Eroe", "pf_attuali": 9, "pf_max": 9, "classe": "Guerriero", "livello": 1}
        damage = regole_sessione.esegui_comando(
            adventure, [hero], '/regola applica-danno "Eroe" 1d4', lambda _: {"dado_vita": 8}
        )
        self.assertIn("PF", damage)
        self.assertLess(hero["pf_attuali"], 9)
        self.assertIn("Eroe", regole_sessione.nomi_con_pf_autorevoli(adventure))
        hero["pf_attuali"] = 1
        healing = regole_sessione.esegui_comando(
            adventure, [hero], '/regola applica-cura "Eroe" 1d4', lambda _: {"dado_vita": 8}
        )
        self.assertIn("PF", healing)
        self.assertGreaterEqual(hero["pf_attuali"], 1)
        self.assertLessEqual(hero["pf_attuali"], hero["pf_max"])

    def test_danno_a_zero_pf_aggiorna_i_fallimenti_e_decesso(self):
        adventure = {
            "titolo": "Prova",
            "stato_dungeon": {"regole_aggiuntive": ["attacco_danno_5e", "morte_5e"]},
        }
        hero = {"nome": "Eroe", "pf_attuali": 0, "pf_max": 9, "deceduto": False}
        adventure["stato_dungeon"]["stato_regole_deterministiche"] = {
            "tiri_salvezza_morte": {"Eroe": {"successi": 0, "fallimenti": 1, "stabile": False}}
        }

        result = regole_sessione.esegui_comando(
            adventure, [hero], '/regola applica-danno "Eroe" 1d4 critico', lambda _: {"dado_vita": 8}
        )

        self.assertIn("Fallimenti contro morte: 3/3", result)
        self.assertTrue(hero["deceduto"])
        self.assertEqual(hero["avventura_morte"], "Prova")

    def test_comando_stabilizza_usa_esito_abilita_e_persistenza(self):
        adventure = {"stato_dungeon": {"regole_aggiuntive": ["morte_5e"]}}
        hero = {"nome": "Eroe", "pf_attuali": 0}
        esito = EsitoTiro("prova_abilita_5e", [12], 0, 12, True, "12 contro CD 10.")

        with patch("regole_sessione.motore_regole.prova_abilita_5e", return_value=esito):
            result = regole_sessione.esegui_comando(
                adventure, [hero], '/regola stabilizza "Eroe" 2', lambda _: {"dado_vita": 8}
            )

        self.assertIn("stabilizzato", result)
        self.assertTrue(adventure["stato_dungeon"]["stato_regole_deterministiche"]["tiri_salvezza_morte"]["Eroe"]["stabile"])

    def test_dm_prompt_includes_hidden_module_text_as_private_reference(self):
        module_path = Path(__file__).with_name("dnd-fork.py")
        spec = importlib.util.spec_from_file_location("dnd_cli_module_prompt_test", module_path)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        hero = cli.normalizza_personaggio_json("Eroe", {})[1]
        secret = "porta segreta a est della sala"

        prompt = cli.costruisci_system_prompt([hero], {
            "modulo_pdf": "Convento.pdf",
            "modulo_testo": f"APPUNTO RISERVATO: {secret}.",
        })

        self.assertIn(secret, prompt)
        self.assertIn("<riferimento_modulo_riservato>", prompt)
        self.assertIn("RIFERIMENTO RISERVATO AL DM", prompt)
        self.assertIn("rivela il segreto solo dopo un esito riuscito", prompt)
        self.assertNotIn("| Torce:", prompt)
        with patch.object(cli, "estrai_testo_pdf", return_value="Nota breve: porta segreta."):
            short_text, pdf_data = cli.prepara_contenuto_modulo("modulo.pdf")
        self.assertEqual(short_text, "Nota breve: porta segreta.")
        self.assertIsNone(pdf_data)
        with patch.object(cli, "chiama_gemini", return_value="") as map_call:
            cli.genera_mappa_ascii(
                {"storia": [], "titolo": "Test", "modulo_testo": secret}, "", [hero]
            )
        map_request = map_call.call_args[0][0][0]["parts"][0]["text"]
        self.assertNotIn(secret, map_request)

    def test_cli_torch_consumption_changes_one_character_once(self):
        module_path = Path(__file__).with_name("dnd-fork.py")
        spec = importlib.util.spec_from_file_location("dnd_cli_torch_test", module_path)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)

        class Database:
            def salva_personaggio(self, hero):
                pass

            def salva_metadati_avventura(self, adventure):
                pass

        heroes = [
            {"nome": name, "equip": ["6 Torce"]}
            for name in ("Elara", "Dorian", "Kael")
        ]
        adventure = {"stato_dungeon": {"torcia_turni": 0, "torcia_attiva": False}}
        with patch("builtins.print"):
            cli.gestisci_comando_torcia(Database(), heroes, adventure, "on")
            cli.gestisci_comando_torcia(Database(), heroes, adventure, "on")
        self.assertEqual(heroes[0]["equip"], ["5 Torce"])
        self.assertEqual(heroes[1]["equip"], ["6 Torce"])
        self.assertEqual(heroes[2]["equip"], ["6 Torce"])

        adventure["stato_dungeon"]["torcia_turni"] = 1
        cli.aggiorna_tempo_e_torce(adventure, heroes)
        self.assertEqual(heroes[0]["equip"], ["4 Torce"])
        self.assertEqual(heroes[1]["equip"], ["6 Torce"])
        self.assertEqual(heroes[2]["equip"], ["6 Torce"])

        empty_adventure = {"stato_dungeon": {"torcia_turni": 0, "torcia_attiva": False}}
        with patch("builtins.print"):
            cli.gestisci_comando_torcia(
                Database(), [{"nome": "Senza scorte", "equip": []}], empty_adventure, "on"
            )
        self.assertEqual(empty_adventure["stato_dungeon"]["torcia_turni"], 0)
        self.assertFalse(empty_adventure["stato_dungeon"]["torcia_attiva"])

    def test_cast_spell_consumes_slot_without_repreparing_it(self):
        module_path = Path(__file__).with_name("dnd-fork.py")
        spec = importlib.util.spec_from_file_location("dnd_cli_cast_test", module_path)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with tempfile.TemporaryDirectory() as temp_dir:
            database = cli.DnDDatabase(str(Path(temp_dir) / "spell-test.db"))
            hero = cli.normalizza_personaggio_json("Elara", {"classe": "Mago"})[1]
            self.assertEqual(hero["incantesimi_memorizzati"], ["Dardo Incantato"])
            database.salva_personaggio(hero)
            hero = database.carica_tutti_personaggi()["Elara"]

            with patch("builtins.input", return_value=""), patch.object(cli, "suona"):
                authorized_action = cli.gestisci_comando_lancia(
                    database, [hero], {"storia": []}, "/lancia Dardo Incantato"
                )

            self.assertIn("[LANCIO INCANTESIMO AUTORIZZATO DAL MOTORE:", authorized_action)
            hero = database.carica_tutti_personaggi()["Elara"]
            self.assertEqual(hero["slot_usati"].get("1"), 1)
            self.assertEqual(hero["incantesimi_memorizzati"], [])
            with patch("builtins.print") as output:
                cli.mostra_grimorio_e_incantesimi(hero)
            self.assertIn("0/1 disponibili", " ".join(str(call) for call in output.call_args_list))
            database.chiudi()

    def test_cli_rejects_unverified_spellcasting_text(self):
        module_path = Path(__file__).with_name("dnd-fork.py")
        spec = importlib.util.spec_from_file_location("dnd_cli_unverified_cast_test", module_path)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.assertTrue(cli.is_unverified_spell_cast("Elara ha lanciato Dardo Incantato"))
        self.assertTrue(cli.is_unverified_spell_cast("Elara lancia un incantesimo"))
        self.assertFalse(cli.is_unverified_spell_cast("Elara cerca un incantesimo nel libro"))

    def test_cli_death_state_survives_database_reload(self):
        module_path = Path(__file__).with_name("dnd-fork.py")
        spec = importlib.util.spec_from_file_location("dnd_cli_rules_test", module_path)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with tempfile.TemporaryDirectory() as temp_dir:
            database = cli.DnDDatabase(str(Path(temp_dir) / "cli-test.db"))
            hero = cli.normalizza_personaggio_json("Eroe", {})[1]
            hero["pf_attuali"] = 0
            hero["deceduto"] = False
            hero["avventura_morte"] = ""
            database.salva_personaggio(hero, permette_zero_pf=True)
            loaded = database.carica_tutti_personaggi()["Eroe"]
            self.assertEqual(loaded["pf_attuali"], 0)
            self.assertFalse(loaded["deceduto"])
            loaded["deceduto"] = True
            loaded["avventura_morte"] = "Prova"
            database.salva_personaggio(loaded, permette_zero_pf=True)
            reloaded = database.carica_tutti_personaggi()["Eroe"]
            self.assertTrue(reloaded["deceduto"])
            self.assertEqual(reloaded["avventura_morte"], "Prova")
            database.conn.close()


if __name__ == "__main__":
    unittest.main()
