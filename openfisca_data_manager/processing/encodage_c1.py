"""Décision de la page de code d'un fichier dont les chaînes portent des caractères de contrôle C1 (0x80-0x9f).

Module PUR (bibliothèque standard seulement), copié À L'IDENTIQUE dans deux paquets qui ne dépendent pas l'un de
l'autre : ``openfisca_data_manager/processing/encodage_c1.py`` (réparation à la construction de la collection) et
``socle/encodage_c1.py`` (diagnostic ``ppg-microdata diagnose``). Toute modification se fait dans les deux.

Constat (21/12/2026) : des fichiers Stata/SPSS écrits sous Windows (cp1252) ou DOS (cp850/cp437) sont décodés en
latin1 par les lecteurs ; les octets 0x80-0x9f deviennent des caractères de contrôle C1 (``'b\\x9cuf'`` pour
``'bœuf'``, ``'ADJAM\\x90'`` pour ``'ADJAMÉ'``). Les octets d'origine se retrouvent exactement par
``valeur.encode('latin1')`` ; il reste à choisir la page qui les redécode.

« La première page qui supprime tous les C1 » ne suffit pas : ``'AUTRES  PAR\\x9cNTE'`` (ENBCV 2005) donne
``'PARœNTE'`` en cp1252 alors que la même colonne porte ``'SANS   PARENTE'``. On ouvre donc la valeur avec
CHAQUE page candidate et on COMPARE les décodages, en les notant :

Note d'un caractère dont l'octet d'origine est >= 0x80 (C1 ou non : un ``é`` latin1 devient ``Ú`` en cp850, c'est
un indice) :
  - +2 s'il appartient à :data:`ATTENDUS` (lettres accentuées et typographie du français) ;
  -  0 pour une autre lettre, ou une espace ;
  - -1 pour une autre ponctuation ; -3 pour un symbole ou autre (``£ ¥ ƒ``, dessin de cadre…) ;
  - -3 de plus si la casse jure avec les lettres voisines : minuscule suivie d'une majuscule, majuscule précédée
    d'une minuscule, minuscule dans un mot dont les autres lettres (au moins deux) sont toutes majuscules.
Note d'un mot contenant un tel caractère : +3 si sa forme normalisée (sans accents, ligatures dépliées,
majuscules) existe parmi les valeurs propres (sans C1) de la même colonne, +1 si elle existe ailleurs dans le
fichier ; +2 si c'est un mot court français (:data:`MOTS_COURTS`, « à ») ; -2 pour une lettre isolée qui n'en est
pas un (« Ö ») ; -2 si une lettre ajoutée en bord de mot forme un mot inconnu alors que le mot sans elle est connu.

Décision (par FICHIER, une seule page) :
  - une page est valide si elle décode toutes les valeurs à C1 sans erreur ni C1 résiduel ;
  - seules les valeurs qu'au moins une page rend plausibles (note > 0) comptent dans la note du fichier : une
    valeur qu'aucune page n'explique (``PAR\\x9cNTE``) n'est pas un indice et ne doit pas faire pencher le choix ;
  - les pages qui donnent exactement les mêmes décodages sont équivalentes (cp850/cp437 sur le français) : la
    première dans :data:`CANDIDATES` les représente ;
  - la meilleure est retenue si sa note totale est > 0 et dépasse la suivante d'au moins :data:`MARGE` = 2.
    Justification : 2 est l'écart minimal produit par UN caractère clairement attendu (+2) contre une lettre
    quelconque (0) ; une égalité ou un écart d'un point n'est fondé sur aucun caractère décisif ;
  - sinon : « indécidable », rien n'est réparé dans le fichier.
Puis, valeur par valeur, la page retenue n'est appliquée que si la note de la valeur est >= :data:`NOTE_VALEUR`
= 1 (au moins un indice positif net) ; sinon la valeur reste brute, marquée « indécidable (valeur) ». Ainsi
``'PARœNTE'`` (œ minuscule entre majuscules : 2 - 3 = -1) n'est jamais écrit.

Pour une valeur indécidable, ``proche`` donne les mots propres de la colonne de même longueur qui coïncident hors
des positions douteuses (``PAR?NTE`` -> ``PARENTE``) : c'est un indice pour un humain, jamais appliqué.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

CANDIDATES = ("cp1252", "cp850", "cp437", "mac_roman")
"""Pages essayées : Windows occidental, DOS Europe de l'Ouest, DOS d'origine, Macintosh. Toutes mono-octet
(un octet -> un caractère), ce qui conserve les positions."""
ATTENDUS = frozenset("éèêëàâäçùûüôöîïÿœæÉÈÊËÀÂÄÇÙÛÜÔÖÎÏŸŒÆ’‘“”«»…–—°")
MOTS_COURTS = frozenset({"à", "À", "où", "là", "çà", "ça", "dès", "ès"})
"""Mots français de moins de trois lettres contenant un caractère accentué (hors vocabulaire du fichier)."""
MARGE = 2
NOTE_VALEUR = 1
INDECIDABLE = "indécidable"
C1 = re.compile(r"[\x80-\x9f]")
_MOT = re.compile(r"[^\W\d_]+")


def a_c1(valeur: object) -> bool:
    return isinstance(valeur, str) and C1.search(valeur) is not None


def redecoder(valeur: str, page: str) -> str | None:
    """Décodage de ``valeur`` (lue à tort en latin1) par ``page`` ; ``None`` si impossible ou s'il reste des C1."""
    try:
        resultat = valeur.encode("latin1").decode(page)
    except (UnicodeEncodeError, UnicodeDecodeError):
        return None
    return None if C1.search(resultat) else resultat


def normaliser(mot: str) -> str:
    mot = mot.replace("œ", "oe").replace("Œ", "OE").replace("æ", "ae").replace("Æ", "AE")
    return "".join(c for c in unicodedata.normalize("NFKD", mot) if not unicodedata.combining(c)).upper()


def vocabulaire(valeurs) -> set[str]:
    return {normaliser(m) for v in valeurs if isinstance(v, str) and not a_c1(v) for m in _MOT.findall(v)
            if len(m) >= 3}


def _casse_jure(texte: str, i: int) -> bool:
    c = texte[i]
    avant = texte[i - 1] if i > 0 else ""
    apres = texte[i + 1] if i + 1 < len(texte) else ""
    if c.islower() and apres.isupper():
        return True
    if c.isupper() and avant.islower():
        return True
    if c.islower():
        debut, fin = i, i + 1
        while debut > 0 and texte[debut - 1].isalpha():
            debut -= 1
        while fin < len(texte) and texte[fin].isalpha():
            fin += 1
        autres = [x for j, x in enumerate(texte[debut:fin], debut) if j != i and x.isalpha() and x.lower() != x.upper()]
        if len(autres) >= 2 and all(x.isupper() for x in autres):
            return True
    return False


def noter(brut: str, decode: str, vocab_colonne: set[str], vocab_fichier: set[str]) -> int:
    """Note du décodage ``decode`` de la valeur ``brut`` (même longueur) ; voir la docstring du module."""
    positions = {i for i, c in enumerate(brut) if ord(c) >= 0x80}
    note = 0
    for i in positions:
        c = decode[i]
        cat = unicodedata.category(c)
        if c in ATTENDUS:
            note += 2
        elif cat.startswith("L") or cat == "Zs":
            note += 0
        elif cat.startswith("P"):
            note -= 1
        else:
            note -= 3
        if cat in ("Ll", "Lu") and _casse_jure(decode, i):
            note -= 3
    for m in _MOT.finditer(decode):
        touchees = positions.intersection(range(m.start(), m.end()))
        if not touchees:
            continue
        forme = normaliser(m.group())
        if m.group() in MOTS_COURTS:
            note += 2
        elif len(m.group()) == 1:
            note -= 2
        elif forme in vocab_colonne:
            note += 3
        elif forme in vocab_fichier:
            note += 1
        else:
            for bord, reste in ((m.start(), m.group()[1:]), (m.end() - 1, m.group()[:-1])):
                if bord in touchees and len(reste) >= 3 and normaliser(reste) in (vocab_colonne | vocab_fichier):
                    note -= 2
                    break
    return note


def proches(brut: str, vocab_colonne: set[str]) -> list[str]:
    """Mots propres de la colonne qui coïncident avec un mot douteux hors des positions >= 0x80."""
    trouves = []
    for m in re.finditer(r"[^\W\d_\x80-\xff]*[\x80-\xff][^\W\d_\x80-\xff]*(?:[\x80-\xff][^\W\d_\x80-\xff]*)*", brut):
        motif = re.compile("".join("." if ord(c) >= 0x80 else re.escape(normaliser(c)) for c in m.group()) + "$")
        trouves += sorted(v for v in vocab_colonne if len(v) == len(m.group()) and motif.match(v))
    return trouves


@dataclass
class Decision:
    page: str                                    # page retenue, ou INDECIDABLE
    motif: str
    notes: dict[str, int]                        # page -> note totale (pages valides)
    remplacements: dict[tuple[str, str], str] = field(default_factory=dict)   # (colonne, brut) -> réparé
    lignes: list[dict] = field(default_factory=list)                         # rapport, une ligne par valeur à C1


def decider(valeurs_par_colonne: dict[str, list[str]], table: str = "") -> Decision | None:
    """Décide la page de code d'un fichier. ``valeurs_par_colonne`` : valeurs distinctes de chaque colonne texte
    (ou catégories, libellés, modalités). ``None`` s'il n'y a aucun C1."""
    vocab_fichier = vocabulaire(v for vals in valeurs_par_colonne.values() for v in vals)
    a_juger = []                                  # (colonne, brut, vocab_colonne)
    indices = []                                  # valeurs sans C1 mais à octet >= 0xa0 : témoins
    for col, vals in valeurs_par_colonne.items():
        vals = [v for v in vals if isinstance(v, str)]
        vocab_col = vocabulaire(vals)
        for v in vals:
            if a_c1(v):
                a_juger.append((col, v, vocab_col))
            elif any(ord(c) >= 0x80 for c in v):
                indices.append((col, v, vocab_col))
    if not a_juger:
        return None
    decodages: dict[str, list[str]] = {}
    notes: dict[str, int] = {}
    notes_valeurs: dict[str, list[int]] = {}
    for page in CANDIDATES:
        d = [redecoder(v, page) for _, v, _ in a_juger]
        if any(x is None for x in d):
            continue
        decodages[page] = d
        notes_valeurs[page] = [noter(v, x, vc, vocab_fichier) for (_, v, vc), x in zip(a_juger, d)]
    # témoins : valeurs sans C1 mais à octet >= 0x80 (un 'é' latin1 devient 'Ú' en cp850)
    notes_temoins = {p: [noter(v, x, vc, vocab_fichier) if (x := redecoder(v, p)) is not None else -3
                         for _, v, vc in indices] for p in decodages}
    # seules comptent les valeurs qu'au moins une page rend plausibles
    probantes = [k for k in range(len(a_juger)) if max((notes_valeurs[p][k] for p in decodages), default=0) > 0]
    temoins_probants = [k for k in range(len(indices)) if max(notes_temoins[p][k] for p in decodages) > 0]
    for page in decodages:
        notes[page] = (sum(notes_valeurs[page][k] for k in probantes)
                       + sum(notes_temoins[page][k] for k in temoins_probants))
    # pages équivalentes : mêmes décodages des valeurs à juger -> la première les représente
    representants: dict[tuple, str] = {}
    for page in decodages:
        representants.setdefault(tuple(decodages[page]), page)
    classement = sorted(representants.values(), key=lambda p: (-notes[p], CANDIDATES.index(p)))
    if not classement:
        page, motif = INDECIDABLE, "aucune page candidate ne décode toutes les valeurs sans C1 résiduel"
    elif notes[classement[0]] <= 0:
        page, motif = INDECIDABLE, f"meilleure note {notes[classement[0]]} <= 0 ({classement[0]})"
    elif len(classement) > 1 and notes[classement[0]] - notes[classement[1]] < MARGE:
        page, motif = INDECIDABLE, (f"écart {notes[classement[0]]} ({classement[0]}) - {notes[classement[1]]} "
                                    f"({classement[1]}) < {MARGE}")
    else:
        page = classement[0]
        motif = f"note {notes[page]}" + (f", suivante {notes[classement[1]]} ({classement[1]})"
                                         if len(classement) > 1 else ", seule page distincte valide")
    decision = Decision(page=page, motif=motif, notes=notes)
    for k, (col, v, vc) in enumerate(a_juger):
        ligne = {"table": table, "colonne": col, "brut": repr(v)}
        for p in CANDIDATES:
            ligne[f"decodage_{p}"] = decodages[p][k] if p in decodages else ""
            ligne[f"note_{p}"] = notes_valeurs[p][k] if p in decodages else ""
        if page != INDECIDABLE and notes_valeurs[page][k] >= NOTE_VALEUR:
            ligne["retenu"] = page
            decision.remplacements[(col, v)] = decodages[page][k]
        else:
            ligne["retenu"] = INDECIDABLE if page == INDECIDABLE else f"{INDECIDABLE} (valeur)"
        ligne["proche"] = " ".join(proches(v, vc)) if ligne["retenu"].startswith(INDECIDABLE) else ""
        ligne["motif_fichier"] = motif
        decision.lignes.append(ligne)
    return decision
