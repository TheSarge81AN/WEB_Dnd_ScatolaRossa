"""Catalogo delle regole aggiuntive selezionabili per avventura.

Le opzioni usano risoluzioni deterministiche parziali tramite `/regola`; il DM AI
resta responsabile delle conseguenze narrative e delle procedure non simulate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RegolaAggiuntiva:
    id: str
    titolo: str
    descrizione: str
    istruzione_dm: str
    compatibilita: str = "Meccaniche 5e (riferimento SRD 5.2.1)"
    implementazione: str = "deterministica"
    motore: str = ""

    def per_interfaccia(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "titolo": self.titolo,
            "descrizione": self.descrizione,
            "compatibilita": self.compatibilita,
            "implementazione": self.implementazione,
        }


class CatalogoRegoleAggiuntive:
    FONTE_5E = "System Reference Document 5.2.1 (SRD 5.2.1), CC BY 4.0"
    URL_5E = "https://www.dndbeyond.com/srd"
    ATTRIBUZIONE_5E = (
        "This work includes material from the System Reference Document 5.2.1 (\"SRD 5.2.1\") "
        "by Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 is "
        "licensed under the Creative Commons Attribution 4.0 International License, available at "
        "https://creativecommons.org/licenses/by/4.0/legalcode."
    )

    FONTE_BASIC_FANTASY = "Basic Fantasy RPG, di Chris Gonnerman e collaboratori (CC BY-SA 4.0)"
    URL_BASIC_FANTASY = "https://www.basicfantasy.org/downloads.html"
    URL_LICENZA_BASIC_FANTASY = "https://creativecommons.org/licenses/by-sa/4.0/"

    REGOLE = (
        RegolaAggiuntiva(
            id="iniziativa_5e",
            titolo="Iniziativa 5e",
            descrizione="Calcolo d20 + modificatore DES dalla scheda; avvio manuale con /regola iniziativa.",
            istruzione_dm=(
                "Avvia l'iniziativa solo all'inizio di un incontro con /regola iniziativa; non generarla "
                "automaticamente a ogni turno. Il motore ricava il modificatore dalla Destrezza in scheda."
            ),
            implementazione="Deterministica su richiesta; modificatore DES ricavato dalla scheda",
            motore="iniziativa_5e",
        ),
        RegolaAggiuntiva(
            id="attacco_danno_5e",
            titolo="Attacco e danno 5e",
            descrizione="Calcoli separati con modificatore e CA inseriti; i danni critici raddoppiano i dadi con l'opzione critico.",
            istruzione_dm=(
                "Usa /regola attacco per il tiro per colpire e /regola danno per i danni. "
                "Dopo un critico confermato, specifica critico al comando danno; il motore non collega "
                "automaticamente i due comandi e non ricava bonus dalla scheda."
            ),
            implementazione="Deterministica via /regola; calcoli separati, bonus forniti dall'utente",
            motore="attacco_5e,danno_5e",
        ),
        RegolaAggiuntiva(
            id="salvezze_abilita_5e",
            titolo="Tiri salvezza e prove di abilità 5e",
            descrizione="Calcolo d20 + modificatore fornito contro CD; competenze e bonus non sono ricavati dalla scheda.",
            istruzione_dm=(
                "Usa /regola salvezza o /regola prova con modificatore e CD corretti. "
                "Il motore non determina competenze o modificatori del personaggio."
            ),
            implementazione="Deterministica via /regola; modificatore e CD forniti dall'utente",
            motore="salvezza_5e,prova_abilita_5e",
        ),
        RegolaAggiuntiva(
            id="morte_5e",
            titolo="Tiri salvezza contro morte 5e",
            descrizione="Gestisce tiri, danni subiti a 0 PF, stabilizzazione e rialzo; il danno critico va indicato.",
            istruzione_dm=(
                "Usa /regola morte per il tiro, /regola stabilizza per il tentativo di Medicina e "
                "/regola applica-danno per il danno; specifica critico quando applicabile."
            ),
            implementazione="Deterministica via /regola; tiro di Medicina inserito dall'utente",
            motore="StatoTiriSalvezzaMorte",
        ),
        RegolaAggiuntiva(
            id="condizioni_5e",
            titolo="Condizioni di stato 5e",
            descrizione="Registra e rimuove le 15 condizioni standard; effetti meccanici e livelli di esaustione restano al DM.",
            istruzione_dm=(
                "Registra o rimuovi le condizioni con /regola condizione. Applica anche i loro effetti "
                "alle azioni e ai tiri: il motore conserva la condizione ma non simula tali effetti né i livelli di esaustione."
            ),
            implementazione="Registrazione deterministica; effetti adjudicati dal DM AI",
            motore="applica_condizione,rimuovi_condizione",
        ),
        RegolaAggiuntiva(
            id="riposo_5e",
            titolo="Riposo breve e lungo 5e",
            descrizione="Recupero PF, dadi vita e slot con procedure semplificate, tramite /regola riposo.",
            istruzione_dm=(
                "Usa /regola riposo breve o lungo; il motore applica recupero e limiti dei dadi vita. "
                "Non attribuire recuperi ulteriori."
            ),
            implementazione="Deterministica via /regola; riposo lungo semplificato",
            motore="riposo_breve,riposo_lungo",
        ),
        RegolaAggiuntiva(
            id="sorpresa_iniziativa",
            titolo="Sorpresa e iniziativa Basic Fantasy",
            descrizione="Adattamento homebrew deterministico, avviato manualmente con /regola sorpresa.",
            istruzione_dm=(
                "Tira sorpresa e iniziativa solo all'inizio di un incontro potenzialmente inatteso, "
                "usando /regola sorpresa. Il lato non sorpreso agisce nel round di sorpresa; per la "
                "procedura completa di round, il DM gestisce le conseguenze narrative."
            ),
            compatibilita="Basic Fantasy RPG (homebrew)",
            implementazione="Deterministica su richiesta; procedure d'incontro completate dal DM AI",
            motore="sorpresa_iniziativa_basic_fantasy",
        ),
        RegolaAggiuntiva(
            id="abilita_ladro",
            titolo="Abilità del Ladro in percentuale",
            descrizione="Adattamento homebrew; /regola ladro risolve su d100 la percentuale fornita.",
            istruzione_dm=(
                "Quando un Ladro usa un'abilità percentuale, usa /regola ladro con la percentuale "
                "riportata sulla scheda e applica il risultato; il motore non sceglie l'abilità né la soglia."
            ),
            compatibilita="Basic Fantasy RPG (homebrew)",
            implementazione="Deterministica via /regola; soglia fornita dall'utente",
            motore="abilita_ladro_basic_fantasy",
        ),
    )

    @classmethod
    def per_interfaccia(cls) -> list[dict[str, Any]]:
        return [regola.per_interfaccia() for regola in cls.REGOLE]

    @classmethod
    def normalizza_selezione(cls, selezionate: Any) -> list[str]:
        if selezionate is None:
            return []
        if not isinstance(selezionate, list):
            raise ValueError("Le regole aggiuntive devono essere inviate come elenco.")

        regole_disponibili = {regola.id for regola in cls.REGOLE}
        selezione: list[str] = []

        for regola_id in selezionate:
            if not isinstance(regola_id, str) or regola_id not in regole_disponibili:
                raise ValueError("È stata selezionata una regola aggiuntiva non valida.")
            if regola_id not in selezione:
                selezione.append(regola_id)

        return selezione

    @classmethod
    def istruzioni_per_dm(cls, selezionate: Any) -> str:
        ids = cls.normalizza_selezione(selezionate)
        if not ids:
            return ""

        regole = {regola.id: regola for regola in cls.REGOLE}
        dettagli = []

        for regola_id in ids:
            regola = regole[regola_id]
            riga = f"- {regola.titolo}: {regola.istruzione_dm}"
            if regola.motore:
                riga += f" Motore deterministico: {regola.motore}."
            dettagli.append(riga)

        return (
            "\nREGOLE AGGIUNTIVE OPZIONALI ATTIVATE PER QUESTA AVVENTURA.\n"
            "Le opzioni hanno copertura parziale: i calcoli supportati sono deterministici via /regola, "
            "mentre scelta dei modificatori, flusso di combattimento e conseguenze non simulate restano al DM.\n"
            f"Fonte di riferimento: {cls.FONTE_5E} ({cls.URL_5E}).\n"
            f"Attribuzione SRD richiesta: {cls.ATTRIBUZIONE_5E}\n"
            f"Fonte Basic Fantasy: {cls.FONTE_BASIC_FANTASY} "
            f"({cls.URL_BASIC_FANTASY}; licenza {cls.URL_LICENZA_BASIC_FANTASY}).\n"
            "In caso di conflitto con il modulo caricato, dai priorità al modulo e segnala "
            "l'eventuale decisione al gruppo.\n\n"
            + "\n".join(dettagli)
            + "\n"
        )
