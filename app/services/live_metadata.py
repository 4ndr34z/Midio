"""Sanntids metadata- og albumcover-motor for nettradio og mediekilder (re-eksporterer hostd.live_metadata)."""

from __future__ import annotations

from hostd.live_metadata import (
    LIVE_ART_DIR,
    detect_image_mime,
    enrich_live_playback_metadata,
    fetch_nrk_live_metadata,
    get_live_art_search_dirs,
    lookup_song_artwork_and_album,
    parse_icy_artist_title,
    resolve_live_art_file,
)

__all__ = [
    "LIVE_ART_DIR",
    "detect_image_mime",
    "enrich_live_playback_metadata",
    "fetch_nrk_live_metadata",
    "get_live_art_search_dirs",
    "lookup_song_artwork_and_album",
    "parse_icy_artist_title",
    "resolve_live_art_file",
]
