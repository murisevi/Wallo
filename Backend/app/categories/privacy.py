"""What may leave Wallo: the name of a shop, and nothing else.

It does not say which category a movement has. In doubt the name stays, and what was
bought there waits until the user says it.

The only number that a name can have is one of three digits at most in its first word,
because some brands do. Accounts and hidden cards are looked for before taking anything
away, so that none of their letters stay behind.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from itertools import combinations

from app.categories.merchant_name import (
    MONEY_SENDING_MCC,
    find_name,
    fold,
    is_paid_through_a_gateway,
    names_a_business,
    words_of,
)

_S = r"[\W_]*"  # What can separate the characters of an account or of a card
_ACCOUNT = re.compile(
    # The country and two digits. Then four letters and a number, or a long number.
    rf"(?:(?<![A-Z0-9])[A-Z]{_S}[A-Z]{_S}|[A-Z]{{2}})\d{_S}\d"
    rf"(?:(?:{_S}[A-Z]){{4}}{_S}\d|(?:(?:{_S}[A-Z]){{0,4}}{_S}\d){{8}})"
    # The same, with the country stuck to something else.
    rf"|\d{_S}\d(?:{_S}[A-Z]){{4}}(?:{_S}\d){{8}}"
)
_MASK = r"[*•●∙·⋅‧■▪█×∗]"  # noqa: RUF001
_MASKS = rf"(?:{_MASK}(?:(?!{_MASK})[\W_])*){{2,}}"
_HIDDEN_CARD = re.compile(
    rf"{_MASKS}\d|\d(?:(?!{_MASK})[\W_])*{_MASKS}"
    rf"|(?!\*){_MASK}{_S}\d|\*{_S}\d{{2,6}}(?![A-Z0-9])"
    rf"|(?<![A-Z])X{{2,}}{_S}\d|\d{_S}X{{2,}}(?![A-Z])"
)
# The first word, with a number that does not go on in the next one.
_FIRST_WORD = r"[^\d\s_*]*(?:\d{1,3}(?![\W_]*\d)[^\d\s_*]*)?(?=[\s_*]|$)"
_NAME = re.compile(rf"{_FIRST_WORD}\D*")

# Money sent to somebody, whatever the code of the bank or the kind of shop say. The
# texts have neither accents nor punctuation.
_TO_A_PERSON = re.compile(
    r"\bBIZUM|MOBILE ?PAY|\bVIPPS|\bSWISH\b|\bTWINT\b|\bMB ?WAY\b|\bBLIK\b"
    r"|\b(?:WERO|TIKKIE|PAYLIB|LYDIA|SATISPAY|KWITT|TWYP|VENMO|ZELLE|CASH APP)\b"
    r"|\b(?:A|EN) FAVOR DE\b|\bTRANSFERENCIA|\bTRASPASO\b|\bTRANSF\b|\bTRF\b"
    r"|^(?:TRANSFER|TO|TILL?|PARA|AAN|NAAR|POUR|DLA)\b|\bSEPA CREDIT"
    r"|\bFASTER PAYMENT|\bVIREMENT\b|^VIR\b|UE?BERWEISUNG|\bBONIFICO\b"
    r"|\bOVERBOEKING|\bOVERFOR(?:SEL|ING)|\bPRZELEW|\bNA TELEFON\b|\bTILISIIRTO\b"
    r"|\bINSTANT PAYMENT|\b(?:PAGO|PAGAMENTO|PAIEMENT) (?:INMEDIAT|I[NS]*TANT)"
    # Paid or sent, maybe how, and to whom.
    r"|\b(?:PAG(?:OS?|ADO|AMENTO)|ENVI(?:O|ADO)|PAYMENT|PAID|SENT|TRANSFER"
    r"|\w*BETAL(?:ING|T)|SENDT|\w*ZAHLUNG|PAIEMENT|PAYE)"
    r"(?: (?:CON|COM|POR|PER|PAR|VIA|MIT|MED|MOVIL|MOVEL|MOBILE?|HANDY|POS|TARJ|TARJETA"
    r"|CARTAO|CARTE|CB))*"
    r" (?:AL?(?= \w\w)|PARA|TO|FROM|TILL?|FRA|AN|AAN|NAAR|POUR)\b"
    r"|\b(?:REGALO|GIFT|CADEAU|GESCHENK|PRESTAMO|DEVOLUCION)"
    r" (?:AL?|PARA|FOR|POUR|FUR)\b|\bPLATBA(?: KARTOU)? PRO\b"
    r"|\bCOMPRA A(?= \w\w)|^(?:YOU )?(?:PAID|SENT)\b"
    # Money, and not something bought with it.
    r"|\b(?:DINERO|DINHEIRO|DENARO|MONEY|GELD|ARGENT)\b|\bGELDANFORDERUNG|\bPENGE"
    r"|\bBETAALVERZOEK|\bGASTOS? COMPARTID|\bDIVIDIR\b|\bSPLIT (?:BILL|WITH)\b"
    # Who receives it.
    r"|\bBENEFICIA|\bDESTINATA(?:RIO|IRE)\b|\bRECIPIENT\b|\bPAYEE\b|\bEMPFAE?NGER\b"
    r"|\bBEGUE?NSTIG|\bONTVANGER\b|\bMODTAGER\b|\bMOTTAKER\b|\bMOTTAGARE\b"
    r"|\bSAAJA\b|\bODBIORCA\b|\bPRIJEMCE\b"
)

# The same, said as banks do: "entre particulares", "person to person", "friends and
# family"… One of these words alone is not enough, because some shops have them.
_FRIENDS = (
    r"(?:FRIENDS?|AMIG[OA]S?|AMIS?|AMIC[OI]|FREUNDE?N?|VRIEND(?:EN)?|VENNER|VANNER"
    r"|KAVERI\w*|YSTAVA\w*|ZNAJOM\w*|PRATEL\w*|PROCHES?)"
)
_FAMILY = r"(?:FAMI(?:L|GLI)\w*|PARENTI|PERHE|RODZIN\w*|RODIN\w*)"
_SOMEBODY = (
    rf"(?:{_FRIENDS}|PERSON\w*|PERSOON|PESSOAS?|PEERS?|INDIVIDUALS?|PRIVAT\w*|OSOB\w*)"
)
_BETWEEN_PEOPLE = re.compile(
    r"\bP ?2 ?P|\bC ?2 ?C\b|PARTICUL|\bPRIVATPERSON|\bPRIVATE (?:PERSON|SELLER)\b"
    r"|\bPERSONAL PAYMENT\b|YKSITYISHENKILO|\bHENKILOLTA\b|\b(?:KAVERI|YSTAVA)LLE\b"
    r"|\bOSOB\w* PRYWATN|\bSOUKROM\w* OSOB"
    r"|\b(?:ENTRE|BETWEEN|AMONG|TRA|FRA|TUSSEN|ONDER|UNTER|ZWISCHEN|MELL[AEO][MN]|MIEDZY"
    rf"|MEZI) {_SOMEBODY}\b"
    rf"|\b{_SOMEBODY} ?(?:2|TO|AL?|ZU|AN|TOT|NAAR|TILL?) ?{_SOMEBODY}\b"
    r"|\b(?:TO|AL?|AN|AAN|TILL?|POUR|PARA|DLA) (?:\w{1,3} |EINEN )?"
    rf"{_SOMEBODY}\b"
    rf"|\b{_FRIENDS} (?:\w{{1,3}} )?{_FAMILY}\b|\b{_FAMILY} (?:\w{{1,3}} )?{_FRIENDS}\b"
)

# Whoever works alone gets paid through these, in their own name.
_SMALL_SELLERS = re.compile(
    r"\b(?:SUMUP|I?ZETTLE|SQUARE|MYPOS|FLATPAY|PAYPAL|STRIPE|VIVA ?WALLET)"
)
# The same, in short. A shop can also be called that, but there is no way to know.
_SHORT_GATEWAY = re.compile(r"(?:SP|SQ|PP|IZ|CCV|NYX|TST)\b")


def without_numbers(source: str) -> str:
    """A name without the words that have numbers: dates, amounts, references…

    It is empty if the first word has more than the number of a brand.
    """
    text = fold(source)
    first = re.match(_FIRST_WORD, text)
    if not first:
        return ""
    others = re.split(r"([\s_*]+)", text[first.end() :])
    kept = [word for word in others if not re.search(r"\d", word)]
    return "".join([first[0], *kept]).rstrip(" _*")


def may_leave(
    name: str,
    *,
    source: str = "",
    originals: Iterable[str] = (),
    mcc: str | None = None,
    is_bill: bool = False,
    people: Iterable[str] = (),
) -> bool:
    """Whether the clean name of a shop can be sent.

    ``source`` is that name before cleaning it, ``originals`` each text that the bank
    wrote, wherever the name comes from, and ``people`` the names of the holder of the
    account.
    """
    texts = [fold(text) for text in (*originals, source or name)]
    # Without what goes before and after the name, like the card that paid.
    names = [find_name(text, with_city=True) for text in texts]
    sentences = [re.sub(r"[\W_]+", " ", text).strip() for text in (*texts, *names)]
    if (
        not words_of(name)
        or not _NAME.fullmatch(fold(name))
        or any(_ACCOUNT.search(text) for text in texts)
        or any("@" in text or _HIDDEN_CARD.search(text) for text in names)
        or any(_TO_A_PERSON.search(text) for text in sentences)
        or any(_BETWEEN_PEOPLE.search(text) for text in sentences)
        or mcc in MONEY_SENDING_MCC
        or _has_a_word_of(name, people)
    ):
        return False
    if not source or names_a_business(source):
        return True
    # It can be the name of a person.
    is_small = any(_SMALL_SELLERS.search(text) for text in sentences) or any(
        _is_paid_through_another(text) for text in names
    )
    return not is_small and not (is_bill and len(words_of(name)) > 1)


def _is_paid_through_another(name: str) -> bool:
    """Whoever takes the payment for others writes a star before the name of the shop.

    After it there can also be a reference, which is not a name.
    """
    return (
        is_paid_through_a_gateway(name)
        or _SHORT_GATEWAY.match(name) is not None
        or re.search(r"[A-Z]\s*\*", without_numbers(name)) is not None
    )


def _has_a_word_of(name: str, people: Iterable[str]) -> bool:
    ours = _join_words(name)
    together = max(ours, key=len, default="")
    theirs = {word for person in people for word in _join_words(person)}
    # Not the short ones, which are part of many other words.
    return not ours.isdisjoint(theirs) or any(
        len(word) >= 5 and word in together for word in theirs
    )


def _join_words(text: str) -> set[str]:
    """Its words, alone and with the next ones: "O'Neil" is also "O Neil" and "ONeil".

    Neither articles nor initials are enough on their own.
    """
    words = re.findall(r"[^\W\d_]+", fold(text))
    return {
        "".join(words[start:end])
        for start, end in combinations(range(len(words) + 1), 2)
        if words_of(" ".join(words[start:end]))
    }
