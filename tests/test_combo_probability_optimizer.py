"""
tests/test_combo_probability_optimizer.py
=========================================
Bateria de proves automatitzades exhaustives segons els requeriments d'auditoria:
- Test 1: Intervals estrictes de quotes (SAFE [2.00, 3.00], SEMI [9.00, 11.00], RISKY [29.00, 31.00]).
- Test 2: Quantitat obligatòria de 6 combinades (2 SAFE, 2 SEMI, 2 RISKY) quan hi ha opcions elegibles.
- Test 3: Optimització exclusivament probabilística (max P_model, ignorant completament el major EV/quota).
- Test 4: Independència absoluta del ROI (modificar artificialment ROI/EV no altera la classificació).
- Test 5: Optimalitat global certificada enfront de força bruta exhaustiva.
- Test 6: Absència de correlacions o seleccions dependents intra-partit (màxim 1 selecció per partit).
- Test 7: Quotes reals verificades (mai quotes fictícies ni sintètiques).
- Test 8: Regressió (Elo, Power Rankings, +EV i Surebets funcionen correctament).
"""

import copy
import itertools
import pytest
from engine.combo_bet_engine import (
    ComboBetEngine,
    INTERVAL_SAFE,
    INTERVAL_SEMI,
    INTERVAL_RISKY
)
from model.rank_engine import RankEngine
from engine.value_bet_engine import ValueBetEngine
from engine.arbitrage_engine import ArbitrageEngine


# =============================================================================
# FIXTURES
# =============================================================================

@pytest.fixture
def combo_engine():
    return ComboBetEngine()


@pytest.fixture
def rich_matches_pool():
    """Pool de 8 partits de prova amb mercats realistes i verificats."""
    matches = []
    base_data = [
        ("M1", "Real Madrid vs Getafe", "LALIGA", 1.25, 78.0, 1.85, 52.0, 1.30, 75.0),
        ("M2", "Barcelona vs Espanyol", "LALIGA", 1.30, 75.0, 1.90, 50.0, 1.35, 72.0),
        ("M3", "Arsenal vs Fulham", "PREMIER", 1.28, 76.0, 1.80, 53.0, 1.25, 77.0),
        ("M4", "Liverpool vs Everton", "PREMIER", 1.35, 72.0, 2.05, 47.0, 1.40, 69.0),
        ("M5", "Bayern Munich vs Augsburg", "BUNDESLIGA", 1.22, 80.0, 1.75, 55.0, 1.28, 76.0),
        ("M6", "Dortmund vs Bochum", "BUNDESLIGA", 1.32, 73.0, 1.95, 49.0, 1.35, 71.0),
        ("M7", "PSG vs Lens", "LIGUE1", 1.30, 74.0, 1.90, 51.0, 1.30, 74.0),
        ("M8", "Inter vs Bologna", "SERIEA", 1.38, 70.0, 2.10, 46.0, 1.42, 68.0),
    ]
    for mid, matchup, comp, q_dc, p_dc, q_win, p_win, q_ou, p_ou in base_data:
        matches.append({
            "match_id": mid,
            "matchup": matchup,
            "competition_id": comp,
            "markets": [
                {"name": f"1X - {matchup.split(' vs ')[0]} o Empat", "category": "Doble Oportunitat", "bookie_odd": q_dc, "model_prob": p_dc, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": f"1 - Victòria {matchup.split(' vs ')[0]}", "category": "1X2", "bookie_odd": q_win, "model_prob": p_win, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": "Més d'1.5 Gols", "category": "Gols", "bookie_odd": q_ou, "model_prob": p_ou, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
            ]
        })
    return matches


# =============================================================================
# TEST 1: INTERVALS ESTRICTES
# =============================================================================

def test_1_strict_odds_intervals(combo_engine, rich_matches_pool):
    """Cap combinada pot sortir del seu interval de quota obligatori."""
    suite = combo_engine.generate_full_combos_suite(rich_matches_pool)

    # SAFE
    assert len(suite["safe"]) >= 1
    for c in suite["safe"]:
        q = c["combined_odd"]
        assert INTERVAL_SAFE[0] <= q <= INTERVAL_SAFE[1], f"SAFE fora d'interval: {q} not in [{INTERVAL_SAFE[0]}, {INTERVAL_SAFE[1]}]"

    # SEMI
    assert len(suite["semi"]) >= 1
    for c in suite["semi"]:
        q = c["combined_odd"]
        assert INTERVAL_SEMI[0] <= q <= INTERVAL_SEMI[1], f"SEMI fora d'interval: {q} not in [{INTERVAL_SEMI[0]}, {INTERVAL_SEMI[1]}]"

    # RISKY
    assert len(suite["risky"]) >= 1
    for c in suite["risky"]:
        q = c["combined_odd"]
        assert INTERVAL_RISKY[0] <= q <= INTERVAL_RISKY[1], f"RISKY fora d'interval: {q} not in [{INTERVAL_RISKY[0]}, {INTERVAL_RISKY[1]}]"


# =============================================================================
# TEST 2: QUANTITAT OBLIGATÒRIA DE 6 COMBINADES
# =============================================================================

def test_2_generates_six_combos_when_sufficient(combo_engine, rich_matches_pool):
    """Quan existeixen suficients opcions elegibles, es generen exactament 6 combinades (2 SAFE, 2 SEMI, 2 RISKY)."""
    suite = combo_engine.generate_full_combos_suite(rich_matches_pool)
    assert len(suite["safe"]) == 2, f"Esperades 2 SAFE, trobades {len(suite['safe'])}"
    assert len(suite["semi"]) == 2, f"Esperades 2 SEMI, trobades {len(suite['semi'])}"
    assert len(suite["risky"]) == 2, f"Esperades 2 RISKY, trobades {len(suite['risky'])}"

    # C1 i C2 han de ser diferents
    def _legs_names(combo):
        return set(l.get("name") or l.get("selection_name") for l in combo["legs"])

    assert suite["safe"][0]["combined_odd"] != suite["safe"][1]["combined_odd"] or _legs_names(suite["safe"][0]) != _legs_names(suite["safe"][1])
    assert suite["semi"][0]["combined_odd"] != suite["semi"][1]["combined_odd"] or _legs_names(suite["semi"][0]) != _legs_names(suite["semi"][1])
    assert suite["risky"][0]["combined_odd"] != suite["risky"][1]["combined_odd"] or _legs_names(suite["risky"][0]) != _legs_names(suite["risky"][1])


# =============================================================================
# TEST 3: OPTIMITZACIÓ EXCLUSIVAMENT PROBABILÍSTICA (TRIAR A SOBRE B)
# =============================================================================

def test_3_pure_probability_optimization_safe(combo_engine):
    """
    Construeix dues combinades vàlides a SAFE:
    - Combinada A: quota 2,10 i probabilitat 51% (EV = 0.51 * 2.10 - 1 = +7.1%).
    - Combinada B: quota 2,90 i probabilitat 40% (EV = 0.40 * 2.90 - 1 = +16.0%).
    Encara que B tingui millor valor esperat i quota més alta, S'HA D'ESCOLLIR A.
    """
    matches = [
        {
            "match_id": "M_A1",
            "matchup": "Match A1",
            "markets": [
                {"name": "Sel A1", "bookie_odd": 1.40, "model_prob": 72.0, "bookie": "Winamax", "is_verified": True},
                {"name": "Sel B1", "bookie_odd": 1.70, "model_prob": 60.0, "bookie": "Winamax", "is_verified": True},
            ]
        },
        {
            "match_id": "M_A2",
            "matchup": "Match A2",
            "markets": [
                # 1.40 * 1.50 = 2.10, probabilitat 0.72 * 0.7083 = 0.51 (51%)
                {"name": "Sel A2", "bookie_odd": 1.50, "model_prob": 70.833, "bookie": "Winamax", "is_verified": True},
                # 1.70 * 1.70588 = 2.90, probabilitat 0.60 * 0.6667 = 0.40 (40%)
                {"name": "Sel B2", "bookie_odd": 1.70588, "model_prob": 66.667, "bookie": "Winamax", "is_verified": True},
            ]
        }
    ]

    c1, c2 = combo_engine.find_pair_safe(matches)
    assert c1["legs"] != [], "C1 ha de trobar-se"

    chosen_names = {l["name"] for l in c1["legs"]}
    assert "Sel A1" in chosen_names and "Sel A2" in chosen_names, f"El sistema havia de triar A (51% prob) però ha triat: {chosen_names}"
    assert c1["combined_odd"] == 2.10
    assert abs(c1["combined_prob_pct"] - 51.0) < 0.2


def test_3_pure_probability_optimization_semi(combo_engine):
    """
    Prova equivalent per a SEMI [9.00, 11.00]:
    - Combinada A: quota 9.20, probabilitat 15%.
    - Combinada B: quota 10.80, probabilitat 11% (millor EV).
    Guanya sempre A.
    """
    matches = [
        {
            "match_id": "M_S1",
            "matchup": "Match S1",
            "markets": [
                {"name": "Sel A1", "bookie_odd": 3.0, "model_prob": 40.0, "bookie": "Winamax", "is_verified": True},
                {"name": "Sel B1", "bookie_odd": 3.2, "model_prob": 34.0, "bookie": "Winamax", "is_verified": True},
            ]
        },
        {
            "match_id": "M_S2",
            "matchup": "Match S2",
            "markets": [
                # 3.0 * 3.067 = 9.20, prob = 0.40 * 0.375 = 15.0%
                {"name": "Sel A2", "bookie_odd": 3.0667, "model_prob": 37.5, "bookie": "Winamax", "is_verified": True},
                # 3.2 * 3.375 = 10.80, prob = 0.34 * 0.3235 = 11.0% (EV: 0.11 * 10.8 = +18.8% vs +38%)
                {"name": "Sel B2", "bookie_odd": 3.375, "model_prob": 32.353, "bookie": "Winamax", "is_verified": True},
            ]
        }
    ]

    c1, _ = combo_engine.find_pair_semi(matches)
    chosen_names = {l["name"] for l in c1["legs"]}
    assert "Sel A1" in chosen_names and "Sel A2" in chosen_names
    assert abs(c1["combined_prob_pct"] - 15.0) < 0.2


def test_3_pure_probability_optimization_risky(combo_engine):
    """
    Prova equivalent per a RISKY [29.00, 31.00]:
    - Combinada A: quota 29.50, probabilitat 4.0%.
    - Combinada B: quota 30.80, probabilitat 3.1% (major quota).
    Guanya sempre A.
    """
    matches = [
        {
            "match_id": "M_R1",
            "matchup": "Match R1",
            "markets": [
                {"name": "Sel A1", "bookie_odd": 5.4, "model_prob": 20.0, "bookie": "Winamax", "is_verified": True},
                {"name": "Sel B1", "bookie_odd": 5.5, "model_prob": 18.0, "bookie": "Winamax", "is_verified": True},
            ]
        },
        {
            "match_id": "M_R2",
            "matchup": "Match R2",
            "markets": [
                # 5.4 * 5.463 = 29.50, prob = 0.20 * 0.20 = 4.0%
                {"name": "Sel A2", "bookie_odd": 5.463, "model_prob": 20.0, "bookie": "Winamax", "is_verified": True},
                # 5.5 * 5.60 = 30.80, prob = 0.18 * 0.172 = 3.1%
                {"name": "Sel B2", "bookie_odd": 5.60, "model_prob": 17.22, "bookie": "Winamax", "is_verified": True},
            ]
        }
    ]

    c1, _ = combo_engine.find_pair_risky(matches)
    chosen_names = {l["name"] for l in c1["legs"]}
    assert "Sel A1" in chosen_names and "Sel A2" in chosen_names
    assert abs(c1["combined_prob_pct"] - 4.0) < 0.2


# =============================================================================
# TEST 4: INDEPENDÈNCIA DEL ROI / VALOR ESPERAT
# =============================================================================

def test_4_roi_independence_guarantee(combo_engine, rich_matches_pool):
    """
    Modifica artificialment els camps de ROI, EV o beneficis als candidats
    sense canviar-ne ni probabilitats ni quotes.
    La classificació final ha de continuar sent EXACTAMENT la mateixa.
    """
    # 1. Execució amb dades originals
    suite_orig = combo_engine.generate_full_combos_suite(rich_matches_pool)

    # 2. Creem una còpia on afegim camps econòmics artificials aleatoris
    corrupted_pool = copy.deepcopy(rich_matches_pool)
    for m in corrupted_pool:
        for mkt in m["markets"]:
            mkt["ev_pct"] = 999.0 # Intent d'enganyar amb EV gegant
            mkt["roi"] = 500.0
            mkt["expected_value"] = 1000.0
            mkt["profit_multiplier"] = 99.0

    suite_corrupted = combo_engine.generate_full_combos_suite(corrupted_pool)

    # Comprovar que cada categoria manté exactament les mateixes seleccions i ordenació
    for cat in ["safe", "semi", "risky"]:
        assert len(suite_orig[cat]) == len(suite_corrupted[cat])
        for idx in range(len(suite_orig[cat])):
            orig_legs = [l["name"] for l in suite_orig[cat][idx]["legs"]]
            corr_legs = [l["name"] for l in suite_corrupted[cat][idx]["legs"]]
            assert orig_legs == corr_legs, f"La classificació a {cat} #{idx+1} ha canviat degut a l'EV/ROI artificial!"


# =============================================================================
# TEST 5: OPTIMALITAT GLOBAL CERTIFICADA (COMPARACIÓ AMB FORÇA BRUTA)
# =============================================================================

def test_5_global_optimality_vs_brute_force(combo_engine):
    """
    Construeix un conjunt controlat de 5 partits.
    Calcula per força bruta exhaustiva (itertools sense podes) totes les combinacions
    i selecciona el màxim teòric absolut.
    Compara amb el resultat de ComboBetEngine. Han de coincidir exactament.
    """
    matches = [
        {"match_id": "M1", "matchup": "Match 1", "markets": [{"name": "M1_1", "bookie_odd": 1.25, "model_prob": 80.0, "bookie": "Winamax", "is_verified": True}, {"name": "M1_2", "bookie_odd": 1.50, "model_prob": 66.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M2", "matchup": "Match 2", "markets": [{"name": "M2_1", "bookie_odd": 1.30, "model_prob": 76.0, "bookie": "Winamax", "is_verified": True}, {"name": "M2_2", "bookie_odd": 1.60, "model_prob": 62.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M3", "matchup": "Match 3", "markets": [{"name": "M3_1", "bookie_odd": 1.28, "model_prob": 77.0, "bookie": "Winamax", "is_verified": True}, {"name": "M3_2", "bookie_odd": 1.70, "model_prob": 58.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M4", "matchup": "Match 4", "markets": [{"name": "M4_1", "bookie_odd": 1.35, "model_prob": 73.0, "bookie": "Winamax", "is_verified": True}, {"name": "M4_2", "bookie_odd": 1.80, "model_prob": 55.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M5", "matchup": "Match 5", "markets": [{"name": "M5_1", "bookie_odd": 1.40, "model_prob": 70.0, "bookie": "Winamax", "is_verified": True}, {"name": "M5_2", "bookie_odd": 1.90, "model_prob": 52.0, "bookie": "Winamax", "is_verified": True}]},
    ]

    # Força bruta pura per a SAFE [2.00, 3.00]
    all_valid_combos = []
    for k in range(2, 6):
        for m_combo in itertools.combinations(matches, k):
            cand_lists = [[dict(leg, match_id=m["match_id"]) for leg in m["markets"]] for m in m_combo]
            for choice in itertools.product(*cand_lists):
                q = 1.0
                p = 1.0
                for leg in choice:
                    q *= leg["bookie_odd"]
                    p *= (leg["model_prob"] / 100.0)
                q_round = round(q, 2)
                if 2.00 <= q_round <= 3.00:
                    sig = frozenset(f"{l['match_id']}_{l['name']}" for l in choice)
                    all_valid_combos.append({
                        "legs": choice,
                        "q": q_round,
                        "p": p,
                        "sig": sig
                    })

    # Ordenar exclusivament per probabilitat descendent
    all_valid_combos.sort(key=lambda x: (x["p"], -x["q"]), reverse=True)
    brute_force_best_p = all_valid_combos[0]["p"]
    brute_force_best_legs = {l["name"] for l in all_valid_combos[0]["legs"]}

    # Execució de ComboBetEngine
    c1, _ = combo_engine.find_pair_safe(matches)
    engine_legs = {l["name"] for l in c1["legs"]}
    engine_p = c1["combined_prob_pct"] / 100.0

    assert abs(engine_p - brute_force_best_p) < 1e-4, f"L'optimitzador no ha trobat l'òptim global! Engine p={engine_p}, BruteForce p={brute_force_best_p}"
    assert engine_legs == brute_force_best_legs, f"Les seleccions de l'òptim global no coincideixen: {engine_legs} != {brute_force_best_legs}"


# =============================================================================
# TEST 6: CORRELACIONS I SELECCIONS DEPENDENTS INTRA-PARTIT
# =============================================================================

def test_6_no_same_match_correlations(combo_engine, rich_matches_pool):
    """Comprova que mai s'inclouen 2 seleccions del mateix partit a cap combinada."""
    suite = combo_engine.generate_full_combos_suite(rich_matches_pool)
    for cat in ["safe", "semi", "risky"]:
        for c in suite[cat]:
            matchups = [l["matchup"] for l in c["legs"]]
            assert len(matchups) == len(set(matchups)), f"Detectades seleccions del mateix partit a {c['profile']}: {matchups}"


# =============================================================================
# TEST 7: QUOTES REALS I CONSISTÈNCIA DE CASA D'APOSTES
# =============================================================================

def test_7_real_verified_odds_only(combo_engine):
    """Cap selecció pot utilitzar quotes no verificades ni inventades."""
    dirty_matches = [
        {
            "match_id": "M1", "matchup": "Match 1",
            "markets": [
                {"name": "Sel 1 Unverified", "bookie_odd": 1.50, "model_prob": 70.0, "provenance": "UNVERIFIED_ODDS", "is_verified": False},
                {"name": "Sel 1 Real", "bookie_odd": 1.40, "model_prob": 72.0, "provenance": "WINAMAX", "is_verified": True}
            ]
        },
        {
            "match_id": "M2", "matchup": "Match 2",
            "markets": [
                {"name": "Sel 2 Real", "bookie_odd": 1.60, "model_prob": 65.0, "provenance": "WINAMAX", "is_verified": True}
            ]
        }
    ]
    c1, _ = combo_engine.find_pair_safe(dirty_matches)
    for leg in c1["legs"]:
        assert leg["provenance"] == "WINAMAX"
        assert leg.get("is_verified") is True
        assert "Unverified" not in leg["name"]


# =============================================================================
# TEST 8: REGRESSIÓ (ELO, POWER RANKINGS, +EV, SUREBETS)
# =============================================================================

def test_8_regression_intact_components():
    """Verifica que el nou optimitzador no altera l'Elo, Power Rankings, Value Bets ni Surebets."""
    # 1. RankEngine Elo
    re = RankEngine()
    delta_home, delta_away = re.calculate_elo_change(1600.0, 1500.0, 2, 0)
    assert delta_home > 0 and delta_away < 0

    # 2. ValueBetEngine
    ve = ValueBetEngine()
    val = ve.calculate_market_value(model_prob=0.60, bookie_odd=2.00)
    assert val["is_value"] is True
    assert val["ev_pct"] == 20.0

    # 3. ArbitrageEngine
    ae = ArbitrageEngine(min_profit_threshold=0.0)
    arb = ae.calculate_2way_arbitrage(
        leg1={"odd": 2.10, "bookmaker": "Winamax", "selection": "Over 2.5"},
        leg2={"odd": 2.10, "bookmaker": "Bet365", "selection": "Under 2.5"},
        market_name="Over/Under 2.5",
        match_info={"match_id": "M1", "matchup": "Team A vs Team B"}
    )
    assert arb is not None
    assert arb["is_surebet"] is True
