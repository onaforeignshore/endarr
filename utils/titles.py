"""Release title normalisation utilities."""

import re
from typing import Optional

# Common scene groups that often appear as "-GROUP" at the end
SCENE_GROUPS = r'\b(?:EVO|TGx|RARBG|NTb|NTG|ETHEL|EDITH|AMZN|TEPES|YTS|MX|YIFY|RZeroX|PSA|OFT|COiN|KOMPOST|SPAMnEGGS|WhiteHat)\b'

# Terms that can legitimately end a release title after a dash.
_PROTECTED_TRAILING = {
    "web", "dl", "webdl", "webrip", "bluray", "brrip", "bdrip", "hdtv",
    "h264", "h265", "x264", "x265", "hevc", "aac", "ac3", "ddp", "dd",
    "hdr", "repack", "proper", "remux", "rerip", "real", "readnfo",
    "extended", "uncut", "unrated", "directors", "cut", "final",
    # Streaming providers that should survive even when dash-attached.
    "hulu", "netflix", "amazon", "prime", "disney", "max", "peacock",
    "paramount", "apple", "hbo", "showtime", "starz", "crunchyroll",
    "funimation", "tubi", "pluto", "roku", "vrv", "atvp", "dsnp",
    "pcok", "nf", "amzn", "dplus", "dsny", "stan", "binge", "itv",
    "bbc", "all4", "channel4", "now", "sky", "virgin",
}


def _strip_trailing_scene_group(title: str) -> str:
    """Remove an unlisted trailing scene group (e.g. -FGT, -KOMPOST).

    A trailing dash token is treated as a scene group only when it contains
    an uppercase letter and is not a common quality term.
    """
    match = re.search(r'[-_.]\s*([A-Za-z][A-Za-z0-9]*)\s*$', title)
    if not match:
        return title
    token = match.group(1)
    # Only treat alphabetic tokens of 3+ chars as possible unlisted groups.
    # This avoids stripping country codes and short quality markers.
    if len(token) < 3 or not token.isalpha():
        return title
    if token.lower() in _PROTECTED_TRAILING:
        return title
    # Scene groups are usually uppercase or mixed case.
    if not any(c.isupper() for c in token):
        return title
    return title[:match.start()]


def normalize_release_title(title: str) -> str:
    """Normalise a release title for comparison.

    Removes common prefixes, brackets, scene group suffixes, emojis, and
    normalises spaces, dots, underscores and dashes.

    Args:
        title: The original release title.

    Returns:
        Normalised title in lowercase with spaces instead of dots/underscores/dashes.
    """
    # Drop non-ASCII characters (emojis and other symbols).
    title = title.encode("ascii", "ignore").decode("ascii")

    # Remove leading website prefixes (e.g., "www.Torrenting.com - ").
    # Require spaces around the dash so "WEB-DL" is not mistaken for a prefix.
    title = re.sub(r'^[\w.-]+\.[a-z]{2,}\s+-\s+', '', title, flags=re.IGNORECASE)

    # Remove bracketed and parenthesised suffixes.
    title = re.sub(r'\[.*?\]', '', title)
    title = re.sub(r'\(.*?\)', '', title)

    # Remove known scene group tags that appear at the end (dash, dot, underscore or space).
    title = re.sub(rf'[-_.\s]\s*{SCENE_GROUPS}\s*$', '', title, flags=re.IGNORECASE)

    # Remove an unlisted trailing scene group.
    title = _strip_trailing_scene_group(title)

    # Replace dots and underscores with spaces.
    title = title.replace('.', ' ').replace('_', ' ')

    # Replace any remaining dashes with spaces.
    title = title.replace('-', ' ')

    # Collapse multiple spaces.
    title = re.sub(r'\s+', ' ', title)

    return title.strip().lower()


def _is_truncated_title(title: str) -> bool:
    """Return True if a title looks like an *Arr-truncated release title.

    Sonarr (and sometimes Radarr/Lidarr) shorten long release titles in
    webhook payloads and append an ellipsis (``...`` or ``…``). Such a
    title is a prefix of the full release title rather than a complete one.
    """
    if not title:
        return False
    stripped = title.rstrip()
    return stripped.endswith("...") or stripped.endswith("…")


def _strip_truncation_marker(title: str) -> str:
    """Remove a trailing ellipsis from a (possibly truncated) title."""
    stripped = (title or "").rstrip()
    while stripped.endswith("...") or stripped.endswith("…"):
        if stripped.endswith("..."):
            stripped = stripped[:-3].rstrip()
        else:
            stripped = stripped[:-1].rstrip()
    return stripped


def is_blacklisted_match(incoming_title: Optional[str], blacklisted_title: Optional[str]) -> bool:
    """Decide whether an incoming release title matches a blacklist entry.

    Full titles are compared case-insensitively on their raw form, so two
    different scene groups are not collapsed into one. A title that is
    truncated (ends in an ellipsis) is matched by its normalised prefix
    against the blacklist entry, which closes the gap where a blacklisted
    release could be re-grabbed under Sonarr's shortened ``releaseTitle``.
    """
    incoming_raw = (incoming_title or "").strip()
    blacklisted_raw = (blacklisted_title or "").strip()
    if not incoming_raw or not blacklisted_raw:
        return False

    # Exact, case-insensitive match for complete titles.
    if incoming_raw.lower() == blacklisted_raw.lower():
        return True

    truncated = _is_truncated_title(incoming_raw) or _is_truncated_title(blacklisted_raw)
    if not truncated:
        return False

    incoming_core = normalize_release_title(_strip_truncation_marker(incoming_raw))
    blacklisted_core = normalize_release_title(_strip_truncation_marker(blacklisted_raw))
    if not incoming_core or not blacklisted_core:
        return False
    # Require a meaningful prefix to avoid matching on tiny fragments.
    if min(len(incoming_core), len(blacklisted_core)) < 8:
        return False
    return (
        incoming_core == blacklisted_core
        or incoming_core.startswith(blacklisted_core)
        or blacklisted_core.startswith(incoming_core)
    )