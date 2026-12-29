from utils.titles import normalize_release_title as n


def test_protected_trailing_tokens_preserved():
    for title in ["Movie-US", "Movie-UK", "Movie-HDR", "Movie-Repack", "Movie-Proper"]:
        result = n(title)
        assert title.split("-")[-1].lower() in result


def test_unlisted_group_removed():
    assert n("Movie-FOO") == "movie"
    assert n("Movie.Bar-BAZ") == "movie bar"


def test_short_or_lowercase_trailing_not_removed():
    assert n("Movie-ab") == "movie ab"
    assert n("Movie-foo") == "movie foo"


def test_false_matches_stay_different():
    assert n("Movie A 2024 1080p WEB-DL") != n("Movie B 2024 1080p WEB-DL")
    assert n("Movie 2024") != n("Movie 2023")


def test_emoji_removed():
    assert n("Movie 2024 ⭐") == "movie 2024"


def test_dashes_and_groups_normalize():
    assert n("Complete.Strangers.2020.1080p.WEB-DL.DD2.0.H.264-FGT") == \
        n("Complete.Strangers.2020.1080p.WEB-DL.DD2.0.H.264-EVO[TGx] ⭐")


def test_space_separated_group_removed():
    assert n("Married at First Sight S14E01 720p WEB h264 KOMPOST[eztv re]") == \
        "married at first sight s14e01 720p web h264"


def test_normal_title_preserved():
    assert n("The Matrix 1999") == "the matrix 1999"

def test_bae_group_removed_dash_only():
    # Conservative rule: unlisted groups are stripped only when attached by
    # a dash/dot/underscore, so space-separated tokens stay by default.
    assert n("Married At First Sight S15E14 720p WEB h264-BAE") == \
        "married at first sight s15e14 720p web h264"
    assert "bae" in n("Married At First Sight S15E14 720p WEB h264 BAE")


def test_source_token_hulu_preserved():
    assert "hulu" in n("Movie 2024 720p WEB h264 HULU")


def test_streaming_provider_tokens_preserved():
    for token in ["HULU", "Netflix", "Amazon", "Prime", "Disney", "Max", "Peacock",
                  "Paramount", "Apple", "HBO", "Showtime", "Starz"]:
        assert token.lower() in n(f"Movie 2024 720p WEB h264 {token}")


def test_mixed_case_group_stripped():
    assert n("Movie 2024 720p WEB h264-WhiteHat") == "movie 2024 720p web h264"
    assert n("Movie 2024 720p WEB h264 KOMPOST") == "movie 2024 720p web h264"


def test_conservative_preserves_space_tokens():
    assert n("Movie 2024 720p WEB h264 HULU") == "movie 2024 720p web h264 hulu"
    assert "bae" in n("Movie 2024 720p WEB h264 BAE")
    assert n("Movie 2024 720p WEB h264-BAE") == "movie 2024 720p web h264"


def test_provider_preserved_even_dash_attached():
    assert n("Movie 2024 720p WEB h264-HULU") == "movie 2024 720p web h264 hulu"
    assert n("Movie 2024 720p WEB h264-BAE") == "movie 2024 720p web h264"


from utils.titles import is_blacklisted_match


def test_blacklisted_match_exact_case_insensitive():
    assert is_blacklisted_match("Test.Movie.2024.1080p", "test.movie.2024.1080p") is True


def test_blacklisted_match_truncated_incoming():
    assert is_blacklisted_match(
        "Married.at.First.Sight.S14E05.Its.Not.a.Shore.Thing.720p.WEB.h264...",
        "Married.at.First.Sight.S14E05.Its.Not.a.Shore.Thing.720p.WEB.h264-KOMPOST[TGx]",
    ) is True


def test_blacklisted_match_full_titles_different_groups_not_collapsed():
    assert is_blacklisted_match(
        "Movie.2024.1080p-GROUP1",
        "Movie.2024.1080p-GROUP2",
    ) is False


def test_blacklisted_match_short_fragment_rejected():
    assert is_blacklisted_match("Movie...", "Movie.2024.1080p") is False
