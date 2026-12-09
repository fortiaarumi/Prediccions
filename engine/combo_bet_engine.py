"""
engine/combo_bet_engine.py
==========================
Motor d'anàlisi i generació d'apostes combinades matemàtiques optimitzades
EXCLUSIVAMENT per màxima probabilitat d'encert P_model(C).

Formulació matemàtica estricta:
    max P_model(C)  subjecte a  Q_min <= Q(C) <= Q_max
    amb exactament màxim 1 selecció per partit (esdeveniments independents).

Categories oficials:
- SAFE (2 combinades): Quota [2.00, 3.00] estricte
- SEMI (2 combinades): Quota [9.00, 11.00] estricte
- RISKY (2 combinades): Quota [29.00, 31.00] estricte

Cap criteri econòmic (ROI, +EV, beneficis, retorn potencial ni quotas més altes)
s'utilitza per filtrar, puntuar, desempatar ni alterar la selecció de combinades.
"""

from __future__ import annotations

import bisect
import itertools
import math
import re
import unicodedata
from collections import Counter
from typing import List, Dict, Any, Optional, Tuple, Set

INTERVAL_SAFE: Tuple[float, float] = (2.00, 3.00)
INTERVAL_SEMI: Tuple[float, float] = (9.00, 11.00)
INTERVAL_RISKY: Tuple[float, float] = (29.00, 31.00)

# Paràmetres calibrats de diversificació multiplicativa sobre P_model(C):
# S(C) = P_model(C) * prod_{leg in C} w(leg), escala-invariant per a SAFE/SEMI/RISKY.
MAX_SELECTION_USAGE_DEFAULT: int = 2
DAILY_RELAXED_MATCH_THRESHOLD: int = 5
SAME_CATEGORY_REPEAT_FACTOR: float = 0.92     # Requereix >= +8.7% guany relatiu per repetir a #2 vs #1
CROSS_CATEGORY_REPEAT_FACTOR: float = 0.96    # Requereix >= +4.2% guany relatiu per repetir entre categories (us=1)
CAP_EXCEEDED_REPEAT_FACTOR: float = 0.72      # Requereix >= +38.9% guany relatiu (caiguda >28% alternativa) per superar topall de 2
DAILY_RELAXED_SAME_CATEGORY_FACTOR: float = 0.97   # Mode diari <=5 partits: llindar suau (~3.1%) dins la mateixa categoria
DAILY_RELAXED_CROSS_CATEGORY_FACTOR: float = 0.99  # Mode diari <=5 partits: gairebé sense penalització entre categories
DAILY_RELAXED_CAP_EXCEEDED_FACTOR: float = 1.00    # Mode diari <=5 partits: permís explícit per repetir seleccions

CANONICAL_TEAM_ALIASES: Dict[str, str] = {
    # LaLiga EA Sports
    "atletico de madrid": "ATM", "atletico madrid": "ATM", "atletico": "ATM", "atleti": "ATM", "atm": "ATM",
    "real madrid": "RMA", "madrid": "RMA", "rma": "RMA",
    "fc barcelona": "FCB", "barcelona": "FCB", "barca": "FCB", "barça": "FCB", "fcb": "FCB",
    "sevilla": "SEV", "sevilla fc": "SEV", "sev": "SEV",
    "villarreal": "VIL", "villarreal cf": "VIL", "vil": "VIL",
    "athletic club": "ATH", "athletic bilbao": "ATH", "athletic": "ATH", "ath": "ATH",
    "real sociedad": "RSO", "la real": "RSO", "rso": "RSO",
    "real betis": "BET", "betis": "BET", "bet": "BET",
    "valencia": "VAL", "valencia cf": "VAL", "val": "VAL",
    "osasuna": "OSA", "ca osasuna": "OSA", "osa": "OSA",
    "celta de vigo": "CEL", "celta": "CEL", "rc celta": "CEL", "rc celta de vigo": "CEL", "cel": "CEL",
    "rayo vallecano": "RAY", "rayo": "RAY", "ray": "RAY",
    "getafe": "GET", "getafe cf": "GET", "get": "GET",
    "alaves": "ALA", "deportivo alaves": "ALA", "ala": "ALA",
    "espanyol": "ESP", "rcd espanyol": "ESP", "esp": "ESP",
    "girona": "GIR", "girona fc": "GIR", "gir": "GIR",
    "mallorca": "MLL", "rcd mallorca": "MLL", "mll": "MLL",
    "las palmas": "LAS", "ud las palmas": "LAS", "las": "LAS",
    "leganes": "LEG", "cd leganes": "LEG", "leg": "LEG",
    "valladolid": "VLL", "real valladolid": "VLL", "vll": "VLL",

    # Hypermotion
    "racing de santander": "RDS", "racing santander": "RDS", "racing": "RDS", "rds": "RDS",
    "deportivo de la coruna": "DEP", "deportivo la coruna": "DEP", "deportivo": "DEP", "depor": "DEP", "dep": "DEP",
    "malaga": "MAL", "malaga cf": "MAL", "mal": "MAL",
    "levante": "LEV", "levante ud": "LEV", "lev": "LEV",
    "elche": "ELC", "elche cf": "ELC", "elc": "ELC",
    "cadiz": "CAD", "cadiz cf": "CAD", "cad": "CAD",
    "cordoba": "COR", "cordoba cf": "COR", "cor": "COR",
    "eibar": "EIB", "sd eibar": "EIB", "eib": "EIB",
    "granada": "GRA", "granada cf": "GRA", "gra": "GRA",
    "oviedo": "ROV", "real oviedo": "ROV", "rov": "ROV",
    "sporting de gijon": "SPG", "sporting gijon": "SPG", "sporting": "SPG", "spg": "SPG",
    "tenerife": "TEN", "cd tenerife": "TEN", "ten": "TEN",
    "zaragoza": "ZAR", "real zaragoza": "ZAR", "zar": "ZAR",

    # Premier League
    "manchester city": "MCI", "man city": "MCI", "mci": "MCI",
    "manchester united": "MUN", "man utd": "MUN", "manchester utd": "MUN", "mun": "MUN",
    "arsenal": "ARS", "arsenal fc": "ARS", "ars": "ARS",
    "liverpool": "LIV", "liverpool fc": "LIV", "liv": "LIV",
    "aston villa": "AVL", "villa": "AVL", "avl": "AVL",
    "tottenham": "TOT", "tottenham hotspur": "TOT", "spurs": "TOT", "tot": "TOT",
    "chelsea": "CHE", "chelsea fc": "CHE", "che": "CHE",
    "newcastle": "NEW", "newcastle united": "NEW", "new": "NEW",
    "brighton": "BHA", "brighton and hove albion": "BHA", "bha": "BHA",
    "west ham": "WHU", "west ham united": "WHU", "whu": "WHU",
    "crystal palace": "CRY", "palace": "CRY", "cry": "CRY",
    "fulham": "FUL", "ful": "FUL",
    "brentford": "BRE", "bre": "BRE",
    "everton": "EVE", "eve": "EVE",
    "wolverhampton": "WOL", "wolves": "WOL", "wol": "WOL",

    # Bundesliga
    "bayern munich": "BAY", "bayern munchen": "BAY", "bayern": "BAY", "bay": "BAY",
    "bayer leverkusen": "B04", "leverkusen": "B04", "b04": "B04",
    "borussia dortmund": "BVB", "dortmund": "BVB", "bvb": "BVB",
    "rb leipzig": "RBL", "leipzig": "RBL", "rbl": "RBL",
    "eintracht frankfurt": "SGE", "frankfurt": "SGE", "sge": "SGE",
    "vfb stuttgart": "VFB", "stuttgart": "VFB", "vfb": "VFB",
    "vfl wolfsburg": "WOB", "wolfsburg": "WOB", "wob": "WOB",

    # Serie A
    "inter": "INT", "inter milan": "INT", "internazionale": "INT", "int": "INT",
    "milan": "ACM", "ac milan": "ACM", "acm": "ACM",
    "juventus": "JUV", "juve": "JUV", "juv": "JUV",
    "atalanta": "ATA", "ata": "ATA",
    "napoli": "NAP", "nap": "NAP",
    "roma": "ASR", "as roma": "ASR", "asr": "ASR",
    "lazio": "LAZ", "laz": "LAZ",
    "fiorentina": "FIO", "fio": "FIO",
    "bologna": "BFC", "bfc": "BFC",
    "torino": "TOR", "tor": "TOR",
    "genoa": "GEN", "gen": "GEN",

    # Ligue 1
    "paris saint-germain": "PSG", "paris saint germain": "PSG", "paris sg": "PSG", "psg": "PSG",
    "monaco": "ASM", "as monaco": "ASM", "asm": "ASM",
    "marseille": "OM", "olympique marseille": "OM", "om": "OM",
    "lyon": "OL", "olympique lyon": "OL", "ol": "OL",
    "lille": "LIL", "losc": "LIL", "lil": "LIL"
}


class ComboBetEngine:
    def __init__(self, db=None):
        self.winamax_base_url = "https://www.winamax.es/apuestas-deportivas/sports/1/32"
        self.db = db

    @staticmethod
    def format_matchup_title(match: Dict[str, Any]) -> str:
        """Return a readable matchup for both flat and nested team records."""
        matchup = str(match.get("matchup") or "").strip()
        if matchup and matchup.casefold() not in {"partit", "partit sense nom", "partit únic"}:
            return matchup

        def team_name(value: Any, fallback: str) -> str:
            if isinstance(value, dict):
                value = value.get("name") or value.get("short_name") or value.get("id")
            return str(value).strip() if value else fallback

        home = team_name(match.get("home_team") or match.get("home_name") or match.get("home"), "Local")
        away = team_name(match.get("away_team") or match.get("away_name") or match.get("away"), "Visitant")
        return f"{home} vs {away}"

    @staticmethod
    def _exclusion_diagnostic(feed: Dict[str, Any], match: Dict[str, Any], reason_code: Optional[str] = None) -> Dict[str, Any]:
        lookup_status = feed.get("lookup_status")
        fetch_error = feed.get("fetch_error")
        fetch_status = feed.get("fetch_status")
        if reason_code is None:
            if lookup_status == "SOURCE_UNAVAILABLE" or (
                fetch_error and fetch_error != "NO_MATCHES_FOR_COMPETITION"
            ) or fetch_status in {
                "BLOCKED", "RATE_LIMITED", "NETWORK_ERROR", "HTTP_ERROR", "INVALID_PAYLOAD",
                "INVALID_OR_UNAVAILABLE", "OFFLINE_MISSING", "NO_DATA",
            }:
                reason_code = "SOURCE_UNAVAILABLE"
            elif lookup_status == "NO_MATCH_ASSOCIATED":
                reason_code = "UNMATCHED_EVENT"
            elif lookup_status == "NO_EVENTS_FOR_COMPETITION" or fetch_error == "NO_MATCHES_FOR_COMPETITION":
                reason_code = "NO_EVENT_IN_COMPETITION"
            elif (
                feed.get("is_stale") is True
                or feed.get("freshness") == "STALE"
                or lookup_status == "MATCHED_STALE"
                or match.get("is_stale") is True
            ):
                reason_code = "STALE_QUOTES"
            elif match.get("is_suspended") or str(match.get("status") or "").upper() == "SUSPENDED":
                reason_code = "SUSPENDED_MARKET"
            else:
                reason_code = "NO_VERIFIED_QUOTES"

        reasons = {
            "SOURCE_UNAVAILABLE": "La font de Winamax no ha lliurat una captura utilitzable.",
            "UNMATCHED_EVENT": "No s'ha pogut associar cap esdeveniment a aquest partit.",
            "NO_EVENT_IN_COMPETITION": "La captura consultada no conté esdeveniments d'aquesta competició.",
            "STALE_QUOTES": "Les quotes disponibles han superat el límit de frescor.",
            "SUSPENDED_MARKET": "El mercat del partit està suspès o no disponible.",
            "NO_VERIFIED_QUOTES": "No hi ha seleccions Winamax verificades amb quota i probabilitat vàlides.",
        }
        return {
            "reason_code": reason_code,
            "reason": reasons.get(reason_code, reasons["NO_VERIFIED_QUOTES"]),
            "lookup_status": lookup_status,
            "lookup": lookup_status,
            "fetch_status": fetch_status,
            "fetch_error": fetch_error,
            "error": fetch_error,
            "fetch_http_status": feed.get("fetch_http_status"),
            "freshness": feed.get("freshness"),
            "matchup": ComboBetEngine.format_matchup_title(match),
        }

    def calculate_combined_probability(self, probabilities: List[float]) -> float:
        """
        Calcula la probabilitat conjunta decimal (0.0 a 1.0) d'esdeveniments estadísticament independents:
        P_comb = P_1 * P_2 * ... * P_k
        """
        if not probabilities:
            return 0.0
        prod = 1.0
        for p in probabilities:
            p_dec = p / 100.0 if p > 1.0 else p
            prod *= max(0.0, min(1.0, float(p_dec)))
        return prod

    def calculate_combined_odds(self, odds: List[float]) -> float:
        """Calcula la quota total decimal arrodonida exactament a 2 decimals: Q_comb = Q_1 * ... * Q_k."""
        if not odds:
            return 1.0
        prod = 1.0
        for o in odds:
            if o and float(o) > 1.0:
                prod *= float(o)
        return round(prod, 2)

    def calculate_winamax_booster(self, num_legs: int) -> float:
        """Percentatge oficial de bonificació Combo Booster de Winamax."""
        booster_table = {4: 5.0, 5: 7.5, 6: 10.0, 7: 12.5, 8: 15.0, 9: 20.0, 10: 25.0}
        if num_legs >= 10:
            return 25.0
        return booster_table.get(num_legs, 0.0)

    def calculate_combo_summary(self, legs: List[Dict[str, Any]], profile_name: str) -> Dict[str, Any]:
        """
        Calcula totes les mètriques d'una combinada a partir de les seves seleccions.
        Aquesta funció NO descarta ni filtra mai la combinada segons l'EV o ROI;
        calcula exclusivament les dades descriptives per a la presentació.
        """
        if not legs:
            return {
                "profile": profile_name,
                "legs": [],
                "legs_count": 0,
                "combined_odd": 1.0,
                "combined_prob_pct": 0.0,
                "fair_odd": 99.0,
                "ev_pct": -100.0,
                "is_value": False,
                "booster_pct": 0.0,
                "boosted_odd": 1.0,
                "winamax_url": self.winamax_base_url
            }

        # Deduplicació defensiva mantenint l'ordre
        unique_legs = []
        seen_keys = set()
        for leg in legs:
            k = self._get_leg_key(leg)
            if k not in seen_keys:
                seen_keys.add(k)
                unique_legs.append(leg)
        legs = unique_legs

        # Una selecció void es liquida a quota 1.00: no canvia la quota efectiva
        # ni el producte de probabilitat de les seleccions que continuen actives.
        active_legs = [leg for leg in legs if not self._is_void_selection(leg)]
        odds_list = [float(leg["bookie_odd"]) for leg in active_legs]
        probs_list = [float(leg["model_prob"]) for leg in active_legs]

        combined_odd = self.calculate_combined_odds(odds_list)
        # Si totes les seleccions són void, el retorn és la quota 1.00 de manera
        # determinista: el producte buit de les seleccions actives és 1.
        p_dec = self.calculate_combined_probability(probs_list) if active_legs else 1.0
        match_keys = [self._get_match_canonical_key(leg) for leg in active_legs]
        independent_matches = len(match_keys) == len(set(match_keys))
        if not independent_matches:
            # No multipliquem probabilitats del mateix partit: són dependents.
            p_dec = 0.0
        combined_prob_pct = round(p_dec * 100.0, 1)

        fair_odd = round(1.0 / p_dec, 2) if p_dec > 0.0 else 999.0

        # Càlcul informatiu d'EV (només descriptiu, no per a optimitzar)
        expected_payout = 1.0
        has_push = False
        for leg in active_legs:
            p_w = float(leg.get("model_prob", 0.0)) / 100.0 if float(leg.get("model_prob", 0.0)) > 1.0 else float(leg.get("model_prob", 0.0))
            p_v = float(leg.get("push_prob", 0.0)) / 100.0 if float(leg.get("push_prob", 0.0)) > 1.0 else float(leg.get("push_prob", 0.0))
            q_i = float(leg.get("bookie_odd", 1.0))
            if p_v > 0.0:
                has_push = True
            expected_payout *= (p_w * q_i + p_v)

        if has_push:
            ev_pct = round((expected_payout - 1.0) * 100.0, 1)
        else:
            ev_pct = round((p_dec * combined_odd - 1.0) * 100.0, 1)

        booster_pct = self.calculate_winamax_booster(len(active_legs))
        boosted_odd = round(combined_odd * (1.0 + booster_pct / 100.0), 2) if booster_pct > 0 else combined_odd

        return {
            "profile": profile_name,
            "legs": legs,
            "legs_count": len(active_legs),
            "combined_odd": combined_odd,
            "combined_prob_pct": combined_prob_pct,
            "combined_prob_exact": p_dec,
            "joint_probability_source": (
                "all_selections_void" if not active_legs else
                ("independent_distinct_matches" if independent_matches else "unavailable_same_match_dependency")
            ),
            "fair_odd": fair_odd,
            "ev_pct": ev_pct,
            "is_value": ev_pct > 0,
            "has_push_legs": has_push,
            "booster_pct": booster_pct,
            "boosted_odd": boosted_odd,
            "winamax_url": self.winamax_base_url
        }

    calculate_combo_stats = calculate_combo_summary

    @staticmethod
    def _is_void_selection(leg: Dict[str, Any]) -> bool:
        status = str(leg.get("status") or leg.get("settlement_status") or "").strip().upper()
        return (
            leg.get("is_void") is True
            or leg.get("void") is True
            or leg.get("cancelled") is True
            or leg.get("canceled") is True
            or status in {"VOID", "CANCELLED", "CANCELED", "ANNULLED", "ANUL·LAT"}
        )

    def _is_unavailable_candidate(self, leg: Dict[str, Any]) -> bool:
        status = str(leg.get("status") or leg.get("settlement_status") or "").strip().upper()
        return (
            self._is_void_selection(leg)
            or status in {"WON", "LOST", "SETTLED", "FINISHED", "ABANDONED", "POSTPONED", "SUSPENDED"}
            or leg.get("provenance") == "UNVERIFIED_ODDS"
            or leg.get("is_stale") is True
            or leg.get("freshness") in {"STALE", "UNKNOWN"}
            or leg.get("unverified") is True
            or leg.get("is_verified") is False
            or leg.get("market_format") == "ASIAN_2WAY"
            or float(leg.get("push_prob") or 0.0) > 0.0
        )

    def _get_leg_key(self, leg: Dict[str, Any]) -> str:
        """Clau d'una selecció exacta, incloent-hi la identitat del partit."""
        match_key = self._get_match_canonical_key(leg)
        name = (leg.get("name") or leg.get("selection_name") or "").strip().lower()
        cat = (leg.get("category") or "").strip().lower()
        return f"{match_key}::{cat}::{name}"

    def _normalize_team_token(self, name: Any) -> Optional[str]:
        """Normalitza el nom o ID d'un equip al seu codi canònic unívoc."""
        if not name:
            return None
        if isinstance(name, dict):
            name = name.get("id") or name.get("short_name") or name.get("name") or ""
        s = str(name).strip().lower()
        if not s or s in ("none", "null", "local", "visitant", "equip 1", "equip 2", "partit", "partit sense nom"):
            return None

        s_norm = unicodedata.normalize('NFD', s).encode('ascii', 'ignore').decode('utf-8')
        s_clean = re.sub(r'[^a-z0-9\s]', ' ', s_norm)
        s_clean = re.sub(r'\s+', ' ', s_clean).strip()

        if s_clean in CANONICAL_TEAM_ALIASES:
            return CANONICAL_TEAM_ALIASES[s_clean]
        if s_norm in CANONICAL_TEAM_ALIASES:
            return CANONICAL_TEAM_ALIASES[s_norm]

        if self.db and hasattr(self.db, "find_team_id"):
            try:
                tid = self.db.find_team_id(str(name))
                if tid:
                    return tid.upper()
            except Exception:
                pass

        tokens = [w for w in s_clean.split() if w not in ("fc", "cf", "cd", "sd", "rcd", "rc", "ud", "ca", "de", "del", "la", "el", "los", "las", "club", "afc", "bsc", "sc")]
        if tokens:
            candidate = " ".join(tokens)
            if candidate in CANONICAL_TEAM_ALIASES:
                return CANONICAL_TEAM_ALIASES[candidate]
            return candidate.replace(" ", "")

        return s_clean.replace(" ", "") if s_clean else None

    def _extract_match_identity(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """Extreu la identitat unívoca d'un partit."""
        explicit_ids = set()
        raw_mid = item.get("match_id") or item.get("event_id") or item.get("id")
        if raw_mid is not None and str(raw_mid).strip() not in ("", "0", "-1", "none", "null", "partit", "partit sense nom"):
            mid_str = str(raw_mid).strip().lower()
            explicit_ids.add(mid_str)

        h_token = self._normalize_team_token(item.get("home_team_id") or item.get("home_team"))
        a_token = self._normalize_team_token(item.get("away_team_id") or item.get("away_team"))

        matchup = (item.get("matchup") or "").strip()
        if (not h_token or not a_token) and matchup:
            parts = re.split(r'\s+(?:vs\.?|v\.?|-|/|contra|@)\s+', matchup, flags=re.IGNORECASE)
            if len(parts) == 2:
                if not h_token:
                    h_token = self._normalize_team_token(parts[0])
                if not a_token:
                    a_token = self._normalize_team_token(parts[1])

        if (not h_token or not a_token) and raw_mid:
            m_code = re.search(r'([A-Za-z0-9]{2,5})_([A-Za-z0-9]{2,5})$', str(raw_mid).strip())
            if m_code:
                if not h_token:
                    h_token = self._normalize_team_token(m_code.group(1))
                if not a_token:
                    a_token = self._normalize_team_token(m_code.group(2))

        comp_id = str(item.get("competition_id") or "").strip().upper() or None
        raw_date = item.get("date_time") or item.get("match_date") or item.get("date")
        date_str = None
        if raw_date:
            raw_date_str = str(raw_date)
            m_d = re.search(r'(\d{4}-\d{2}-\d{2})', raw_date_str)
            if m_d:
                date_str = m_d.group(1)
            else:
                m_d = re.search(r'(\d{1,2})[./](\d{1,2})[./](\d{4})', raw_date_str)
                if m_d:
                    day, month, year = m_d.groups()
                    date_str = f"{year}-{month.zfill(2)}-{day.zfill(2)}"

        has_sufficient = bool(explicit_ids) or bool(h_token and a_token) or bool(matchup and matchup.lower() not in ("partit", "partit sense nom"))
        canonical_pair = (h_token, a_token) if (h_token and a_token) else None

        return {
            "explicit_ids": explicit_ids,
            "home": h_token,
            "away": a_token,
            "canonical_pair": canonical_pair,
            "competition_id": comp_id,
            "date": date_str,
            "has_sufficient_identity": has_sufficient,
            "raw_matchup": matchup
        }

    def _are_same_match(self, item1: Dict[str, Any], item2: Dict[str, Any]) -> bool:
        """Comprova si dues seleccions pertanyen al mateix partit."""
        id1 = self._extract_match_identity(item1)
        id2 = self._extract_match_identity(item2)

        # 1. IDs explícits compartits
        if id1["explicit_ids"] and id2["explicit_ids"]:
            if id1["explicit_ids"] & id2["explicit_ids"]:
                return True

        # 2. Competició o data comprovadament diferents
        c1, c2 = id1.get("competition_id"), id2.get("competition_id")
        d1, d2 = id1.get("date"), id2.get("date")
        if c1 and c2 and c1 != c2:
            return False
        if d1 and d2 and d1 != d2:
            return False

        # 3. Equips canònics idèntics
        p1, p2 = id1["canonical_pair"], id2["canonical_pair"]
        if p1 and p2:
            if p1[0] == p2[0] and p1[1] == p2[1]:
                return True

        # 4. Coincidència de text matchup net
        m1 = (id1.get("raw_matchup") or "").lower().strip()
        m2 = (id2.get("raw_matchup") or "").lower().strip()
        if m1 and m2 and m1 == m2 and m1 not in ("partit", "partit sense nom", ""):
            return True

        return False

    def _get_match_canonical_key(self, m: Dict[str, Any]) -> str:
        """Retorna una clau canònica del partit."""
        ident = self._extract_match_identity(m)
        explicit_match_id = m.get("match_id") or m.get("event_id")
        if explicit_match_id is not None and str(explicit_match_id).strip():
            return f"id:{str(explicit_match_id).strip().lower()}"
        if ident["canonical_pair"]:
            competition = ident.get("competition_id") or ""
            date = ident.get("date") or ""
            return f"match:{ident['home']}::{ident['away']}::{competition}::{date}"
        if ident["explicit_ids"]:
            return f"id:{sorted(ident['explicit_ids'])[0]}"
        return (m.get("matchup") or "partit_sense_nom").strip().lower()

    def has_logical_contradiction(self, legs: List[Dict[str, Any]]) -> bool:
        """
        Detecta contradiccions lògiques incompatibles DINS del mateix partit.
        Les seleccions de partits DIFERENTS (match_id o matchup distints) no es poden
        considerar contradictoris entre elles: 1X de RMA vs GET i 1 de BAY vs FCA
        son perfectament compatibles en una combinada multi-partit.
        Contradiccions que sí s'avaluen:
        - BTTS Sí + BTTS No del mateix partit.
        - Over X.5 + Under Y.5 on X >= Y del mateix partit.
        - 1X2 contradictoris (ex: Victòria local + Visitant) del mateix partit.
        - Doble Oportunitat incompatible amb 1X2 oposat del mateix partit.
        - BTTS No + marcador exacte on marquen tots dos del mateix partit.
        """
        if not legs or len(legs) < 2:
            return False

        # Agrupar seleccions per clau canònica de partit
        legs_by_match: Dict[str, List[Dict[str, Any]]] = {}
        for leg in legs:
            m_key = self._get_match_canonical_key(leg)
            legs_by_match.setdefault(m_key, []).append(leg)

        # Also check cross-match Over/Under contradictions (global — these are only
        # really problematic when from the same match, but keep the O/U check scoped)
        # We evaluate each match's legs independently for 1X2/DC/BTTS/Over-Under contradictions
        for m_key, m_legs in legs_by_match.items():
            btts_yes = False
            btts_no = False
            exact_scores = []
            under_lines = []
            over_lines = []
            outcomes_1x2 = set()
            double_chances = set()

            for leg in m_legs:
                name = (leg.get("name") or leg.get("selection_name") or "").lower()
                cat = (leg.get("category") or "").lower()

                if "btts" in cat or "ambdós marquen" in name or "ambos equipos marcan" in name or "btts" in name:
                    if "no" in name:
                        btts_no = True
                    elif "sí" in name or "si" in name or "yes" in name:
                        btts_yes = True

                if "marcador exacte" in cat or "resultado exacto" in name or "marcador exacte" in name:
                    mg = re.search(r'(\d+)\s*[-:]\s*(\d+)', name)
                    if mg:
                        exact_scores.append((int(mg.group(1)), int(mg.group(2))))

                m_ou = re.search(r'(?:més de|over|\+)\s*(\d+(?:\.\d+)?)', name)
                if m_ou and "córner" not in name and "corner" not in name and "target" not in name and "card" not in name:
                    try:
                        over_lines.append(float(m_ou.group(1)))
                    except ValueError:
                        pass

                m_u = re.search(r'(?:menys de|under|-)\s*(\d+(?:\.\d+)?)', name)
                if m_u and "córner" not in name and "corner" not in name and "target" not in name and "card" not in name:
                    try:
                        under_lines.append(float(m_u.group(1)))
                    except ValueError:
                        pass

                if "1x2" in cat or name.startswith("1 -") or name.startswith("x -") or name.startswith("2 -"):
                    if name.startswith("1 -") or "victòria local" in name:
                        outcomes_1x2.add("1")
                    elif name.startswith("x -") or "empat" in name:
                        outcomes_1x2.add("X")
                    elif name.startswith("2 -") or "victòria visitant" in name:
                        outcomes_1x2.add("2")

                if "doble oportunitat" in cat or "double chance" in cat:
                    if "1x" in name:
                        double_chances.add("1X")
                    elif "x2" in name:
                        double_chances.add("X2")
                    elif "12" in name:
                        double_chances.add("12")

            if btts_yes and btts_no:
                return True

            for h, a in exact_scores:
                if btts_no and (h > 0 and a > 0):
                    return True
                if btts_yes and (h == 0 or a == 0):
                    return True
                tot = h + a
                for u in under_lines:
                    if tot >= u:
                        return True
                for o in over_lines:
                    if tot <= o:
                        return True

            if len(set(exact_scores)) > 1:
                return True
            for h, a in exact_scores:
                exact_outcome = "1" if h > a else ("2" if h < a else "X")
                if any(outcome != exact_outcome for outcome in outcomes_1x2):
                    return True
                allowed_double_chance = {"1X": {"1", "X"}, "X2": {"X", "2"}, "12": {"1", "2"}}
                if any(exact_outcome not in allowed_double_chance[dc] for dc in double_chances):
                    return True

            for o in over_lines:
                for u in under_lines:
                    if o >= u:
                        return True

            if len(outcomes_1x2) > 1:
                return True

            if "1" in outcomes_1x2 and "X2" in double_chances:
                return True
            if "2" in outcomes_1x2 and "1X" in double_chances:
                return True
            if "X" in outcomes_1x2 and "12" in double_chances:
                return True

        return False

    def is_valid_combo_legs(self, legs: List[Dict[str, Any]], allow_duos: bool = False) -> bool:
        """
        Valida que les seleccions siguin estrictament vàlides per a combinades ordinàries:
        - Mínim 2 seleccions.
        - Seleccions úniques.
        - Cada selecció prové d'un partit diferent DEMOSTRABLE (identitat suficient).
        - Cap contradicció lògica (avaluada per partit).
        - Sense quotes no verificades ni asiàtics amb devolució.
        """
        if not legs or len(legs) < 2:
            return False

        leg_keys = [self._get_leg_key(l) for l in legs]
        if len(set(leg_keys)) != len(legs):
            return False

        # Verificar que cada selecció té identitat de partit suficient
        for leg in legs:
            ident = self._extract_match_identity(leg)
            if not ident["has_sufficient_identity"]:
                return False

        # Exigència estricta de partits diferents
        n = len(legs)
        for i in range(n):
            for j in range(i + 1, n):
                if self._are_same_match(legs[i], legs[j]):
                    return False

        if self.has_logical_contradiction(legs):
            return False

        for l in legs:
            if self._is_unavailable_candidate(l):
                return False
            if l.get("category") == "Córners":
                if l.get("market_type") == "EXACT" or "exact" in str(l.get("name", "") or l.get("selection_name", "")).lower():
                    return False

        return True

    def _get_combo_sig(self, legs: List[Dict[str, Any]]) -> frozenset:
        """Signatura immutable del conjunt de seleccions d'una combinada."""
        return frozenset(self._get_leg_key(l) for l in legs)

    def _extract_all_match_markets(self, predicted_matches: List[Dict[str, Any]], diagnostics=None) -> List[Dict[str, Any]]:
        """
        Extreu tots els mercats vàlids amb quotes reals i verificades per a cada partit.
        Suporta tant prediccions completes com objectes amb `odds_winamax` o `single_markets`.
        NO INVENTA MAI QUOTES FICTÍCIES NI SYNTHÈTIQUES.
        """
        match_markets = []
        seen_matches = set()

        for p in predicted_matches:
            m_key = self._get_match_canonical_key(p)
            if m_key in seen_matches:
                continue
            seen_matches.add(m_key)

            matchup = str(p.get("matchup") or "").strip()
            parts = matchup.split(" vs ", 1)
            if len(parts) != 2 or matchup.lower() in ("partit", "partit sense nom"):
                home = p.get("home_team") or p.get("home_name") or p.get("home") or "Local"
                away = p.get("away_team") or p.get("away_name") or p.get("away") or "Visitant"
                h_name = str(home.get("name") or home.get("short_name") or "Local") if isinstance(home, dict) else str(home)
                a_name = str(away.get("name") or away.get("short_name") or "Visitant") if isinstance(away, dict) else str(away)
                matchup = f"{h_name} vs {a_name}"
            else:
                h_name, a_name = parts

            comp_id = p.get("competition_id", "")
            date_str = p.get("date", "Pendent")
            match_id = p.get("match_id") or p.get("id") or m_key

            odds_info = p.get("odds", {}) or {}
            match_url = odds_info.get("url") or p.get("url") or p.get("url_winamax") or self.winamax_base_url

            bet_analysis = p.get("bet_analysis", {})
            raw_pred = p.get("raw_pred", {})
            if not bet_analysis and raw_pred:
                bet_analysis = raw_pred.get("bet_analysis", {})

            prepared_markets = p.get("markets") or bet_analysis.get("single_markets") or []
            fallback_value_bets = p.get("value_bets") or []
            single_markets = prepared_markets

            feed = p.get("odds_winamax") or odds_info
            # Explicit source failures invalidate even flattened prices copied earlier.
            blocked = feed.get("matched") is False or feed.get("is_stale") or feed.get("freshness") in {"STALE", "UNKNOWN"}
            if blocked or self._is_unavailable_candidate(p) or p.get("is_suspended"):
                if diagnostics is not None:
                    diagnostics["discarded_prepared"] += len(single_markets)
                    diagnostics["excluded_matches"].append(
                        self._exclusion_diagnostic(feed, p)
                    )
                continue

            valid_markets = []
            seen_leg_names = set()

            def _ingest_prepared_list(items: List[Dict[str, Any]]) -> None:
                for m in items:
                    winamax_odd = m.get("bookie_odd_winamax")
                    try:
                        odd = float(winamax_odd if winamax_odd is not None else m.get("bookie_odd") or 0)
                        prob = float(m.get("model_prob") or 0)
                    except (TypeError, ValueError):
                        continue
                    if self._is_unavailable_candidate(m):
                        continue
                    if m.get("category") == "Córners" and (m.get("market_type") == "EXACT" or "exact" in str(m.get("name", "")).lower()):
                        continue
                    if not math.isfinite(odd) or odd <= 1.01 or not 0 < prob <= 100:
                        continue

                    source = str(m.get("bookie") or m.get("provenance") or "").strip().upper()
                    if source and "WINAMAX" not in source:
                        continue
                    if not source and winamax_odd is None:
                        # Una quota genèrica sense procedència no és una quota
                        # Winamax verificable i no pot entrar al pipeline.
                        continue

                    name_k = (m.get("name") or m.get("selection_name") or "").strip().lower()
                    if name_k in seen_leg_names:
                        continue
                    seen_leg_names.add(name_k)
                    item = dict(m)
                    item["bookie_odd"] = odd
                    item["matchup"] = matchup
                    item["competition_id"] = comp_id
                    item["date"] = date_str
                    item["url"] = match_url
                    item["match_id"] = match_id
                    item["bookie"] = "Winamax"
                    item["provenance"] = "WINAMAX"
                    item["is_verified"] = True
                    valid_markets.append(item)

            # A) Aprofitar mercats complets ja preparats si existeixen (MAI substituir-los per value_bets parcials)
            if single_markets:
                _ingest_prepared_list(single_markets)

            if diagnostics is not None:
                diagnostics["discarded_prepared"] += len(single_markets) - len(valid_markets)

            # B) Si no tenia single_markets preparats, extreure directament totes les quotes oficials Winamax del partit
            if not valid_markets:
                generic_odds_source = str(p.get("odds_source") or p.get("bookie") or p.get("provenance") or "").upper()
                generic_odds_are_winamax = "WINAMAX" in generic_odds_source
                w_odds = p.get("odds_winamax") or (p.get("odds") if generic_odds_are_winamax else {}) or {}

                # 1X2
                o_1x2 = p.get("odds_1x2_winamax") or w_odds.get("1X2") or (p.get("odds_1x2") if generic_odds_are_winamax else {}) or {}
                goals_pred = p.get("goals") or raw_pred.get("goals", {})
                p1 = float(p.get("prob_1") or goals_pred.get("prob_1X2", {}).get("1") or 0.0)
                px = float(p.get("prob_x") or goals_pred.get("prob_1X2", {}).get("X") or 0.0)
                p2 = float(p.get("prob_2") or goals_pred.get("prob_1X2", {}).get("2") or 0.0)

                if o_1x2.get("1") and float(o_1x2["1"]) > 1.01 and p1 > 0:
                    valid_markets.append({"name": f"1 - Victòria {h_name}", "category": "1X2", "bookie_odd": float(o_1x2["1"]), "model_prob": p1, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if o_1x2.get("X") and float(o_1x2["X"]) > 1.01 and px > 0:
                    valid_markets.append({"name": "X - Empat", "category": "1X2", "bookie_odd": float(o_1x2["X"]), "model_prob": px, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if o_1x2.get("2") and float(o_1x2["2"]) > 1.01 and p2 > 0:
                    valid_markets.append({"name": f"2 - Victòria {a_name}", "category": "1X2", "bookie_odd": float(o_1x2["2"]), "model_prob": p2, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})

                # Doble Oportunitat
                o_dc = p.get("odds_dc_winamax") or w_odds.get("double_chance") or (p.get("odds_dc") if generic_odds_are_winamax else {}) or {}
                if o_dc.get("1X") and float(o_dc["1X"]) > 1.01 and (p1 + px) > 0:
                    valid_markets.append({"name": f"1X - {h_name} o Empat", "category": "Doble Oportunitat", "bookie_odd": float(o_dc["1X"]), "model_prob": round(p1 + px, 1), "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if o_dc.get("X2") and float(o_dc["X2"]) > 1.01 and (p2 + px) > 0:
                    valid_markets.append({"name": f"X2 - Empat o {a_name}", "category": "Doble Oportunitat", "bookie_odd": float(o_dc["X2"]), "model_prob": round(p2 + px, 1), "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if o_dc.get("12") and float(o_dc["12"]) > 1.01 and (p1 + p2) > 0:
                    valid_markets.append({"name": f"12 - {h_name} o {a_name}", "category": "Doble Oportunitat", "bookie_odd": float(o_dc["12"]), "model_prob": round(p1 + p2, 1), "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})

                # Gols Over / Under (1.5, 2.5, 3.5)
                o_goals = w_odds.get("goals") or {}
                o_ou = p.get("odds_ou25_winamax") or w_odds.get("over_under_2_5") or o_goals or (p.get("odds_ou25") if generic_odds_are_winamax else {}) or {}
                ou_probs = goals_pred.get("over_under", {})
                p_o25 = float(p.get("prob_over_25") or ou_probs.get("over_2_5") or 0.0)
                p_u25 = float(p.get("prob_under_25") or ou_probs.get("under_2_5") or 0.0)
                o25_odd = o_ou.get("over") or o_ou.get("Over 2.5") or o_goals.get("Over 2.5")
                u25_odd = o_ou.get("under") or o_ou.get("Under 2.5") or o_goals.get("Under 2.5")
                if o25_odd and float(o25_odd) > 1.01 and p_o25 > 0:
                    valid_markets.append({"name": "Més de 2.5 Gols (Over 2.5)", "category": "Gols", "bookie_odd": float(o25_odd), "model_prob": p_o25, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if u25_odd and float(u25_odd) > 1.01 and p_u25 > 0:
                    valid_markets.append({"name": "Menys de 2.5 Gols (Under 2.5)", "category": "Gols", "bookie_odd": float(u25_odd), "model_prob": p_u25, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})

                p_o15 = float(ou_probs.get("over_1_5") or 0.0)
                if o_goals.get("Over 1.5") and float(o_goals["Over 1.5"]) > 1.01 and p_o15 > 0:
                    valid_markets.append({"name": "Més d'1.5 Gols (Over 1.5)", "category": "Gols", "bookie_odd": float(o_goals["Over 1.5"]), "model_prob": p_o15, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if o_goals.get("Under 1.5") and float(o_goals["Under 1.5"]) > 1.01 and 0 < p_o15 < 100:
                    valid_markets.append({"name": "Menys d'1.5 Gols (Under 1.5)", "category": "Gols", "bookie_odd": float(o_goals["Under 1.5"]), "model_prob": round(100.0 - p_o15, 1), "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                p_o35 = float(ou_probs.get("over_3_5") or 0.0)
                if o_goals.get("Over 3.5") and float(o_goals["Over 3.5"]) > 1.01 and p_o35 > 0:
                    valid_markets.append({"name": "Més de 3.5 Gols (Over 3.5)", "category": "Gols", "bookie_odd": float(o_goals["Over 3.5"]), "model_prob": p_o35, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if o_goals.get("Under 3.5") and float(o_goals["Under 3.5"]) > 1.01 and 0 < p_o35 < 100:
                    valid_markets.append({"name": "Menys de 3.5 Gols (Under 3.5)", "category": "Gols", "bookie_odd": float(o_goals["Under 3.5"]), "model_prob": round(100.0 - p_o35, 1), "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})

                # BTTS
                o_btts = p.get("odds_btts_winamax") or w_odds.get("btts") or (p.get("odds_btts") if generic_odds_are_winamax else {}) or {}
                p_by = float(p.get("prob_btts_yes") or (raw_pred.get("goals", {}).get("btts", {}).get("yes") or 0.0))
                p_bn = float(p.get("prob_btts_no") or (raw_pred.get("goals", {}).get("btts", {}).get("no") or 0.0))
                b_y_odd = o_btts.get("yes") or o_btts.get("Sí") or o_btts.get("si")
                b_n_odd = o_btts.get("no") or o_btts.get("No")
                if b_y_odd and float(b_y_odd) > 1.01 and p_by > 0:
                    valid_markets.append({"name": "Ambdós Equips Marquen (BTTS Sí)", "category": "BTTS", "bookie_odd": float(b_y_odd), "model_prob": p_by, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})
                if b_n_odd and float(b_n_odd) > 1.01 and p_bn > 0:
                    valid_markets.append({"name": "Ambdós Equips Marquen (BTTS No)", "category": "BTTS", "bookie_odd": float(b_n_odd), "model_prob": p_bn, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})

                # Córners (.5) si hi ha quotes i mitjana esperada
                o_corners = p.get("odds_corners_winamax") or w_odds.get("corners") or {}
                lambda_corn = p.get("corners_total") or (raw_pred.get("corners") or {}).get("expected_total_corners")
                if o_corners and lambda_corn and float(lambda_corn) > 0:
                    from engine.value_bet_engine import ValueBetEngine
                    for c_key, c_odd in o_corners.items():
                        try:
                            c_odd_f = float(c_odd)
                        except (TypeError, ValueError):
                            continue
                        if not math.isfinite(c_odd_f) or c_odd_f <= 1.01:
                            continue
                        parsed_c = ValueBetEngine.classify_corner_market(c_key, available_keys=o_corners.keys())
                        if parsed_c["market_type"] not in ("OVER", "UNDER") or parsed_c["market_format"] != "HALF_BALL_2WAY":
                            continue
                        c_probs = ValueBetEngine.calculate_corner_probabilities(
                            parsed_c["market_type"], parsed_c["threshold"], float(lambda_corn), market_format="HALF_BALL_2WAY"
                        )
                        if c_probs and c_probs["p_win"] > 0:
                            c_label = f"{'Menys' if parsed_c['market_type'] == 'UNDER' else 'Més'} de {parsed_c['threshold']} Córners"
                            valid_markets.append({"name": c_label, "category": "Córners", "bookie_odd": c_odd_f, "model_prob": round(c_probs["p_win"] * 100.0, 1), "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True, "matchup": matchup, "competition_id": comp_id, "date": date_str, "url": match_url, "match_id": match_id})

                # Fallback final a value_bets només si no hi havia quotes estructurades al partit
                if not valid_markets and fallback_value_bets:
                    _ingest_prepared_list(fallback_value_bets)

            if diagnostics is not None and not valid_markets:
                diagnostics["excluded_matches"].append(
                    self._exclusion_diagnostic(feed, p)
                )
            if valid_markets:
                for market in valid_markets:
                    market.setdefault("home_team_id", p.get("home_team_id"))
                    market.setdefault("away_team_id", p.get("away_team_id"))
                match_markets.append({
                    "matchup": matchup,
                    "competition_id": comp_id,
                    "date": date_str,
                    "url": match_url,
                    "match_id": match_id,
                    "markets": valid_markets
                })

        return match_markets

    def _extract_single_match_markets(self, match: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Extreu mercats reals exclusivament si estan presents i verificats.
        NO INVENTA MAI QUOTES SINTÈTIQUES O PLACEHOLDERS.
        """
        mms = self._extract_all_match_markets([match])
        return mms[0]["markets"] if mms else []

    @staticmethod
    def _compute_leg_weight(
        leg_key: str,
        global_counts: Optional[Dict[str, int]] = None,
        same_category_first_legs: Optional[Set[str]] = None,
        *,
        max_usage: int = MAX_SELECTION_USAGE_DEFAULT,
        relaxed_daily: bool = False,
    ) -> float:
        """
        Retorna el factor multiplicatiu w(leg) in (0, 1] per a la funció objectiu:
            S(C) = P_model(C) * prod_{leg in C} w(leg)
        - Mode estàndard (jornada o diari amb >5 partits):
          * us == 0: 1.00
          * mateixa categoria (#2 vs #1): 0.92 (~8.7% guany relatiu mínim per repetir)
          * altra categoria dins topall (us == 1 < max_usage): 0.96 (~4.2% guany relatiu mínim)
          * superant topall de max_usage (us >= 2): 0.72^(us - max_usage + 1) (només s'autoritza
            si l'alternativa desploma la probabilitat >28%, aplicant el principi rector).
        - Mode diari relaxat (<=5 partits):
          * permís explícit per repetir entre categories (0.99 / 1.00) i llindar molt suau (0.97)
            dins la mateixa categoria per maximitzar probabilitat sense penalització artificial.
        """
        counts = global_counts or {}
        usage = int(counts.get(leg_key, 0))
        in_same_first = bool(same_category_first_legs and leg_key in same_category_first_legs)

        if relaxed_daily:
            if in_same_first:
                return DAILY_RELAXED_SAME_CATEGORY_FACTOR
            if usage >= max_usage:
                return DAILY_RELAXED_CAP_EXCEEDED_FACTOR
            if usage > 0:
                return DAILY_RELAXED_CROSS_CATEGORY_FACTOR
            return 1.0

        if usage >= max_usage:
            excess = usage - max_usage + 1
            weight = CAP_EXCEEDED_REPEAT_FACTOR ** excess
            if in_same_first:
                weight *= SAME_CATEGORY_REPEAT_FACTOR
            return weight
        if in_same_first:
            return SAME_CATEGORY_REPEAT_FACTOR
        if usage > 0:
            return CROSS_CATEGORY_REPEAT_FACTOR
        return 1.0

    def _find_top_combos_exact(
        self,
        cleaned_matches: List[Dict[str, Any]],
        q_min: float,
        q_max: float,
        min_legs: int,
        max_legs: int,
        *,
        top_n: int = 1,
        forbidden_sigs: Optional[Set[frozenset]] = None,
        leg_weights: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Cerca exhaustiva exacta dels `top_n` candidats que maximitzen:
            S(C) = prod_{leg in C} (p_leg * w(leg))
        subjecte a q_min <= round(prod(odd_leg), 2) <= q_max i <=1 selecció per partit.
        Utilitza poda exacta per quota i cota superior d'score tant per k<=3 com
        en meet-in-the-middle (k>=4), preservant optimalitat global certificada.
        """
        forbidden_sigs = forbidden_sigs or set()
        weights = leg_weights or {}
        q_upper_tol = q_max + 0.005 + 1e-12
        q_lower_tol = q_min - 0.005 - 1e-12

        weighted_matches = []
        for mc in cleaned_matches:
            w_mkts = []
            for m in mc["markets"]:
                w = float(weights.get(m["leg_key"], 1.0))
                eff = m["p_dec"] * w
                w_mkts.append((eff, m["p_dec"], m["odd"], m))
            w_mkts.sort(key=lambda x: (-x[0], -x[1], x[3]["leg_key"]))
            weighted_matches.append({
                "markets": w_mkts,
                "min_odd": mc["min_odd"],
                "max_odd": mc["max_odd"],
                "max_eff": w_mkts[0][0],
            })

        weighted_matches.sort(key=lambda x: x["max_eff"], reverse=True)
        top_candidates: List[Dict[str, Any]] = []

        def current_threshold() -> float:
            if len(top_candidates) < top_n:
                return -1.0
            return top_candidates[-1]["score"]

        def consider_candidate(candidate: Dict[str, Any]) -> None:
            if candidate["sig"] in forbidden_sigs:
                return
            if any(existing["sig"] == candidate["sig"] for existing in top_candidates):
                return
            top_candidates.append(candidate)
            top_candidates.sort(key=lambda item: (-item["score"], -item["p_dec"], tuple(sorted(item["sig"]))))
            del top_candidates[top_n:]

        def build_half_states(
            match_slice: Tuple[Dict[str, Any], ...],
            other_min_q: float,
            other_max_q: float,
            other_max_eff: float,
        ) -> List[Tuple[float, float, float, Tuple[Dict[str, Any], ...]]]:
            n = len(match_slice)
            rem_min_q = [1.0] * (n + 1)
            rem_max_q = [1.0] * (n + 1)
            rem_max_eff = [1.0] * (n + 1)
            for i in range(n - 1, -1, -1):
                rem_min_q[i] = rem_min_q[i + 1] * match_slice[i]["min_odd"]
                rem_max_q[i] = rem_max_q[i + 1] * match_slice[i]["max_odd"]
                rem_max_eff[i] = rem_max_eff[i + 1] * match_slice[i]["max_eff"]

            states: List[Tuple[float, float, float, Tuple[Dict[str, Any], ...]]] = []
            chosen: List[Optional[Dict[str, Any]]] = [None] * n

            def dfs(idx: int, q_acc: float, p_acc: float, eff_acc: float) -> None:
                thresh = current_threshold()
                if thresh > 0 and eff_acc * rem_max_eff[idx] * other_max_eff + 1e-15 < thresh:
                    return
                if q_acc * rem_min_q[idx] * other_min_q > q_upper_tol:
                    return
                if q_acc * rem_max_q[idx] * other_max_q < q_lower_tol:
                    return
                if idx == n:
                    states.append((q_acc, eff_acc, p_acc, tuple(chosen)))  # type: ignore[arg-type]
                    return
                for eff, p_dec, odd, leg in match_slice[idx]["markets"]:
                    chosen[idx] = leg
                    dfs(idx + 1, q_acc * odd, p_acc * p_dec, eff_acc * eff)

            dfs(0, 1.0, 1.0, 1.0)
            return states

        for k in range(min_legs, max_legs + 1):
            for match_combo in itertools.combinations(weighted_matches, k):
                combo_min_q = 1.0
                combo_max_q = 1.0
                combo_max_eff = 1.0
                for mc in match_combo:
                    combo_min_q *= mc["min_odd"]
                    combo_max_q *= mc["max_odd"]
                    combo_max_eff *= mc["max_eff"]

                if round(combo_max_q, 2) < q_min or round(combo_min_q, 2) > q_max:
                    continue

                thresh = current_threshold()
                if thresh > 0 and combo_max_eff + 1e-15 < thresh:
                    continue

                if k <= 3:
                    # Exploració directa amb poda exacta per prefix
                    chosen_direct: List[Optional[Dict[str, Any]]] = [None] * k
                    rem_min_q = [1.0] * (k + 1)
                    rem_max_q = [1.0] * (k + 1)
                    rem_max_eff = [1.0] * (k + 1)
                    for i in range(k - 1, -1, -1):
                        rem_min_q[i] = rem_min_q[i + 1] * match_combo[i]["min_odd"]
                        rem_max_q[i] = rem_max_q[i + 1] * match_combo[i]["max_odd"]
                        rem_max_eff[i] = rem_max_eff[i + 1] * match_combo[i]["max_eff"]

                    def dfs_direct(idx: int, q_acc: float, p_acc: float, eff_acc: float) -> None:
                        cur_t = current_threshold()
                        if cur_t > 0 and eff_acc * rem_max_eff[idx] + 1e-15 < cur_t:
                            return
                        if q_acc * rem_min_q[idx] > q_upper_tol:
                            return
                        if q_acc * rem_max_q[idx] < q_lower_tol:
                            return
                        if idx == k:
                            tot_odd = round(q_acc, 2)
                            if q_min <= tot_odd <= q_max:
                                choice_list = list(chosen_direct)  # type: ignore[arg-type]
                                if not self.is_valid_combo_legs(choice_list):
                                    return
                                sig = frozenset(l["leg_key"] for l in choice_list)
                                consider_candidate({
                                    "legs": choice_list,
                                    "combined_odd": tot_odd,
                                    "p_dec": p_acc,
                                    "score": eff_acc,
                                    "sig": sig,
                                })
                            return
                        for eff, p_dec, odd, leg in match_combo[idx]["markets"]:
                            chosen_direct[idx] = leg
                            dfs_direct(idx + 1, q_acc * odd, p_acc * p_dec, eff_acc * eff)

                    dfs_direct(0, 1.0, 1.0, 1.0)
                else:
                    mid = k // 2
                    left_matches = match_combo[:mid]
                    right_matches = match_combo[mid:]

                    left_min_q = math.prod(mc["min_odd"] for mc in left_matches)
                    left_max_q = math.prod(mc["max_odd"] for mc in left_matches)
                    left_max_eff = math.prod(mc["max_eff"] for mc in left_matches)
                    right_min_q = math.prod(mc["min_odd"] for mc in right_matches)
                    right_max_q = math.prod(mc["max_odd"] for mc in right_matches)
                    right_max_eff = math.prod(mc["max_eff"] for mc in right_matches)

                    right_states = build_half_states(right_matches, left_min_q, left_max_q, left_max_eff)
                    if not right_states:
                        continue
                    right_states.sort(key=lambda x: x[0])
                    right_qs = [x[0] for x in right_states]
                    max_right_eff = max(x[1] for x in right_states)

                    left_states = build_half_states(left_matches, right_min_q, right_max_q, max_right_eff)
                    if not left_states:
                        continue
                    left_states.sort(key=lambda x: -x[1])

                    for q_l, eff_l, p_l, left_choice in left_states:
                        cur_t = current_threshold()
                        if cur_t > 0 and eff_l * max_right_eff + 1e-15 < cur_t:
                            break

                        target_min_qr = q_lower_tol / q_l
                        target_max_qr = q_upper_tol / q_l

                        idx_start = bisect.bisect_left(right_qs, target_min_qr)
                        idx_end = bisect.bisect_right(right_qs, target_max_qr)

                        for idx in range(idx_start, idx_end):
                            q_r, eff_r, p_r, right_choice = right_states[idx]
                            score_comb = eff_l * eff_r
                            cur_t = current_threshold()
                            if cur_t > 0 and score_comb + 1e-15 < cur_t:
                                continue
                            tot_odd = round(q_l * q_r, 2)
                            if q_min <= tot_odd <= q_max:
                                legs = list(left_choice) + list(right_choice)
                                if not self.is_valid_combo_legs(legs):
                                    continue
                                sig = frozenset(l["leg_key"] for l in legs)
                                consider_candidate({
                                    "legs": legs,
                                    "combined_odd": tot_odd,
                                    "p_dec": p_l * p_r,
                                    "score": score_comb,
                                    "sig": sig,
                                })

        return top_candidates

    def find_optimal_category_pair(
        self,
        match_markets: List[Dict[str, Any]],
        q_min: float,
        q_max: float,
        profile_p1: str,
        profile_p2: str,
        cat_code: str,
        recommended_stake: float,
        min_legs: int = 2,
        max_legs: Optional[int] = None,
        is_multi: bool = False,
        require_positive_ev: bool = False,
        forbidden_exact: Optional[Set[str]] = None,
        global_counts: Optional[Dict[str, int]] = None,
        max_usage: int = MAX_SELECTION_USAGE_DEFAULT,
        diversify: bool = False,
        relaxed_daily: bool = False,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Cerca de la màxima probabilitat conjunta dins del conjunt de candidats.

        Compara exhaustivament totes les combinacions de fins a max_legs partits
        i mercats candidats. Si `diversify=True` o es passa `global_counts`,
        aplica la funció objectiu multiplicativa de diversificació calibrada
        sobre P_model(C) per evitar repeticions per guanys marginals mentre
        preserva el principi rector de no desplomar la probabilitat conjunta.
        """
        forbidden_exact = forbidden_exact or set()
        use_diversification = bool(diversify or global_counts is not None)

        # 1. Preparar els partits i les seves seleccions candidates
        cleaned_matches = []
        for mm in match_markets:
            m_key = self._get_match_canonical_key(mm)
            m_id = mm.get("match_id") or m_key
            valid_mkts = []
            for m in mm.get("markets", []):
                odd = float(m.get("bookie_odd", 0.0))
                prob = float(m.get("model_prob", 0.0))
                p_dec = prob / 100.0 if prob > 1.0 else prob

                if self._get_leg_key(m) in forbidden_exact or self._is_unavailable_candidate(m):
                    continue
                # require_positive_ev es conserva per compatibilitat amb callers antics;
                # l'EV no filtra candidats perquè l'objectiu és només P conjunta.
                source = str(m.get("bookie") or m.get("provenance") or "").strip().upper()
                winamax_odd = m.get("bookie_odd_winamax")
                if source and "WINAMAX" not in source:
                    continue
                if not source and winamax_odd is None:
                    continue
                if winamax_odd is not None:
                    odd = float(winamax_odd)
                if odd < 1.01 or odd > q_max or p_dec <= 0.0 or p_dec > 1.0:
                    continue

                item = dict(m)
                item["odd"] = odd
                item["p_dec"] = p_dec
                item["match_id"] = m_id
                item["bookie"] = "Winamax"
                item["provenance"] = "WINAMAX"
                item["leg_key"] = self._get_leg_key(item)
                valid_mkts.append(item)

            if valid_mkts:
                valid_mkts.sort(key=lambda x: x["p_dec"], reverse=True)
                cleaned_matches.append({
                    "match": mm,
                    "match_id": m_id,
                    "canonical_key": m_key,
                    "markets": valid_mkts,
                    "min_odd": min(x["odd"] for x in valid_mkts),
                    "max_odd": max(x["odd"] for x in valid_mkts),
                    "max_prob": max(x["p_dec"] for x in valid_mkts),
                    "min_prob": min(x["p_dec"] for x in valid_mkts)
                })

        num_matches = len(cleaned_matches)
        if num_matches < min_legs:
            empty_1 = self.calculate_combo_summary([], profile_p1)
            empty_2 = self.calculate_combo_summary([], profile_p2)
            empty_1["category_code"] = cat_code
            empty_2["category_code"] = cat_code
            empty_1["recommended_stake"] = recommended_stake
            empty_2["recommended_stake"] = recommended_stake
            return empty_1, empty_2

        if max_legs is None:
            cheapest_per_match = sorted(mc["min_odd"] for mc in cleaned_matches)
            min_product = 1.0
            feasible_max_legs = 0
            for odd in cheapest_per_match:
                if round(min_product * odd, 2) > q_max:
                    break
                min_product *= odd
                feasible_max_legs += 1
            max_legs = min(num_matches, feasible_max_legs)
        else:
            max_legs = min(num_matches, max_legs)

        if max_legs < min_legs:
            empty_1 = self.calculate_combo_summary([], profile_p1)
            empty_2 = self.calculate_combo_summary([], profile_p2)
            for empty in (empty_1, empty_2):
                empty["category_code"] = cat_code
                empty["recommended_stake"] = recommended_stake
            return empty_1, empty_2

        all_leg_keys = {m["leg_key"] for mc in cleaned_matches for m in mc["markets"]}

        if not use_diversification:
            top_candidates = self._find_top_combos_exact(
                cleaned_matches, q_min, q_max, min_legs, max_legs, top_n=2
            )
            best_c1 = top_candidates[0] if top_candidates else None
            best_c2 = top_candidates[1] if len(top_candidates) > 1 else None
        else:
            base_counts = dict(global_counts or {})
            weights_1 = {
                lk: self._compute_leg_weight(
                    lk, base_counts, None, max_usage=max_usage, relaxed_daily=relaxed_daily
                )
                for lk in all_leg_keys
            }
            first_list = self._find_top_combos_exact(
                cleaned_matches, q_min, q_max, min_legs, max_legs,
                top_n=1, leg_weights=weights_1,
            )
            best_c1 = first_list[0] if first_list else None
            best_c2 = None
            if best_c1 is not None:
                after_first_counts = dict(base_counts)
                first_keys = set(best_c1["sig"])
                for lk in first_keys:
                    after_first_counts[lk] = after_first_counts.get(lk, 0) + 1
                weights_2 = {
                    lk: self._compute_leg_weight(
                        lk, after_first_counts, first_keys,
                        max_usage=max_usage, relaxed_daily=relaxed_daily,
                    )
                    for lk in all_leg_keys
                }
                second_list = self._find_top_combos_exact(
                    cleaned_matches, q_min, q_max, min_legs, max_legs,
                    top_n=1, forbidden_sigs={best_c1["sig"]}, leg_weights=weights_2,
                )
                best_c2 = second_list[0] if second_list else None

        # Garantir ordre #1 >= #2 en probabilitat real del model
        chosen_pair = [c for c in (best_c1, best_c2) if c is not None]
        chosen_pair.sort(key=lambda item: (-item["p_dec"], tuple(sorted(item["sig"]))))

        c1_legs = chosen_pair[0]["legs"] if len(chosen_pair) >= 1 else []
        c2_legs = chosen_pair[1]["legs"] if len(chosen_pair) >= 2 else []

        c1_res = self.calculate_combo_summary(c1_legs, profile_p1)
        c2_res = self.calculate_combo_summary(c2_legs, profile_p2)

        c1_res["category_code"] = cat_code
        c2_res["category_code"] = cat_code
        c1_res["recommended_stake"] = recommended_stake
        c2_res["recommended_stake"] = recommended_stake

        return c1_res, c2_res

    def find_pair_safe(
        self,
        match_markets: List[Dict[str, Any]],
        is_multi: bool = False,
        global_counts: Optional[Dict[str, int]] = None,
        forbidden_exact: Optional[Set[str]] = None,
        max_usage: int = MAX_SELECTION_USAGE_DEFAULT,
        allow_duos: bool = False,
        require_positive_ev: bool = False,
        diversify: bool = False,
        relaxed_daily: bool = False,
        **kwargs
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Genera exactament les 2 combinades segures de quota 2.00 - 3.00 optimitzant probabilitat."""
        prefix = "Mega-Combinada Multi-Lliga" if is_multi else "Combinada"
        return self.find_optimal_category_pair(
            match_markets=match_markets,
            q_min=INTERVAL_SAFE[0],
            q_max=INTERVAL_SAFE[1],
            profile_p1=f"{prefix} Segura #1 (Cuota 2-3)",
            profile_p2=f"{prefix} Segura #2 (Cuota 2-3 Alternativa)",
            cat_code="SAFE",
            recommended_stake=25.0,
            min_legs=2,
            is_multi=is_multi,
            require_positive_ev=require_positive_ev,
            forbidden_exact=forbidden_exact,
            global_counts=global_counts,
            max_usage=max_usage,
            diversify=diversify,
            relaxed_daily=relaxed_daily,
        )

    def find_pair_semi(
        self,
        match_markets: List[Dict[str, Any]],
        is_multi: bool = False,
        global_counts: Optional[Dict[str, int]] = None,
        forbidden_exact: Optional[Set[str]] = None,
        max_usage: int = MAX_SELECTION_USAGE_DEFAULT,
        allow_duos: bool = False,
        require_positive_ev: bool = False,
        diversify: bool = False,
        relaxed_daily: bool = False,
        **kwargs
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Genera exactament les 2 combinades semi-arriscades de quota 9.00 - 11.00 optimitzant probabilitat."""
        prefix = "Mega-Combinada Multi-Lliga" if is_multi else "Combinada"
        return self.find_optimal_category_pair(
            match_markets=match_markets,
            q_min=INTERVAL_SEMI[0],
            q_max=INTERVAL_SEMI[1],
            profile_p1=f"{prefix} Semi-Arriscada #1 (Cuota ~10.0)",
            profile_p2=f"{prefix} Semi-Arriscada #2 (Cuota ~10.0 Alternativa)",
            cat_code="SEMI",
            recommended_stake=10.0,
            min_legs=2,
            is_multi=is_multi,
            require_positive_ev=require_positive_ev,
            forbidden_exact=forbidden_exact,
            global_counts=global_counts,
            max_usage=max_usage,
            diversify=diversify,
            relaxed_daily=relaxed_daily,
        )

    def find_pair_risky(
        self,
        match_markets: List[Dict[str, Any]],
        is_multi: bool = False,
        global_counts: Optional[Dict[str, int]] = None,
        forbidden_exact: Optional[Set[str]] = None,
        max_usage: int = MAX_SELECTION_USAGE_DEFAULT,
        allow_duos: bool = False,
        require_positive_ev: bool = False,
        diversify: bool = False,
        relaxed_daily: bool = False,
        **kwargs
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Genera exactament les 2 combinades arriscades de quota 29.00 - 31.00 optimitzant probabilitat."""
        prefix = "Mega-Combinada Multi-Lliga" if is_multi else "Combinada"
        return self.find_optimal_category_pair(
            match_markets=match_markets,
            q_min=INTERVAL_RISKY[0],
            q_max=INTERVAL_RISKY[1],
            profile_p1=f"{prefix} Arriscada #1 (Cuota >= 30.0)",
            profile_p2=f"{prefix} Arriscada #2 (Cuota >= 30.0 Alternativa)",
            cat_code="RISKY",
            recommended_stake=5.0,
            min_legs=2,
            is_multi=is_multi,
            require_positive_ev=require_positive_ev,
            forbidden_exact=forbidden_exact,
            global_counts=global_counts,
            max_usage=max_usage,
            diversify=diversify,
            relaxed_daily=relaxed_daily,
        )

    def find_safe_combination(self, predicted_matches: List[Dict[str, Any]], **kwargs) -> Dict[str, Any]:
        """Troba la millor combinada segura C1 (compatibilitat)."""
        mms = self._extract_all_match_markets(predicted_matches)
        c1, _ = self.find_pair_safe(mms, is_multi=False, **kwargs)
        return c1

    def find_semi_combination(self, predicted_matches: List[Dict[str, Any]], **kwargs) -> Dict[str, Any]:
        """Troba la millor combinada semi-arriscada C1 (compatibilitat)."""
        mms = self._extract_all_match_markets(predicted_matches)
        c1, _ = self.find_pair_semi(mms, is_multi=False, **kwargs)
        return c1

    def find_high_odd_combination(self, predicted_matches: List[Dict[str, Any]], **kwargs) -> Dict[str, Any]:
        """Troba la millor combinada arriscada C1 (compatibilitat)."""
        mms = self._extract_all_match_markets(predicted_matches)
        c1, _ = self.find_pair_risky(mms, is_multi=False, **kwargs)
        return c1

    def generate_full_combos_suite(
        self,
        matches: List[Dict[str, Any]],
        is_multi: bool = False,
        allow_same_match_duo: bool = False,
        require_positive_ev: bool = False,
        is_daily: bool = False,
        max_selection_usage: int = MAX_SELECTION_USAGE_DEFAULT,
    ) -> Dict[str, Any]:
        """
        Genera el paquet oficial de 6 combinades ordinàries:
        - 2 Combinades Segures (cuota 2.00 - 3.00)
        - 2 Combinades Semi-Arriscades (cuota 9.00 - 11.00)
        - 2 Combinades Arriscades (cuota 29.00 - 31.00)
        Ordenades DINS de cada categoria exclusivament per probabilitat conjunta descendent: #1 >= #2,
        amb diversificació multiplicativa calibrada (sense repetir per guanys marginals i topall suau
        de 2 usos per selecció a la jornada; relaxat en dies amb <=5 partits).
        """
        diagnostics = {"discarded_prepared": 0, "excluded_matches": []}
        mms = self._extract_all_match_markets(matches or [], diagnostics)
        diagnostics["matches_with_odds"] = len(mms)
        diagnostics["matches_count"] = len(mms) + len(diagnostics["excluded_matches"])
        diagnostics["eligible_selections"] = sum(len(m["markets"]) for m in mms)
        excluded_counts = Counter(
            item.get("reason_code", "NO_VERIFIED_QUOTES")
            for item in diagnostics["excluded_matches"]
        )
        diagnostics["excluded_by_reason"] = dict(sorted(excluded_counts.items()))
        if len(mms) < 2:
            if diagnostics["matches_count"] == 0:
                reason_code = "NO_MATCHES"
                reason = "No hi ha partits programats per analitzar en aquesta data."
            elif len(mms) == 0 and excluded_counts.get("SOURCE_UNAVAILABLE", 0):
                reason_code = "SOURCE_UNAVAILABLE"
                error_codes = sorted({
                    str(item["fetch_error"])
                    for item in diagnostics["excluded_matches"]
                    if item.get("reason_code") == "SOURCE_UNAVAILABLE" and item.get("fetch_error")
                })
                error_suffix = f" Codi de font: {', '.join(error_codes)}." if error_codes else ""
                reason = (
                    f"No hi ha quotes verificades perquè la font de Winamax no ha lliurat una captura utilitzable."
                    f" {diagnostics['matches_count']} partits afectats.{error_suffix}"
                )
            elif len(mms) == 0 and excluded_counts.get("STALE_QUOTES", 0):
                reason_code = "STALE_QUOTES"
                reason = (
                    f"No hi ha quotes verificades actuals; les úniques quotes disponibles són caducades. "
                    f"Partits analitzats: {diagnostics['matches_count']}."
                )
            elif len(mms) == 0:
                reason_code = "NO_VERIFIED_QUOTES"
                reason = (
                    f"No hi ha seleccions Winamax verificades amb quota vàlida. "
                    f"Partits analitzats: {diagnostics['matches_count']}."
                )
            else:
                reason_code = "INSUFFICIENT_DISTINCT_MATCHES"
                reason = (
                    f"Només {len(mms)} partit té seleccions Winamax verificades; "
                    "les combinades ordinàries requereixen almenys dos partits diferents."
                )
            diagnostics["reason_code"] = reason_code
            diagnostics["reason"] = reason
            category_results = {}
            for code, interval in (
                ("SAFE", INTERVAL_SAFE), ("SEMI", INTERVAL_SEMI), ("RISKY", INTERVAL_RISKY)
            ):
                category_results[code] = {
                    "interval": {"min": interval[0], "max": interval[1]},
                    "required": 2,
                    "generated": 0,
                    "reason_code": reason_code,
                    "reason": reason,
                    "search_performed": False,
                }
            diagnostics["category_results"] = category_results
            return {
                "safe": [], "semi": [], "risky": [],
                "safe_combo": self.calculate_combo_summary([], "Combinada Segura"),
                "risky_combo": self.calculate_combo_summary([], "Combinada Arriscada"),
                "diagnostics": diagnostics,
                "unavailable_reasons": dict.fromkeys(("SAFE", "SEMI", "RISKY"), reason),
            }

        relaxed_daily = bool(is_daily and len(mms) <= DAILY_RELAXED_MATCH_THRESHOLD)
        global_counts: Dict[str, int] = {}

        def _record_usage(combo: Dict[str, Any]) -> None:
            for leg in combo.get("legs") or []:
                lk = leg.get("leg_key") or self._get_leg_key(leg)
                global_counts[lk] = global_counts.get(lk, 0) + 1

        # 1. SAFE (2.00 - 3.00)
        safe_1, safe_2 = self.find_pair_safe(
            mms, is_multi=is_multi, require_positive_ev=require_positive_ev,
            global_counts=global_counts, max_usage=max_selection_usage,
            diversify=True, relaxed_daily=relaxed_daily,
        )
        for combo in (safe_1, safe_2):
            _record_usage(combo)

        # 2. SEMI (9.00 - 11.00)
        semi_1, semi_2 = self.find_pair_semi(
            mms, is_multi=is_multi, require_positive_ev=require_positive_ev,
            global_counts=global_counts, max_usage=max_selection_usage,
            diversify=True, relaxed_daily=relaxed_daily,
        )
        for combo in (semi_1, semi_2):
            _record_usage(combo)

        # 3. RISKY (29.00 - 31.00)
        risky_1, risky_2 = self.find_pair_risky(
            mms, is_multi=is_multi, require_positive_ev=require_positive_ev,
            global_counts=global_counts, max_usage=max_selection_usage,
            diversify=True, relaxed_daily=relaxed_daily,
        )
        for combo in (risky_1, risky_2):
            _record_usage(combo)

        safe_list = [c for c in [safe_1, safe_2] if c.get("legs")]
        semi_list = [c for c in [semi_1, semi_2] if c.get("legs")]
        risky_list = [c for c in [risky_1, risky_2] if c.get("legs")]

        # Ordenar per la probabilitat decimal sense arrodoniments de presentació.
        safe_list.sort(key=lambda x: x.get("combined_prob_exact", 0.0), reverse=True)
        semi_list.sort(key=lambda x: x.get("combined_prob_exact", 0.0), reverse=True)
        risky_list.sort(key=lambda x: x.get("combined_prob_exact", 0.0), reverse=True)

        unavailable_reasons = {}
        category_results = {}
        interval_by_code = {
            "SAFE": INTERVAL_SAFE,
            "SEMI": INTERVAL_SEMI,
            "RISKY": INTERVAL_RISKY,
        }
        for code, combos in (("SAFE", safe_list), ("SEMI", semi_list), ("RISKY", risky_list)):
            interval = interval_by_code[code]
            if len(combos) < 2:
                unavailable_reasons[code] = (
                    f"S'han generat {len(combos)} de 2 combinades dins de la quota "
                    f"{interval[0]:g}–{interval[1]:g}; les combinades han d'utilitzar quotes verificades "
                    "i una selecció com a màxim per partit."
                )
            category_results[code] = {
                "interval": {"min": interval[0], "max": interval[1]},
                "required": 2,
                "generated": len(combos),
                "reason_code": "OK" if len(combos) >= 2 else "NO_FEASIBLE_COMBINATION",
                "reason": unavailable_reasons.get(code),
                "search_performed": True,
            }

        missing_categories = [code for code, result in category_results.items() if result["generated"] < 2]
        diagnostics["category_results"] = category_results
        diagnostics["reason_code"] = "NO_FEASIBLE_COMBINATION" if missing_categories else "OK"
        diagnostics["reason"] = (
            "No s'han trobat dues combinades vàlides en una o més categories després d'aplicar els intervals "
            "de quota, les quotes verificades i el límit d'una selecció per partit."
            if missing_categories else "S'han generat dues combinades vàlides per a cada categoria."
        )
        diagnostics["categories_without_two_combos"] = missing_categories

        return {
            "safe": safe_list,
            "semi": semi_list,
            "risky": risky_list,
            "safe_combo": safe_list[0] if safe_list else safe_1,
            "risky_combo": risky_list[0] if risky_list else risky_1,
            "unavailable_reasons": unavailable_reasons,
            "diagnostics": diagnostics,
            "optimization": {
                "method": "exhaustive_distinct_match_combinations",
                "objective": "joint_model_probability_with_repetition_control",
                "joint_probability_assumption": "independence_between_distinct_matches",
                "global_optimum_within_candidates": True,
                "diversification": {
                    "mode": "relaxed_daily" if relaxed_daily else "standard",
                    "max_selection_usage_soft_cap": max_selection_usage,
                    "relaxed_daily_threshold": DAILY_RELAXED_MATCH_THRESHOLD,
                    "same_category_repeat_factor": (
                        DAILY_RELAXED_SAME_CATEGORY_FACTOR if relaxed_daily else SAME_CATEGORY_REPEAT_FACTOR
                    ),
                    "cross_category_repeat_factor": (
                        DAILY_RELAXED_CROSS_CATEGORY_FACTOR if relaxed_daily else CROSS_CATEGORY_REPEAT_FACTOR
                    ),
                    "cap_exceeded_repeat_factor": (
                        DAILY_RELAXED_CAP_EXCEEDED_FACTOR if relaxed_daily else CAP_EXCEEDED_REPEAT_FACTOR
                    ),
                    "max_observed_selection_usage": max(global_counts.values(), default=0),
                },
            }
        }

    def generate_few_matches_combos_suite(
        self,
        day_matches: List[Dict[str, Any]],
        require_positive_ev: bool = False
    ) -> Dict[str, Any]:
        """
        Genera combinades per a dies amb 2 o 3 partits.
        Exigeix estrictament partits diferents i quotes reals verificades.
        Si una categoria no pot assolir el seu interval estricte, retorna buit
        sense inventar quotes fictícies ni relaxar intervals.
        """
        return self.generate_full_combos_suite(
            day_matches,
            is_multi=len(set(m.get("competition_id") for m in day_matches if m.get("competition_id"))) > 1,
            require_positive_ev=require_positive_ev
        )

    def generate_daily_combos_suite(self, day_matches: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Genera la Suite Oficial de 6 Combinades del Dia (2 Segures, 2 Semi, 2 Arriscades):
        - Sense partits programats: has_matches = False.
        - Partit únic: no es poden crear combinades ordinàries (requereixen >= 2 partits diferents).
        - 2 o més partits: genera les combinades òptimes de màxima probabilitat conjunta.
        """
        if not day_matches:
            suite = self.generate_full_combos_suite([])
            suite.update({
                "has_matches": False,
                "matches_count": 0,
                "league_note": "Sense partits programats per a avui a cap de les 7 lligues analitzades.",
            })
            return suite

        # Deduplicar per identitat canònica
        seen_suite_keys = set()
        deduped = []
        for m in day_matches:
            mk = self._get_match_canonical_key(m)
            if mk not in seen_suite_keys:
                seen_suite_keys.add(mk)
                deduped.append(m)
        day_matches = deduped

        comps = {m.get("competition_id") for m in day_matches if m.get("competition_id")}
        comp_map = {
            "LALIGA": "LaLiga EA Sports",
            "PREMIER": "Premier League",
            "HYPERMOTION": "LaLiga Hypermotion",
            "CHAMPIONSHIP": "EFL Championship",
            "BUNDESLIGA": "Bundesliga",
            "LIGUE1": "Ligue 1",
            "SERIEA": "Serie A"
        }
        comp_names = sorted(comp_map.get(c, c) for c in comps)

        if len(day_matches) == 1:
            m_title = self.format_matchup_title(day_matches[0])
            suite = self.generate_full_combos_suite(day_matches)
            suite.update(has_matches=True, matches_count=1, league_note=f"Partit únic d’avui: {m_title}. No es poden generar combinades ordinàries amb menys de dos partits diferents.")
            return suite

        is_multi = len(comps) > 1
        suite = self.generate_full_combos_suite(
            day_matches, is_multi=is_multi, require_positive_ev=False, is_daily=True
        )
        suite["has_matches"] = True
        suite["matches_count"] = len(day_matches)

        if len(comps) == 1:
            suite["league_note"] = f"Partits exclusius de {comp_names[0]} d'avui ({len(day_matches)} partits)"
        else:
            suite["league_note"] = f"Partits del dia de múltiples lligues ({', '.join(comp_names)}) · {len(day_matches)} partits"

        return suite

    def analyze_jornada_combos(self, predicted_matches: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Genera el paquet complet de 6 combinades per a la jornada."""
        return self.generate_full_combos_suite(predicted_matches, is_multi=False, require_positive_ev=False)

    def analyze_multileague_combos(self, all_matches: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Genera el paquet complet de 6 combinades multilliga."""
        return self.generate_daily_combos_suite(all_matches)
