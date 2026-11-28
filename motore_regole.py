"""Motore deterministico per regole D&D 5e e adattamenti Basic Fantasy RPG.

Questo modulo isola i calcoli meccanici dal DM AI: i tiri, i confronti,
le condizioni e i riposi producono esiti strutturati e verificabili.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional


DICE_PATTERN = re.compile(
    r"^\s*(\d*)\s*d\s*(\d+)\s*(?:([+-])\s*(\d+))?\s*$",
    re.IGNORECASE,
)


@dataclass
class EsitoTiro:
    """Risultato strutturato di una risoluzione meccanica."""

    tipo: str
    dadi: list[int]
    modificatore: int = 0
    totale: int = 0
    successo: Optional[bool] = None
    dettaglio: str = ""
    metadati: dict[str, Any] = field(default_factory=dict)

    def per_registrazione(self) -> dict[str, Any]:
        return {
            "tipo": self.tipo,
            "dadi": self.dadi,
            "modificatore": self.modificatore,
            "totale": self.totale,
            "successo": self.successo,
            "dettaglio": self.dettaglio,
            "metadati": self.metadati,
        }


def _rng(rng: Optional[random.Random]) -> random.Random:
    return rng if rng is not None else random.Random()


def lancia_dadi(espressione: str, rng: Optional[random.Random] = None) -> EsitoTiro:
    """Lancia un'espressione nella forma `NdM`, `NdM+K` oppure `NdM-K`."""

    match = DICE_PATTERN.match(espressione)
    if not match:
        raise ValueError(f"Espressione dado non valida: {espressione!r}")

    quantita = int(match.group(1) or 1)
    facce = int(match.group(2))
    segno = -1 if match.group(3) == "-" else 1
    modificatore = segno * int(match.group(4) or 0)

    if not 1 <= quantita <= 100:
        raise ValueError("Il numero di dadi deve essere compreso tra 1 e 100.")
    if not 2 <= facce <= 1000:
        raise ValueError("Il numero di facce deve essere compreso tra 2 e 1000.")

    generatore = _rng(rng)
    dadi = [generatore.randint(1, facce) for _ in range(quantita)]
    totale = sum(dadi) + modificatore

    return EsitoTiro(
        tipo="dadi",
        dadi=dadi,
        modificatore=modificatore,
        totale=totale,
        dettaglio=f"{espressione}: {dadi} {modificatore:+d} = {totale}",
        metadati={"espressione": espressione, "facce": facce},
    )


def _tiro_d20(
    vantaggio: str = "normale",
    rng: Optional[random.Random] = None,
) -> tuple[int, list[int]]:
    generatore = _rng(rng)

    if vantaggio not in {"normale", "vantaggio", "svantaggio"}:
        raise ValueError("vantaggio deve essere 'normale', 'vantaggio' o 'svantaggio'.")

    primo = generatore.randint(1, 20)

    if vantaggio == "normale":
        return primo, [primo]

    secondo = generatore.randint(1, 20)
    risultato = max(primo, secondo) if vantaggio == "vantaggio" else min(primo, secondo)
    return risultato, [primo, secondo]


def iniziativa_5e(
    partecipanti: Iterable[Mapping[str, Any]],
    rng: Optional[random.Random] = None,
) -> list[dict[str, Any]]:
    """Calcola l'iniziativa D&D 5e: d20 + modificatore di iniziativa."""

    generatore = _rng(rng)
    esiti: list[dict[str, Any]] = []

    for partecipante in partecipanti:
        nome = str(partecipante.get("nome", "Partecipante"))
        modificatore = int(partecipante.get("iniziativa", 0))
        tiro = generatore.randint(1, 20)
        totale = tiro + modificatore

        esiti.append(
            {
                "nome": nome,
                "tiro": tiro,
                "modificatore": modificatore,
                "totale": totale,
                "esito": EsitoTiro(
                    tipo="iniziativa_5e",
                    dadi=[tiro],
                    modificatore=modificatore,
                    totale=totale,
                    dettaglio=f"{nome}: d20({tiro}) + {modificatore} = {totale}",
                ).per_registrazione(),
            }
        )

    esiti.sort(key=lambda voce: (voce["totale"], generatore.random()), reverse=True)
    return esiti


def attacco_5e(
    bonus_attacco: int,
    classe_armatura: int,
    vantaggio: str = "normale",
    rng: Optional[random.Random] = None,
) -> EsitoTiro:
    """Risolve un attacco D&D 5e contro una CA."""

    tiro, dadi = _tiro_d20(vantaggio, rng)
    totale = tiro + bonus_attacco

    if tiro == 20:
        successo = True
        dettaglio = "Colpo critico naturale."
    elif tiro == 1:
        successo = False
        dettaglio = "Fallimento critico naturale."
    else:
        successo = totale >= classe_armatura
        dettaglio = f"d20({tiro}) + {bonus_attacco} = {totale} contro CA {classe_armatura}."

    return EsitoTiro(
        tipo="attacco_5e",
        dadi=dadi,
        modificatore=bonus_attacco,
        totale=totale,
        successo=successo,
        dettaglio=dettaglio,
        metadati={
            "classe_armatura": classe_armatura,
            "critico": tiro == 20,
            "fallimento_critico": tiro == 1,
            "vantaggio": vantaggio,
        },
    )


def danno_5e(
    espressione: str,
    tipo_danno: str = "fisico",
    resistenze: Iterable[str] = (),
    immunita: Iterable[str] = (),
    vulnerabilita: Iterable[str] = (),
    rng: Optional[random.Random] = None,
    critico: bool = False,
) -> EsitoTiro:
    """Calcola i danni, applicando critici, resistenze, immunità e vulnerabilità."""

    tiro = lancia_dadi(espressione, rng)
    dadi = list(tiro.dadi)
    if critico:
        generatore = _rng(rng)
        dadi.extend(generatore.randint(1, tiro.metadati["facce"]) for _ in tiro.dadi)
    danno_base = sum(dadi) + tiro.modificatore
    danno = danno_base
    tipo = tipo_danno.lower()

    if tipo in {item.lower() for item in immunita}:
        danno = 0
        moltiplicatore = 0
    elif tipo in {item.lower() for item in resistenze}:
        danno = danno // 2
        moltiplicatore = 0.5
    elif tipo in {item.lower() for item in vulnerabilita}:
        danno *= 2
        moltiplicatore = 2
    else:
        moltiplicatore = 1

    return EsitoTiro(
        tipo="danno_5e",
        dadi=dadi,
        modificatore=tiro.modificatore,
        totale=danno,
        dettaglio=(
            f"Danno base {danno_base}{' (critico)' if critico else ''}; tipo {tipo_danno}; "
            f"danno finale {danno}."
        ),
        metadati={
            "danno_base": danno_base,
            "tipo_danno": tipo_danno,
            "moltiplicatore": moltiplicatore,
            "critico": critico,
        },
    )


def salvezza_5e(
    modificatore: int,
    classe_difficolta: int,
    vantaggio: str = "normale",
    rng: Optional[random.Random] = None,
) -> EsitoTiro:
    """Risolve un tiro salvezza D&D 5e contro una CD."""

    tiro, dadi = _tiro_d20(vantaggio, rng)
    totale = tiro + modificatore
    successo = totale >= classe_difficolta

    return EsitoTiro(
        tipo="salvezza_5e",
        dadi=dadi,
        modificatore=modificatore,
        totale=totale,
        successo=successo,
        dettaglio=(
            f"d20({tiro}) + {modificatore} = {totale} "
            f"contro CD {classe_difficolta}."
        ),
        metadati={"classe_difficolta": classe_difficolta, "vantaggio": vantaggio},
    )


def prova_abilita_5e(
    modificatore: int,
    classe_difficolta: int,
    vantaggio: str = "normale",
    rng: Optional[random.Random] = None,
) -> EsitoTiro:
    """Risolve una prova di abilità D&D 5e contro una CD."""

    tiro, dadi = _tiro_d20(vantaggio, rng)
    totale = tiro + modificatore
    successo = totale >= classe_difficolta

    return EsitoTiro(
        tipo="prova_abilita_5e",
        dadi=dadi,
        modificatore=modificatore,
        totale=totale,
        successo=successo,
        dettaglio=(
            f"d20({tiro}) + {modificatore} = {totale} "
            f"contro CD {classe_difficolta}."
        ),
        metadati={"classe_difficolta": classe_difficolta, "vantaggio": vantaggio},
    )


@dataclass
class StatoTiriSalvezzaMorte:
    """Stato dei tiri salvezza contro morte D&D 5e."""

    successi: int = 0
    fallimenti: int = 0
    stabile: bool = False
    morto: bool = False
    rialzato: bool = False

    def subisci_danno(self, critico: bool = False) -> None:
        """Registra il danno subito a 0 PF e aggiorna stabilizzazione/morte."""

        if self.morto or self.rialzato:
            raise ValueError("Lo stato dei tiri salvezza contro morte è già concluso.")
        if self.stabile:
            self.successi = 0
            self.fallimenti = 0
        self.stabile = False
        self.fallimenti = min(3, self.fallimenti + (2 if critico else 1))
        if self.fallimenti >= 3:
            self.morto = True

    def tiro_salvezza_morte(
        self,
        rng: Optional[random.Random] = None,
    ) -> EsitoTiro:
        """Esegue un tiro salvezza contro morte e aggiorna lo stato."""

        if self.morto or self.rialzato or self.stabile:
            raise ValueError("Il personaggio non può effettuare altri tiri salvezza contro morte.")

        generatore = _rng(rng)
        tiro = generatore.randint(1, 20)

        if tiro == 20:
            self.rialzato = True
            self.successi = 0
            self.fallimenti = 0
            esito = "Il personaggio recupera 1 PF e torna cosciente."
        elif tiro == 1:
            self.fallimenti = min(3, self.fallimenti + 2)
            esito = "Fallimento critico: due fallimenti registrati."
        elif tiro >= 10:
            self.successi += 1
            esito = "Successo registrato."
        else:
            self.fallimenti = min(3, self.fallimenti + 1)
            esito = "Fallimento registrato."

        if self.successi >= 3:
            self.stabile = True
            esito += " Il personaggio è stabilizzato."
        if self.fallimenti >= 3:
            self.morto = True
            esito += " Il personaggio muore."

        return EsitoTiro(
            tipo="tiro_salvezza_morte_5e",
            dadi=[tiro],
            totale=tiro,
            successo=tiro >= 10 or tiro == 20,
            dettaglio=esito,
            metadati={
                "successi": self.successi,
                "fallimenti": self.fallimenti,
                "stabile": self.stabile,
                "morto": self.morto,
                "rialzato": self.rialzato,
            },
        )


CONDIZIONI_5E = {
    "accecato",
    "affascinato",
    "assordato",
    "afferrato",
    "esausto",
    "spaventato",
    "impedito",
    "incapacitato",
    "invisibile",
    "paralizzato",
    "pietrificato",
    "avvelenato",
    "prono",
    "svenuto",
    "stordito",
    "vincolato",
}


def applica_condizione(stato: Mapping[str, Any], condizione: str) -> dict[str, Any]:
    """Applica una condizione D&D 5e a uno stato personaggio."""

    condizione = condizione.lower()
    if condizione not in CONDIZIONI_5E:
        raise ValueError(f"Condizione non supportata: {condizione}")

    nuovo_stato = dict(stato)
    condizioni = set(nuovo_stato.get("condizioni", []))
    condizioni.add(condizione)
    nuovo_stato["condizioni"] = sorted(condizioni)
    return nuovo_stato


def rimuovi_condizione(stato: Mapping[str, Any], condizione: str) -> dict[str, Any]:
    """Rimuove una condizione D&D 5e da uno stato personaggio."""

    condizione = condizione.lower()
    if condizione not in CONDIZIONI_5E:
        raise ValueError(f"Condizione non supportata: {condizione}")
    nuovo_stato = dict(stato)
    condizioni = set(nuovo_stato.get("condizioni", []))
    condizioni.discard(condizione)
    nuovo_stato["condizioni"] = sorted(condizioni)
    return nuovo_stato


def riposo_breve(
    personaggio: Mapping[str, Any],
    dadi_vita_usati: int,
    rng: Optional[random.Random] = None,
) -> tuple[dict[str, Any], EsitoTiro]:
    """Esegue un riposo breve D&D 5e usando dadi vita disponibili."""

    if dadi_vita_usati < 0:
        raise ValueError("Il numero di dadi vita usati non può essere negativo.")

    dadi_disponibili = max(0, int(personaggio.get("dadi_vita", 0)))
    livello = max(1, int(personaggio.get("livello", dadi_disponibili or 1)))
    dadi_vita = min(livello, dadi_disponibili)
    dadi_vita_usati = min(dadi_vita_usati, dadi_vita)

    if dadi_vita_usati == 0:
        esito = EsitoTiro(
            tipo="riposo_breve_5e",
            dadi=[],
            totale=0,
            dettaglio="Nessun dado vita speso.",
        )
        return dict(personaggio), esito

    dadi_per_livello = str(personaggio.get("dadi_per_livello", "1d8"))
    modificatore_costituzione = int(personaggio.get("modificatore_costituzione", 0))
    generatore = _rng(rng)
    pf_recuperati = 0
    dadi = []

    for _ in range(dadi_vita_usati):
        tiro = lancia_dadi(dadi_per_livello, generatore)
        dadi.extend(tiro.dadi)
        pf_recuperati += max(1, tiro.totale + modificatore_costituzione)

    aggiornato = dict(personaggio)
    pf_attuali = int(aggiornato.get("pf", 0))
    pf_massimi = int(aggiornato.get("pf_massimi", pf_attuali))
    aggiornato["pf"] = min(pf_massimi, pf_attuali + pf_recuperati)
    aggiornato["dadi_vita"] = dadi_vita - dadi_vita_usati

    esito = EsitoTiro(
        tipo="riposo_breve_5e",
        dadi=dadi,
        modificatore=modificatore_costituzione,
        totale=pf_recuperati,
        dettaglio=(
            f"Recuperati {pf_recuperati} PF con {dadi_vita_usati} dadi vita."
        ),
        metadati={
            "pf_prima": pf_attuali,
            "pf_dopo": aggiornato["pf"],
            "dadi_vita_rimanenti": aggiornato["dadi_vita"],
        },
    )
    return aggiornato, esito


def riposo_lungo(personaggio: Mapping[str, Any]) -> tuple[dict[str, Any], EsitoTiro]:
    """Esegue un riposo lungo D&D 5e semplificato e deterministico."""

    aggiornato = dict(personaggio)
    pf_massimi = int(aggiornato.get("pf_massimi", aggiornato.get("pf", 0)))
    livello = max(1, int(aggiornato.get("livello", 1)))
    dadi_vita = min(livello, max(0, int(aggiornato.get("dadi_vita", 0))))

    dadi_recuperati = max(1, livello // 2)
    aggiornato["pf"] = pf_massimi
    aggiornato["dadi_vita"] = min(livello, dadi_vita + dadi_recuperati)

    if "slot_incantesimo_massimi" in aggiornato:
        aggiornato["slot_incantesimo"] = dict(aggiornato["slot_incantesimo_massimi"])
    elif "slot_incantesimo" in aggiornato:
        aggiornato["slot_incantesimo"] = dict(aggiornato["slot_incantesimo"])
    if "slot_incantesimo_usati" in aggiornato:
        aggiornato["slot_incantesimo_usati"] = {}

    esito = EsitoTiro(
        tipo="riposo_lungo_5e",
        dadi=[],
        totale=pf_massimi,
        dettaglio=(
            f"PF ripristinati a {pf_massimi}; recuperati {dadi_recuperati} dadi vita."
        ),
        metadati={
            "pf": pf_massimi,
            "dadi_vita": aggiornato["dadi_vita"],
            "slot_incantesimo_ripristinati": "slot_incantesimo" in aggiornato,
        },
    )
    return aggiornato, esito


def sorpresa_iniziativa_basic_fantasy(
    rng: Optional[random.Random] = None,
) -> dict[str, Any]:
    """Adattamento homebrew Basic Fantasy: sorpresa e iniziativa per lato."""

    generatore = _rng(rng)
    sorpresa_eroi = generatore.randint(1, 6)
    sorpresa_nemici = generatore.randint(1, 6)
    iniziativa_eroi = generatore.randint(1, 6)
    iniziativa_nemici = generatore.randint(1, 6)

    return {
        "sorpresa": {
            "eroi": sorpresa_eroi,
            "nemici": sorpresa_nemici,
            "eroi_sorpresi": sorpresa_eroi <= 2,
            "nemici_sorpresi": sorpresa_nemici <= 2,
        },
        "iniziativa": {
            "eroi": iniziativa_eroi,
            "nemici": iniziativa_nemici,
            "prima_mossa": (
                "eroi" if iniziativa_eroi > iniziativa_nemici
                else "nemici" if iniziativa_nemici > iniziativa_eroi
                else "simultanea"
            ),
        },
    }


def abilita_ladro_basic_fantasy(
    percentuale: int,
    rng: Optional[random.Random] = None,
) -> EsitoTiro:
    """Adattamento homebrew Basic Fantasy: abilità del Ladro su d100."""

    if not 0 <= percentuale <= 100:
        raise ValueError("La percentuale deve essere compresa tra 0 e 100.")

    generatore = _rng(rng)
    tiro = generatore.randint(1, 100)
    successo = tiro <= percentuale

    return EsitoTiro(
        tipo="abilita_ladro_basic_fantasy",
        dadi=[tiro],
        totale=tiro,
        successo=successo,
        dettaglio=f"d100({tiro}) contro {percentuale}%.",
        metadati={"percentuale": percentuale},
    )
