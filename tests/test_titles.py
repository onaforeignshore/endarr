from utils.titles import normalize_release_title as n


def test_dashes_and_groups_normalize():
    assert n("Complete.Strangers.2020.1080p.WEB-DL.DD2.0.H.264-FGT") == \
        n("Complete.Strangers.2020.1080p.WEB-DL.DD2.0.H.264-EVO[TGx] ⭐")


def test_space_separated_group_removed():
    assert n("Married at First Sight S14E01 720p WEB h264 KOMPOST[eztv re]") == \
        "married at first sight s14e01 720p web h264"


def test_normal_title_preserved():
    assert n("The Matrix 1999") == "the matrix 1999"