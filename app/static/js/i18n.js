/* Midio Flerspråklig UI-motor (Norsk bokmål & Engelsk) – 100 % lokal, null CDN, null innerHTML */
(() => {
  "use strict";

  const UI_STRINGS = {
  "nb": {
    "page_title": "Midio – Hi-Fi Multi-rom, Radio & Podkast",
    "manifest_name": "Midio – Hi-Fi Multi-rom & Radio",
    "manifest_desc": "Selvhostet Hi-Fi streamer med AirPlay 2 Multi-rom, nettradio, podkaster, TV og lokalt bibliotek.",
    "header_ready": "Klar",
    "header_tagline": "Hi-Fi Streamer • AirPlay 2 Multi-rom • Radio & Podkast • FLAC • TV & HomeKit",
    "header_settings": "Innstillinger",
    "header_admin": "Admin",
    "lang_group_aria": "Velg språk",
    "nav_aria": "Mediekilder",
    "nav_radio": "Direkteradio",
    "nav_podcasts": "Podkaster",
    "nav_library": "Bibliotek",
    "nav_tv": "TV & Video",
    "fav_heading": "Husets favoritter",
    "fav_hint": "Klikk ★ for å feste / løsne",
    "fav_empty": "Ingen favoritter valgt akkurat nå. Klikk på ☆ ved en kanal i listen under for å feste den her.",
    "fav_remove_title": "Fjern fra Husets favoritter (kanalen beholdes i katalogen)",
    "fav_add_title": "Legg til i Husets favoritter",
    "fav_remove_short": "Fjern fra favoritter",
    "fav_add_short": "Legg til i favoritter",
    "catalog_heading": "Radiokanaler",
    "catalog_sub_suffix": "direktestrømmer • Lokalt cachede logoer",
    "station_search_ph": "Søk kanal, distrikt, sjanger...",
    "cat_aria": "Kanalkategorier",
    "cat_all": "Alle",
    "cat_nrk": "NRK Riks & Distrikt",
    "cat_riks": "P4 & Riks",
    "cat_lokal": "Lokalradio",
    "cat_custom": "Egne",
    "no_stations_match": "Ingen kanaler samsvarer med søket. Du kan importere flere hundre kanaler under Admin → Kanaler & Import.",
    "pod_continue_heading": "Fortsett der du slapp",
    "pod_continue_sync": "Synkronisert på tvers av rom",
    "pod_catalog_heading": "Podkaster & Apple Podcasts-katalog",
    "pod_catalog_sub": "Søk i hele Apple Podcasts eller lim inn delingslenke fra iPhone • Spiller lokalt eller på AirPlay 2 Multi-rom",
    "pod_search_ph": "Søk i Apple Podcasts (f.eks. Forklart, Krim, Tech, News) eller lim inn Apple-lenke...",
    "pod_search_btn": "Søk i Apple Podcasts",
    "pod_iphone_tip_lead": "iPhone & Apple Podkaster:",
    "pod_iphone_tip_body": "Podkaster du legger til her spilles selvstendig av Midio (uten å tappe telefonbatteriet). For låste betalingsabonnementer (Apple Podcasts+) kan du også velge Midio som AirPlay 2-høyttaler direkte i Apple Podkaster-appen.",
    "pod_ready_badge": "Episoder klare til avspilling",
    "pod_choose_title": "Velg en podkast",
    "pod_unfollow_btn": "Slutt å følge",
    "pod_close_list_btn": "Lukk liste",
    "pod_your_heading": "Dine podkaster",
    "pod_tap_to_open": "Trykk for å åpne episoder",
    "lib_heading": "Lokalt Musikkbibliotek",
    "lib_sub_prefix": "Lossless FLAC, ALAC, WAV & MP3 fra",
    "lib_search_ph": "Søk artist, låt eller album...",
    "tv_heading": "TV, Video & Trådløs Skjermdeling",
    "tv_sub": "HDMI-utgang for AirPlay Skjermdeling, YouTube/HLS, DLNA (Android/Windows) og PC-skjermdeling",
    "tv_checking_hdmi": "Sjekker HDMI...",
    "tv_uxplay_title": "Apple AirPlay TV («Midio TV»)",
    "tv_uxplay_sub": "Skjermdublering & video fra iPhone, iPad og Mac via UxPlay",
    "tv_dlna_title": "Android & Windows Cast (DLNA)",
    "tv_dlna_sub": "Motta video/lyd fra VLC, BubbleUPnP & Windows «Cast to Device»",
    "tv_off": "Av",
    "tv_url_heading": "Send nettvideo til HDMI-TV",
    "tv_url_sub": "Lim inn YouTube-lenke, åpen NRK/HLS (.m3u8), Twitch eller direkte .mp4-adresse.",
    "tv_url_ph": "https://www.youtube.com/watch?v=... eller https://.../stream.m3u8",
    "tv_play_btn": "Spill på TV",
    "tv_pause_btn": "Pause / Fortsett",
    "tv_subs_btn": "Undertekst",
    "tv_audio_btn": "Lydspor",
    "tv_cast_heading": "Trådløs Skjermdeling fra Windows, Mac & Linux",
    "tv_cast_sub": "Del hele skjermen, et programvindu eller en nettleserfane (med lyd) rett opp på TV-en uten drivere.",
    "tv_cast_start_btn": "Del skjerm til TV",
    "tv_cast_stop_btn": "Stopp deling",
    "tv_https_notice": "Nettleseren krever sikker tilkobling (https://) for skjermopptak over lokalnett:",
    "tv_https_open_btn": "Åpne https-modus nå",
    "tv_local_heading": "Lokale filmer (MP4 / MKV / NAS)",
    "mob_drawer_title": "Spiller & Multi-rom",
    "mob_done_btn": "Ferdig",
    "cockpit_now_playing": "Spiller nå",
    "cockpit_idle_artist": "Ingen aktiv avspilling",
    "cockpit_idle_title": "Velg radio, podkast eller lokalt bibliotek",
    "cockpit_idle_sub": "Sist startet kilde tar automatisk over",
    "seek_back_15": "← 15 sek",
    "seek_fwd_30": "30 sek →",
    "btn_stop": "Stopp",
    "btn_mute_aria": "Demp eller slå på lyd",
    "btn_mute": "Demp",
    "master_volume": "Mastervolum",
    "vol_down_aria": "Senk volum 5 prosent",
    "vol_up_aria": "Øk volum 5 prosent",
    "browser_audio_title": "Lyd på denne enheten",
    "browser_audio_off_badge": "Av",
    "browser_audio_pi_only": "Kun Pi",
    "browser_audio_here_only": "Kun her",
    "browser_audio_both": "Her + Pi",
    "browser_audio_buffering": "Buffrer direkte lydstrøm til denne enheten...",
    "multiroom_title": "AirPlay 2 Multi-rom",
    "multiroom_sub": "Trykk for å koble rom inn eller ut",
    "multiroom_pi_only": "Kun Pi",
    "room_scenes_label": "Rom-scener",
    "room_save_btn": "+ Lagre aktive rom",
    "multiroom_connecting": "Kobler til AirPlay 2-høyttaler...",
    "multiroom_sync_sub": "Vekker høyttaler og synkroniserer lydstrøm",
    "multiroom_searching": "Søker etter AirPlay 2-høyttalere...",
    "dsp_title": "Lydprofil (DSP / EQ)",
    "dsp_flat": "Direkte",
    "dsp_warm": "Varm",
    "dsp_voice": "Tale",
    "dsp_night": "Natt",
    "dsp_bass": "Fylde",
    "sleep_title": "Sleep-timer",
    "sleep_sub": "Myk nedtoning",
    "sleep_off": "Av",
    "bt_shortcut_title": "Åpne Bluetooth-paring (2 min)",
    "mob_ready_title": "Midio Klar",
    "mob_ready_sub": "Trykk for spiller & multi-rom",
    "mob_rooms_btn": "Rom",
    "login_title": "Lås opp systeminnstillinger",
    "login_sub": "Kreves for lydutgang på Pi, Bluetooth-paring, vekkerklokke, kanaltillegg, systemoppdatering og HomeKit.",
    "login_pin_label": "Admin-PIN eller passord",
    "login_pin_ph": "Skriv inn PIN...",
    "btn_cancel": "Avbryt",
    "btn_unlock": "Lås opp",
    "admin_title": "Midio Systeminnstillinger",
    "admin_sub": "Lydutganger, Bluetooth, HomeKit, Vekkerklokke, Radiokatalog og Systemoppdatering",
    "admin_lock_btn": "Lås Admin",
    "admin_close_btn": "Lukk",
    "default_pin_lead": "Sikkerhetsanbefaling:",
    "default_pin_body": "Standard Admin-PIN er fortsatt aktiv. Bytt til din egen PIN under fanen «Sikkerhet».",
    "tab_hw": "Lyd, BT & HomeKit",
    "tab_alarms": "Vekkerklokke",
    "tab_stations": "Kanaler & Import",
    "tab_update": "Oppdatering",
    "tab_security": "Sikkerhet & HTTPS",
    "hw_title": "Maskinvare- & RPi 3/4/5 Kompatibilitetstest",
    "hw_checking": "Sjekker...",
    "hw_sub": "Automatisk tilpasning av minne, swap, PostgreSQL og Gunicorn for Raspberry Pi 3, 4 og 5.",
    "hw_run_btn": "Kjør maskinvaretest",
    "out_title": "Lokal lydutgang på Raspberry Pi",
    "out_sub": "Brukes når du spiller lokalt på Pi-en (I2S DAC HAT, USB-DAC, HDMI eller 3,5 mm minijack).",
    "bt_title": "Bluetooth-lydmottaker (A2DP)",
    "bt_sub": "Usynlig til vanlig. Åpne 2-minutters paringsvindu for å legge til ny telefon.",
    "bt_start_btn": "Start paring (2 min)",
    "bt_stop_btn": "Avslutt paring",
    "hk_title": "Apple HomeKit & Hjem-automatiseringer",
    "hk_sub": "Legg til både AirPlay 2-høyttaleren og «Midio Bro» i Apple Hjem-appen.",
    "hk_code_label": "HomeKit Paringskode",
    "hk_desc": "Eksponerer av/på-bryter og favorittkanalene dine i Apple Hjem-automatiseringer.",
    "cec_title": "HDMI-CEC Forsterker / TV-styring",
    "cec_sub": "Vekk eller sett tilkoblet receiver/TV i standby over HDMI-kabelen.",
    "cec_wake_btn": "Vekk nå",
    "cec_standby_btn": "Standby",
    "cec_autowake_label": "Vekk forsterker/TV automatisk når avspilling starter lokalt på Pi-en",
    "knob_title": "Fysisk Volumhjul & Hurtigknapp",
    "knob_sub": "Støtter trådløse/kablede USB/Bluetooth HID-volumhjul automatisk, samt valgfri GPIO Rotary Encoder (KY-040).",
    "knob_listening": "Lytter",
    "knob_usb_label": "Aktiver USB / Bluetooth HID-mediehjul (Volum opp/ned, Mute & Play/Pause)",
    "knob_gpio_label": "Aktiver fysisk GPIO Rotary Encoder på Raspberry Pi 40-pins header",
    "knob_sw_label": "BCM Pin Trykknapp (SW)",
    "knob_save_btn": "Lagre volumhjul-oppsett",
    "nas_title": "Lokalt Musikkbibliotek (FLAC / ALAC / NAS / USB)",
    "nas_sub_prefix": "Monter SMB/NFS eller legg lydfiler i",
    "nas_rescan_btn": "Skann bibliotek på nytt",
    "sim_title": "PC-Simulator: Test «Sist startet vinner»",
    "sim_sub": "Simuler at en telefon starter AirPlay 2, Spotify Connect eller Bluetooth mens radioen spiller.",
    "sim_airplay": "Simuler AirPlay 2",
    "sim_spotify": "Simuler Spotify Connect",
    "sim_bt": "Simuler Bluetooth A2DP",
    "alarm_new_title": "Ny vekkerklokke (med myk fade-in og offline-reserve)",
    "alarm_time_label": "Klokkeslett",
    "alarm_station_label": "Radiokanal",
    "alarm_name_label": "Navn",
    "alarm_vol_label": "Målvolum (%)",
    "alarm_fade_label": "Myk fade-in (sekunder)",
    "alarm_scene_label": "Rom-scene (Multi-rom)",
    "alarm_local_only_opt": "Kun lokal Pi",
    "alarm_days_label": "Ukedager",
    "day_mon": "Ma",
    "day_tue": "Ti",
    "day_wed": "On",
    "day_thu": "To",
    "day_fri": "Fr",
    "day_sat": "Lø",
    "day_sun": "Sø",
    "alarm_save_btn": "Lagre vekkerklokke",
    "alarm_saved_title": "Lagrede alarmer",
    "rb_title": "Importer kanaler fra hele verden (Radio-Browser)",
    "rb_sub": "Velg land (eller alle land) – søker fra serveren og cacher kanallogo lokalt på Pi-en.",
    "rb_ph": "F.eks. BBC, NPR, Bergen, Jazz, Rock...",
    "rb_btn": "Søk kanaler",
    "rb_all_countries": "Alle land (Globalt)",
    "country_pill_title": "Endre land / radioregion",
    "country_mgmt_title": "Land & Radioregion",
    "country_mgmt_sub": "Bytter standardpakke for radio og Apple Podcasts-land. Dine egne kanaler, alarmer og stjernemerkede favoritter beholdes.",
    "country_apply_btn": "Bytt landpakke",
    "country_dismiss_btn": "Skjul",
    "cat_public_intl": "Allmennkringkaster",
    "cat_national_intl": "Riks & Hits",
    "cat_local_intl": "Lokal & Indie",
    "cust_st_title": "Legg til egen strømme-URL manuelt",
    "cust_name_ph": "Kanalnavn",
    "cust_region_ph": "Region / beskrivelse",
    "cust_opt_custom": "Egendefinert",
    "cust_opt_local": "Lokalradio",
    "cust_opt_national": "Riks",
    "cust_add_btn": "Legg til kanal",
    "cust_pod_title": "Legg til podkast (NRK-serie eller RSS-strøm)",
    "cust_pod_name_ph": "Podkastnavn",
    "cust_pod_opt_rss": "RSS-feed URL",
    "cust_pod_opt_nrk": "NRK Serie-ID",
    "cust_pod_src_ph": "https://.../rss.xml eller f.eks. trygdekontoret",
    "cust_pod_author_ph": "Utgiver (valgfritt)",
    "cust_pod_desc_ph": "Kort beskrivelse (valgfritt)",
    "cust_pod_btn": "Legg til podkast",
    "cat_mgmt_title": "Kanalkatalog & Husets favoritter",
    "cat_mgmt_sub": "Bruk stjerneknappen for å velge favoritter på forsiden. Innebygde standardkanaler er beskyttet mot sletting.",
    "cat_restore_btn": "Gjenopprett standardkanaler",
    "upd_title": "Systemoppdatering fra GitHub",
    "upd_sub_prefix": "Henter nyeste versjon direkte fra",
    "upd_sub_suffix": "Beholder database, favoritter, alarmer og HomeKit – med automatisk tilbakerulling ved feil.",
    "upd_check_btn": "Sjekk nå",
    "upd_run_btn": "Oppgrader nå",
    "upd_installed_label": "Installert på denne enheten",
    "upd_latest_label": "Siste versjon på GitHub",
    "upd_preparing": "Forbereder oppgradering...",
    "upd_auto_title": "Automatisk nattlig oppdatering (kl. 04:10)",
    "upd_auto_sub": "Oppdaterer kun når ingen lyd spilles og ingen vekkerklokke ringer den neste timen.",
    "upd_auto_active": "Aktiv",
    "upd_changelog_title": "Siste endringer på GitHub",
    "sec_pin_title": "Endre Admin-PIN / passord",
    "sec_pin_sub": "Avspilling, volum og multi-rom på lokalnettet forblir åpent, mens innstillinger beskyttes med denne koden.",
    "sec_pin_ph": "Ny PIN eller passord (minst 4 tegn)",
    "sec_pin_btn": "Oppdater PIN",
    "tls_title": "HTTPS-sertifikat via Let's Encrypt DNS-API",
    "tls_sub": "Henter gyldig, betrodd TLS-sertifikat på lokalnettet uten å åpne brannmurporter (DNS-01). Støtter Domeneshop.no, Cloudflare, Hetzner, DigitalOcean, Porkbun, deSEC og DuckDNS.",
    "tls_active_domain_label": "Aktivt sertifikat (SAN / CN)",
    "tls_expiry_label": "Utsteder & utløpstid",
    "tls_provider_label": "DNS-leverandør",
    "tls_domain_label": "Domenenavn (f.eks. midio.dittdomene.no eller *.hjem.dittdomene.no)",
    "tls_domain_ph": "midio.dittdomene.no",
    "tls_email_label": "E-post for Let's Encrypt utløpsvarsler (valgfritt)",
    "tls_email_ph": "deg@dittdomene.no",
    "tls_token_label": "API-token / API Key",
    "tls_token_ph": "Lim inn API-token...",
    "tls_secret_label": "API-hemlighet (Secret)",
    "tls_secret_ph": "Lim inn API-secret...",
    "tls_staging_label": "Test-modus (Let's Encrypt Staging – anbefalt ved første test av API-nøkkel)",
    "tls_autorenew_label": "Forny sertifikatet automatisk i bakgrunnen (< 30 dager før utløp)",
    "tls_test_btn": "Lagre & test DNS-API",
    "tls_issue_btn": "Hent / Forny sertifikat nå",
    "tls_lan_tip_lead": "Tips for lokalnett (Split-DNS):",
    "tls_lan_tip_body": "Pek domenet (f.eks. midio.dittdomene.no) til Pi-ens lokale IP-adresse i ruteren/UniFi (Local DNS Record) eller som A-peker hos Domeneshop – så får du grønn hengelås, PWA og trådløs TV-skjermdeling helt uten nettleseradvarsel!"
  },
  "en": {
    "page_title": "Midio – Hi-Fi Multi-Room, Radio & Podcasts",
    "manifest_name": "Midio – Hi-Fi Multi-Room & Radio",
    "manifest_desc": "Self-hosted Hi-Fi streamer with AirPlay 2 Multi-room, live radio, podcasts, TV casting, and local FLAC library.",
    "header_ready": "Ready",
    "header_tagline": "Hi-Fi Streamer • AirPlay 2 Multi-Room • Radio & Podcasts • FLAC • TV & HomeKit",
    "header_settings": "Settings",
    "header_admin": "Admin",
    "lang_group_aria": "Choose language",
    "nav_aria": "Media sources",
    "nav_radio": "Live Radio",
    "nav_podcasts": "Podcasts",
    "nav_library": "Library",
    "nav_tv": "TV & Video",
    "fav_heading": "House Favorites",
    "fav_hint": "Tap ★ to pin / unpin",
    "fav_empty": "No favorites selected right now. Click ☆ next to any station below to pin it here.",
    "fav_remove_title": "Remove from House Favorites (station remains in catalog)",
    "fav_add_title": "Add to House Favorites",
    "fav_remove_short": "Remove from favorites",
    "fav_add_short": "Add to favorites",
    "catalog_heading": "Radio Stations",
    "catalog_sub_suffix": "live streams • Locally cached artwork",
    "station_search_ph": "Search station, region, genre...",
    "cat_aria": "Station categories",
    "cat_all": "All",
    "cat_nrk": "NRK National & Regional",
    "cat_riks": "National",
    "cat_lokal": "Local Radio",
    "cat_custom": "Custom",
    "no_stations_match": "No stations match your search. You can import hundreds of stations under Settings → Stations & Import.",
    "pod_continue_heading": "Continue Listening",
    "pod_continue_sync": "Synced across rooms",
    "pod_catalog_heading": "Podcasts & Apple Podcasts Directory",
    "pod_catalog_sub": "Search all of Apple Podcasts or paste an iPhone share link • Plays locally or over AirPlay 2 Multi-room",
    "pod_search_ph": "Search Apple Podcasts (e.g. Daily, Tech, True Crime, News) or paste an Apple link...",
    "pod_search_btn": "Search Apple Podcasts",
    "pod_iphone_tip_lead": "iPhone & Apple Podcasts:",
    "pod_iphone_tip_body": "Podcasts added here stream directly from Midio (without draining your phone battery). For locked paid subscriptions (Apple Podcasts+), simply select Midio as an AirPlay 2 speaker inside the Apple Podcasts app.",
    "pod_ready_badge": "Episodes ready to play",
    "pod_choose_title": "Select a podcast",
    "pod_unfollow_btn": "Unfollow",
    "pod_close_list_btn": "Close list",
    "pod_your_heading": "Your Podcasts",
    "pod_tap_to_open": "Tap to browse episodes",
    "lib_heading": "Local Music Library",
    "lib_sub_prefix": "Lossless FLAC, ALAC, WAV & MP3 from",
    "lib_search_ph": "Search artist, track, or album...",
    "tv_heading": "TV, Video & Wireless Screen Sharing",
    "tv_sub": "HDMI output for AirPlay Screen Mirroring, YouTube/HLS, DLNA (Android/Windows), and PC screen sharing",
    "tv_checking_hdmi": "Checking HDMI...",
    "tv_uxplay_title": "Apple AirPlay TV (“Midio TV”)",
    "tv_uxplay_sub": "Screen mirroring & video from iPhone, iPad, and Mac via UxPlay",
    "tv_dlna_title": "Android & Windows Cast (DLNA)",
    "tv_dlna_sub": "Receive video/audio from VLC, BubbleUPnP & Windows “Cast to Device”",
    "tv_off": "Off",
    "tv_url_heading": "Send Web Video to HDMI TV",
    "tv_url_sub": "Paste a YouTube URL, open HLS (.m3u8) stream, Twitch link, or direct .mp4 address.",
    "tv_url_ph": "https://www.youtube.com/watch?v=... or https://.../stream.m3u8",
    "tv_play_btn": "Play on TV",
    "tv_pause_btn": "Pause / Resume",
    "tv_subs_btn": "Subtitles",
    "tv_audio_btn": "Audio Track",
    "tv_cast_heading": "Wireless Screen Sharing from Windows, Mac & Linux",
    "tv_cast_sub": "Share your entire screen, an application window, or a browser tab (with audio) straight to your TV with zero drivers.",
    "tv_cast_start_btn": "Share Screen to TV",
    "tv_cast_stop_btn": "Stop Sharing",
    "tv_https_notice": "Your browser requires a secure connection (https://) to capture screen over LAN:",
    "tv_https_open_btn": "Open HTTPS mode now",
    "tv_local_heading": "Local Movies (MP4 / MKV / NAS)",
    "mob_drawer_title": "Player & Multi-Room",
    "mob_done_btn": "Done",
    "cockpit_now_playing": "Now Playing",
    "cockpit_idle_artist": "Nothing playing",
    "cockpit_idle_title": "Choose radio, podcast, or local library",
    "cockpit_idle_sub": "Last started source takes over automatically",
    "seek_back_15": "← 15 sec",
    "seek_fwd_30": "30 sec →",
    "btn_stop": "Stop",
    "btn_mute_aria": "Mute or unmute audio",
    "btn_mute": "Mute",
    "master_volume": "Master Volume",
    "vol_down_aria": "Lower volume 5 percent",
    "vol_up_aria": "Raise volume 5 percent",
    "browser_audio_title": "Audio on This Device",
    "browser_audio_off_badge": "Off",
    "browser_audio_pi_only": "Pi Only",
    "browser_audio_here_only": "Here Only",
    "browser_audio_both": "Here + Pi",
    "browser_audio_buffering": "Buffering live audio stream to this device...",
    "multiroom_title": "AirPlay 2 Multi-Room",
    "multiroom_sub": "Tap rooms to connect or disconnect",
    "multiroom_pi_only": "Pi Only",
    "room_scenes_label": "Room Scenes",
    "room_save_btn": "+ Save active rooms",
    "multiroom_connecting": "Connecting to AirPlay 2 speaker...",
    "multiroom_sync_sub": "Waking speaker and syncing audio stream",
    "multiroom_searching": "Searching for AirPlay 2 speakers...",
    "dsp_title": "Sound Profile (DSP / EQ)",
    "dsp_flat": "Direct",
    "dsp_warm": "Warm",
    "dsp_voice": "Voice",
    "dsp_night": "Night",
    "dsp_bass": "Bass",
    "sleep_title": "Sleep Timer",
    "sleep_sub": "Gentle fade-out",
    "sleep_off": "Off",
    "bt_shortcut_title": "Open Bluetooth pairing (2 min)",
    "mob_ready_title": "Midio Ready",
    "mob_ready_sub": "Tap for player & multi-room",
    "mob_rooms_btn": "Rooms",
    "login_title": "Unlock System Settings",
    "login_sub": "Required for Pi audio output, Bluetooth pairing, wake-up alarms, adding stations, system updates, and HomeKit.",
    "login_pin_label": "Admin PIN or password",
    "login_pin_ph": "Enter PIN...",
    "btn_cancel": "Cancel",
    "btn_unlock": "Unlock",
    "admin_title": "Midio System Settings",
    "admin_sub": "Audio Outputs, Bluetooth, HomeKit, Wake-Up Alarms, Radio Catalog, and System Updates",
    "admin_lock_btn": "Lock Admin",
    "admin_close_btn": "Close",
    "default_pin_lead": "Security recommendation:",
    "default_pin_body": "The default Admin PIN is still active. Change to your own PIN under the “Security” tab.",
    "tab_hw": "Audio, BT & HomeKit",
    "tab_alarms": "Alarm Clock",
    "tab_stations": "Stations & Import",
    "tab_update": "Updates",
    "tab_security": "Security & HTTPS",
    "hw_title": "Hardware & RPi 3/4/5 Compatibility Check",
    "hw_checking": "Checking...",
    "hw_sub": "Automatic tuning of memory, swap, PostgreSQL, and Gunicorn for Raspberry Pi 3, 4, and 5.",
    "hw_run_btn": "Run hardware test",
    "out_title": "Local Audio Output on Raspberry Pi",
    "out_sub": "Used when playing locally on the Pi (I2S DAC HAT, USB DAC, HDMI, or 3.5 mm jack).",
    "bt_title": "Bluetooth Audio Receiver (A2DP)",
    "bt_sub": "Hidden by default. Open a 2-minute pairing window to pair a new phone or computer.",
    "bt_start_btn": "Start pairing (2 min)",
    "bt_stop_btn": "Stop pairing",
    "hk_title": "Apple HomeKit & Home Automations",
    "hk_sub": "Add both the AirPlay 2 speaker and “Midio Bridge” in the Apple Home app.",
    "hk_code_label": "HomeKit Pairing Code",
    "hk_desc": "Exposes power toggle and your favorite radio stations for Apple Home automations.",
    "cec_title": "HDMI-CEC Amplifier / TV Control",
    "cec_sub": "Wake or put your connected AV receiver/TV into standby over HDMI.",
    "cec_wake_btn": "Wake now",
    "cec_standby_btn": "Standby",
    "cec_autowake_label": "Automatically wake amplifier/TV when playback starts locally on the Pi",
    "knob_title": "Physical Volume Knob & Quick Button",
    "knob_sub": "Supports wireless/wired USB & Bluetooth HID volume knobs automatically, plus optional GPIO Rotary Encoder (KY-040).",
    "knob_listening": "Listening",
    "knob_usb_label": "Enable USB / Bluetooth HID media knob (Volume up/down, Mute & Play/Pause)",
    "knob_gpio_label": "Enable physical GPIO Rotary Encoder on Raspberry Pi 40-pin header",
    "knob_sw_label": "BCM Pin Push Button (SW)",
    "knob_save_btn": "Save knob settings",
    "nas_title": "Local Music Library (FLAC / ALAC / NAS / USB)",
    "nas_sub_prefix": "Mount SMB/NFS or place audio files in",
    "nas_rescan_btn": "Rescan library",
    "sim_title": "PC Simulator: Test “Last Started Wins”",
    "sim_sub": "Simulate an incoming phone starting AirPlay 2, Spotify Connect, or Bluetooth while radio is playing.",
    "sim_airplay": "Simulate AirPlay 2",
    "sim_spotify": "Simulate Spotify Connect",
    "sim_bt": "Simulate Bluetooth A2DP",
    "alarm_new_title": "New Alarm Clock (with gentle fade-in & offline fallback)",
    "alarm_time_label": "Time",
    "alarm_station_label": "Radio Station",
    "alarm_name_label": "Label",
    "alarm_vol_label": "Target Volume (%)",
    "alarm_fade_label": "Gentle fade-in (seconds)",
    "alarm_scene_label": "Room Scene (Multi-room)",
    "alarm_local_only_opt": "Local Pi only",
    "alarm_days_label": "Days of week",
    "day_mon": "Mo",
    "day_tue": "Tu",
    "day_wed": "We",
    "day_thu": "Th",
    "day_fri": "Fr",
    "day_sat": "Sa",
    "day_sun": "Su",
    "alarm_save_btn": "Save alarm",
    "alarm_saved_title": "Saved Alarms",
    "rb_title": "Import Stations Worldwide (Radio-Browser)",
    "rb_sub": "Choose a country (or Worldwide) – searches server-side and caches logos locally on your Pi.",
    "rb_ph": "E.g. BBC, NPR, Triple J, Jazz, Rock...",
    "rb_btn": "Search stations",
    "rb_all_countries": "Worldwide (All countries)",
    "country_pill_title": "Change country / radio region",
    "country_mgmt_title": "Country & Radio Region",
    "country_mgmt_sub": "Switches the default radio pack and Apple Podcasts store region. Your custom stations, alarms, and starred favorites are preserved.",
    "country_apply_btn": "Apply country pack",
    "country_dismiss_btn": "Dismiss",
    "cat_public_intl": "Public Radio",
    "cat_national_intl": "National & Hits",
    "cat_local_intl": "Local & Indie",
    "cust_st_title": "Add Custom Stream URL Manually",
    "cust_name_ph": "Station name",
    "cust_region_ph": "Region / description",
    "cust_opt_custom": "Custom",
    "cust_opt_local": "Local radio",
    "cust_opt_national": "National",
    "cust_add_btn": "Add station",
    "cust_pod_title": "Add Podcast (NRK Series or RSS Feed)",
    "cust_pod_name_ph": "Podcast title",
    "cust_pod_opt_rss": "RSS Feed URL",
    "cust_pod_opt_nrk": "NRK Series ID",
    "cust_pod_src_ph": "https://.../rss.xml or NRK series slug",
    "cust_pod_author_ph": "Publisher (optional)",
    "cust_pod_desc_ph": "Short description (optional)",
    "cust_pod_btn": "Add podcast",
    "cat_mgmt_title": "Station Catalog & House Favorites",
    "cat_mgmt_sub": "Use the star button to pick front-page favorites. Built-in default stations are protected against accidental deletion.",
    "cat_restore_btn": "Restore default stations",
    "upd_title": "System Update from GitHub",
    "upd_sub_prefix": "Fetches the latest release directly from",
    "upd_sub_suffix": "Preserves database, favorites, alarms, and HomeKit – with automatic rollback on failure.",
    "upd_check_btn": "Check now",
    "upd_run_btn": "Upgrade now",
    "upd_installed_label": "Installed on this device",
    "upd_latest_label": "Latest version on GitHub",
    "upd_preparing": "Preparing upgrade...",
    "upd_auto_title": "Automatic nightly update (04:10 AM)",
    "upd_auto_sub": "Only updates when no audio is playing and no alarm is scheduled within the next hour.",
    "upd_auto_active": "Enabled",
    "upd_changelog_title": "Recent Changes on GitHub",
    "sec_pin_title": "Change Admin PIN / Password",
    "sec_pin_sub": "Playback, volume, and multi-room on your local network stay open, while settings are protected by this code.",
    "sec_pin_ph": "New PIN or password (min 4 characters)",
    "sec_pin_btn": "Update PIN",
    "tls_title": "HTTPS Certificate via Let's Encrypt DNS API",
    "tls_sub": "Issues a trusted TLS certificate on your private LAN with zero open firewall ports (DNS-01). Supports Domeneshop.no, Cloudflare, Hetzner, DigitalOcean, Porkbun, deSEC, and DuckDNS.",
    "tls_active_domain_label": "Active Certificate (SAN / CN)",
    "tls_expiry_label": "Issuer & Expiration",
    "tls_provider_label": "DNS Provider",
    "tls_domain_label": "Domain name (e.g. midio.yourdomain.com or *.home.yourdomain.com)",
    "tls_domain_ph": "midio.yourdomain.com",
    "tls_email_label": "Email for Let's Encrypt expiry notices (optional)",
    "tls_email_ph": "you@yourdomain.com",
    "tls_token_label": "API Token / API Key",
    "tls_token_ph": "Paste API token...",
    "tls_secret_label": "API Secret",
    "tls_secret_ph": "Paste API secret...",
    "tls_staging_label": "Test mode (Let's Encrypt Staging – recommended when testing API keys)",
    "tls_autorenew_label": "Automatically renew certificate in background (< 30 days left)",
    "tls_test_btn": "Save & test DNS API",
    "tls_issue_btn": "Issue / Renew certificate now",
    "tls_lan_tip_lead": "LAN Split-DNS Tip:",
    "tls_lan_tip_body": "Point your domain (e.g. midio.yourdomain.com) to the Pi's local LAN IP in your router/UniFi (Local DNS Record) or as an A record at your DNS provider for warning-free HTTPS, PWA, and TV screen sharing!"
  }
};

  const BACKEND_REPLACEMENTS_EN = [
    ["Kobler til strøm...", "Connecting to stream..."],
    ["Strømmer fra Apple-enhet", "Streaming from Apple device"],
    ["Strømmer via Spotify", "Streaming via Spotify"],
    ["Strømmer via Bluetooth A2DP", "Streaming via Bluetooth A2DP"],
    ["Tilkoblet via Bluetooth A2DP", "Connected via Bluetooth A2DP"],
    ["Fullskjerms HDMI-video", "Fullscreen HDMI video"],
    ["Direktestrøm til HDMI-TV", "Live stream to HDMI TV"],
    ["Trådløs Skjermdeling", "Wireless Screen Sharing"],
    ["Lokalt Bibliotek", "Local Library"],
    ["Norsk Podkast", "Podcast"],
    ["Systemstandard lydutgang (ALSA/PipeWire)", "System default audio output (ALSA/PipeWire)"],
    ["Raspberry Pi (Lokal utgang)", "Raspberry Pi (Local output)"],
    ["RPi 3 Lavminne-profil (1 worker / 32MB PG)", "RPi 3 Low-Memory Profile (1 worker / 32MB PG)"],
    ["RPi 4/5 Full Hi-Fi-profil", "RPi 4/5 Full Hi-Fi Profile"],
    ["kjerner) – full 64-bit støtte for RPi 3/4/5", "cores) – full 64-bit support for RPi 3/4/5"],
    ["CPU-arkitektur", "CPU Architecture"],
    ["RPi 3 Minne & Swap", "RPi 3 Memory & Swap"],
    ["Minne (RAM)", "Memory (RAM)"],
    ["MB ledig)", "MB free)"],
    ["MB swap-sikring aktiv", "MB swap guard active"],
    ["Strømforsyning (Spenning)", "Power Supply (Voltage)"],
    ["Under-voltage registrert", "Under-voltage detected"],
    ["bruk 5.1V/2.5A+ strømforsyning", "use a 5.1V/2.5A+ power supply"],
    ["Kjøling & Temperatur", "Cooling & Temperature"],
    ["Høy CPU-temperatur", "High CPU temperature"],
    ["Strøm & Temperatur", "Power & Temperature"],
    ["Spenning OK", "Voltage OK"],
    ["SD-kort / Diskplass", "SD Card / Disk Space"],
    ["GB ledig lagringsplass", "GB free storage"],
    ["GB ledig på /", "GB free on /"],
    ["Lyd- & AirPlay 2-stakk", "Audio & AirPlay 2 Stack"],
    ["Simulator-modus aktiv på utviklingsmaskin", "Simulator mode active on dev machine"],
    ["installert + OwnTone Multi-rom aktiv", "installed + OwnTone Multi-room active"],
    ["HDMI TV & Videostrømming", "HDMI TV & Video Streaming"],
    ["Skjerm tilkoblet", "Display connected"],
    ["Maks 720p H.264 (tilpasset RPi 3 1 GB)", "Max 720p H.264 (tuned for RPi 3 1 GB)"],
    ["Maks 1080p60 Full HD", "Max 1080p60 Full HD"],
    ["Ingen HDMI-skjerm tilkoblet nå (0 MB ekstra RAM i hvile • klar for ", "No HDMI display connected (0 MB extra idle RAM • ready for "],
    ["tilpasset RPi 3 1 GB)", "tuned for RPi 3 1 GB)"],
    ["Simulert 1080p HDMI-utgang klar", "Simulated 1080p HDMI output ready"],
    ["Kunne ikke kontakte GitHub akkurat nå.", "Could not reach GitHub right now."],
    ["Ugyldig PIN eller passord.", "Invalid PIN or password."],
    ["For mange mislykkede innloggingsforsøk. Vent 10 minutter.", "Too many failed login attempts. Wait 10 minutes."],
    ["Krever Admin-innlogging.", "Admin login required."],
    ["Ugyldig eller manglende CSRF-token.", "Invalid or missing CSRF token."],
    ["Tar sikkerhetskopi av nåværende versjon og .env...", "Backing up current version and .env..."],
    ["Feil oppdaget – ruller automatisk tilbake til forrige versjon...", "Error detected – automatically rolling back to previous version..."],
    ["Oppgradering avbrutt", "Upgrade aborted"],
    ["Rullet trygt tilbake til", "Safely rolled back to"],
    ["Henter siste versjon fra GitHub (4ndr34z/Midio)...", "Downloading latest version from GitHub (4ndr34z/Midio)..."],
    ["Oppdaterer maskinvareprofil og vertstjenester", "Updating hardware profile and host services"],
    ["Bygger nytt brukergrensesnitt og web-container (kan ta 20–90 sek)...", "Building new UI and web container (takes 20–90s)..."],
    ["Verifiserer at Midio svarer friskt på helsesjekk (/healthz)...", "Verifying Midio health check (/healthz)..."],
    ["Oppgradert til versjon ", "Upgraded to version "],
    [" – alle helsesjekker bestått!", " – all health checks passed!"],
    ["Starter bakgrunnstjeneste for oppgradering...", "Starting background upgrade service..."],
    ["Simulator-modus: På ekte Raspberry Pi kjører dette midio-self-update.service med automatisk Rollback.", "Simulator mode: On a real Raspberry Pi this runs midio-self-update.service with automatic Rollback."],
    ["Kontrollerer DNS-API", "Checking DNS API"],
    ["Domeneshop API OK – fant sone:", "Domeneshop API OK – found zone:"],
    ["Cloudflare API OK – fant sone:", "Cloudflare API OK – found zone:"],
    ["Hetzner DNS API OK – fant sone:", "Hetzner DNS API OK – found zone:"],
    ["DigitalOcean DNS OK – fant sone:", "DigitalOcean DNS OK – found zone:"],
    ["Porkbun API OK – fant sone:", "Porkbun API OK – found zone:"],
    ["deSEC API OK – fant sone:", "deSEC API OK – found zone:"],
    ["Kobler til Let's Encrypt", "Connecting to Let's Encrypt"],
    ["Oppretter sertifikatordre for ", "Creating certificate order for "],
    ["Oppretter TXT-post ", "Creating TXT record "],
    ["Venter på at _acme-challenge TXT-post blir synlig i DNS (10–60 sek)...", "Waiting for _acme-challenge TXT record to propagate in DNS (10–60s)..."],
    ["DNS TXT-post bekreftet synlig på offentlige DNS-servere!", "DNS TXT record confirmed visible on public DNS resolvers!"],
    ["Ber Let's Encrypt verifisere DNS-01 for ", "Requesting Let's Encrypt DNS-01 verification for "],
    ["DNS-01 godkjent! Genererer EC P-256 nøkkel og laster ned sertifikatkjede...", "DNS-01 verified! Generating EC P-256 key and downloading certificate chain..."],
    ["Laster inn nytt TLS-sertifikat i Nginx uten nedetid...", "Reloading new TLS certificate into Nginx with zero downtime..."],
    ["Gyldig TLS-sertifikat installert og aktivt for ", "Trusted TLS certificate installed and active for "],
    ["Starter ACME DNS-01 mot ", "Starting ACME DNS-01 with "],
  ];

  function readCookieLang() {
    const m = document.cookie.match(/(?:^|;\s*)midio_lang=(nb|en)(?:;|$)/i);
    return m ? m[1].toLowerCase() : "";
  }

  function detectInitialLang() {
    try {
      const saved = (window.localStorage.getItem("midio_lang") || "").toLowerCase();
      if (saved === "nb" || saved === "en") return saved;
    } catch (_e) {}

    const cLang = readCookieLang();
    if (cLang === "nb" || cLang === "en") return cLang;

    const navLangs = Array.isArray(navigator.languages) && navigator.languages.length
      ? navigator.languages
      : [navigator.language || ""];
    for (const raw of navLangs) {
      const tag = String(raw || "").toLowerCase();
      if (!tag) continue;
      if (tag.startsWith("nb") || tag.startsWith("nn") || tag.startsWith("no")) return "nb";
      if (tag.startsWith("en")) return "en";
    }

    const docLang = (document.documentElement.getAttribute("lang") || "").toLowerCase();
    if (docLang === "en") return "en";
    if (navLangs[0] && !String(navLangs[0]).toLowerCase().startsWith("n")) return "en";
    return "nb";
  }

  let currentLang = detectInitialLang();

  function persistLang(lang) {
    try {
      window.localStorage.setItem("midio_lang", lang);
    } catch (_e) {}
    document.cookie = `midio_lang=${lang}; Path=/; Max-Age=31536000; SameSite=Lax`;
  }

  function getLang() {
    return currentLang;
  }

  function isEn() {
    return currentLang === "en";
  }

  function t(key) {
    const table = UI_STRINGS[currentLang] || UI_STRINGS.nb;
    return table[key] !== undefined ? table[key] : (UI_STRINGS.nb[key] || key);
  }

  function tx(nbText, enText) {
    return currentLang === "en" ? enText : nbText;
  }

  function trBackend(rawText) {
    const s = String(rawText || "");
    if (!s || currentLang !== "en") return s;
    let out = s;
    for (const [nbSub, enSub] of BACKEND_REPLACEMENTS_EN) {
      if (out.includes(nbSub)) {
        out = out.split(nbSub).join(enSub);
      }
    }
    return out;
  }

  function applyDom() {
    document.documentElement.setAttribute("lang", currentLang);
    if (document.body) {
      document.body.dataset.lang = currentLang;
    }
    document.title = t("page_title");

    document.querySelectorAll("[data-i18n]").forEach((node) => {
      const key = node.getAttribute("data-i18n");
      if (key) node.textContent = t(key);
    });

    document.querySelectorAll("[data-i18n-placeholder]").forEach((node) => {
      const key = node.getAttribute("data-i18n-placeholder");
      if (key) node.setAttribute("placeholder", t(key));
    });

    document.querySelectorAll("[data-i18n-title]").forEach((node) => {
      const key = node.getAttribute("data-i18n-title");
      if (key) node.setAttribute("title", t(key));
    });

    document.querySelectorAll("[data-i18n-aria]").forEach((node) => {
      const key = node.getAttribute("data-i18n-aria");
      if (key) node.setAttribute("aria-label", t(key));
    });

    document.querySelectorAll("[data-set-lang]").forEach((btn) => {
      const code = btn.getAttribute("data-set-lang");
      const active = code === currentLang;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.className = active
        ? "lang-switch-btn rounded-lg bg-amber-500 px-2 py-1 text-[11px] font-extrabold text-zinc-950 shadow"
        : "lang-switch-btn rounded-lg px-2 py-1 text-[11px] font-bold text-zinc-400 transition hover:text-white";
    });
  }

  function setLang(nextLang) {
    const norm = String(nextLang || "").toLowerCase() === "en" ? "en" : "nb";
    currentLang = norm;
    persistLang(norm);
    applyDom();
    window.dispatchEvent(new CustomEvent("midio:langchange", { detail: { lang: norm } }));
  }

  document.addEventListener("DOMContentLoaded", () => {
    persistLang(currentLang);
    applyDom();
    document.querySelectorAll("[data-set-lang]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.getAttribute("data-set-lang");
        if (code) setLang(code);
      });
    });
  });

  window.MidioI18n = {
    getLang,
    setLang,
    isEn,
    t,
    tx,
    trBackend,
    applyDom,
  };
})();
