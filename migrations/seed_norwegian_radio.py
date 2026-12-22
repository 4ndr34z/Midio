#!/usr/bin/env python3
"""Idempotent skjemamigrering, SVG-logogenerator og kuratert norsk radiokatalog for Midio."""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
SCHEMA_UP_PATH = BASE_DIR / "migrations" / "001_initial_schema.up.sql"
SCHEMA_V2_UP_PATH = BASE_DIR / "migrations" / "002_v2_features.up.sql"
SCHEMA_V3_UP_PATH = BASE_DIR / "migrations" / "003_country_radio.up.sql"
SCHEMA_V4_UP_PATH = BASE_DIR / "migrations" / "004_audiobooks.up.sql"
DEFAULT_LOGOS_DIR = BASE_DIR / "app" / "static" / "logos"
DEFAULT_ICONS_DIR = BASE_DIR / "app" / "static" / "icons"

CURATED_PODCASTS: list[dict[str, Any]] = [
    {
        "slug": "pod-oppdatert",
        "title": "Oppdatert",
        "author": "NRK",
        "description": "En historie fra nyhetsbildet forklart på 15–20 minutter hver hverdag.",
        "feed_type": "nrk",
        "nrk_series_id": "oppdatert",
        "badge_top": "PODKAST",
        "badge_main": "OPPD",
        "accent_color": "#38bdf8",
        "sort_order": 1,
    },
    {
        "slug": "pod-dagsnytt-atten",
        "title": "Dagsnytt 18",
        "author": "NRK",
        "description": "Norges viktigste debattprogram med dagens sentrale aktører.",
        "feed_type": "nrk",
        "nrk_series_id": "dagsnytt_atten",
        "badge_top": "NRK DEBATT",
        "badge_main": "DN18",
        "accent_color": "#ef4444",
        "sort_order": 2,
    },
    {
        "slug": "pod-abels-taarn",
        "title": "Abels tårn",
        "author": "NRK",
        "description": "Forskere svarer på lytternes nysgjerrige vitenskapsspørsmål.",
        "feed_type": "nrk",
        "nrk_series_id": "abels_taarn",
        "badge_top": "VITENSKAP",
        "badge_main": "ABEL",
        "accent_color": "#34d399",
        "sort_order": 3,
    },
    {
        "slug": "pod-hele-historien",
        "title": "Hele historien",
        "author": "NRK",
        "description": "Dramatiske hendelser fra virkeligheten fortalt av dem som var der.",
        "feed_type": "nrk",
        "nrk_series_id": "hele_historien",
        "badge_top": "DOKUMENTAR",
        "badge_main": "HIST",
        "accent_color": "#f59e0b",
        "sort_order": 4,
    },
    {
        "slug": "pod-berrum-beyer",
        "title": "Berrum & Beyer snakker om greier",
        "author": "NRK",
        "description": "Humor, digresjoner og dypdykk i uventede temaer.",
        "feed_type": "nrk",
        "nrk_series_id": "berrum_beyer_snakker_om_greier",
        "badge_top": "HUMOR",
        "badge_main": "B&B",
        "accent_color": "#a78bfa",
        "sort_order": 5,
    },
    {
        "slug": "pod-urix-paa-loerdag",
        "title": "Urix på lørdag",
        "author": "NRK",
        "description": "Bakgrunn og fordypning i ukens viktigste internasjonale hendelser.",
        "feed_type": "nrk",
        "nrk_series_id": "urix_paa_loerdag",
        "badge_top": "UTENRIKS",
        "badge_main": "URIX",
        "accent_color": "#06b6d4",
        "sort_order": 6,
    },
]

# Komplett kuratert norsk basiskatalog (NRK riks + distrikt, P4-gruppen, Bauer Media og lokalradio)
CURATED_STATIONS: list[dict[str, Any]] = [
    # --- NRK Riksdekkende ---
    {
        "slug": "nrk-p1-ostlandssendingen",
        "name": "NRK P1 Østlandssendingen",
        "subtitle": "Norges største radiokanal – nyheter, underholdning og musikk",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/p1_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/p1",
        "category": "nrk",
        "region": "Oslo og Viken",
        "nrk_channel_id": "p1",
        "badge_top": "NRK",
        "badge_main": "P1",
        "accent_color": "#38bdf8",
        "is_favorite": True,
        "favorite_order": 1,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-p2",
        "name": "NRK P2",
        "subtitle": "Kultur, samfunn, vitenskap og aktualitet",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/p2_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/p2",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "p2",
        "badge_top": "NRK",
        "badge_main": "P2",
        "accent_color": "#fb7185",
        "is_favorite": True,
        "favorite_order": 2,
        "codec": "AAC",
        "bitrate": 160,
    },
    {
        "slug": "nrk-p3",
        "name": "NRK P3",
        "subtitle": "Ny musikk, humor og ung kultur",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/p3_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/p3",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "p3",
        "badge_top": "NRK",
        "badge_main": "P3",
        "accent_color": "#34d399",
        "is_favorite": True,
        "favorite_order": 3,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-alltid-nyheter",
        "name": "NRK Alltid Nyheter",
        "subtitle": "Direkte nyheter døgnet rundt fra NRK, BBC og NPR",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/nyheter_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/alltid_nyheter",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "alltid_nyheter",
        "badge_top": "NRK",
        "badge_main": "NYH",
        "accent_color": "#60a5fa",
        "is_favorite": True,
        "favorite_order": 4,
        "codec": "AAC",
        "bitrate": 160,
    },
    {
        "slug": "nrk-mp3",
        "name": "NRK mP3",
        "subtitle": "Hitmusikk og elektronisk musikk uten avbrudd",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/mp3_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/mp3",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "mp3",
        "badge_top": "NRK",
        "badge_main": "mP3",
        "accent_color": "#a78bfa",
        "is_favorite": False,
        "favorite_order": 10,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-p13",
        "name": "NRK P13",
        "subtitle": "Rock, indie og musikkjournalistikk",
        "stream_url": "https://lyd.nrk.no/nrk_radio_p13_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/p13",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "p13",
        "badge_top": "NRK",
        "badge_main": "P13",
        "accent_color": "#f97316",
        "is_favorite": False,
        "favorite_order": 11,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "nrk-p1-pluss",
        "name": "NRK P1+",
        "subtitle": "Godt selskap, klassiske perler og arkivgull",
        "stream_url": "https://lyd.nrk.no/nrk_radio_p1pluss_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/p1pluss",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "p1pluss",
        "badge_top": "NRK",
        "badge_main": "P1+",
        "accent_color": "#2dd4bf",
        "is_favorite": False,
        "favorite_order": 12,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "nrk-klassisk",
        "name": "NRK Klassisk",
        "subtitle": "Klassisk musikk døgnet rundt",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/klassisk_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/klassisk",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "klassisk",
        "badge_top": "NRK",
        "badge_main": "KLA",
        "accent_color": "#e879f9",
        "is_favorite": False,
        "favorite_order": 13,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-jazz",
        "name": "NRK Jazz",
        "subtitle": "Norsk og internasjonal jazz hele døgnet",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/jazz_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/jazz",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "jazz",
        "badge_top": "NRK",
        "badge_main": "JAZZ",
        "accent_color": "#fbbf24",
        "is_favorite": True,
        "favorite_order": 5,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-folkemusikk",
        "name": "NRK Folkemusikk",
        "subtitle": "Tradisjonsmusikk og verdensmusikk",
        "stream_url": "https://lyd.nrk.no/icecast/aac/high/s0w7hwn47m/folkemusikk",
        "homepage_url": "https://radio.nrk.no/direkte/folkemusikk",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "folkemusikk",
        "badge_top": "NRK",
        "badge_main": "FOLK",
        "accent_color": "#84cc16",
        "is_favorite": False,
        "favorite_order": 14,
        "codec": "AAC",
        "bitrate": 160,
    },
    {
        "slug": "nrk-sapmi",
        "name": "NRK Sápmi",
        "subtitle": "Samiske nyheter, musikk og kultur",
        "stream_url": "https://lyd.nrk.no/nrk_radio_sami_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/sapmi",
        "category": "nrk",
        "region": "Sápmi / Riksdekkende",
        "nrk_channel_id": "sapmi",
        "badge_top": "NRK",
        "badge_main": "SÁP",
        "accent_color": "#f43f5e",
        "is_favorite": False,
        "favorite_order": 15,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "nrk-sport",
        "name": "NRK Sport",
        "subtitle": "Direktesendt sport og mesterskap",
        "stream_url": "https://lyd.nrk.no/nrk_radio_sport_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/sport",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "sport",
        "badge_top": "NRK",
        "badge_main": "SPRT",
        "accent_color": "#22c55e",
        "is_favorite": False,
        "favorite_order": 16,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "nrk-super",
        "name": "NRK Radio Super",
        "subtitle": "Radio og musikk for barn og familier",
        "stream_url": "https://lyd.nrk.no/nrk_radio_super_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/super",
        "category": "nrk",
        "region": "Riksdekkende",
        "nrk_channel_id": "super",
        "badge_top": "NRK",
        "badge_main": "SUPR",
        "accent_color": "#facc15",
        "is_favorite": False,
        "favorite_order": 17,
        "codec": "AAC",
        "bitrate": 192,
    },

    # --- NRK P1 Distriktssendinger ---
    {
        "slug": "nrk-p1-hordaland",
        "name": "NRK P1 Vestland (Hordaland)",
        "subtitle": "Distriktssending for Bergen og Hordaland",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/p1_dk8_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/p1_hordaland",
        "category": "nrk",
        "region": "Vestland",
        "nrk_channel_id": "p1_hordaland",
        "badge_top": "NRK P1",
        "badge_main": "VEST",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 30,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-p1-rogaland",
        "name": "NRK P1 Rogaland",
        "subtitle": "Distriktssending for Stavanger, Haugalandet og Rogaland",
        "stream_url": "https://lyd.nrk.no/icecast/aac/high/s0w7hwn47m/p1_dk9",
        "homepage_url": "https://radio.nrk.no/direkte/p1_rogaland",
        "category": "nrk",
        "region": "Rogaland",
        "nrk_channel_id": "p1_rogaland",
        "badge_top": "NRK P1",
        "badge_main": "ROG",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 31,
        "codec": "AAC",
        "bitrate": 160,
    },
    {
        "slug": "nrk-p1-trondelag",
        "name": "NRK P1 Trøndelag",
        "subtitle": "Distriktssending for Trondheim og Trøndelag",
        "stream_url": "https://lyd.nrk.no/icecast/mp3/high/s0w7hwn47m/p1_dk5",
        "homepage_url": "https://radio.nrk.no/direkte/p1_trondelag",
        "category": "nrk",
        "region": "Trøndelag",
        "nrk_channel_id": "p1_trondelag",
        "badge_top": "NRK P1",
        "badge_main": "TRØ",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 32,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-p1-innlandet",
        "name": "NRK P1 Innlandet",
        "subtitle": "Distriktssending for Hedmark og Oppland",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/p1_dk14_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/p1_hedmark_og_oppland",
        "category": "nrk",
        "region": "Innlandet",
        "nrk_channel_id": "p1_hedmark_og_oppland",
        "badge_top": "NRK P1",
        "badge_main": "INNL",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 33,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-p1-nordland",
        "name": "NRK P1 Nordland",
        "subtitle": "Distriktssending for Bodø, Helgeland og Lofoten",
        "stream_url": "https://lyd.nrk.no/icecast/aac/high/s0w7hwn47m/p1_dk4",
        "homepage_url": "https://radio.nrk.no/direkte/p1_nordland",
        "category": "nrk",
        "region": "Nordland",
        "nrk_channel_id": "p1_nordland",
        "badge_top": "NRK P1",
        "badge_main": "NORD",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 34,
        "codec": "AAC",
        "bitrate": 160,
    },
    {
        "slug": "nrk-p1-finnmark",
        "name": "NRK P1 Troms og Finnmark",
        "subtitle": "Distriktssending for Nord-Norge og Finnmark",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/p1_dk2_mp3_h",
        "homepage_url": "https://radio.nrk.no/direkte/p1_finnmark",
        "category": "nrk",
        "region": "Troms og Finnmark",
        "nrk_channel_id": "p1_finnmark",
        "badge_top": "NRK P1",
        "badge_main": "FINN",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 35,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "nrk-p1-vestfold",
        "name": "NRK P1 Vestfold og Telemark",
        "subtitle": "Distriktssending for Vestfold og Telemark",
        "stream_url": "https://lyd.nrk.no/icecast/aac/high/s0w7hwn47m/p1_dk12",
        "homepage_url": "https://radio.nrk.no/direkte/p1_vestfold",
        "category": "nrk",
        "region": "Vestfold og Telemark",
        "nrk_channel_id": "p1_vestfold",
        "badge_top": "NRK P1",
        "badge_main": "VTF",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 36,
        "codec": "AAC",
        "bitrate": 160,
    },
    {
        "slug": "nrk-p1-more-og-romsdal",
        "name": "NRK P1 Møre og Romsdal",
        "subtitle": "Distriktssending for Sunnmøre, Romsdal og Nordmøre",
        "stream_url": "https://cdn0-47115-liveicecast0.dna.contentdelivery.net/p1_dk6_mp3_l",
        "homepage_url": "https://radio.nrk.no/direkte/p1_more_og_romsdal",
        "category": "nrk",
        "region": "Møre og Romsdal",
        "nrk_channel_id": "p1_more_og_romsdal",
        "badge_top": "NRK P1",
        "badge_main": "M&R",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 37,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "nrk-p1-sorlandet",
        "name": "NRK P1 Sørlandet",
        "subtitle": "Distriktssending for Agder",
        "stream_url": "https://lyd.nrk.no/nrk_radio_p1_sorlandet_aac_h",
        "homepage_url": "https://radio.nrk.no/direkte/p1_sorlandet",
        "category": "nrk",
        "region": "Agder",
        "nrk_channel_id": "p1_sorlandet",
        "badge_top": "NRK P1",
        "badge_main": "SØR",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 38,
        "codec": "AAC",
        "bitrate": 192,
    },

    # --- P4-gruppen (Riksdekkende) ---
    {
        "slug": "p4-lyden-av-norge",
        "name": "P4 Lyden av Norge",
        "subtitle": "Underholdning, nyheter og variert musikk hele dagen",
        "stream_url": "https://p4.p4groupaudio.com/P04_AH",
        "homepage_url": "https://www.p4.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "NORGE",
        "badge_main": "P4",
        "accent_color": "#f59e0b",
        "is_favorite": True,
        "favorite_order": 6,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "p5-hits",
        "name": "P5 Hits",
        "subtitle": "Dagens største hits og energisk pop",
        "stream_url": "https://p5n.p4groupaudio.com/P05AAH",
        "homepage_url": "https://www.p5.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "HITS",
        "badge_main": "P5",
        "accent_color": "#ec4899",
        "is_favorite": False,
        "favorite_order": 40,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "p6-rock",
        "name": "P6 Rock",
        "subtitle": "Klassisk og moderne rock",
        "stream_url": "https://p6.p4groupaudio.com/P06_MM",
        "homepage_url": "https://www.p6rock.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "ROCK",
        "badge_main": "P6",
        "accent_color": "#ef4444",
        "is_favorite": False,
        "favorite_order": 41,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "p7-klem",
        "name": "P7 Klem",
        "subtitle": "Rolige favoritter og myke klassikere",
        "stream_url": "https://p7.p4groupaudio.com/P07_AH",
        "homepage_url": "https://www.p7klem.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "KLEM",
        "badge_main": "P7",
        "accent_color": "#f472b6",
        "is_favorite": False,
        "favorite_order": 42,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "p8-pop",
        "name": "P8 Pop",
        "subtitle": "Popklassikere fra 80-, 90- og 2000-tallet",
        "stream_url": "https://p8.p4groupaudio.com/P08_MM",
        "homepage_url": "https://www.p8pop.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "POP",
        "badge_main": "P8",
        "accent_color": "#38bdf8",
        "is_favorite": False,
        "favorite_order": 43,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "p9-retro",
        "name": "P9 Retro",
        "subtitle": "Tidløse gullkorn fra 60-, 70- og 80-tallet",
        "stream_url": "https://p9.p4groupaudio.com/P09_MH",
        "homepage_url": "https://www.p9retro.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "RETRO",
        "badge_main": "P9",
        "accent_color": "#d97706",
        "is_favorite": False,
        "favorite_order": 44,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "p10-country",
        "name": "P10 Country",
        "subtitle": "Norges countrykanal døgnet rundt",
        "stream_url": "https://p10.p4groupaudio.com/P10_AH",
        "homepage_url": "https://www.p10country.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "CNTRY",
        "badge_main": "P10",
        "accent_color": "#ca8a04",
        "is_favorite": False,
        "favorite_order": 45,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "p11-dance",
        "name": "P11 Dance",
        "subtitle": "Klubb, dance og elektroniske rytmer",
        "stream_url": "https://p11.p4groupaudio.com/P11_MH",
        "homepage_url": "https://www.p4.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "DANCE",
        "badge_main": "P11",
        "accent_color": "#8b5cf6",
        "is_favorite": False,
        "favorite_order": 46,
        "codec": "MP3",
        "bitrate": 192,
    },

    # --- Bauer Media (Riksdekkende) ---
    {
        "slug": "radio-norge",
        "name": "Radio Norge",
        "subtitle": "Variert musikk fra de siste fire tiårene",
        "stream_url": "https://live-bauerno.sharp-stream.com/radionorge_no_mp3",
        "homepage_url": "https://radioplay.no/radio-norge/",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "RADIO",
        "badge_main": "NO",
        "accent_color": "#ef4444",
        "is_favorite": True,
        "favorite_order": 7,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "radio-rock",
        "name": "Radio Rock",
        "subtitle": "Ekte rock hele døgnet",
        "stream_url": "https://live-bauerno.sharp-stream.com/radiorock_no_mp3",
        "homepage_url": "https://radioplay.no/radio-rock/",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "RADIO",
        "badge_main": "ROCK",
        "accent_color": "#f97316",
        "is_favorite": False,
        "favorite_order": 50,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "kiss-norge",
        "name": "KISS Norge",
        "subtitle": "Dance, R&B og klubbhits",
        "stream_url": "https://live-bauerno.sharp-stream.com/kiss_no_mp3",
        "homepage_url": "https://radioplay.no/kiss/",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "NORGE",
        "badge_main": "KISS",
        "accent_color": "#ec4899",
        "is_favorite": False,
        "favorite_order": 51,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "p24-7-mix",
        "name": "P24-7 Mix",
        "subtitle": "Kjente hits og nyheter gjennom hele døgnet",
        "stream_url": "https://live-bauerno.sharp-stream.com/p247mix_no_mp3",
        "homepage_url": "https://radioplay.no/p24-7-mix/",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "P24-7",
        "badge_main": "MIX",
        "accent_color": "#14b8a6",
        "is_favorite": False,
        "favorite_order": 52,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "radio-vinyl",
        "name": "Radio Vinyl",
        "subtitle": "Tidenes største klassikere fra 50-, 60- og 70-tallet",
        "stream_url": "https://live-bauerno.sharp-stream.com/vinyl_no_mp3",
        "homepage_url": "https://radioplay.no/radio-vinyl/",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "RADIO",
        "badge_main": "VINYL",
        "accent_color": "#eab308",
        "is_favorite": False,
        "favorite_order": 53,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "nrj-norge",
        "name": "NRJ Norge",
        "subtitle": "Hitmusikk kun – dagens største internasjonale hits",
        "stream_url": "https://nrj.p4groupaudio.com/NRJ_AH",
        "homepage_url": "https://www.nrj.no",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "HIT",
        "badge_main": "NRJ",
        "accent_color": "#ef4444",
        "is_favorite": False,
        "favorite_order": 54,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "norsk-pop",
        "name": "Norsk Pop",
        "subtitle": "100 % norsk musikk på norsk og engelsk",
        "stream_url": "https://live-bauerno.sharp-stream.com/norskpop_no_mp3",
        "homepage_url": "https://radioplay.no/norsk-pop/",
        "category": "riks",
        "region": "Riksdekkende",
        "nrk_channel_id": "",
        "badge_top": "NORSK",
        "badge_main": "POP",
        "accent_color": "#3b82f6",
        "is_favorite": False,
        "favorite_order": 55,
        "codec": "MP3",
        "bitrate": 128,
    },

    # --- Utvalgte Norske Lokalradioer (flere kan synkroniseres via Radio-Browser i Admin) ---
    {
        "slug": "hamar-radioen",
        "name": "HamarRadioen",
        "subtitle": "Lokalradio for Hamar og Hedmarken",
        "stream_url": "https://lyd.radioene.no/hamar.mp3",
        "homepage_url": "https://lokalradioene.no",
        "category": "lokal",
        "region": "Innlandet",
        "nrk_channel_id": "",
        "badge_top": "LOKAL",
        "badge_main": "HMR",
        "accent_color": "#10b981",
        "is_favorite": False,
        "favorite_order": 80,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "radio-bardufoss",
        "name": "Radio Bardufoss",
        "subtitle": "Lokalradio i Indre Troms",
        "stream_url": "https://stream.bardufoss.no/radiobardufoss192",
        "homepage_url": "https://radiobardufoss.no",
        "category": "lokal",
        "region": "Troms",
        "nrk_channel_id": "",
        "badge_top": "LOKAL",
        "badge_main": "BDF",
        "accent_color": "#06b6d4",
        "is_favorite": False,
        "favorite_order": 81,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "radio-dsf-finnmark",
        "name": "Radio DSF Finnmark",
        "subtitle": "Lokalradio fra Finnmark i høy kvalitet",
        "stream_url": "https://lyd.radiodsf.no/dsf_hq",
        "homepage_url": "https://radiodsf.no",
        "category": "lokal",
        "region": "Finnmark",
        "nrk_channel_id": "",
        "badge_top": "LOKAL",
        "badge_main": "DSF",
        "accent_color": "#f59e0b",
        "is_favorite": False,
        "favorite_order": 82,
        "codec": "MP3",
        "bitrate": 192,
    },
]


def render_svg_logo(badge_top: str, badge_main: str, accent_color: str) -> str:
    top_escaped = html.escape(badge_top[:8].upper())
    main_escaped = html.escape(badge_main[:5].upper())
    color_escaped = html.escape(accent_color)
    font_size = "36" if len(main_escaped) <= 2 else ("30" if len(main_escaped) == 3 else ("24" if len(main_escaped) == 4 else "20"))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120" width="120" height="120" role="img" aria-label="{top_escaped} {main_escaped}">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#171923"/>
      <stop offset="55%" stop-color="#0d0f17"/>
      <stop offset="100%" stop-color="#090a0f"/>
    </linearGradient>
    <radialGradient id="glow" cx="85%" cy="15%" r="75%">
      <stop offset="0%" stop-color="{color_escaped}" stop-opacity="0.42"/>
      <stop offset="55%" stop-color="{color_escaped}" stop-opacity="0.10"/>
      <stop offset="100%" stop-color="{color_escaped}" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="bar" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{color_escaped}"/>
      <stop offset="100%" stop-color="{color_escaped}" stop-opacity="0.35"/>
    </linearGradient>
  </defs>
  <rect width="120" height="120" rx="28" fill="url(#bg)"/>
  <rect width="120" height="120" rx="28" fill="url(#glow)"/>
  <path d="M 80 18 A 34 34 0 0 1 104 42" fill="none" stroke="{color_escaped}" stroke-opacity="0.32" stroke-width="2.2" stroke-linecap="round"/>
  <path d="M 86 10 A 44 44 0 0 1 112 36" fill="none" stroke="{color_escaped}" stroke-opacity="0.18" stroke-width="2" stroke-linecap="round"/>
  <rect x="1.5" y="1.5" width="117" height="117" rx="26.5" fill="none" stroke="#ffffff" stroke-opacity="0.10" stroke-width="1.5"/>
  <rect x="3" y="3" width="114" height="114" rx="25" fill="none" stroke="{color_escaped}" stroke-opacity="0.28" stroke-width="1.5"/>
  <circle cx="94" cy="26" r="4.5" fill="{color_escaped}"/>
  <text x="16" y="33" fill="#d4d4d8" fill-opacity="0.85" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="800" letter-spacing="1.8">{top_escaped}</text>
  <text x="16" y="84" fill="#ffffff" font-family="system-ui, -apple-system, sans-serif" font-size="{font_size}" font-weight="900" letter-spacing="-0.8">{main_escaped}</text>
  <rect x="16" y="96" width="54" height="5" rx="2.5" fill="url(#bar)"/>
</svg>
"""


def generate_station_logos(logos_dir: Path | None = None) -> None:
    target_dir = logos_dir or Path(os.environ.get("MIDIO_LOGOS_DIR", str(DEFAULT_LOGOS_DIR)))
    target_dir.mkdir(parents=True, exist_ok=True)
    for st in CURATED_STATIONS:
        svg_path = target_dir / f"{st['slug']}.svg"
        svg_content = render_svg_logo(st["badge_top"], st["badge_main"], st["accent_color"])
        svg_path.write_text(svg_content, encoding="utf-8")
    for pod in CURATED_PODCASTS:
        svg_path = target_dir / f"{pod['slug']}.svg"
        svg_content = render_svg_logo(pod["badge_top"], pod["badge_main"], pod["accent_color"])
        svg_path.write_text(svg_content, encoding="utf-8")

    pwa_icon = DEFAULT_ICONS_DIR / "midio-icon.svg"
    if not pwa_icon.is_file():
        try:
            DEFAULT_ICONS_DIR.mkdir(parents=True, exist_ok=True)
            pwa_icon.write_text(
                """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">
  <defs>
    <linearGradient id="mbg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1a1d28"/>
      <stop offset="100%" stop-color="#06070b"/>
    </linearGradient>
    <linearGradient id="macc" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#fcd34d"/>
      <stop offset="50%" stop-color="#f59e0b"/>
      <stop offset="100%" stop-color="#ea580c"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="116" fill="url(#mbg)"/>
  <rect x="8" y="8" width="496" height="496" rx="108" fill="none" stroke="#f59e0b" stroke-opacity="0.35" stroke-width="6"/>
  <path d="M 88 264 H 142 L 194 136 L 274 376 L 342 192 L 386 264 H 424" fill="none" stroke="url(#macc)" stroke-width="38" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
""",
                encoding="utf-8",
            )
        except OSError:
            pass


def bootstrap_database(database_url: str, logos_dir: Path | None = None) -> None:
    import psycopg
    from werkzeug.security import generate_password_hash
    from app.services.country_packs import (
        CURATED_COUNTRY_PACKS,
        get_default_env_country,
        normalize_country_code,
        seed_curated_pack_in_cursor,
    )

    target_logos_dir = logos_dir or DEFAULT_LOGOS_DIR
    generate_station_logos(target_logos_dir)
    schema_sql = SCHEMA_UP_PATH.read_text(encoding="utf-8")
    schema_v2_sql = SCHEMA_V2_UP_PATH.read_text(encoding="utf-8")
    schema_v3_sql = SCHEMA_V3_UP_PATH.read_text(encoding="utf-8")
    schema_v4_sql = SCHEMA_V4_UP_PATH.read_text(encoding="utf-8")

    initial_pin = os.environ.get("MIDIO_ADMIN_PIN", "1234").strip() or "1234"
    device_name = os.environ.get("MIDIO_DEVICE_NAME", "Midio").strip() or "Midio"
    env_country = get_default_env_country()

    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            # Sesjonsnivå advisory lock (overlever BEGIN/COMMIT i SQL-migreringene) så parallelle workers aldri kolliderer
            cur.execute("SELECT pg_advisory_lock(948271)")
            try:
                cur.execute(schema_sql)
                cur.execute(schema_v2_sql)
                cur.execute(schema_v3_sql)
                cur.execute(schema_v4_sql)

                # Finn eksisterende lagret radioland (hvis allerede konfigurert)
                cur.execute("SELECT value_json FROM app_settings WHERE key = 'radio_country'")
                rc_row = cur.fetchone()
                active_country = env_country
                has_saved_country = False
                if rc_row and rc_row[0]:
                    raw_val = rc_row[0] if isinstance(rc_row[0], dict) else json.loads(str(rc_row[0]))
                    if isinstance(raw_val, dict) and raw_val.get("code"):
                        active_country = normalize_country_code(str(raw_val["code"]), fallback=env_country)
                        has_saved_country = True

                if active_country in CURATED_COUNTRY_PACKS:
                    seed_curated_pack_in_cursor(cur, target_logos_dir, active_country)
                elif not has_saved_country:
                    # Første oppstart med et land uten fast kuratert pakke: hent toppkanaler fra Radio-Browser,
                    # og fall trygt tilbake til NO dersom enheten starter helt offline.
                    try:
                        from app.services.country_packs import apply_country_pack
                        conn.commit()
                        apply_country_pack(conn, target_logos_dir, active_country)
                    except Exception:
                        seed_curated_pack_in_cursor(cur, target_logos_dir, "NO")
                        active_country = "NO"

                if active_country == "NO":
                    for pod in CURATED_PODCASTS:
                        cur.execute(
                            """
                            INSERT INTO podcast_feeds (
                                slug, title, author, description, feed_type,
                                nrk_series_id, rss_url, logo_filename, accent_color,
                                sort_order, is_active
                            ) VALUES (
                                %s, %s, %s, %s, %s,
                                %s, '', %s, %s,
                                %s, TRUE
                            )
                            ON CONFLICT (slug) DO UPDATE SET
                                title = EXCLUDED.title,
                                author = EXCLUDED.author,
                                description = EXCLUDED.description,
                                nrk_series_id = EXCLUDED.nrk_series_id,
                                logo_filename = EXCLUDED.logo_filename,
                                accent_color = EXCLUDED.accent_color
                            """,
                            (
                                pod["slug"],
                                pod["title"],
                                pod["author"],
                                pod["description"],
                                pod["feed_type"],
                                pod["nrk_series_id"],
                                f"{pod['slug']}.svg",
                                pod["accent_color"],
                                pod["sort_order"],
                            ),
                        )

                # Opprett standardinnstillinger kun dersom de ikke finnes fra før
                default_settings = {
                    "radio_country": {
                        "code": active_country,
                    },
                    "admin_pin_hash": {
                        "hash": generate_password_hash(initial_pin, method="scrypt"),
                        "is_default": initial_pin == "1234",
                    },
                    "device_profile": {
                        "name": device_name,
                        "airplay_enabled": True,
                        "spotify_enabled": True,
                        "bluetooth_enabled": True,
                        "homekit_enabled": True,
                    },
                    "audio_output": {
                        "selected_sink": "auto",
                    },
                    "dsp_eq": {
                        "profile": "flat",
                    },
                    "hdmi_cec": {
                        "auto_wake": False,
                        "auto_standby": False,
                    },
                    "hardware_knob": {
                        "usb_hid_enabled": True,
                        "gpio_enabled": False,
                        "pin_clk": 17,
                        "pin_dt": 27,
                        "pin_sw": 22,
                    },
                }
                for key, val in default_settings.items():
                    cur.execute(
                        """
                        INSERT INTO app_settings (key, value_json, updated_at)
                        VALUES (%s, %s::jsonb, NOW())
                        ON CONFLICT (key) DO NOTHING
                        """,
                        (key, json.dumps(val)),
                    )
                # Hold audit_events kompakt ved å rydde hendelser eldre enn 90 dager ved oppstart
                cur.execute("DELETE FROM audit_events WHERE created_at < NOW() - INTERVAL '90 days'")
                conn.commit()
            finally:
                cur.execute("SELECT pg_advisory_unlock(948271)")
                conn.commit()


if __name__ == "__main__":
    db_url = os.environ.get("DATABASE_URL", "")
    generate_station_logos()
    if db_url:
        bootstrap_database(db_url)
        print("Database migrert og norsk radiokatalog lastet inn.")
    else:
        print("Genererte lokale SVG-logoer (DATABASE_URL ikke satt).")
