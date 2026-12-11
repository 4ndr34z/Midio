"""Landpakker for radiokanaler (NO, GB, US, AU, CA) + automatisk Radio-Browser Topp-pakke for alle verdens land."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from app.services.radio_catalog import create_or_cache_station_logo, search_radiobrowser
from app.validators import ValidationError, slugify_name
from migrations.seed_norwegian_radio import CURATED_STATIONS as CURATED_NO_STATIONS, render_svg_logo

COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")

SUPPORTED_COUNTRIES: list[dict[str, Any]] = [
    {"code": "NO", "name_nb": "Norge", "name_en": "Norway", "has_curated": True, "timezone": "Europe/Oslo"},
    {"code": "GB", "name_nb": "Storbritannia (UK)", "name_en": "United Kingdom", "has_curated": True, "timezone": "Europe/London"},
    {"code": "US", "name_nb": "USA", "name_en": "United States", "has_curated": True, "timezone": "America/New_York"},
    {"code": "AU", "name_nb": "Australia", "name_en": "Australia", "has_curated": True, "timezone": "Australia/Sydney"},
    {"code": "CA", "name_nb": "Canada", "name_en": "Canada", "has_curated": True, "timezone": "America/Toronto"},
    {"code": "SE", "name_nb": "Sverige", "name_en": "Sweden", "has_curated": False, "timezone": "Europe/Stockholm"},
    {"code": "DK", "name_nb": "Danmark", "name_en": "Denmark", "has_curated": False, "timezone": "Europe/Copenhagen"},
    {"code": "FI", "name_nb": "Finland", "name_en": "Finland", "has_curated": False, "timezone": "Europe/Helsinki"},
    {"code": "IS", "name_nb": "Island", "name_en": "Iceland", "has_curated": False, "timezone": "Atlantic/Reykjavik"},
    {"code": "IE", "name_nb": "Irland", "name_en": "Ireland", "has_curated": False, "timezone": "Europe/Dublin"},
    {"code": "NZ", "name_nb": "New Zealand", "name_en": "New Zealand", "has_curated": False, "timezone": "Pacific/Auckland"},
    {"code": "DE", "name_nb": "Tyskland", "name_en": "Germany", "has_curated": False, "timezone": "Europe/Berlin"},
    {"code": "NL", "name_nb": "Nederland", "name_en": "Netherlands", "has_curated": False, "timezone": "Europe/Amsterdam"},
    {"code": "BE", "name_nb": "Belgia", "name_en": "Belgium", "has_curated": False, "timezone": "Europe/Brussels"},
    {"code": "FR", "name_nb": "Frankrike", "name_en": "France", "has_curated": False, "timezone": "Europe/Paris"},
    {"code": "ES", "name_nb": "Spania", "name_en": "Spain", "has_curated": False, "timezone": "Europe/Madrid"},
    {"code": "IT", "name_nb": "Italia", "name_en": "Italy", "has_curated": False, "timezone": "Europe/Rome"},
    {"code": "PT", "name_nb": "Portugal", "name_en": "Portugal", "has_curated": False, "timezone": "Europe/Lisbon"},
    {"code": "CH", "name_nb": "Sveits", "name_en": "Switzerland", "has_curated": False, "timezone": "Europe/Zurich"},
    {"code": "AT", "name_nb": "Østerrike", "name_en": "Austria", "has_curated": False, "timezone": "Europe/Vienna"},
    {"code": "PL", "name_nb": "Polen", "name_en": "Poland", "has_curated": False, "timezone": "Europe/Warsaw"},
    {"code": "CZ", "name_nb": "Tsjekkia", "name_en": "Czechia", "has_curated": False, "timezone": "Europe/Prague"},
    {"code": "JP", "name_nb": "Japan", "name_en": "Japan", "has_curated": False, "timezone": "Asia/Tokyo"},
    {"code": "BR", "name_nb": "Brasil", "name_en": "Brazil", "has_curated": False, "timezone": "America/Sao_Paulo"},
    {"code": "ZA", "name_nb": "Sør-Afrika", "name_en": "South Africa", "has_curated": False, "timezone": "Africa/Johannesburg"},
]

COUNTRY_MAP: dict[str, dict[str, Any]] = {c["code"]: c for c in SUPPORTED_COUNTRIES}


CURATED_GB_STATIONS: list[dict[str, Any]] = [
    {
        "slug": "gb-bbc-radio-1",
        "name": "BBC Radio 1",
        "subtitle": "New music, pop, electronic & live sessions",
        "stream_url": "http://as-hls-ww-live.akamaized.net/pool_01505109/live/ww/bbc_radio_one/bbc_radio_one.isml/bbc_radio_one-audio%3d96000.norewind.m3u8",
        "homepage_url": "https://www.bbc.co.uk/sounds/play/live:bbc_radio_one",
        "category": "nrk",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "BBC",
        "badge_main": "R1",
        "accent_color": "#ec4899",
        "is_favorite": True,
        "favorite_order": 1,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "gb-bbc-radio-2",
        "name": "BBC Radio 2",
        "subtitle": "Pop, rock, soul & Britain's most popular radio station",
        "stream_url": "http://as-hls-ww-live.akamaized.net/pool_74208725/live/ww/bbc_radio_two/bbc_radio_two.isml/bbc_radio_two-audio%3d96000.norewind.m3u8",
        "homepage_url": "https://www.bbc.co.uk/sounds/play/live:bbc_radio_two",
        "category": "nrk",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "BBC",
        "badge_main": "R2",
        "accent_color": "#f97316",
        "is_favorite": True,
        "favorite_order": 2,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "gb-bbc-radio-6-music",
        "name": "BBC Radio 6 Music",
        "subtitle": "Alternative, indie, electronic, hip-hop & cult classics",
        "stream_url": "http://as-hls-ww-live.akamaized.net/pool_81827798/live/ww/bbc_6music/bbc_6music.isml/bbc_6music-audio%3d96000.norewind.m3u8",
        "homepage_url": "https://www.bbc.co.uk/sounds/play/live:bbc_6music",
        "category": "nrk",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "BBC",
        "badge_main": "6MUS",
        "accent_color": "#10b981",
        "is_favorite": True,
        "favorite_order": 3,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "gb-bbc-radio-4",
        "name": "BBC Radio 4",
        "subtitle": "News, current affairs, drama, science & documentaries",
        "stream_url": "http://as-hls-ww-live.akamaized.net/pool_55057080/live/ww/bbc_radio_fourfm/bbc_radio_fourfm.isml/bbc_radio_fourfm-audio%3d96000.norewind.m3u8",
        "homepage_url": "https://www.bbc.co.uk/sounds/play/live:bbc_radio_fourfm",
        "category": "nrk",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "BBC",
        "badge_main": "R4",
        "accent_color": "#3b82f6",
        "is_favorite": True,
        "favorite_order": 4,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "gb-bbc-radio-3",
        "name": "BBC Radio 3",
        "subtitle": "Classical music, opera, jazz, world music & arts",
        "stream_url": "http://as-hls-ww-live.akamaized.net/pool_23461179/live/ww/bbc_radio_three/bbc_radio_three.isml/bbc_radio_three-audio%3d96000.norewind.m3u8",
        "homepage_url": "https://www.bbc.co.uk/sounds/play/live:bbc_radio_three",
        "category": "nrk",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "BBC",
        "badge_main": "R3",
        "accent_color": "#ef4444",
        "is_favorite": False,
        "favorite_order": 10,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "gb-bbc-world-service",
        "name": "BBC World Service",
        "subtitle": "24/7 international news, analysis & global stories",
        "stream_url": "http://stream.live.vc.bbcmedia.co.uk/bbc_world_service",
        "homepage_url": "https://www.bbc.co.uk/worldserviceradio",
        "category": "nrk",
        "region": "London / Global",
        "nrk_channel_id": "",
        "badge_top": "BBC",
        "badge_main": "WS",
        "accent_color": "#dc2626",
        "is_favorite": True,
        "favorite_order": 5,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "gb-classic-fm",
        "name": "Classic FM",
        "subtitle": "The UK's favourite classical music station",
        "stream_url": "https://media-ice.musicradio.com/ClassicFMMP3",
        "homepage_url": "https://www.classicfm.com",
        "category": "riks",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "UK",
        "badge_main": "CLAS",
        "accent_color": "#eab308",
        "is_favorite": True,
        "favorite_order": 6,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "gb-lbc-london",
        "name": "LBC",
        "subtitle": "Leading Britain's Conversation – live talk & news",
        "stream_url": "https://media-ice.musicradio.com/LBCUKMP3Low",
        "homepage_url": "https://www.lbc.co.uk",
        "category": "riks",
        "region": "London / UK",
        "nrk_channel_id": "",
        "badge_top": "TALK",
        "badge_main": "LBC",
        "accent_color": "#2563eb",
        "is_favorite": False,
        "favorite_order": 15,
        "codec": "MP3",
        "bitrate": 64,
    },
    {
        "slug": "gb-times-radio",
        "name": "Times Radio",
        "subtitle": "Live journalism, politics & intelligent conversation",
        "stream_url": "https://times.live.stream.broadcasting.news/stream",
        "homepage_url": "https://www.thetimes.com/radio",
        "category": "riks",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "NEWS",
        "badge_main": "TIME",
        "accent_color": "#a855f7",
        "is_favorite": False,
        "favorite_order": 16,
        "codec": "AAC",
        "bitrate": 128,
    },
    {
        "slug": "gb-virgin-radio",
        "name": "Virgin Radio UK",
        "subtitle": "Rock, indie & guitar classics",
        "stream_url": "https://virgin.live.stream.broadcasting.news/stream",
        "homepage_url": "https://virginradio.co.uk",
        "category": "riks",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "ROCK",
        "badge_main": "VRGN",
        "accent_color": "#ef4444",
        "is_favorite": False,
        "favorite_order": 17,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "gb-capital-uk",
        "name": "Capital UK",
        "subtitle": "The UK's No.1 Hit Music Station",
        "stream_url": "https://media-ice.musicradio.com/CapitalUKMP3",
        "homepage_url": "https://www.capitalfm.com",
        "category": "riks",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "HITS",
        "badge_main": "CAP",
        "accent_color": "#06b6d4",
        "is_favorite": False,
        "favorite_order": 18,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "gb-heart-uk",
        "name": "Heart UK",
        "subtitle": "Turn up the feel good – pop & upbeat classics",
        "stream_url": "https://media-ice.musicradio.com/HeartUKMP3",
        "homepage_url": "https://www.heart.co.uk",
        "category": "riks",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "POP",
        "badge_main": "HRT",
        "accent_color": "#f43f5e",
        "is_favorite": False,
        "favorite_order": 19,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "gb-smooth-uk",
        "name": "Smooth Radio",
        "subtitle": "Relaxing soul, Motown & timeless easy classics",
        "stream_url": "https://media-ice.musicradio.com/SmoothUKMP3",
        "homepage_url": "https://www.smoothradio.com",
        "category": "riks",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "EASY",
        "badge_main": "SMTH",
        "accent_color": "#8b5cf6",
        "is_favorite": False,
        "favorite_order": 20,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "gb-talksport",
        "name": "talkSPORT",
        "subtitle": "Live Premier League commentary & 24/7 sports radio",
        "stream_url": "https://radio.talksport.com/stream",
        "homepage_url": "https://talksport.com",
        "category": "riks",
        "region": "UK National",
        "nrk_channel_id": "",
        "badge_top": "SPORT",
        "badge_main": "TALK",
        "accent_color": "#f59e0b",
        "is_favorite": False,
        "favorite_order": 21,
        "codec": "AAC",
        "bitrate": 64,
    },
    {
        "slug": "gb-nts-radio-1",
        "name": "NTS Radio 1",
        "subtitle": "Underground music, DJ mixes & global sounds from London",
        "stream_url": "https://stream-relay-geo.ntslive.net/stream",
        "homepage_url": "https://www.nts.live",
        "category": "lokal",
        "region": "London",
        "nrk_channel_id": "",
        "badge_top": "INDIE",
        "badge_main": "NTS1",
        "accent_color": "#14b8a6",
        "is_favorite": True,
        "favorite_order": 7,
        "codec": "MP3",
        "bitrate": 256,
    },
    {
        "slug": "gb-nts-radio-2",
        "name": "NTS Radio 2",
        "subtitle": "Ambient, jazz, dub & experimental live mixes",
        "stream_url": "https://stream-relay-geo.ntslive.net/stream2",
        "homepage_url": "https://www.nts.live",
        "category": "lokal",
        "region": "London",
        "nrk_channel_id": "",
        "badge_top": "INDIE",
        "badge_main": "NTS2",
        "accent_color": "#0ea5e9",
        "is_favorite": False,
        "favorite_order": 30,
        "codec": "MP3",
        "bitrate": 256,
    },
    {
        "slug": "gb-resonance-fm",
        "name": "Resonance 104.4 FM",
        "subtitle": "London's arts, experimental music & culture radio",
        "stream_url": "https://stream.resonance.fm/resonance",
        "homepage_url": "https://www.resonancefm.com",
        "category": "lokal",
        "region": "London",
        "nrk_channel_id": "",
        "badge_top": "ARTS",
        "badge_main": "RES",
        "accent_color": "#f59e0b",
        "is_favorite": False,
        "favorite_order": 31,
        "codec": "MP3",
        "bitrate": 192,
    },
]


CURATED_US_STATIONS: list[dict[str, Any]] = [
    {
        "slug": "us-npr-live",
        "name": "NPR 24 Hour Program Stream",
        "subtitle": "National Public Radio – news, talk & cultural storytelling",
        "stream_url": "https://npr-ice.streamguys1.com/live.mp3",
        "homepage_url": "https://www.npr.org",
        "category": "nrk",
        "region": "Washington, D.C.",
        "nrk_channel_id": "",
        "badge_top": "PUBLIC",
        "badge_main": "NPR",
        "accent_color": "#2563eb",
        "is_favorite": True,
        "favorite_order": 1,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "us-kexp-seattle",
        "name": "KEXP 90.3 FM Seattle",
        "subtitle": "Where the Music Matters – listener-powered indie & discovery",
        "stream_url": "https://kexp-mp3-128.streamguys1.com/kexp128.mp3",
        "homepage_url": "https://www.kexp.org",
        "category": "nrk",
        "region": "Seattle, WA",
        "nrk_channel_id": "",
        "badge_top": "90.3",
        "badge_main": "KEXP",
        "accent_color": "#f59e0b",
        "is_favorite": True,
        "favorite_order": 2,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "us-wnyc-fm",
        "name": "WNYC 93.9 FM",
        "subtitle": "New York Public Radio – NPR news & NYC conversation",
        "stream_url": "https://fm939.wnyc.org/wnycfm",
        "homepage_url": "https://www.wnyc.org",
        "category": "nrk",
        "region": "New York, NY",
        "nrk_channel_id": "",
        "badge_top": "NYC",
        "badge_main": "WNYC",
        "accent_color": "#ef4444",
        "is_favorite": True,
        "favorite_order": 3,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "us-kcrw-eclectic24",
        "name": "KCRW Eclectic24",
        "subtitle": "Santa Monica's 24/7 all-music blend from KCRW DJs",
        "stream_url": "https://streams.kcrw.com/e24_mp3",
        "homepage_url": "https://www.kcrw.com",
        "category": "nrk",
        "region": "Los Angeles, CA",
        "nrk_channel_id": "",
        "badge_top": "89.9",
        "badge_main": "KCRW",
        "accent_color": "#10b981",
        "is_favorite": True,
        "favorite_order": 4,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "us-jazz24",
        "name": "Jazz24 (KNKX)",
        "subtitle": "256 kbps Hi-Fi jazz stream from Seattle/Tacoma",
        "stream_url": "https://knkx-live-a.edge.audiocdn.com/6285_256k",
        "homepage_url": "https://www.jazz24.org",
        "category": "nrk",
        "region": "Seattle, WA",
        "nrk_channel_id": "",
        "badge_top": "JAZZ",
        "badge_main": "24",
        "accent_color": "#eab308",
        "is_favorite": True,
        "favorite_order": 5,
        "codec": "AAC",
        "bitrate": 256,
    },
    {
        "slug": "us-wqxr-classical",
        "name": "WQXR 105.9 Classical",
        "subtitle": "New York City's classical music public radio station",
        "stream_url": "https://stream.wqxr.org/wqxr",
        "homepage_url": "https://www.wqxr.org",
        "category": "nrk",
        "region": "New York, NY",
        "nrk_channel_id": "",
        "badge_top": "105.9",
        "badge_main": "WQXR",
        "accent_color": "#38bdf8",
        "is_favorite": False,
        "favorite_order": 12,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "us-wbgo-jazz",
        "name": "WBGO Jazz 88.3 FM",
        "subtitle": "Newark / New York classic & contemporary jazz",
        "stream_url": "https://ais-sa8.cdnstream1.com/3629_128.mp3",
        "homepage_url": "https://www.wbgo.org",
        "category": "nrk",
        "region": "Newark / NYC",
        "nrk_channel_id": "",
        "badge_top": "88.3",
        "badge_main": "WBGO",
        "accent_color": "#a855f7",
        "is_favorite": False,
        "favorite_order": 13,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "us-wbez-chicago",
        "name": "WBEZ 91.5 Chicago",
        "subtitle": "Chicago's NPR news source & public radio",
        "stream_url": "https://stream.wbez.org/wbez64-web.aac",
        "homepage_url": "https://www.wbez.org",
        "category": "nrk",
        "region": "Chicago, IL",
        "nrk_channel_id": "",
        "badge_top": "91.5",
        "badge_main": "WBEZ",
        "accent_color": "#dc2626",
        "is_favorite": False,
        "favorite_order": 14,
        "codec": "AAC",
        "bitrate": 64,
    },
    {
        "slug": "us-radio-paradise-main",
        "name": "Radio Paradise (Main Mix)",
        "subtitle": "320 kbps audiophile eclectic rock, world & indie – ad-free",
        "stream_url": "https://stream.radioparadise.com/aac-320",
        "homepage_url": "https://radioparadise.com",
        "category": "riks",
        "region": "California",
        "nrk_channel_id": "",
        "badge_top": "320K",
        "badge_main": "RP",
        "accent_color": "#f97316",
        "is_favorite": True,
        "favorite_order": 6,
        "codec": "AAC",
        "bitrate": 320,
    },
    {
        "slug": "us-radio-paradise-mellow",
        "name": "Radio Paradise (Mellow Mix)",
        "subtitle": "320 kbps acoustic, chill & laid-back audiophile mix",
        "stream_url": "https://stream.radioparadise.com/mellow-320",
        "homepage_url": "https://radioparadise.com",
        "category": "riks",
        "region": "California",
        "nrk_channel_id": "",
        "badge_top": "320K",
        "badge_main": "RPM",
        "accent_color": "#14b8a6",
        "is_favorite": False,
        "favorite_order": 20,
        "codec": "AAC",
        "bitrate": 320,
    },
    {
        "slug": "us-somafm-groovesalad",
        "name": "SomaFM Groove Salad",
        "subtitle": "A nicely chilled plate of ambient/downtempo beats from SF",
        "stream_url": "https://ice2.somafm.com/groovesalad-128-aac",
        "homepage_url": "https://somafm.com/groovesalad/",
        "category": "riks",
        "region": "San Francisco, CA",
        "nrk_channel_id": "",
        "badge_top": "SOMA",
        "badge_main": "GRV",
        "accent_color": "#22c55e",
        "is_favorite": True,
        "favorite_order": 7,
        "codec": "AAC",
        "bitrate": 128,
    },
    {
        "slug": "us-somafm-indiepop",
        "name": "SomaFM Indie Pop Rocks!",
        "subtitle": "New & classic favorite indie pop tracks – commercial-free",
        "stream_url": "https://ice2.somafm.com/indiepop-128-aac",
        "homepage_url": "https://somafm.com/indiepop/",
        "category": "riks",
        "region": "San Francisco, CA",
        "nrk_channel_id": "",
        "badge_top": "SOMA",
        "badge_main": "POP",
        "accent_color": "#ec4899",
        "is_favorite": False,
        "favorite_order": 21,
        "codec": "AAC",
        "bitrate": 128,
    },
    {
        "slug": "us-somafm-lush",
        "name": "SomaFM Lush",
        "subtitle": "Sensuous and mellow vocals with an electronic influence",
        "stream_url": "https://ice2.somafm.com/lush-128-aac",
        "homepage_url": "https://somafm.com/lush/",
        "category": "riks",
        "region": "San Francisco, CA",
        "nrk_channel_id": "",
        "badge_top": "SOMA",
        "badge_main": "LUSH",
        "accent_color": "#8b5cf6",
        "is_favorite": False,
        "favorite_order": 22,
        "codec": "AAC",
        "bitrate": 128,
    },
    {
        "slug": "us-somafm-secretagent",
        "name": "SomaFM Secret Agent",
        "subtitle": "The soundtrack for your stylish, mysterious, lounge life",
        "stream_url": "https://ice2.somafm.com/secretagent-128-aac",
        "homepage_url": "https://somafm.com/secretagent/",
        "category": "riks",
        "region": "San Francisco, CA",
        "nrk_channel_id": "",
        "badge_top": "SOMA",
        "badge_main": "007",
        "accent_color": "#ef4444",
        "is_favorite": False,
        "favorite_order": 23,
        "codec": "AAC",
        "bitrate": 128,
    },
    {
        "slug": "us-kutx-austin",
        "name": "KUTX 98.9 Austin",
        "subtitle": "The Austin Music Experience – live roots, rock & indie",
        "stream_url": "https://streams.kut.org/4428_192.mp3",
        "homepage_url": "https://kutx.org",
        "category": "lokal",
        "region": "Austin, TX",
        "nrk_channel_id": "",
        "badge_top": "98.9",
        "badge_main": "KUTX",
        "accent_color": "#f59e0b",
        "is_favorite": False,
        "favorite_order": 30,
        "codec": "MP3",
        "bitrate": 192,
    },
    {
        "slug": "us-wfmu-freeform",
        "name": "WFMU 91.1 Freeform",
        "subtitle": "America's longest-running independent freeform station",
        "stream_url": "https://stream0.wfmu.org/freeform-128k",
        "homepage_url": "https://wfmu.org",
        "category": "lokal",
        "region": "Jersey City, NJ",
        "nrk_channel_id": "",
        "badge_top": "91.1",
        "badge_main": "WFMU",
        "accent_color": "#06b6d4",
        "is_favorite": False,
        "favorite_order": 31,
        "codec": "MP3",
        "bitrate": 128,
    },
]


CURATED_AU_STATIONS: list[dict[str, Any]] = [
    {
        "slug": "au-abc-triple-j",
        "name": "ABC triple j",
        "subtitle": "New Australian & international alternative, indie & hip-hop",
        "stream_url": "http://abc.streamguys1.com/live/triplejnsw/icecast.audio",
        "homepage_url": "https://www.abc.net.au/triplej",
        "category": "nrk",
        "region": "Australia National",
        "nrk_channel_id": "",
        "badge_top": "ABC",
        "badge_main": "JJJ",
        "accent_color": "#ef4444",
        "is_favorite": True,
        "favorite_order": 1,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "au-abc-double-j",
        "name": "ABC Double J",
        "subtitle": "252 kbps Hi-Fi – music from your past, present & future",
        "stream_url": "https://streaming.abc-cdn.net.au/audio/hls/doublejnsw.m3u8?source=web",
        "homepage_url": "https://www.abc.net.au/doublej",
        "category": "nrk",
        "region": "Australia National",
        "nrk_channel_id": "",
        "badge_top": "ABC",
        "badge_main": "JJ",
        "accent_color": "#f97316",
        "is_favorite": True,
        "favorite_order": 2,
        "codec": "AAC",
        "bitrate": 252,
    },
    {
        "slug": "au-abc-radio-national",
        "name": "ABC Radio National (RN)",
        "subtitle": "Ideas, culture, science, politics & in-depth stories",
        "stream_url": "http://abc.streamguys1.com/live/rnnsw/icecast.audio",
        "homepage_url": "https://www.abc.net.au/listen/radionational",
        "category": "nrk",
        "region": "Australia National",
        "nrk_channel_id": "",
        "badge_top": "ABC",
        "badge_main": "RN",
        "accent_color": "#3b82f6",
        "is_favorite": True,
        "favorite_order": 3,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "au-abc-newsradio",
        "name": "ABC NewsRadio",
        "subtitle": "Continuous 24/7 Australian & world rolling news",
        "stream_url": "https://streaming.abc-cdn.net.au/audio/hls/newsradio.m3u8?source=web",
        "homepage_url": "https://www.abc.net.au/listen/news",
        "category": "nrk",
        "region": "Australia National",
        "nrk_channel_id": "",
        "badge_top": "ABC",
        "badge_main": "NEWS",
        "accent_color": "#0ea5e9",
        "is_favorite": True,
        "favorite_order": 4,
        "codec": "AAC",
        "bitrate": 115,
    },
    {
        "slug": "au-abc-classic",
        "name": "ABC Classic",
        "subtitle": "252 kbps Hi-Fi classical performances & Australian concerts",
        "stream_url": "https://mediaserviceslive.akamaized.net/hls/live/2038317/classic2/index.m3u8",
        "homepage_url": "https://www.abc.net.au/classic",
        "category": "nrk",
        "region": "Australia National",
        "nrk_channel_id": "",
        "badge_top": "ABC",
        "badge_main": "CLAS",
        "accent_color": "#eab308",
        "is_favorite": True,
        "favorite_order": 5,
        "codec": "AAC",
        "bitrate": 252,
    },
    {
        "slug": "au-abc-jazz",
        "name": "ABC Jazz",
        "subtitle": "252 kbps Hi-Fi smooth, modern & Australian jazz",
        "stream_url": "https://mediaserviceslive.akamaized.net/hls/live/2038319/abcjazz/index.m3u8",
        "homepage_url": "https://www.abc.net.au/jazz",
        "category": "nrk",
        "region": "Australia National",
        "nrk_channel_id": "",
        "badge_top": "ABC",
        "badge_main": "JAZZ",
        "accent_color": "#a855f7",
        "is_favorite": False,
        "favorite_order": 12,
        "codec": "AAC",
        "bitrate": 252,
    },
    {
        "slug": "au-sbs-chill",
        "name": "SBS Chill",
        "subtitle": "Ambient, downtempo, lounge & world grooves",
        "stream_url": "https://sbs-ice.streamguys1.com/sbschill-sbs-web",
        "homepage_url": "https://www.sbs.com.au/audio/music/chill",
        "category": "riks",
        "region": "Australia National",
        "nrk_channel_id": "",
        "badge_top": "SBS",
        "badge_main": "CHIL",
        "accent_color": "#14b8a6",
        "is_favorite": True,
        "favorite_order": 6,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "au-nova-100",
        "name": "Nova 100 Melbourne",
        "subtitle": "320 kbps AAC+ fresh hits & Australian chart pop",
        "stream_url": "http://playerservices.streamtheworld.com/api/livestream-redirect/NOVA_100_AAC320.aac",
        "homepage_url": "https://www.novafm.com.au",
        "category": "riks",
        "region": "Melbourne, VIC",
        "nrk_channel_id": "",
        "badge_top": "HITS",
        "badge_main": "NOVA",
        "accent_color": "#ec4899",
        "is_favorite": False,
        "favorite_order": 16,
        "codec": "AAC",
        "bitrate": 320,
    },
    {
        "slug": "au-2ser-sydney",
        "name": "2SER 107.3 Sydney",
        "subtitle": "Independent Sydney music, culture & community radio",
        "stream_url": "https://livestream.2ser.com/streamrelay",
        "homepage_url": "https://2ser.com",
        "category": "lokal",
        "region": "Sydney, NSW",
        "nrk_channel_id": "",
        "badge_top": "107.3",
        "badge_main": "2SER",
        "accent_color": "#10b981",
        "is_favorite": False,
        "favorite_order": 20,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "au-pbs-1067-melbourne",
        "name": "PBS 106.7 FM Melbourne",
        "subtitle": "192 kbps specialist soul, funk, jazz, rock & global music",
        "stream_url": "https://playerservices.streamtheworld.com/api/livestream-redirect/3PBS_FMAACHIGH.aac",
        "homepage_url": "https://www.pbsfm.org.au",
        "category": "lokal",
        "region": "Melbourne, VIC",
        "nrk_channel_id": "",
        "badge_top": "106.7",
        "badge_main": "PBS",
        "accent_color": "#f59e0b",
        "is_favorite": False,
        "favorite_order": 21,
        "codec": "AAC",
        "bitrate": 192,
    },
    {
        "slug": "au-kiss-fm-melbourne",
        "name": "Kiss FM Dance Australia",
        "subtitle": "Melbourne's independent electronic & club music station",
        "stream_url": "http://cc.net2streams.com:8565/kissfm.mp3",
        "homepage_url": "https://kissfm.com.au",
        "category": "lokal",
        "region": "Melbourne, VIC",
        "nrk_channel_id": "",
        "badge_top": "CLUB",
        "badge_main": "KISS",
        "accent_color": "#8b5cf6",
        "is_favorite": False,
        "favorite_order": 22,
        "codec": "MP3",
        "bitrate": 128,
    },
]


CURATED_CA_STATIONS: list[dict[str, Any]] = [
    {
        "slug": "ca-cbc-radio-one-toronto",
        "name": "CBC Radio One (Toronto)",
        "subtitle": "Canada's public broadcaster – national news, documentaries & talk",
        "stream_url": "https://17813.live.streamtheworld.com/CBLAFM_CBC_SC",
        "homepage_url": "https://www.cbc.ca/listen/live-radio",
        "category": "nrk",
        "region": "Toronto, ON",
        "nrk_channel_id": "",
        "badge_top": "CBC",
        "badge_main": "R1",
        "accent_color": "#ef4444",
        "is_favorite": True,
        "favorite_order": 1,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "ca-cbc-music",
        "name": "CBC Music",
        "subtitle": "Canadian indie, folk, classical, jazz & roots",
        "stream_url": "https://26183.live.streamtheworld.com/CBUFM_CBC_SC",
        "homepage_url": "https://www.cbc.ca/listen/cbc-music-playlists",
        "category": "nrk",
        "region": "Canada National",
        "nrk_channel_id": "",
        "badge_top": "CBC",
        "badge_main": "MUS",
        "accent_color": "#f97316",
        "is_favorite": True,
        "favorite_order": 2,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "ca-jazz-fm91",
        "name": "JAZZ.FM91 Toronto",
        "subtitle": "Canada's premier 24/7 listener-supported jazz station",
        "stream_url": "https://jazzfm91.streamb.live/SB00009?args=web_01",
        "homepage_url": "https://jazz.fm",
        "category": "riks",
        "region": "Toronto, ON",
        "nrk_channel_id": "",
        "badge_top": "91.1",
        "badge_main": "JAZZ",
        "accent_color": "#eab308",
        "is_favorite": True,
        "favorite_order": 3,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "ca-indie88-toronto",
        "name": "Indie88 Toronto",
        "subtitle": "Toronto's independent alternative & modern rock radio",
        "stream_url": "https://localradio.streamb.live/SB00348",
        "homepage_url": "https://indie88.com",
        "category": "riks",
        "region": "Toronto, ON",
        "nrk_channel_id": "",
        "badge_top": "88.1",
        "badge_main": "IND",
        "accent_color": "#10b981",
        "is_favorite": True,
        "favorite_order": 4,
        "codec": "MP3",
        "bitrate": 128,
    },
    {
        "slug": "ca-boom-973",
        "name": "boom 97.3 Toronto",
        "subtitle": "70s, 80s & 90s classic hits from Toronto",
        "stream_url": "http://newcap.leanstream.co/CHBMFM",
        "homepage_url": "https://www.boom973.com",
        "category": "riks",
        "region": "Toronto, ON",
        "nrk_channel_id": "",
        "badge_top": "97.3",
        "badge_main": "BOOM",
        "accent_color": "#3b82f6",
        "is_favorite": True,
        "favorite_order": 5,
        "codec": "AAC",
        "bitrate": 128,
    },
    {
        "slug": "ca-chom-977-montreal",
        "name": "CHOM 97.7 Montréal",
        "subtitle": "The Spirit of Rock – Montréal's legendary rock station",
        "stream_url": "https://rogers-hls.leanstream.co/rogers/chomfm.stream/playlist.m3u8",
        "homepage_url": "https://www.iheartradio.ca/chom",
        "category": "riks",
        "region": "Montréal, QC",
        "nrk_channel_id": "",
        "badge_top": "97.7",
        "badge_main": "CHOM",
        "accent_color": "#a855f7",
        "is_favorite": False,
        "favorite_order": 15,
        "codec": "AAC",
        "bitrate": 96,
    },
    {
        "slug": "ca-chfi-981",
        "name": "98.1 CHFI Toronto",
        "subtitle": "Toronto's adult contemporary & pop favourites",
        "stream_url": "https://rogers-hls.leanstream.co/rogers/tor981.stream/playlist.m3u8",
        "homepage_url": "https://www.chfi.com",
        "category": "riks",
        "region": "Toronto, ON",
        "nrk_channel_id": "",
        "badge_top": "98.1",
        "badge_main": "CHFI",
        "accent_color": "#ec4899",
        "is_favorite": False,
        "favorite_order": 16,
        "codec": "AAC",
        "bitrate": 64,
    },
    {
        "slug": "ca-cjsw-909-calgary",
        "name": "CJSW 90.9 FM Calgary",
        "subtitle": "Campus & community radio – eclectic music from Alberta",
        "stream_url": "https://stream.cjsw.com/cjsw.mp3",
        "homepage_url": "https://cjsw.com",
        "category": "lokal",
        "region": "Calgary, AB",
        "nrk_channel_id": "",
        "badge_top": "90.9",
        "badge_main": "CJSW",
        "accent_color": "#14b8a6",
        "is_favorite": True,
        "favorite_order": 6,
        "codec": "MP3",
        "bitrate": 128,
    },
]

CURATED_COUNTRY_PACKS: dict[str, list[dict[str, Any]]] = {
    "NO": CURATED_NO_STATIONS,
    "GB": CURATED_GB_STATIONS,
    "US": CURATED_US_STATIONS,
    "AU": CURATED_AU_STATIONS,
    "CA": CURATED_CA_STATIONS,
}


def normalize_country_code(raw: str | None, fallback: str = "NO") -> str:
    code = (raw or "").strip().upper()
    if code == "UK":
        code = "GB"
    if COUNTRY_CODE_RE.match(code):
        return code
    return fallback


def get_default_env_country() -> str:
    return normalize_country_code(os.environ.get("MIDIO_COUNTRY"), fallback="NO")


def get_active_radio_country(conn) -> str:
    """Henter aktivt radioland fra app_settings (faller tilbake til MIDIO_COUNTRY eller 'NO')."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT value_json FROM app_settings WHERE key = 'radio_country'")
            row = cur.fetchone()
            if row:
                val = row["value_json"] if isinstance(row, dict) else row[0]
                if isinstance(val, str):
                    val = json.loads(val)
                if isinstance(val, dict) and val.get("code"):
                    return normalize_country_code(str(val["code"]))
    except Exception:
        pass
    return get_default_env_country()


def get_country_display_name(code: str, lang: str = "nb") -> str:
    norm = normalize_country_code(code)
    meta = COUNTRY_MAP.get(norm)
    if not meta:
        return norm
    return str(meta["name_en"] if lang == "en" else meta["name_nb"])


def _ensure_curated_pack_logos(logos_dir: Path, stations: list[dict[str, Any]]) -> None:
    logos_dir.mkdir(parents=True, exist_ok=True)
    for st in stations:
        target = logos_dir / f"{st['slug']}.svg"
        if not target.is_file():
            svg = render_svg_logo(st["badge_top"], st["badge_main"], st["accent_color"])
            target.write_text(svg, encoding="utf-8")


def seed_curated_pack_in_cursor(cur, logos_dir: Path, country_code: str) -> int:
    """Setter inn eller re-aktiverer en kuratert landpakke (NO/GB/US/AU/CA) idempotent."""
    pack = CURATED_COUNTRY_PACKS.get(country_code, [])
    if not pack:
        return 0
    _ensure_curated_pack_logos(logos_dir, pack)

    for st in pack:
        logo_filename = f"{st['slug']}.svg"
        cur.execute(
            """
            INSERT INTO stations (
                slug, name, subtitle, stream_url, homepage_url,
                category, region, nrk_channel_id, logo_filename,
                accent_color, is_favorite, user_pinned, favorite_order,
                codec, bitrate, source, country_code, is_active
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, FALSE, %s,
                %s, %s, 'curated', %s, TRUE
            )
            ON CONFLICT (slug) DO UPDATE SET
                name = EXCLUDED.name,
                subtitle = EXCLUDED.subtitle,
                stream_url = EXCLUDED.stream_url,
                homepage_url = EXCLUDED.homepage_url,
                category = EXCLUDED.category,
                region = EXCLUDED.region,
                nrk_channel_id = EXCLUDED.nrk_channel_id,
                logo_filename = EXCLUDED.logo_filename,
                accent_color = EXCLUDED.accent_color,
                codec = EXCLUDED.codec,
                bitrate = EXCLUDED.bitrate,
                country_code = EXCLUDED.country_code,
                is_active = TRUE,
                is_favorite = CASE
                    WHEN stations.user_pinned THEN TRUE
                    ELSE EXCLUDED.is_favorite
                END
            """,
            (
                st["slug"],
                st["name"],
                st["subtitle"],
                st["stream_url"],
                st["homepage_url"],
                st["category"],
                st["region"],
                st.get("nrk_channel_id", ""),
                logo_filename,
                st["accent_color"],
                bool(st["is_favorite"]),
                int(st["favorite_order"]),
                st["codec"],
                int(st["bitrate"]),
                country_code,
            ),
        )
    return len(pack)


def apply_country_pack(conn, logos_dir: Path, raw_country: str) -> dict[str, Any]:
    """
    Bytter aktiv radiokatalog til valgt landkode uten å miste brukerens egne kanaler,
    personlig stjernemerkede favoritter (user_pinned = TRUE) eller alarmer.
    """
    code = normalize_country_code(raw_country, fallback="")
    if not code:
        raise ValidationError("Ugyldig 2-bokstavers landkode.")

    source_mode = "curated" if code in CURATED_COUNTRY_PACKS else "radiobrowser"
    fetched_rb: list[dict[str, Any]] = []

    if source_mode == "radiobrowser":
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM stations WHERE country_code = %s", (code,))
            row = cur.fetchone()
            existing_cnt = int((row["cnt"] if isinstance(row, dict) else row[0]) if row else 0)
        if existing_cnt < 5:
            fetched_rb = search_radiobrowser(query="", country_code=code, limit=24)
            if not fetched_rb:
                raise ValidationError(f"Fant ingen aktive radiokanaler for landkode {code} i Radio-Browser.")

    accent_palette = ["#f59e0b", "#10b981", "#3b82f6", "#ec4899", "#a855f7", "#06b6d4", "#ef4444", "#eab308"]

    with conn.cursor() as cur:
        # 1. Skjul standardkanaler fra andre land som brukeren IKKE selv har stjernemerket og som ikke brukes i alarmer
        cur.execute(
            """
            UPDATE stations
            SET is_active = FALSE,
                is_favorite = FALSE
            WHERE country_code <> %s
              AND source <> 'custom'
              AND user_pinned = FALSE
              AND id NOT IN (SELECT station_id FROM alarms)
            """,
            (code,),
        )

        # 2. Aktiver valgt landpakke
        if source_mode == "curated":
            station_count = seed_curated_pack_in_cursor(cur, logos_dir, code)
        else:
            cur.execute(
                """
                UPDATE stations
                SET is_active = TRUE
                WHERE country_code = %s
                """,
                (code,),
            )
            station_count = 0
            for idx, item in enumerate(fetched_rb):
                slug = f"{code.lower()}-{slugify_name(item['name'])[:96]}"
                accent = accent_palette[idx % len(accent_palette)]
                cat = "riks" if idx < 10 else "lokal"
                logo_fn = create_or_cache_station_logo(
                    logos_dir=logos_dir,
                    slug=slug,
                    name=item["name"],
                    category=cat,
                    accent_color=accent,
                    favicon_url=item.get("favicon_url", ""),
                )
                default_fav = idx < 6
                cur.execute(
                    """
                    INSERT INTO stations (
                        slug, name, subtitle, stream_url, homepage_url,
                        category, region, nrk_channel_id, logo_filename,
                        accent_color, is_favorite, user_pinned, favorite_order,
                        codec, bitrate, source, country_code, is_active
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, '', %s,
                        %s, %s, FALSE, %s,
                        %s, %s, 'radiobrowser', %s, TRUE
                    )
                    ON CONFLICT (slug) DO UPDATE SET
                        stream_url = EXCLUDED.stream_url,
                        region = EXCLUDED.region,
                        logo_filename = EXCLUDED.logo_filename,
                        country_code = EXCLUDED.country_code,
                        is_active = TRUE,
                        is_favorite = CASE
                            WHEN stations.user_pinned THEN TRUE
                            ELSE EXCLUDED.is_favorite
                        END
                    """,
                    (
                        slug,
                        item["name"],
                        item["subtitle"],
                        item["stream_url"],
                        item.get("homepage_url", ""),
                        cat,
                        item["region"],
                        logo_fn,
                        accent,
                        default_fav,
                        idx + 1,
                        item["codec"],
                        int(item["bitrate"]),
                        code,
                    ),
                )
                station_count += 1

            if station_count == 0:
                cur.execute("SELECT COUNT(*) AS cnt FROM stations WHERE country_code = %s AND is_active = TRUE", (code,))
                r2 = cur.fetchone()
                station_count = int((r2["cnt"] if isinstance(r2, dict) else r2[0]) if r2 else 0)

        # 3. Lagre aktivt land i app_settings
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('radio_country', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value_json = EXCLUDED.value_json,
                updated_at = NOW()
            """,
            (json.dumps({"code": code}),),
        )
    conn.commit()

    return {
        "country_code": code,
        "source_mode": source_mode,
        "station_count": station_count,
    }
