"""Collegamento condiviso tra le regole opzionali e il motore deterministico."""

from __future__ import annotations

import shlex
from dataclasses import asdict
from typing import Any, Callable

import motore_regole
import regole_aggiuntive


def regole_attive(avventura: Any) -> list[str]:
	stato = avventura.get("stato_dungeon", {}) if isinstance(avventura, dict) else {}
	return regole_aggiuntive.CatalogoRegoleAggiuntive.normalizza_selezione(
		stato.get("regole_aggiuntive", [])
	)


def nomi_con_pf_autorevoli(avventura: Any) -> set[str]:
	stato = avventura.get("stato_dungeon", {}) if isinstance(avventura, dict) else {}
	regole = stato.get("stato_regole_deterministiche", {})
	return set(regole.get("pf_autorevoli", []))


def segna_pf_autorevoli(avventura: dict, eroe: dict) -> None:
	stato = avventura.setdefault("stato_dungeon", {}).setdefault("stato_regole_deterministiche", {})
	nomi = set(stato.get("pf_autorevoli", []))
	nomi.add(eroe["nome"])
	stato["pf_autorevoli"] = sorted(nomi)


def istruzioni_pf_autorevoli(avventura: Any, eroi_party: list[dict]) -> str:
	nomi_autorevoli = nomi_con_pf_autorevoli(avventura)
	stati = [eroe for eroe in eroi_party if eroe["nome"] in nomi_autorevoli]
	if not stati:
		return ""
	valori = "; ".join(
		f"{eroe['nome']}: {eroe['pf_attuali']}/{eroe['pf_max']} PF" for eroe in stati
	)
	return (
		"STATO PF ATTUALE REGISTRATO DAL MOTORE: " + valori + ". Parti da questi valori; "
		"rispetta gli esiti dei comandi deterministici, ma aggiorna i PF nei riquadri "
		"quando gli eventi successivi della storia causano danni o cure.\n"
	)


def modificatore_5e(valore: Any) -> int:
	return (int(valore) - 10) // 2


def esegui_comando(avventura: dict, eroi_party: list[dict], comando: str,
					dati_classe: Callable[[str], dict],
					slot_incantesimi: Callable[[str, int, bool], dict] | None = None) -> str:
	try:
		parti = shlex.split(comando)
	except ValueError as exc:
		raise ValueError(f"Sintassi /regola non valida: {exc}") from exc
	if len(parti) < 2 or parti[1].lower() in ("help", "aiuto"):
		return (
			"Regole deterministiche (solo se attive per questa avventura):\n"
			"/regola iniziativa | sorpresa | ladro <percentuale>\n"
			"/regola attacco <bonus> <CA> [vantaggio|svantaggio]\n"
			"/regola danno <NdM[+/-K]> [tipo] [critico] [resistenze=a,b] [immunita=a,b] [vulnerabilita=a,b]\n"
			"/regola applica-danno \"Nome PG\" <NdM[+/-K]> [tipo] [critico]\n"
			"/regola applica-cura \"Nome PG\" <NdM[+/-K]>\n"
			"/regola salvezza|prova <modificatore> <CD> [vantaggio|svantaggio]\n"
			"/regola morte \"Nome PG\" | stabilizza \"Nome PG\" <modificatore Saggezza (Medicina)>\n"
			"/regola condizione \"Nome PG\" <condizione> | condizione rimuovi \"Nome PG\" <condizione>\n"
			"/regola riposo breve \"Nome PG\" <dadi vita> | riposo lungo \"Nome PG\""
		)

	avventura.setdefault("stato_dungeon", {})
	regole_selezionate = set(regole_attive(avventura))
	azione = parti[1].lower()
	regola_richiesta = {
		"iniziativa": "iniziativa_5e",
		"attacco": "attacco_danno_5e",
		"danno": "attacco_danno_5e",
		"applica-danno": "attacco_danno_5e",
		"applica-cura": "attacco_danno_5e",
		"salvezza": "salvezze_abilita_5e",
		"prova": "salvezze_abilita_5e",
		"morte": "morte_5e",
		"stabilizza": "morte_5e",
		"condizione": "condizioni_5e",
		"riposo": "riposo_5e",
		"sorpresa": "sorpresa_iniziativa",
		"ladro": "abilita_ladro",
	}.get(azione)
	if not regola_richiesta or regola_richiesta not in regole_selezionate:
		raise ValueError("La regola richiesta non è attiva in questa avventura.")
	stato = avventura["stato_dungeon"].setdefault("stato_regole_deterministiche", {})

	if azione == "iniziativa":
		if len(parti) != 2:
			raise ValueError("Uso: /regola iniziativa")
		risultati = motore_regole.iniziativa_5e([
			{"nome": eroe["nome"], "iniziativa": modificatore_5e(eroe.get("destrezza", 10))}
			for eroe in eroi_party
		])
		return "Iniziativa D&D 5e (d20 + modificatore DES):\n" + "\n".join(
			f"{indice}. {esito['nome']}: {esito['tiro']} {esito['modificatore']:+d} = {esito['totale']}"
			for indice, esito in enumerate(risultati, start=1)
		)
	if azione == "sorpresa":
		if len(parti) != 2:
			raise ValueError("Uso: /regola sorpresa")
		esito = motore_regole.sorpresa_iniziativa_basic_fantasy()
		sorpresa, iniziativa = esito["sorpresa"], esito["iniziativa"]
		return (
			f"Sorpresa 1d6: eroi {sorpresa['eroi']} ({'sorpresi' if sorpresa['eroi_sorpresi'] else 'pronti'}), "
			f"nemici {sorpresa['nemici']} ({'sorpresi' if sorpresa['nemici_sorpresi'] else 'pronti'}). "
			f"Iniziativa 1d6: eroi {iniziativa['eroi']}, nemici {iniziativa['nemici']}; "
			f"agiscono prima: {iniziativa['prima_mossa']}."
		)
	if azione == "ladro":
		if len(parti) != 3:
			raise ValueError("Uso: /regola ladro <percentuale>")
		esito = motore_regole.abilita_ladro_basic_fantasy(int(parti[2]))
		return f"Abilità del Ladro: {esito.dettaglio} {'Successo' if esito.successo else 'Fallimento'}."
	if azione in ("attacco", "salvezza", "prova"):
		if len(parti) not in (4, 5):
			raise ValueError(f"Uso: /regola {azione} <modificatore> <CA/CD> [vantaggio|svantaggio]")
		modificatore, soglia = int(parti[2]), int(parti[3])
		vantaggio = parti[4].lower() if len(parti) == 5 else "normale"
		if azione == "attacco":
			esito = motore_regole.attacco_5e(modificatore, soglia, vantaggio)
		elif azione == "salvezza":
			esito = motore_regole.salvezza_5e(modificatore, soglia, vantaggio)
		else:
			esito = motore_regole.prova_abilita_5e(modificatore, soglia, vantaggio)
		return f"{esito.dettaglio} {'Successo' if esito.successo else 'Fallimento'}."
	if azione in ("danno", "applica-danno", "applica-cura"):
		bersaglio = None
		if azione in ("applica-danno", "applica-cura"):
			if len(parti) < 4 or (azione == "applica-cura" and len(parti) != 4):
				raise ValueError(f"Uso: /regola {azione} \"Nome PG\" <NdM[+/-K]>" + (" [tipo] [critico]" if azione == "applica-danno" else ""))
			nome = parti[2]
			bersaglio = next((eroe for eroe in eroi_party if eroe["nome"].casefold() == nome.casefold()), None)
			if bersaglio is None:
				raise ValueError("Personaggio non trovato nel party.")
			dado_indice, elementi_modificatori = 3, parti[4:] if azione == "applica-danno" else []
		else:
			if len(parti) < 3:
				raise ValueError("Uso: /regola danno <NdM[+/-K]> [tipo] [resistenze=a,b] [immunita=a,b] [vulnerabilita=a,b]")
			dado_indice, elementi_modificatori = 2, parti[3:]
		tipo = "fisico"
		modificatori = {}
		for elemento in elementi_modificatori:
			if elemento.lower() == "critico":
				modificatori["critico"] = True
				continue
			if "=" not in elemento and tipo == "fisico":
				tipo = elemento
				continue
			chiave, valore = elemento.split("=", 1)
			if chiave not in ("resistenze", "immunita", "vulnerabilita"):
				raise ValueError(f"Categoria di danno non valida: {chiave}")
			modificatori[chiave] = tuple(filtro for filtro in valore.split(",") if filtro)
		if azione == "applica-cura":
			if bersaglio.get("deceduto"):
				raise ValueError("Un personaggio deceduto non può essere curato.")
			esito = motore_regole.lancia_dadi(parti[dado_indice])
			pf_prima = max(0, int(bersaglio.get("pf_attuali", 0)))
			bersaglio["pf_attuali"] = min(int(bersaglio.get("pf_max", 1)), pf_prima + esito.totale)
			if bersaglio["pf_attuali"] > 0:
				stato.setdefault("tiri_salvezza_morte", {}).pop(bersaglio["nome"], None)
			segna_pf_autorevoli(avventura, bersaglio)
			return f"{esito.dettaglio} {bersaglio['nome']}: {pf_prima} PF + {esito.totale} = {bersaglio['pf_attuali']}/{bersaglio['pf_max']} PF."
		esito = motore_regole.danno_5e(
			parti[dado_indice], tipo,
			resistenze=modificatori.get("resistenze", ()),
			immunita=modificatori.get("immunita", ()),
			vulnerabilita=modificatori.get("vulnerabilita", ()),
			critico=modificatori.get("critico", False),
		)
		if azione == "applica-danno":
			if bersaglio.get("deceduto"):
				raise ValueError("Non è possibile applicare danni a un personaggio deceduto.")
			pf_prima = max(0, int(bersaglio.get("pf_attuali", 0)))
			bersaglio["pf_attuali"] = max(0, pf_prima - esito.totale)
			dettaglio_morte = ""
			if pf_prima == 0 and esito.totale > 0 and "morte_5e" in regole_selezionate:
				stati_morte = stato.setdefault("tiri_salvezza_morte", {})
				tiro_morte = motore_regole.StatoTiriSalvezzaMorte(**stati_morte.get(bersaglio["nome"], {}))
				tiro_morte.subisci_danno(modificatori.get("critico", False))
				stati_morte[bersaglio["nome"]] = asdict(tiro_morte)
				dettaglio_morte = f" Fallimenti contro morte: {tiro_morte.fallimenti}/3."
				if tiro_morte.morto:
					bersaglio["deceduto"] = True
					bersaglio["avventura_morte"] = avventura.get("titolo", "Avventura corrente")
			segna_pf_autorevoli(avventura, bersaglio)
			return f"{esito.dettaglio} {bersaglio['nome']}: {pf_prima} PF - {esito.totale} = {bersaglio['pf_attuali']}/{bersaglio['pf_max']} PF.{dettaglio_morte}"
		return esito.dettaglio
	if azione == "condizione":
		rimuovi = len(parti) > 2 and parti[2].lower() == "rimuovi"
		nome_indice = 3 if rimuovi else 2
		if len(parti) != nome_indice + 2:
			raise ValueError("Uso: /regola condizione [rimuovi] \"Nome PG\" <condizione>")
		nome, condizione = parti[nome_indice], parti[nome_indice + 1]
		eroe = next((eroe for eroe in eroi_party if eroe["nome"].casefold() == nome.casefold()), None)
		if eroe is None:
			raise ValueError("Personaggio non trovato nel party.")
		nome = eroe["nome"]
		condizioni = stato.setdefault("condizioni", {})
		attuale = {"condizioni": condizioni.get(nome, [])}
		aggiornato = (
			motore_regole.rimuovi_condizione(attuale, condizione)
			if rimuovi else motore_regole.applica_condizione(attuale, condizione)
		)
		condizioni[nome] = aggiornato["condizioni"]
		return f"Condizioni di {nome}: {', '.join(aggiornato['condizioni']) or 'nessuna'}."
	if azione == "stabilizza":
		if len(parti) != 4:
			raise ValueError("Uso: /regola stabilizza \"Nome PG\" <modificatore Saggezza (Medicina)>")
		nome = parti[2]
		eroe = next((p for p in eroi_party if p["nome"].casefold() == nome.casefold()), None)
		if eroe is None:
			raise ValueError("Personaggio non trovato nel party.")
		if int(eroe.get("pf_attuali", 0)) > 0:
			raise ValueError("La stabilizzazione si effettua solo a 0 PF.")
		stati_morte = stato.setdefault("tiri_salvezza_morte", {})
		tiro_morte = motore_regole.StatoTiriSalvezzaMorte(**stati_morte.get(eroe["nome"], {}))
		if tiro_morte.morto or tiro_morte.rialzato or tiro_morte.stabile:
			raise ValueError("Lo stato dei tiri salvezza contro morte è già concluso o stabilizzato.")
		esito = motore_regole.prova_abilita_5e(int(parti[3]), 10)
		if esito.successo:
			tiro_morte.stabile = True
			tiro_morte.successi = 0
			tiro_morte.fallimenti = 0
		stati_morte[eroe["nome"]] = asdict(tiro_morte)
		return f"{eroe['nome']}: {esito.dettaglio} {'stabilizzato' if esito.successo else 'non stabilizzato'} (CD 10, Saggezza (Medicina))."
	if azione == "morte":
		if len(parti) != 3:
			raise ValueError("Uso: /regola morte \"Nome PG\"")
		eroe = next((p for p in eroi_party if p["nome"].casefold() == parti[2].casefold()), None)
		if eroe is None:
			raise ValueError("Personaggio non trovato nel party.")
		if int(eroe.get("pf_attuali", 0)) > 0:
			raise ValueError("I tiri salvezza contro morte si effettuano solo a 0 PF.")
		stati_morte = stato.setdefault("tiri_salvezza_morte", {})
		tiro_morte = motore_regole.StatoTiriSalvezzaMorte(**stati_morte.get(eroe["nome"], {}))
		esito = tiro_morte.tiro_salvezza_morte()
		stati_morte[eroe["nome"]] = asdict(tiro_morte)
		if tiro_morte.rialzato:
			eroe["pf_attuali"] = 1
		segna_pf_autorevoli(avventura, eroe)
		if tiro_morte.morto:
			eroe["deceduto"] = True
			eroe["avventura_morte"] = avventura.get("titolo", "Avventura corrente")
		return f"{eroe['nome']}: {esito.dettaglio} (successi {tiro_morte.successi}/3, fallimenti {tiro_morte.fallimenti}/3)."
	if azione == "riposo":
		if len(parti) not in (4, 5) or parti[2].lower() not in ("breve", "lungo"):
			raise ValueError("Uso: /regola riposo breve \"Nome PG\" <dadi vita> | riposo lungo \"Nome PG\"")
		tipo_riposo, nome = parti[2].lower(), parti[3]
		eroe = next((p for p in eroi_party if p["nome"].casefold() == nome.casefold()), None)
		if eroe is None:
			raise ValueError("Personaggio non trovato nel party.")
		if eroe.get("deceduto"):
			raise ValueError("Un personaggio deceduto non può beneficiare di un riposo.")
		riposi = stato.setdefault("riposi", {})
		riposo = riposi.setdefault(eroe["nome"], {"dadi_vita": max(1, int(eroe.get("livello", 1)))})
		slot_massimi = (
			slot_incantesimi(eroe["classe"], int(eroe.get("livello", 1)), bool(eroe.get("immortale", False)))
			if slot_incantesimi else {}
		)
		personaggio_5e = {
			"pf": int(eroe.get("pf_attuali", 0)),
			"pf_massimi": int(eroe.get("pf_max", 1)),
			"dadi_vita": int(riposo["dadi_vita"]),
			"dadi_per_livello": f"1d{dati_classe(eroe['classe']).get('dado_vita', 8)}",
			"modificatore_costituzione": modificatore_5e(eroe.get("costituzione", 10)),
			"livello": int(eroe.get("livello", 1)),
			"slot_incantesimo": {str(cerchio): quantita for cerchio, quantita in slot_massimi.items()},
			"slot_incantesimo_massimi": {str(cerchio): quantita for cerchio, quantita in slot_massimi.items()},
			"slot_incantesimo_usati": dict(eroe.get("slot_usati", {})),
		}
		if tipo_riposo == "breve":
			if len(parti) != 5:
				raise ValueError("Specifica quanti dadi vita spendere nel riposo breve.")
			aggiornato, esito = motore_regole.riposo_breve(personaggio_5e, int(parti[4]))
		else:
			if len(parti) != 4:
				raise ValueError("Il riposo lungo non accetta un numero di dadi vita.")
			aggiornato, esito = motore_regole.riposo_lungo(personaggio_5e)
		eroe["pf_attuali"] = aggiornato["pf"]
		riposo["dadi_vita"] = aggiornato["dadi_vita"]
		if tipo_riposo == "lungo":
			eroe["slot_usati"] = aggiornato["slot_incantesimo_usati"]
			segna_pf_autorevoli(avventura, eroe)
		return f"{eroe['nome']}: {esito.dettaglio} PF {eroe['pf_attuali']}/{eroe['pf_max']}; dadi vita disponibili {riposo['dadi_vita']}."
	raise ValueError("Sottocomando /regola non riconosciuto.")
