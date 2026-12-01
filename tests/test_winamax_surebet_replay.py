from scripts.replay_winamax_surebet import _jornada_bucket


def test_jornada_replay_keeps_rounds_separate_and_unknown_rounds_unmerged():
    assert _jornada_bucket("PREMIER", {"jornada": 13}) == ("PREMIER", "J13")
    assert _jornada_bucket("PREMIER", {"jornada": 14}) == ("PREMIER", "J14")
    assert _jornada_bucket("PREMIER", {"match_id": "match-a"}) == ("PREMIER", "UNKNOWN:match-a")
    assert _jornada_bucket("PREMIER", {"match_id": "match-b"}) == ("PREMIER", "UNKNOWN:match-b")
