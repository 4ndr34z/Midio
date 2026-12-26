/* Midio Innebygd Hjelp & Bruksguide (Norsk bokmål & Engelsk)
 * 100 % lokal, null CDN, null innerHTML (kun createElement + textContent).
 */
(() => {
  "use strict";

  const HELP_CHAPTERS = [
    {
      id: "getting_started",
      badge: "01",
      title_nb: "Kom i gang & Tilpasning",
      title_en: "Getting Started & Customization",
      intro_nb: "Slik tilpasser du Midio til telefonen din, nettbrettet på kjøkkenet og stilen i hjemmet.",
      intro_en: "How to tailor Midio to your phone, kitchen tablet, and the look of your home.",
      items: [
        {
          tag_nb: "Anbefalt",
          tag_en: "Recommended",
          title_nb: "Få Midio som egen app på mobilen eller nettbrettet",
          title_en: "Install Midio as an App on Your Phone or Tablet",
          summary_nb: "Du trenger ingen app-butikk eller brukerkonto. Legger du Midio på Hjem-skjermen, åpnes den i fullskjerm som en vanlig app – og lar deg laste ned lydbøker til offline-bruk.",
          summary_en: "No app store or account needed. Adding Midio to your Home Screen opens it fullscreen like a native app and enables offline audiobook downloads.",
          steps_nb: [
            "iPhone & iPad: Åpne Midio i Safari, trykk på Del-ikonet (firkant med pil opp) og velg «Legg til på Hjem-skjerm».",
            "Android: Åpne Midio i Chrome, trykk på menyen (⋮) øverst til høyre og velg «Legg til på startskjermen» / «Installer app».",
            "Tips: Bruk gjerne sikker tilkobling (https://) dersom du også vil bruke mikrofon-romkalibrering og offline-lydbøker."
          ],
          steps_en: [
            "iPhone & iPad: Open Midio in Safari, tap the Share icon, and choose “Add to Home Screen”.",
            "Android: Open Midio in Chrome, tap the menu (⋮) in the top right, and choose “Add to Home screen” / “Install app”.",
            "Tip: Open Midio over https:// if you also want microphone room calibration and offline audiobooks."
          ],
          keywords: "pwa app iphone ipad android safari chrome hjem-skjerm fullskjerm installere"
        },
        {
          tag_nb: "5 Temaer",
          tag_en: "5 Themes",
          title_nb: "Velg mellom 5 visuelle temaer",
          title_en: "Choose Between 5 Visual Themes",
          summary_nb: "Bytt uttrykk når som helst uten at musikken stopper: Spatial Audio (mørkt glass), Nordic Minimal (skandinavisk ro), Vintage Hi-Fi Rack (børstet metall og VU-detaljer), Roon-stil (lyst magasinuttrykk) eller Bento Dashboard.",
          summary_en: "Switch visual style anytime without interrupting playback: Spatial Audio, Nordic Minimal, Vintage Hi-Fi Rack, Roon Editorial, or Bento Dashboard.",
          steps_nb: [
            "Åpne menyen (☰) øverst til høyre og trykk «Velg tema», eller gå til Innstillinger → Utseende & Startside.",
            "Temaet oppdateres umiddelbart på hele skjermen, inkludert spilleren og fullskjermsvisningen."
          ],
          steps_en: [
            "Open the menu (☰) at the top right and tap “Choose theme”, or go to Settings → Appearance & Home.",
            "The theme updates immediately across all screens and players."
          ],
          action: { type: "click", target: "open-theme-modal-btn", label_nb: "Velg tema nå", label_en: "Choose Theme" },
          keywords: "tema utseende farger mørk lys spatial nordic hifi roon bento design"
        },
        {
          tag_nb: "Per skjerm",
          tag_en: "Per Screen",
          title_nb: "Tilpass startsiden og bunnmenyen",
          title_en: "Customize the Home Screen & Bottom Dock",
          summary_nb: "Hver skjerm husker sitt eget oppsett! Telefonen din kan være enkel med bare favorittkanaler, mens kjøkken-iPaden viser klokke, vær, kalender og Intercom.",
          summary_en: "Each screen remembers its own layout! Your phone can stay minimal with favorite stations while a kitchen tablet shows clock, weather, calendar, and Intercom.",
          steps_nb: [
            "Trykk «Tilpass Hjem» på startsiden (eller åpne menyen ☰ → «Tilpass Hjem & Bunnmeny»).",
            "Velg et ferdig hurtigoppsett (Rolig standard, Minimal radio, Kjøkken & Familie eller Hi-Fi-entusiast) – eller slå enkeltkort av/på, endre rekkefølge (↑/↓) og velg Hel eller Halv bredde.",
            "Huk av/på hvilke faner som skal vises i bunnmenyen. Når «Skjul frakoblede fysiske kilder» står på, gjemmes CD, DVD, platespiller, DAB+ og NAS automatisk til du faktisk kobler dem til.",
            "Som Admin kan du også trykke «Lagre som husstandsstandard» slik at nye enheter i huset får samme oppsett."
          ],
          steps_en: [
            "Tap “Customize Home” on the home page (or menu ☰ → “Customize Home & Dock”).",
            "Pick a quick preset or toggle individual modules on/off, reorder them (↑/↓), and choose Full or Half width.",
            "Select which tabs appear in the bottom dock. With auto-hide enabled, disconnected CD, DVD, turntable, DAB+, and NAS sources stay hidden until plugged in.",
            "Admins can tap “Save as household default” for new devices."
          ],
          action: { type: "click", target: "quick-open-customize-btn", label_nb: "Tilpass Hjem & Bunnmeny", label_en: "Customize Home & Dock" },
          keywords: "startside hjem modul dock bunnmeny kort bredde skjul oppsett layout"
        },
        {
          tag_nb: "Snarvei",
          tag_en: "Shortcut",
          title_nb: "Hurtigsøk (⌘K), Låthistorikk og Språk (NO | EN)",
          title_en: "Quick Search (⌘K), Track History & Language (NO | EN)",
          summary_nb: "Finn det du leter etter på sekunder, sjekk hva som nettopp ble spilt på radioen, eller bytt språk mellom norsk og engelsk.",
          summary_en: "Find anything in seconds, see what song just played on the radio, or switch between Norwegian and English.",
          steps_nb: [
            "Hurtigsøk: Trykk på forstørrelsesglasset øverst til høyre (eller Ctrl+K / ⌘K på tastatur) for å søke samtidig i radiokanaler, podkaster, CD-spor, musikk og historikk.",
            "Låthistorikk: Åpne menyen (☰) → «Låthistorikk» for å se sanger som har blitt spilt på radio, vinyl eller strømming.",
            "Språk: Bytt mellom NO og EN øverst i menyen (☰) – alt skifter språk øyeblikkelig uten å avbryte lyden."
          ],
          steps_en: [
            "Quick Search: Tap the search icon in the top bar (or press Ctrl+K / ⌘K) to search across stations, podcasts, CD tracks, music, and history.",
            "Track History: Open the menu (☰) → “Track History” to view recently played songs.",
            "Language: Toggle NO or EN at the top of the menu (☰) without interrupting playback."
          ],
          action: { type: "click", target: "open-global-search-btn", label_nb: "Åpne Hurtigsøk", label_en: "Open Quick Search" },
          keywords: "søk hurtigsøk historikk låthistorikk språk norsk engelsk tastatur snarvei"
        }
      ]
    },
    {
      id: "radio",
      badge: "02",
      title_nb: "Radio, NRK & DAB+/FM",
      title_en: "Radio, NRK & Offline DAB+/FM",
      intro_nb: "Direkteradio med sanntids låtnavn og albumcover, NRK «Start fra begynnelsen» og luftbåren DAB+/FM uten internett.",
      intro_en: "Live radio with real-time song metadata and cover art, NRK “Start from Beginning”, and over-the-air DAB+/FM without internet.",
      items: [
        {
          tag_nb: "Favoritter",
          tag_en: "Favorites",
          title_nb: "Husets favoritter på forsiden",
          title_en: "House Favorites on the Home Screen",
          summary_nb: "Fest kanalene dere hører mest på øverst på startsiden, i Radio-fanen, på veggpanelet og på TV-ens kanalstripe.",
          summary_en: "Pin your household's most-played stations to the top of Home, Radio, the Wall Panel, and the TV channel strip.",
          steps_nb: [
            "Gå til Radio-fanen og trykk på stjernen (☆) ved en kanal for å legge den til i Husets favoritter (★).",
            "Trykk på stjernen (★) igjen hvis du vil fjerne den fra favorittene – selve kanalen beholdes trygt i kanallisten."
          ],
          steps_en: [
            "Go to the Radio tab and tap the star (☆) on any station to pin it to House Favorites (★).",
            "Tap the filled star (★) again to unpin it while keeping the station in your catalog."
          ],
          action: { type: "view", target: "radio", label_nb: "Gå til Radio", label_en: "Go to Radio" },
          keywords: "favoritter stjerne kanaler radio forside feste"
        },
        {
          tag_nb: "NRK",
          tag_en: "NRK",
          title_nb: "NRK direkteprogram & «⟲ Fra start»",
          title_en: "NRK Live Program Guide & “⟲ From Start”",
          summary_nb: "Se på kanalkortet hvilket program som går på NRK akkurat nå og hvor mye som gjenstår – eller start sendingen helt fra begynnelsen selv om du slo på midt i programmet.",
          summary_en: "See what program is airing right now on NRK stations with a live progress bar – or restart the current broadcast from the very first second.",
          steps_nb: [
            "På NRK-kortene i Radio-fanen og på forsiden vises programtittel, klokkeslett og fremdriftslinje automatisk.",
            "Trykk på knappen «⟲ Fra start» på kortet (eller inne i fullskjermsspilleren) for å spole tilbake til starten av det pågående NRK-programmet."
          ],
          steps_en: [
            "NRK station cards automatically display the current show, schedule time, and live progress bar.",
            "Tap “⟲ From start” on the card (or inside the fullscreen player) to play the ongoing broadcast from the beginning."
          ],
          action: { type: "view", target: "radio", label_nb: "Se NRK-kanaler", label_en: "Browse NRK Stations" },
          keywords: "nrk p1 p2 p3 alltid nyheter fra start begynnelsen programoversikt spole"
        },
        {
          tag_nb: "25+ Land",
          tag_en: "25+ Countries",
          title_nb: "Landspakker, 30 000+ globale kanaler & egne lenker",
          title_en: "Country Packs, 30,000+ Global Stations & Custom URLs",
          summary_nb: "Importer kanaler fra hele verden med ett klikk, bytt landpakke eller legg inn egne strømme-adresser.",
          summary_en: "Import stations from anywhere in the world in one tap, switch country packs, or add custom stream URLs.",
          steps_nb: [
            "Åpne Innstillinger → Radio & Podkast.",
            "Søk etter navn, by eller sjanger (f.eks. BBC, Jazz, Rock, Stockholm) under «Importer kanaler fra hele verden» og trykk Legg til – logoen lagres lokalt på boksen.",
            "Under «Land & Radioregion» kan du bytte standardpakke til et annet land uten at dine egne kanaler, alarmer eller favoritter slettes."
          ],
          steps_en: [
            "Open Settings → Radio & Podcasts.",
            "Search by name, city, or genre under “Import stations worldwide” and tap Add – station logos are cached locally.",
            "Under “Country & Radio Region” you can switch the default country pack while keeping your pinned favorites and alarms."
          ],
          action: { type: "admin", tab: "tab-stations", label_nb: "Åpne Kanalinnstillinger", label_en: "Open Station Settings" },
          keywords: "land kanalsøk radiobrowser bbc utland strømme-url legge til kanal"
        },
        {
          tag_nb: "Hytte & Beredskap",
          tag_en: "Cabin & Offline",
          title_nb: "DAB+ og FM uten internett (USB-antenne)",
          title_en: "Over-the-Air DAB+ & FM Without Internet (USB Antenna)",
          summary_nb: "Med en rimelig RTL-SDR USB-antennepinne tar Midio inn vanlige luftbårne DAB+- og FM-sendinger helt uten internett – perfekt på hytta eller som automatisk nød-radio ved strøm-/fiberbrudd.",
          summary_en: "With an inexpensive RTL-SDR USB antenna stick, Midio receives live over-the-air DAB+ and FM broadcasts with zero internet – ideal for off-grid cabins or automatic outage fallback.",
          steps_nb: [
            "Plugg USB-antennen i Raspberry Pi-en – DAB+/FM-seksjonen dukker opp automatisk.",
            "Under Innstillinger → Utstyr, CD & TV kan du søke inn lokale DAB+-blokker, lagre FM-frekvenser og aktivere automatisk nød-overgang dersom internett faller ut."
          ],
          steps_en: [
            "Plug the USB antenna into the Raspberry Pi – DAB+/FM controls appear automatically.",
            "Under Settings → Devices, CD & TV you can scan local DAB+ ensembles, store FM frequencies, and enable automatic offline fallback."
          ],
          action: { type: "admin", tab: "tab-devices", label_nb: "Åpne DAB+/FM-utstyr", label_en: "Open DAB+/FM Settings" },
          keywords: "dab dab+ fm antenne usb rtlsdr offline beredskap hytte uten internett nødradio"
        }
      ]
    },
    {
      id: "podcasts",
      badge: "03",
      title_nb: "Podkast",
      title_en: "Podcasts",
      intro_nb: "Lytt til serier og episoder fra NRK og Apple Podcasts uten å tappe telefonbatteriet.",
      intro_en: "Stream series and episodes from NRK and Apple Podcasts directly on Midio without draining your phone battery.",
      items: [
        {
          tag_nb: "NRK + Apple",
          tag_en: "NRK + Apple",
          title_nb: "Søk i NRK Radio/Podkast og Apple Podcasts",
          title_en: "Search NRK Radio/Podcasts & Apple Podcasts",
          summary_nb: "Finn både norske NRK-programmer og internasjonale podkaster i ett og samme søkefelt.",
          summary_en: "Discover both NRK series/episodes and global Apple Podcasts from a single search bar.",
          steps_nb: [
            "Åpne Podkast-fanen og bruk kildefilteret (Alle kilder • NRK Radio & Podkast • Apple Podcasts) eller bla i «Populære fra NRK».",
            "Trykk «▶ Spill nå» på en enkelt-episode for å lytte med en gang, eller trykk «+ Følg» på en serie for å legge den fast under «Dine podkaster».",
            "Du kan også lime inn en delingslenke direkte fra radio.nrk.no, Apple Podkaster eller en vanlig RSS-lenke."
          ],
          steps_en: [
            "Open the Podcasts tab, filter by source (All • NRK • Apple Podcasts), or browse popular shows.",
            "Tap “▶ Play now” on any single episode for instant playback, or “+ Follow” to save a series to “Your Podcasts”.",
            "You can also paste share links directly from radio.nrk.no, Apple Podcasts, or any RSS feed URL."
          ],
          action: { type: "view", target: "podcasts", label_nb: "Åpne Podkast", label_en: "Open Podcasts" },
          keywords: "podkast podcast nrk apple rss følge abonnere episoder"
        },
        {
          tag_nb: "Synkronisert",
          tag_en: "Synced",
          title_nb: "Fortsett der du slapp & spoling",
          title_en: "Continue Listening & Scrubbing",
          summary_nb: "Midio lagrer automatisk hvor langt ut i episoden du har kommet, slik at du kan fortsette senere eller i et annet rom.",
          summary_en: "Midio automatically remembers your playback position so you can resume later or in another room.",
          steps_nb: [
            "Påbegynte episoder legger seg øverst under «Fortsett der du slapp» både på Hjem-siden og i Podkast-fanen.",
            "Bruk «← 15 sek» og «30 sek →» eller dra direkte i tidslinjen inne i fullskjermsspilleren."
          ],
          steps_en: [
            "In-progress episodes appear under “Continue Listening” on both Home and the Podcasts tab.",
            "Use “← 15s” and “30s →” or drag the timeline slider in the fullscreen player."
          ],
          keywords: "fortsett podkast spoling 15 sek 30 sek tidslinje fremdrift"
        }
      ]
    },
    {
      id: "audiobooks",
      badge: "04",
      title_nb: "Lydbøker & Offline-reise",
      title_en: "Audiobooks & Offline Travel",
      intro_nb: "Kapitteldelte lydbøker med egne familieprofiler, offline-nedlasting til mobil og innlesing fra fysiske CD-er.",
      intro_en: "Chaptered audiobooks with personal family profiles, offline phone downloads, and multi-disc CD importing.",
      items: [
        {
          tag_nb: "Familieprofiler",
          tag_en: "Family Profiles",
          title_nb: "Egne lytteprofiler, kapitler & hastighet",
          title_en: "Personal Profiles, Chapters & Playback Speed",
          summary_nb: "Flere i familien kan høre på samme lydbok uten å ødelegge bokmerket for hverandre.",
          summary_en: "Multiple family members can listen to the same audiobook without overwriting each other's progress.",
          steps_nb: [
            "Åpne Lydbok-fanen og velg eller opprett din egen lytteprofil øverst (f.eks. Felles, Mor, Far, Barn).",
            "Trykk på en bok for å se kapitteloversikt, justere lesehastighet (0.75x – 2.0x) og legge til egne bokmerker.",
            "Smart tilbakespoling: Har boken stått på pause en stund, spoler Midio automatisk noen få sekunder tilbake når du starter igjen.",
            "Innsovningstimer: Under «Lyd & Timer» kan du velge at avspillingen stopper automatisk når det nåværende kapittelet er ferdig."
          ],
          steps_en: [
            "Open the Audiobooks tab and select or create your listener profile at the top.",
            "Tap any book for chapters, playback speed (0.75x – 2.0x), and bookmarks.",
            "Smart Auto-Rewind gently steps back a few seconds after a long pause so you never lose the thread.",
            "Sleep Timer includes an “End of current chapter” option under Sound & Timer."
          ],
          action: { type: "view", target: "audiobooks", label_nb: "Åpne Lydbøker", label_en: "Open Audiobooks" },
          keywords: "lydbok lydbøker m4b profil familie kapitler hastighet bokmerke kapitteltimer"
        },
        {
          tag_nb: "✈️ På farten",
          tag_en: "✈️ On the Go",
          title_nb: "Last ned lydbøker for offline-bruk på fly og hytte",
          title_en: "Download Audiobooks for Offline Flights & Trips",
          summary_nb: "Ta med deg lydboken på reise uten mobildekning eller Wi-Fi – fremdriften synkroniseres automatisk når du kommer hjem.",
          summary_en: "Take your audiobook on flights or mountain trips with zero signal – progress syncs automatically when you return to Wi-Fi.",
          steps_nb: [
            "Åpne Midio på mobilen/nettbrettet (gjerne lagt til på Hjem-skjermen over https://), åpne ønsket lydbok og trykk «Last ned for offline-bruk».",
            "Når du ikke har kontakt med hjemmenettet, går Midio automatisk over i «✈️ På farten – Offline-modus» og spiller dine nedlastede bøker direkte fra telefonen.",
            "Så snart telefonen kobler seg på Wi-Fi hjemme igjen, oppdateres bokmerker og lytteposisjon automatisk (nyeste tidsstempel vinner)."
          ],
          steps_en: [
            "Open Midio on your phone/tablet over https://, select an audiobook, and tap “Download for offline use”.",
            "Away from home Wi-Fi, Midio automatically enters “✈️ On the Go – Offline Mode” and plays your downloaded books locally.",
            "When you reconnect to home Wi-Fi, your latest listening position and bookmarks sync back automatically."
          ],
          action: { type: "view", target: "audiobooks", label_nb: "Velg bok å laste ned", label_en: "Choose Book to Download" },
          keywords: "offline reise flymodus fly nedlasting lydbok mobil uten dekning synkronisering"
        },
        {
          tag_nb: "CD → Lydbok",
          tag_en: "CD → Audiobook",
          title_nb: "Les inn fysiske lydbok-CD-er (én eller flere plater)",
          title_en: "Import Multi-Disc Audiobook CDs",
          summary_nb: "Har du en lydbokboks med 4–12 CD-plater? Midio leser inn én og én plate og syr dem sammen til én enkel, kapitteldelt lydbok.",
          summary_en: "Own a physical audiobook box set on multiple CDs? Midio imports each disc in order and merges them into one seamless chaptered audiobook.",
          steps_nb: [
            "Sett første CD i et tilkoblet USB CD-drev og åpne Lydbok-fanen (eller Innstillinger → Utstyr, CD & TV).",
            "Fyll inn tittel/forfatter, start innlesingen, sett inn neste plate når Midio ber om det, og trykk Fullfør når siste plate er lest inn."
          ],
          steps_en: [
            "Insert Disc 1 into a USB CD drive and open the Audiobooks tab.",
            "Enter title/author, start importing each disc in turn, and tap Finalize after the last disc to build a single chaptered .m4b book."
          ],
          keywords: "lydbok cd rippe flere plater m4b usb cd-drev"
        }
      ]
    },
    {
      id: "multiroom",
      badge: "05",
      title_nb: "Høyttalere, Multi-rom & Intercom",
      title_en: "Speakers, Multi-Room & Intercom",
      intro_nb: "Spill synkront på tvers av AirPlay 2, Bluetooth, TV, forsterker og flere Midio-bokser i huset.",
      intro_en: "Play in sync across AirPlay 2 rooms, Bluetooth speakers, TV, amplifier, and multiple Midio boxes.",
      items: [
        {
          tag_nb: "Multi-rom",
          tag_en: "Multi-Room",
          title_nb: "Velg høyttalere, rom-scener & lytt på egen mobil",
          title_en: "Select Speakers, Room Scenes & Listen on Your Phone",
          summary_nb: "Kombiner ulike typer høyttalere fritt uten å låses til ett merke – og juster volumet både samlet og per enkeltrom.",
          summary_en: "Freely combine different speaker brands and types – with individual per-speaker volume memory plus master volume.",
          steps_nb: [
            "Trykk på «Høyttalere»-knappen øverst eller nederst i spilleren.",
            "Huk av for hvilke rom som skal spille (lokal utgang, HDMI TV, AirPlay 2-høyttalere og parede Bluetooth-høyttalere). Hver høyttaler husker sitt eget volumnivå.",
            "Vil du lagre kombinasjonen som en hurtigknapp, trykker du «+ Lagre aktive rom» under Rom-scener.",
            "Vil du høre sendingen rett på telefonen eller PC-en du holder i hånden, velger du «Kun her» eller «Begge» øverst i Høyttalere-menyen."
          ],
          steps_en: [
            "Tap the “Speakers” button in the top bar or bottom player.",
            "Toggle any combination of local output, HDMI TV, AirPlay 2 rooms, and paired Bluetooth speakers. Each speaker remembers its own volume.",
            "Tap “+ Save active rooms” under Room Scenes to save your favorite room combinations.",
            "Choose “Here only” or “Both” under “This phone / PC” to listen directly through your phone or headphones."
          ],
          action: { type: "click", target: "toggle-speakers-popover-btn", label_nb: "Åpne Høyttalere", label_en: "Open Speakers" },
          keywords: "høyttalere multirom airplay homepod sonos bluetooth rom-scener volum mobil kun her"
        },
        {
          tag_nb: "Mikrofon-synk",
          tag_en: "Mic Sync",
          title_nb: "Automatisk synkronisering mellom rom (Auto-Sync)",
          title_en: "Automatic Microphone Speaker Sync (Auto-Sync)",
          summary_nb: "Opplever du et lite ekko når både TV/forsterker, Bluetooth og AirPlay spiller i tilstøtende rom? Auto-Sync måler og nullstiller avviket automatisk.",
          summary_en: "Hear a slight echo between local/TV speakers, Bluetooth, and AirPlay rooms? Auto-Sync measures and aligns timing in milliseconds.",
          steps_nb: [
            "Åpne «Høyttalere»-menyen, ekspander «Oppsett, Bluetooth-søk & høyttalersynk» nederst og velg «Automatisk mikrofonsynk» (krever https://).",
            "Hold telefonen midt mellom rommene i noen sekunder mens Midio spiller korte testtoner og finjusterer forsinkelsen automatisk."
          ],
          steps_en: [
            "Open “Speakers”, expand “Setup, Bluetooth scan & speaker sync”, and tap “Automatic mic sync” (requires https://).",
            "Hold your phone between the speakers for a few seconds while Midio plays short test tones and aligns the delay."
          ],
          action: { type: "click", target: "toggle-speakers-popover-btn", label_nb: "Åpne Høyttalersynk", label_en: "Open Speaker Sync" },
          keywords: "synkronisering ekko forsinkelse ms auto-sync mikrofon bluetooth airplay tv"
        },
        {
          tag_nb: "Flere bokser",
          tag_en: "Multi-Box Fleet",
          title_nb: "Flere Midio-bokser i huset, «Del i flåte» & «Følg meg»",
          title_en: "Multiple Midio Boxes, “Share in Fleet” & “Follow Me”",
          summary_nb: "Har du en Midio i stua og en på kjøkkenet, soverommet eller hytta? Koble dem sammen for felles lyd, delte NAS-biblioteker og automatisk rombytte.",
          summary_en: "Have Midio boxes in multiple rooms? Link them together for synchronized whole-home audio, shared NAS libraries, and automatic room handoff.",
          steps_nb: [
            "Trykk på flåteknappen ved siden av Midio-logoen øverst til venstre og trykk «Skann LAN» for å finne andre Midio-bokser automatisk – eller skriv inn «navn.local / IP» og Admin-PIN nederst i menyen (fungerer også over VLAN og WireGuard).",
            "Når to bokser pares, synkroniseres aktive «Del i flåte»-innstillinger (som film-, lydbok- og musikk-NAS eller USB over Ethernet) automatisk begge veier slik at bibliotekene dukker opp uten dobbelt oppsett.",
            "Trykk «🔗 Grupper alle bokser» for 100 % taktfast lyd i hele huset med felles gruppevolum, eller «Flytt hit» for å ta med avspillingen til et annet rom.",
            "Følg meg i huset: Trykk «Skann nærhet» (viser aktivt Bluetooth-søk i ca. 5 sek) og velg klokken, telefonen eller brikken din – så flytter lyden seg automatisk til rommet du går inn i."
          ],
          steps_en: [
            "Tap the fleet pill next to the Midio logo at the top left and tap “Scan LAN” to discover other Midio boxes – or enter “name.local / IP” and Admin PIN directly (also works across VLANs and WireGuard).",
            "Pairing automatically syncs active “Share in fleet” configurations (Movie, Audiobook, and Music NAS shares plus USB over Ethernet devices) in both directions so libraries appear immediately.",
            "Tap “🔗 Group all boxes” for sample-synced whole-home audio with shared volume, or “Move here” to transfer playback.",
            "Follow Me: Tap “Scan nearby” (runs a live ~5s Bluetooth proximity scan) and pick your watch, phone, or tag so audio follows you from room to room."
          ],
          action: { type: "click", target: "fleet-switcher-btn", label_nb: "Åpne Flåte-meny", label_en: "Open Fleet Menu" },
          keywords: "flåte flere bokser synk grupper følg meg bluetooth nærhet skann lan del i flåte paring"
        },
        {
          tag_nb: "Familie",
          tag_en: "Family",
          title_nb: "Hus-Intercom («Middagen er klar!»)",
          title_en: "Home Intercom (“Dinner is ready!”)",
          summary_nb: "Send en beskjed til høyttalerne i stua, på barnerommet eller i hele huset uten å rope i trappa.",
          summary_en: "Broadcast an announcement to speakers in the living room or across the whole house.",
          steps_nb: [
            "Åpne menyen (☰) øverst til høyre → «Kunngjøring» (eller bruk Intercom-kortet på startsiden / veggpanelet).",
            "Velg en hurtigmelding, skriv inn valgfri tekst som leses opp med naturlig norsk stemme, eller hold inne mikrofonknappen for å snakke selv.",
            "Musikken som spiller dempes mykt under beskjeden og skrur seg automatisk opp igjen etterpå."
          ],
          steps_en: [
            "Open the menu (☰) → “Announcement” (or use the Quick Intercom card on Home / Wall Panel).",
            "Pick a preset, type a custom message to be spoken aloud locally, or record your own voice.",
            "Active music gently ducks during the announcement and resumes automatically afterward."
          ],
          action: { type: "click", target: "open-intercom-modal-btn", label_nb: "Åpne Kunngjøring", label_en: "Open Intercom" },
          keywords: "intercom kunngjøring tale beskjed middag stemme høyttaler"
        }
      ]
    },
    {
      id: "sound_eq",
      badge: "06",
      title_nb: "Lydkvalitet, EQ & Subwoofer",
      title_en: "Sound Quality, EQ & Subwoofer",
      intro_nb: "Skreddersy klangen til hvert enkelt rom med romkalibrering, 10-bånds Studio-EQ, Kvelds-Loudness og aktiv subwoofer.",
      intro_en: "Shape the sound for every room with acoustic room calibration, 10-band Studio EQ, Evening Loudness, and 2.1 subwoofer crossover.",
      items: [
        {
          tag_nb: "12 sekunder",
          tag_en: "12 Seconds",
          title_nb: "Akustisk romkalibrering (Midio TrueRoom)",
          title_en: "12-Second Acoustic Room Calibration (Midio TrueRoom)",
          summary_nb: "Alle stuer farger lyden med stående bassbølger og refleksjoner. TrueRoom måler rommet fra godstolen din og rydder opp klangen automatisk.",
          summary_en: "Every room colors sound with standing bass waves and reflections. TrueRoom measures from your listening chair and balances the response automatically.",
          steps_nb: [
            "Åpne Midio over https:// på mobilen, trykk på «Lyd & Timer» og velg «Studio-EQ, Romkorreksjon & 2.1 Delefilter».",
            "Velg hvilken utgang/høyttaler som skal måles, trykk «Kalibrer rommet (12 sek)» og hold telefonen i hodehøyde der du pleier å sitte.",
            "Midio lagrer korreksjonen separat for akkurat den lydutgangen!"
          ],
          steps_en: [
            "Open Midio over https:// on your phone, tap “Sound & Timer”, and open “Studio EQ, Room Correction & 2.1 Crossover”.",
            "Select the output to calibrate, tap “Calibrate room (12 sec)”, and hold your phone at ear height in your listening spot.",
            "Midio saves the resulting curve individually for that output."
          ],
          action: { type: "click", target: "toggle-sound-popover-btn", label_nb: "Åpne Lyd & EQ", label_en: "Open Sound & EQ" },
          keywords: "trueroom romkorreksjon kalibrering akustikk mikrofon bass stue"
        },
        {
          tag_nb: "Per høyttaler",
          tag_en: "Per Output",
          title_nb: "10-bånds Studio-EQ, Kvelds-Loudness & 2.1 Subwoofer",
          title_en: "10-Band Studio EQ, Evening Loudness & 2.1 Subwoofer",
          summary_nb: "Finjuster 10 frekvensspaker, bruk ferdige lydprofiler og koble til egen aktiv subwoofer med ekte delefilter.",
          summary_en: "Fine-tune 10 frequency faders, pick sound presets, and drive an active subwoofer with a dedicated crossover.",
          steps_nb: [
            "Hver fysiske utgang (HDMI, DAC, minijack) og hver Bluetooth-høyttaler husker sin egen EQ-kurve automatisk når du bytter.",
            "Slå på «Automatisk Kvelds-Loudness» for å bevare fyldig bass og klarhet når du spiller lavt om kvelden (flater automatisk ut når du skrur opp).",
            "Har du aktiv subwoofer på en egen utgang (f.eks. 3,5 mm AUX eller ekstra USB-lydkort), aktiverer du 2.1 Subwoofer-delefilter (40–120 Hz) med fasevender (0°/180°)."
          ],
          steps_en: [
            "Every physical output and paired Bluetooth speaker automatically remembers its own 10-band EQ curve.",
            "Enable “Automatic Evening Loudness” to keep rich bass and clarity at low nighttime volumes.",
            "Connect an active subwoofer to a secondary output (such as 3.5 mm AUX or USB DAC) and enable the 2.1 crossover (40–120 Hz) with 0°/180° phase switch."
          ],
          action: { type: "click", target: "toggle-sound-popover-btn", label_nb: "Åpne Studio-EQ", label_en: "Open Studio EQ" },
          keywords: "eq equalizer bass diskant loudness subwoofer 2.1 delefilter fase"
        },
        {
          tag_nb: "Visuelt",
          tag_en: "Visuals",
          title_nb: "VU-metere, Frekvensspekter & Rullende Sangtekster",
          title_en: "Analog VU Meters, Spectrum Analyzer & Live Lyrics",
          summary_nb: "Gjør mobilskjermen eller stue-TV-en om til et levende Hi-Fi-display med analoge visere eller tidsstemplede sangtekster.",
          summary_en: "Turn your screen or living room TV into a warm Hi-Fi display with analog VU needles, spectrum bars, or synced lyrics.",
          steps_nb: [
            "Trykk på sangtittelen i spilleren for å åpne fullskjermsvisningen.",
            "Trykk én gang på albumcoveret (eller bruk visningsknappene) for å bytte mellom Cover, Analog VU, 24-bånds RTA, 3D Spektrum og Sangtekst.",
            "Under TV-fanen kan du også velge hvilken av disse visningene som skal brukes på TV-en når musikk spiller."
          ],
          steps_en: [
            "Tap the current track bar to open the fullscreen Now Playing view.",
            "Tap the album cover (or mode pills) to switch between Cover, Analog VU, 24-Band RTA, 3D Spectrum, and Live Lyrics.",
            "Under the TV tab you can also set the default visualization shown on your HDMI TV."
          ],
          keywords: "vu meter spekter rta 3d sangtekst lyrics fullskjerm visualisering"
        }
      ]
    },
    {
      id: "music_vinyl_cd",
      badge: "07",
      title_nb: "Musikk, Vinyl, CD & NAS",
      title_en: "Music, Vinyl, CD & NAS",
      intro_nb: "Spill fra Spotify, AirPlay, platespiller, CD-samling eller tusenvis av tapsfrie album på nettverksdisk.",
      intro_en: "Play from Spotify, AirPlay, your turntable, CDs, or thousands of lossless albums on network storage.",
      items: [
        {
          tag_nb: "Fra mobil",
          tag_en: "From Phone",
          title_nb: "AirPlay 2, Spotify Connect & Nabo-sikret Bluetooth",
          title_en: "AirPlay 2, Spotify Connect & Neighbor-Safe Bluetooth",
          summary_nb: "Bruk favorittappene dine på telefonen – Midio tar imot lyden og sender den videre til alle høyttalere du har valgt.",
          summary_en: "Stream straight from your favorite phone apps – Midio routes incoming audio across all selected rooms.",
          steps_nb: [
            "AirPlay 2 & Spotify Connect er alltid klare på lokalnettet: velg bare boksens navn i Apple Music, Spotify eller kontrollsenteret på iPhone/Mac.",
            "Bluetooth fra telefon: For at ukjente naboer aldri skal kunne koble seg på høyttalerne dine, er Bluetooth-paring skjult til vanlig. Åpne Innstillinger → Lyd & Bluetooth → «Start paring (2 min)» kun første gang du legger til en ny telefon."
          ],
          steps_en: [
            "AirPlay 2 & Spotify Connect are always ready on your Wi-Fi: simply choose Midio inside Spotify, Apple Music, or iOS/Mac Control Center.",
            "Bluetooth from phone: To prevent neighbors from connecting accidentally, Bluetooth pairing stays hidden until you tap “Start pairing (2 min)” under Settings → Audio & Bluetooth."
          ],
          action: { type: "admin", tab: "tab-hardware", label_nb: "Lyd & Bluetooth-paring", label_en: "Audio & Bluetooth Pairing" },
          keywords: "spotify connect airplay bluetooth paring telefon iphone android"
        },
        {
          tag_nb: "Vinyl & Kassett",
          tag_en: "Vinyl & Tape",
          title_nb: "Platespiller med automatisk start, Vinyl-ID & opptak",
          title_en: "Turntable Auto-Start, Vinyl-ID & LP/Cassette Recording",
          summary_nb: "Gi platespilleren trådløs lyd i hele huset, få automatisk LP-cover på TV-en og digitaliser plater eller kassetter.",
          summary_en: "Play your vinyl records wirelessly in every room, see automatic LP cover art on TV, and archive LPs or cassettes.",
          steps_nb: [
            "Koble en USB-platespiller (eller phono-forsterker via USB-lydkort) til Pi-en. Under Innstillinger → Utstyr, CD & TV kan du velge hvilken Rom-scene som skal vekkes automatisk så snart du legger stiften på platen.",
            "Vinyl-ID lytter på musikken i noen sekunder og finner automatisk albumcover, artist, låttittel og sangtekst.",
            "I Musikk-fanen kan du åpne Vinyl/Kassett-Studio for å ta opp hele LP-sider eller kassetter i tapsfri FLAC-kvalitet med automatisk sporoppdeling."
          ],
          steps_en: [
            "Connect a USB turntable or USB audio input. Under Settings → Devices, CD & TV you can pick a Room Scene that wakes automatically as soon as the needle drops.",
            "Vinyl-ID listens for a few seconds and fetches LP cover art, artist, track title, and lyrics.",
            "Open Vinyl/Cassette Studio in the Music tab to record full LP sides or tapes into lossless FLAC files with automatic track splitting."
          ],
          action: { type: "view", target: "library", label_nb: "Åpne Musikk & Kilder", label_en: "Open Music & Sources" },
          keywords: "vinyl platespiller lp kassett line-in usb vinyl-id opptak flac"
        },
        {
          tag_nb: "USB CD",
          tag_en: "USB CD",
          title_nb: "USB CD-spiller – spill direkte eller lagre til biblioteket",
          title_en: "USB CD Player – Play Directly or Rip to Library",
          summary_nb: "Koble til et rimelig USB CD/DVD-drev og få en fullverdig Hi-Fi CD-spiller med albumcover og automatisk innlesing.",
          summary_en: "Plug in an affordable USB CD/DVD drive for a full Hi-Fi CD player with cover art and lossless archiving.",
          steps_nb: [
            "Sett inn en musikk-CD: Midio slår automatisk opp albumtittel, sporliste og forsidebilde.",
            "Spill platen direkte til valgte rom (støtter også sporvalg med TV-fjernkontrollen), eller trykk «Ripp til FLAC» for å lagre hele albumet på lokal disk eller nettverksdisk (NAS)."
          ],
          steps_en: [
            "Insert an audio CD: Midio automatically looks up the album title, tracklist, and cover art.",
            "Play the disc directly across any rooms, or tap “Rip to FLAC” to save the album to local storage or your NAS."
          ],
          action: { type: "view", target: "library", label_nb: "Åpne CD & Musikk", label_en: "Open CD & Music" },
          keywords: "cd spiller usb drev rippe flac album musikk"
        },
        {
          tag_nb: "SMB / NAS",
          tag_en: "SMB / NAS",
          title_nb: "Nettverkslagring (SMB/NFS) & Navidrome / Jellyfin",
          title_en: "Network Shares (SMB/NFS) & Navidrome / Jellyfin",
          summary_nb: "Spill hele musikksamlingen fra NAS eller hjemmeserver uten å flytte filene.",
          summary_en: "Browse and play your entire music archive straight from your NAS or home server.",
          steps_nb: [
            "Åpne Innstillinger → Lagring (SMB & NAS).",
            "Her kan du koble til delte nettverksmapper (SMB eller NFS, med eller uten brukernavn/passord) separat for Musikk, Lydbøker og Filmer & Serier.",
            "Huker du av «Del i flåte», monteres NAS-mappen automatisk på alle sammenkoblede Midio-bokser i huset slik at film-, lydbok- og musikkbibliotekene dukker opp overalt uten dobbelt arbeid.",
            "Har du Navidrome, Subsonic, Jellyfin eller Lyrion Music Server (Squeezelite), aktiverer du disse på samme side."
          ],
          steps_en: [
            "Open Settings → Storage (SMB & NAS).",
            "Mount shared network folders (SMB or NFS, guest or password-protected) separately for Music, Audiobooks, and Movies & Series.",
            "Check “Share in fleet” to automatically mount the NAS across all paired Midio boxes so your Movie, Audiobook, and Music libraries appear everywhere.",
            "You can also connect directly to Navidrome, Subsonic, Jellyfin, or Lyrion Music Server (Squeezelite)."
          ],
          action: { type: "admin", tab: "tab-storage", label_nb: "Åpne Lagring & NAS", label_en: "Open Storage & NAS" },
          keywords: "nas smb nfs delt mappe server navidrome subsonic jellyfin squeezelite flac"
        }
      ]
    },
    {
      id: "movies_dvd",
      badge: "08",
      title_nb: "Film, Serier & DVD-kino",
      title_en: "Movies, Series & DVD Cinema",
      intro_nb: "Se filmer, TV-serier og fysiske DVD-plater på stue-TV-en eller direkte på mobilen og nettbrettet.",
      intro_en: "Watch movies, TV series, and physical DVDs on your HDMI TV or stream directly to your phone and tablet.",
      items: [
        {
          tag_nb: "TV & Mobil",
          tag_en: "TV & Mobile",
          title_nb: "Filmbibliotek med visning på TV og i nettleser",
          title_en: "Movie & Series Library on TV and in Browser",
          summary_nb: "Spill de vanligste videoformatene (.mkv, .mp4, .avi, .mpg m.fl.) både på HDMI-TV og trådløst på telefon/iPad med undertekster.",
          summary_en: "Play common video formats (.mkv, .mp4, .avi, .mpg, etc.) both on your HDMI TV and directly in your mobile/desktop browser with subtitles.",
          steps_nb: [
            "Åpne TV-fanen → «🎬 Filmer & DVD». Her vises filmer og serier (sortert på sesonger og episoder) fra lokal lagring og tilkoblet film-NAS.",
            "Trykk på en film for å velge «Spill på TV» eller strøm filmen direkte på telefonen/nettbrettet med undertekster.",
            "Fullskjerms Kino-HUD på TV: Trykk OK eller piltastene på TV-fjernkontrollen mens filmen spiller for å hente frem kontrollinjen med tidslinje, spoling (-30s/+30s), volum, lydspor, undertekst, kapittelvalg og «Action / Nattkino»-lydmodus. Tilbake-tasten lukker først kontrollinjen trygt uten å stoppe filmen.",
            "Hver familieprofil husker automatisk hvor langt ut i filmen eller episoden du kom."
          ],
          steps_en: [
            "Open the TV tab → “🎬 Movies & DVD” to browse movies and series from local storage and your mounted movie NAS.",
            "Tap any title to play fullscreen on your HDMI TV or stream directly in your mobile/tablet browser with subtitles.",
            "Fullscreen Cinema HUD on TV: Press OK or arrow keys on your TV remote during playback to open the on-screen HUD for timeline/seek (-30s/+30s), volume, audio track, subtitles, chapters, and “Action / Night Cinema” sound mode. Pressing Back safely dismisses the HUD without stopping playback.",
            "Each family profile remembers its own resume position."
          ],
          action: { type: "view", target: "tv", label_nb: "Åpne Filmer & DVD", label_en: "Open Movies & DVD" },
          keywords: "film filmer serier mkv mp4 undertekster tv mobil ipad kino"
        },
        {
          tag_nb: "DVD & Kinolys",
          tag_en: "DVD & Lights",
          title_nb: "Fysisk USB DVD-spiller, DVD-lagring & Kinobelysning",
          title_en: "USB DVD Player, DVD Archiving & Cinema Lights",
          summary_nb: "Bruk samme USB-drev som DVD-spiller, kopier DVD-samlingen til filmbiblioteket og la stuebelysningen skape kinostemning automatisk.",
          summary_en: "Play physical DVDs, archive discs to your movie library, and let smart lights dim automatically when the movie begins.",
          steps_nb: [
            "Sett inn en DVD i USB-drevet – platen dukker opp automatisk på Hjem-siden og under TV → Filmer & DVD.",
            "Spill DVD-en direkte på TV-en eller i nettleseren, eller velg «Lagre / Ripp DVD til MKV» for å legge filmen med kapitler inn i filmbiblioteket.",
            "Kinolys: Har du koblet til smarthjem-lys, kan Midio dempe lyset mykt når filmen starter og løfte det litt når du trykker pause."
          ],
          steps_en: [
            "Insert a DVD into the USB drive – the disc appears automatically on Home and under TV → Movies & DVD.",
            "Play the DVD on your TV or browser, or archive it with chapters into your movie library (.mkv).",
            "Cinema Lights: Connected smart lights can automatically dim when playback starts and brighten softly on pause."
          ],
          action: { type: "view", target: "tv", label_nb: "Gå til TV & Kino", label_en: "Go to TV & Cinema" },
          keywords: "dvd plate rippe mkv kinolys belysning pause film"
        }
      ]
    },
    {
      id: "tv_cast_panel",
      badge: "09",
      title_nb: "TV, Fjernkontroll, Veggpanel & Møterom",
      title_en: "TV, Remote, Wall Panel & Meeting Room",
      intro_nb: "Bruk TV-fjernkontrollen, vis Yr-vær og familiebilder på TV-en, del skjerm trådløst og sett opp veggpanel eller fest-jukebox.",
      intro_en: "Use your TV remote, show weather and photos on standby, share screens wirelessly, and run a wall panel or party jukebox.",
      items: [
        {
          tag_nb: "TV-fjernkontroll",
          tag_en: "TV Remote",
          title_nb: "To valg på TV-en: Klassisk Hvileskjerm eller Full Interaktiv Web-app",
          title_en: "Two TV Display Modes: Classic Standby or Full Interactive Web App",
          summary_nb: "Velg mellom rolig hvileskjerm med kanalstripe eller å få hele Midio-webappen direkte på TV-en styrt 100 % fra sofaen med fjernkontrollen.",
          summary_en: "Choose between a calm ambient standby screen or running the full Midio web app on your TV controlled entirely with your remote.",
          steps_nb: [
            "Åpne TV → «🖥 TV-hvileskjerm» for å velge visningsmodus: 1) Klassisk Hvileskjerm & Nå Spilles (lavest strøm- og minnebruk, pil venstre/høyre åpner rask kanalstripe) eller 2) Full Interaktiv Web-app på TV.",
            "I Full Interaktiv Web-app på TV navigerer du overalt med piltastene + OK og Tilbake. Trykker du OK på et søkefelt eller PIN-felt, åpnes et eget norsk skjermtastatur på TV-en – og på volum/EQ-spaker låser OK piltastene til å justere verdien.",
            "Fargetastene på fjernkontrollen gir hurtigvalg: Rød = Spiller nå / VU-meter, Grønn = Høyttalere & Rom, Gul = Lyd, EQ & Stemning, Blå = Hurtigsøk. Starter du en film eller DVD, bytter TV-en automatisk til fullskjerms kino og tilbake til appen etterpå."
          ],
          steps_en: [
            "Open TV → “🖥 TV Standby Screen” to choose between 1) Classic Standby & Now Playing (lowest memory use with quick channel strip) or 2) Full Interactive Web App on TV.",
            "In Full Interactive Web App mode, navigate every tab, speaker drawer, EQ slider, and setting with arrow keys + OK and Back. Selecting any search or PIN box opens an on-screen keyboard right on the TV.",
            "Color button shortcuts: Red = Now Playing / VU meter, Green = Speakers & Rooms, Yellow = Sound, EQ & Mood, Blue = Quick Search. Playing a movie or DVD automatically switches to fullscreen cinema and returns afterward."
          ],
          action: { type: "view", target: "tv", label_nb: "Velg TV-visningsmodus", label_en: "Choose TV Display Mode" },
          keywords: "fjernkontroll tv hdmi cec piltaster kanaler interaktiv webapp kiosk skjermtastatur fargetaster"
        },
        {
          tag_nb: "Hvileskjerm",
          tag_en: "Standby Screen",
          title_nb: "Yr-vær, Kalender og Fotokarusell (USB MidioPhotos)",
          title_en: "Weather, Calendar & Photo Carousel (USB MidioPhotos)",
          summary_nb: "Når TV-en ikke viser video, kan den være en rolig informasjonsskjerm eller digital fotoramme i full HD.",
          summary_en: "When idle, your TV can act as a calm ambient display with weather, schedule status, and family photos.",
          steps_nb: [
            "Åpne TV-fanen → «🖥 TV-hvileskjerm» (som Admin).",
            "Yr-vær: Slå på værkortet og søk etter ethvert norsk stedsnavn, by, bygd eller fjell.",
            "Kalender: Lim inn en privat kalenderlenke (.ics) fra Google, Outlook, iCloud eller Nextcloud for å vise neste avtale eller LEDIG / OPPTATT NÅ.",
            "Fotokarusell: Last opp bilder rett fra mobilen, eller stikk inn en USB-minnepenn med en mappe som heter «MidioPhotos»."
          ],
          steps_en: [
            "Open the TV tab → “🖥 TV Standby Screen” (as Admin).",
            "Weather: Enable the Yr weather card and search for any Norwegian town, village, island, or international city.",
            "Calendar: Paste a private .ics calendar link to show upcoming events or room availability.",
            "Photo Carousel: Upload photos from your phone or plug in a USB flash drive containing a folder named “MidioPhotos”."
          ],
          action: { type: "view", target: "tv", label_nb: "Åpne TV-innstillinger", label_en: "Open TV Settings" },
          keywords: "yr vær kalender ics bilder foto fotoramme usb midiophotos hvileskjerm"
        },
        {
          tag_nb: "Skjermdeling",
          tag_en: "Screen Share",
          title_nb: "Trådløs skjermdeling (/cast, AirPlay TV, Win+K) & 5 GHz Gjeste-Wi-Fi",
          title_en: "Wireless Screen Sharing (/cast, AirPlay TV, Win+K) & Guest Wi-Fi",
          summary_nb: "Del skjerm fra alle typer datamaskiner og telefoner – både hjemme i stua og på møterom med roterende PIN-kode.",
          summary_en: "Mirror screens from any laptop or phone – at home without a PIN or in meeting rooms with a rotating 4-digit PIN.",
          steps_nb: [
            "Mac, iPhone & iPad: Velg Midio direkte i Skjermdublering (AirPlay).",
            "Windows 10/11 & Linux: Trykk Win + K («Koble til trådløs skjerm»).",
            "Alle nettlesere (PC/Mac/Linux): Åpne adressen /cast (f.eks. https://midio.local/cast) for direkte skjermdeling med «Frys bilde»-funksjon – eller lim inn en YouTube-/nettvideo-lenke under TV → Skjermdeling & Nettvideo.",
            "5 GHz Møteroms-Wi-Fi: Med en ekstra USB Wi-Fi-adapter kan du slå på et eget trådløst gjestenett (med eller uten passord og med QR-kode på TV-en) som gir gjester internett og tilgang til skjermdeling uten å slippe dem inn på resten av lokalnettet."
          ],
          steps_en: [
            "Mac, iPhone & iPad: Select Midio in Screen Mirroring (AirPlay).",
            "Windows 10/11 & Linux: Press Win + K to connect wirelessly.",
            "Any browser: Open /cast (e.g. https://midio.local/cast) to share your screen with a Freeze Frame button, or paste web video links under TV → Screen Share & Web Video.",
            "5 GHz Guest Wi-Fi: With a USB Wi-Fi adapter plugged in, Midio can broadcast an isolated guest hotspot with an on-screen Wi-Fi QR code."
          ],
          action: { type: "url", href: "/cast", label_nb: "Åpne /cast-siden", label_en: "Open /cast Page" },
          keywords: "cast skjermdeling møterom airplay miracast win+k youtube hotspot gjestenett wifi qr"
        },
        {
          tag_nb: "Vegg & Fest",
          tag_en: "Wall & Party",
          title_nb: "Veggpanel (/panel) og Fest-Jukebox (/jukebox)",
          title_en: "Wall Panel (/panel) & Party Jukebox (/jukebox)",
          summary_nb: "To spesialtilpassede visninger for fastmontert berøringsskjerm på veggen og for selskap med gjester.",
          summary_en: "Two dedicated views built for wall-mounted touchscreens and social gatherings.",
          steps_nb: [
            "Veggpanel (/panel): Åpne menyen (☰) → «Veggpanel» på en eldre iPad eller skjerm på kjøkkenet/gangen. Gir store berøringsfliser, klokke, vær, Intercom og automatisk nattdemping.",
            "Fest-Jukebox (/jukebox): Slå på Fest-kø i Musikk- eller TV-fanen. Gjester skanner QR-koden på TV-en, ønsker seg sanger og stemmer (▲) favorittene oppover i køen uten å avbryte låten som spilles."
          ],
          steps_en: [
            "Wall Panel (/panel): Open menu (☰) → “Wall Panel” on a wall-mounted iPad or touchscreen for large tiles, clock, weather, Intercom, and automatic night dimming.",
            "Party Jukebox (/jukebox): Enable Party Queue so guests can scan the TV QR code, request tracks, and upvote (▲) songs without interrupting current playback."
          ],
          action: { type: "url", href: "/panel", label_nb: "Åpne Veggpanel (/panel)", label_en: "Open Wall Panel (/panel)" },
          keywords: "panel veggpanel kiosk ipad jukebox fest kø gjester stemme qr"
        }
      ]
    },
    {
      id: "smarthome_alarms",
      badge: "10",
      title_nb: "Smarthjem, Lys & Vekkerklokke",
      title_en: "Smart Home, Lights & Alarms",
      intro_nb: "Synkroniser stuebelysningen med musikken, spill rolige lydlandskap, styr fra Home Assistant/HomeKit og våkn mykt til radio.",
      intro_en: "Sync room lights to the music beat, play offline Nordic soundscapes, integrate with Home Assistant/HomeKit, and wake gently to radio.",
      items: [
        {
          tag_nb: "Lys & Lyd",
          tag_en: "Lights & Mood",
          title_nb: "Romstemninger, Musikklys & Nordiske Lydlandskap",
          title_en: "Room Moods, Beat-Synced Lights & Nordic Soundscapes",
          summary_nb: "Skap riktig stemning i stua med ett trykk – enten med rolig peisglød og naturlyder, eller lys som følger takten og fargene i musikken.",
          summary_en: "Transform your room in one tap with calm warm lighting and nature soundscapes, or dynamic lights synced to the music beat.",
          steps_nb: [
            "Koble til Home Assistant-lys (automatisk søk på lokalnettet og enkel avhuking av lamper), Philips Hue, Twinkly eller WLED under Innstillinger → Smarthjem.",
            "Åpne «Lyd & Timer» (eller menyen ☰ → «Romstemning») for å velge f.eks. Peiskos, Regnværsro, Nattskog, Følg musikken eller Fest & Rytme.",
            "Du kan også sette på frittstående Nordiske Lydlandskap (peis, kystregn, nattskog, vinylvarme) – helt uten internett."
          ],
          steps_en: [
            "Connect Home Assistant lights (with automatic LAN discovery and visual lamp picker), Philips Hue, Twinkly, or WLED under Settings → Smart Home.",
            "Open “Sound & Timer” (or menu ☰ → “Room Mood”) to activate Fireplace, Rain Calm, Night Forest, Follow Music, or Party & Rhythm.",
            "You can also play standalone offline Nordic Soundscapes across any rooms."
          ],
          action: { type: "admin", tab: "tab-smarthome", label_nb: "Åpne Smarthjem & Lys", label_en: "Open Smart Home & Lights" },
          keywords: "lys musikklys stemning home assistant hue twinkly wled peis regn lydlandskap"
        },
        {
          tag_nb: "Automatisering",
          tag_en: "Automation",
          title_nb: "Home Assistant (MQTT), Apple HomeKit & Fysisk volumhjul",
          title_en: "Home Assistant (MQTT), Apple HomeKit & Physical Volume Knob",
          summary_nb: "Styr Midio fra veggbrytere, smarthjem-rutiner eller et fysisk volumhjul på bordet.",
          summary_en: "Control Midio from smart wall switches, home automations, or a tactile rotary volume knob.",
          steps_nb: [
            "MQTT / Home Assistant: Skriv inn adressen til din lokale MQTT-server under Innstillinger → Smarthjem – alle kontroller, favoritter og TV-fjernkontrolltrykk dukker opp automatisk i Home Assistant.",
            "Apple HomeKit: Paringskoden for Apple Hjem-appen finner du under Innstillinger → Lyd & Bluetooth.",
            "Volumhjul: Plugg inn et USB- eller Bluetooth-mediehjul (eller et fysisk dreiehjul på Pi-ens pinner) under Innstillinger → Utstyr, CD & TV."
          ],
          steps_en: [
            "MQTT / Home Assistant: Enter your local MQTT broker under Settings → Smart Home for zero-config auto-discovery.",
            "Apple HomeKit: Find the Home app pairing code under Settings → Audio & Bluetooth.",
            "Volume Knob: Use any USB/Bluetooth media dial or GPIO rotary encoder under Settings → Devices, CD & TV."
          ],
          action: { type: "admin", tab: "tab-smarthome", label_nb: "Smarthjem-oppsett", label_en: "Smart Home Setup" },
          keywords: "mqtt home assistant homekit apple hjem volumhjul knapp gpio"
        },
        {
          tag_nb: "Morgen",
          tag_en: "Morning",
          title_nb: "Vekkerklokke med myk oppstart & offline-sikring",
          title_en: "Alarm Clock with Gentle Fade-In & Offline Backup",
          summary_nb: "Våkn behagelig til favorittkanalen din i valgte rom – og vær trygg på at du vekkes selv om nettet skulle være borte.",
          summary_en: "Wake gently to your favorite radio station in selected rooms – with an automatic local alarm tone if the internet is down.",
          steps_nb: [
            "Åpne Innstillinger → Vekkerklokke.",
            "Velg klokkeslett, ukedager, radiokanal, målvolum, myk oppstartstid (fade-in i sekunder) og ønsket Rom-scene.",
            "Du kan teste alarmen direkte i listen med ett klikk."
          ],
          steps_en: [
            "Open Settings → Alarm Clock.",
            "Choose time, weekdays, radio station, target volume, gentle fade-in duration, and an optional Room Scene.",
            "Use the Test button on any saved alarm to preview it."
          ],
          action: { type: "admin", tab: "tab-alarms", label_nb: "Åpne Vekkerklokke", label_en: "Open Alarm Clock" },
          keywords: "vekkerklokke alarm morgen fade-in ukedager offline"
        }
      ]
    },
    {
      id: "vpn_security_system",
      badge: "11",
      title_nb: "WireGuard VPN, Sikkerhet & System",
      title_en: "WireGuard VPN, Security & System",
      intro_nb: "Bruk Midio som WireGuard VPN-klient og Gateway for andre enheter på nettet, administrer sikkerhet, ta backup og oppdater med ett klikk.",
      intro_en: "Run Midio as a WireGuard VPN client and LAN Gateway for other devices, manage security, back up or clone settings, and update in one click.",
      items: [
        {
          tag_nb: "VPN & Gateway",
          tag_en: "VPN & Gateway",
          title_nb: "WireGuard VPN-klient & LAN-Gateway for andre enheter",
          title_en: "WireGuard VPN Client & LAN Gateway for Other Devices",
          summary_nb: "Last inn en ferdig WireGuard .conf-fil på sekunder – og del gjerne VPN-forbindelsen med f.eks. Apple TV, Smart-TV, PC eller mobil på lokalnettet uten å installere apper på dem.",
          summary_en: "Load any ready-made WireGuard .conf file in seconds – and optionally share the VPN tunnel as a Gateway for Apple TV, Smart TVs, PCs, or phones on your LAN.",
          steps_nb: [
            "Åpne Innstillinger → Sikkerhet & VPN → «WireGuard VPN-klient & LAN-Gateway».",
            "Velg en ferdig .conf-fil (eller lim inn teksten) og trykk «Last inn WireGuard-konfigurasjon».",
            "Vil du bruke Midio som VPN-Gateway for andre enheter på nettet? Huk av for «Aktiver LAN-Gateway» og velg rutingmodus:",
            "• Hele boksen + Gateway: Både Midio selv og Gateway-klienter går gjennom VPN (perfekt f.eks. i feriehus i utlandet mot norsk VPN hjemme).",
            "• Kun Gateway for andre enheter: Midios egen radio/NRK går som vanlig direkte på lokalnettet, mens kun enheter som bruker Midio som Gateway sendes via VPN.",
            "På enheten som skal bruke VPN-et (f.eks. Apple TV): sett IP-innstilling til Manuelt, og sett både «Ruter / Standard Gateway» og «DNS» til Midios lokale IP-adresse som vises i det grønne kortet. Kill-Switch hindrer ukryptert lekkasje hvis VPN-et faller ned."
          ],
          steps_en: [
            "Open Settings → Security & VPN → “WireGuard VPN Client & LAN Gateway”.",
            "Choose a .conf file (or paste its text) and tap “Load WireGuard configuration”.",
            "To share the VPN with other LAN devices, check “Enable LAN Gateway” and choose a routing mode:",
            "• Entire device + Gateway: Both Midio and LAN gateway clients use the VPN tunnel.",
            "• Gateway clients only: Midio's own radio/streams stay on your local ISP while devices pointing to Midio as Gateway route over VPN.",
            "On your Apple TV / Smart TV / PC: switch IP settings to Manual and set both “Router / Default Gateway” and “DNS” to Midio's LAN IP shown in the green guide card."
          ],
          action: { type: "admin", tab: "tab-security", label_nb: "Åpne WireGuard & VPN", label_en: "Open WireGuard & VPN" },
          keywords: "wireguard vpn conf gateway ruter apple tv utland kill-switch dns tunnel"
        },
        {
          tag_nb: "USB over Ethernet",
          tag_en: "USB over Ethernet",
          title_nb: "Del og koble til USB-utstyr over nettverket (USB/IP)",
          title_en: "Share & Attach USB Hardware Over the Network (USB/IP)",
          summary_nb: "Bruk en fysisk USB CD/DVD-spiller, DAB+-antenne, platespiller/USB-lydkort eller annet USB-utstyr på tvers av rom – enten mellom to Midio-bokser eller mot en annen PC/server på lokalnettet og WireGuard.",
          summary_en: "Use a physical USB CD/DVD drive, DAB+ tuner, turntable/USB sound card, or other USB hardware across rooms – between Midio boxes or any PC/server on your LAN or WireGuard.",
          steps_nb: [
            "Åpne Innstillinger → Utstyr, CD & TV → «USB over Ethernet (USB/IP – Klient & Tjener)».",
            "Dele en USB-enhet fra en boks (Tjener): Klikk «Del på nettet» ved ønsket USB-enhet. Systemdisk og aktiv nettverksforbindelse er automatisk låst og beskyttet mot feilutkobling.",
            "Koble til en delt USB-enhet (Klient): Klikk «Søk i Midio-flåten» for å finne USB-utstyr som andre Midio-bokser deler, eller skriv inn IP-adresse/vertsnavn (f.eks. over WireGuard) og trykk «Koble til».",
            "Del i flåte & 1-klikks rombytte: Huker du av «Del i flåte», legges USB-enheten klar på alle sammenkoblede Midio-bokser slik at du kan ta over enheten i et annet rom med ett klikk på «Koble til her» (forrige boks frigjør den automatisk).",
            "Automatisk gjenoppkobling: Midio husker tilkoblede USB-enheter og kobler dem automatisk opp igjen etter omstart eller nettverksbrudd, mens brannmuren sperrer all tilgang utenfor lokalnett/WireGuard (eller valgt IP-hviteliste)."
          ],
          steps_en: [
            "Open Settings → Devices, CD & TV → “USB over Ethernet (USB/IP – Client & Server)”.",
            "Share a USB device (Server): Tap “Share on network” next to any physical USB device. Boot/system drives and active network adapters are automatically protected.",
            "Attach a shared USB device (Client): Tap “Scan Midio Fleet” to discover USB devices shared by other Midio boxes, or enter an IP/hostname and tap “Attach”.",
            "Share in Fleet & 1-Click Room Handoff: Check “Share in fleet” to register the USB device across all paired Midio boxes so any room can take over in one tap via “Attach here” (automatically releasing the previous box).",
            "Auto-reconnect & Firewall: Midio automatically reconnects devices after reboots or network drops, while blocking access outside your LAN/WireGuard (or an optional IP allowlist)."
          ],
          action: { type: "admin", tab: "tab-devices", label_nb: "Åpne USB over Ethernet", label_en: "Open USB over Ethernet" },
          keywords: "usb over ethernet usbip nettverk dele klient tjener cd dvd dab platespiller flåte auto-attach"
        },
        {
          tag_nb: "NFS NAS-tjener",
          tag_en: "NFS NAS Server",
          title_nb: "Del lokal lagring og USB-disker som NAS over NFS",
          title_en: "Share Local Storage & USB Drives as a NAS Over NFS",
          summary_nb: "Gjør enhver Midio-enhet om til en sikker nettverkslagring (NAS) som deler både lokale mapper (Fellesfiler, Filmer, Musikk, Lydbøker, Bilder) og tilkoblede USB-harddisker/minnepenner over NFS.",
          summary_en: "Turn any Midio box into a secure NAS sharing local storage folders and attached USB drives over NFS to other Midio boxes, Mac, Linux, TV apps, or over WireGuard.",
          steps_nb: [
            "Åpne Innstillinger → Lagring (SMB & NAS) → «Del denne enheten som NAS over NFS».",
            "Dele lokal lagring: Trykk «Del på NFS» ved mappene du ønsker å dele (f.eks. Felles NAS-lagring, Filmer & Serier, Musikk, Lydbøker eller Bilder) og velg «Kun lesing (ro)» eller «Les & skriv (rw)».",
            "Dele USB-harddisk eller minnepenn: Plugg inn en USB-disk (fysisk eller via USB over Ethernet). Midio monterer den automatisk (støtter exFAT, ext4, NTFS, FAT32 m.fl.) og deler den under /nfs/usb/<navn>. Bruk «Løs ut trygt» før du trekker ut disken.",
            "Koble til fra andre enheter: På en annen Midio-boks klikker du bare «Søk i Midio-flåten» under Lagring og kobler til med ett klikk. Fra Mac/Linux/TV-apper bruker du stien som vises med «Kopier sti» (f.eks. midio.local:/nfs/filmer)."
          ],
          steps_en: [
            "Open Settings → Storage (SMB & NAS) → “Share This Device as a NAS Over NFS”.",
            "Share local folders: Tap “Share over NFS” next to any local folder (Shared NAS files, Movies, Music, Audiobooks, Photos) and choose Read-Only (ro) or Read & Write (rw).",
            "Share attached USB drives: Plug in any USB SSD/HDD/flash drive. Midio mounts it automatically (exFAT, ext4, NTFS, FAT32, etc.) and exports it under /nfs/usb/<name>. Tap “Safe Eject” before unplugging.",
            "Connect from other devices: On another Midio box, tap “Scan Midio Fleet” under Storage for 1-click mounting, or copy the export path (e.g. midio.local:/nfs/filmer) for Mac, Linux, Kodi, or VLC."
          ],
          action: { type: "admin", tab: "tab-storage", label_nb: "Åpne Lagring & NFS NAS", label_en: "Open Storage & NFS NAS" },
          keywords: "nfs nas tjener server dele lokal lagring usb disk harddisk minnepenn exfat ntfs ext4 nettverksmappe"
        },
        {
          tag_nb: "Sikkerhet",
          tag_en: "Security",
          title_nb: "Admin-PIN, Gjestelås & Ekte HTTPS-sertifikat",
          title_en: "Admin PIN, Network Guest Lock & HTTPS Certificate",
          summary_nb: "Beskytt innstillingene, lås hovedsiden på bedriftsnett og slippe nettleseradvarsler på https://.",
          summary_en: "Protect settings, lock the main UI on corporate networks, and get a trusted https:// certificate without open router ports.",
          steps_nb: [
            "Bytt standard Admin-PIN øverst under Innstillinger → Sikkerhet & VPN.",
            "Nettverkslås / Gjestelås: Står Midio på et kontor- eller skolenett, kan du kreve en egen Tilgangs-PIN på hovedsiden mens møteromssiden (/cast) forblir åpen med TV-ens 4-sifrede Rom-PIN.",
            "HTTPS-sertifikat: Har du eget domene (f.eks. hos Domeneshop eller Cloudflare), kan Midio hente og fornye gyldig Let's Encrypt-sertifikat automatisk uten å åpne én eneste port i brannmuren."
          ],
          steps_en: [
            "Change your Admin PIN at the top of Settings → Security & VPN.",
            "Network Access Lock: Require an Access PIN on shared/corporate networks while keeping /cast accessible via the TV's 4-digit Room PIN.",
            "HTTPS Certificate: Automatically issue and renew a valid Let's Encrypt certificate via DNS API (Cloudflare, Domeneshop, etc.) with zero open firewall ports."
          ],
          action: { type: "admin", tab: "tab-security", label_nb: "Åpne Sikkerhet & PIN", label_en: "Open Security & PIN" },
          keywords: "pin passord sikkerhet gjestelås nettverkslås https ssl sertifikat domeneshop cloudflare"
        },
        {
          tag_nb: "Drift & Backup",
          tag_en: "System & Backup",
          title_nb: "Endre .local-navn, Backup/Kloning & Systemoppdatering",
          title_en: "Rename .local Address, Backup/Cloning & System Update",
          summary_nb: "Gi boksen navn etter rommet den står i, ta sikkerhetskopi med ett klikk og hold Midio oppdatert.",
          summary_en: "Name the box after its room, export or clone your setup in one tap, and upgrade safely.",
          steps_nb: [
            "Enhetsnavn: Under Innstillinger → System & Backup kan du endre både visningsnavn og nettverksadresse (f.eks. til stue.local eller hytte.local).",
            "Del i flåte (NAS & USB over Ethernet): Kryss av for «Del i flåte» på NAS-tilkoblinger (Musikk, Lydbøker, Filmer, Medieserver), innebygd NFS NAS eller USB over Ethernet – så monteres NAS-ene og bibliotekene dukker opp automatisk på alle sammenkoblede Midio-enheter i flåten! Parer du inn en ny boks senere, synkroniseres flåtedelte oppsett automatisk begge veier.",
            "Sikkerhetskopi & Kloning: Under System & Backup kan du eksportere hele oppsettet til fil eller dytte kanaler, podkaster, lydbokprofiler, EQ, alarmer, NAS-tilkoblinger og USB over Ethernet-enheter til hele flåten (eller én valgt boks) med ett klikk.",
            "Selvhelbredende app (iPad / Veggpanel): Står en iPad eller skjerm fast åpen og mister Wi-Fi-kontakt et øyeblikk, rydder appen automatisk bort feilmeldinger og oppdaterer innholdet selv straks forbindelsen er tilbake.",
            "Systemoppdatering (manuell & nattlig): Oppgrader med ett klikk eller slå på nattlig auto-oppdatering. Midio tar sikkerhetskopi med automatisk tilbakerulling ved feil og sletter gamle midlertidige byggefiler automatisk så lagringsplassen aldri fylles opp."
          ],
          steps_en: [
            "Device Name: Under Settings → System & Backup you can rename both display name and .local address (e.g. livingroom.local).",
            "Share in Fleet (NAS & USB over Ethernet): Check “Share in fleet” on any NAS share (Music, Audiobooks, Movies, Media Server), built-in NFS NAS, or USB over Ethernet device to automatically mount and populate libraries across all paired Midio boxes – and sync both ways whenever new boxes are paired.",
            "Backup & Fleet Sync: Under System & Backup you can export a backup file or push stations, podcasts, audiobook profiles, EQ, alarms, NAS shares, and USB over Ethernet devices to the entire fleet (or a single box) in one tap.",
            "Self-Healing App (iPad / Wall Panel): If an always-on iPad briefly loses Wi-Fi or Midio restarts, the app automatically clears transient errors and refreshes itself as soon as contact returns.",
            "System Upgrade (Manual & Nightly): Upgrade in one tap or enable nightly auto-updates – complete with automatic rollback protection and automatic cleanup of old temporary build cache files so disk space never fills up."
          ],
          action: { type: "admin", tab: "tab-update", label_nb: "Åpne System & Backup", label_en: "Open System & Backup" },
          keywords: "navn vertsnavn local backup sikkerhetskopi klone oppdatering oppgradere versjon del i flåte fleet selvhelbredende self-healing ipad cache nattlig"
        }
      ]
    }
  ];

  let activeChapterId = "getting_started";
  let searchQuery = "";

  function isEnglish() {
    if (window.MidioI18n && typeof window.MidioI18n.isEn === "function") {
      return Boolean(window.MidioI18n.isEn());
    }
    return (document.documentElement.lang || "").toLowerCase().startsWith("en");
  }

  function tx(nb, en) {
    return isEnglish() ? en : nb;
  }

  function createEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearEl(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function closeHelpModal() {
    const modal = document.getElementById("help-guide-modal");
    if (!modal) return;
    modal.classList.add("hidden");
    modal.classList.remove("flex");
  }

  function openHelpModal(initialChapterId) {
    if (window.MidioHelpActions && typeof window.MidioHelpActions.closeAllPopovers === "function") {
      window.MidioHelpActions.closeAllPopovers();
    }
    if (initialChapterId && HELP_CHAPTERS.some((c) => c.id === initialChapterId)) {
      activeChapterId = initialChapterId;
    }
    const modal = document.getElementById("help-guide-modal");
    if (!modal) return;
    renderHelpGuide();
    modal.classList.remove("hidden");
    modal.classList.add("flex");
    setTimeout(() => {
      document.getElementById("help-search-input")?.focus();
    }, 60);
  }

  function runHelpCardAction(action) {
    if (!action) return;
    const bridge = window.MidioHelpActions || {};
    closeHelpModal();

    if (action.type === "url" && action.href) {
      window.location.href = action.href;
      return;
    }
    if (action.type === "view" && action.target) {
      if (typeof bridge.closeModal === "function") bridge.closeModal("admin-modal");
      if (typeof bridge.switchMainView === "function") {
        bridge.switchMainView(action.target);
      } else {
        document.querySelector(`[data-main-view="${action.target}"]`)?.click();
      }
      return;
    }
    if (action.type === "admin" && action.tab) {
      if (typeof bridge.openAdminSettingsTab === "function") {
        bridge.openAdminSettingsTab(action.tab);
      } else {
        document.getElementById("open-admin-btn")?.click();
      }
      return;
    }
    if (action.type === "click" && action.target) {
      if (typeof bridge.closeModal === "function") bridge.closeModal("admin-modal");
      setTimeout(() => {
        document.getElementById(action.target)?.click();
      }, 40);
    }
  }

  function itemMatchesQuery(chapter, item, qLower) {
    if (!qLower) return true;
    const haystack = [
      chapter.title_nb,
      chapter.title_en,
      item.tag_nb,
      item.tag_en,
      item.title_nb,
      item.title_en,
      item.summary_nb,
      item.summary_en,
      ...(item.steps_nb || []),
      ...(item.steps_en || []),
      item.keywords || ""
    ]
      .join(" ")
      .toLowerCase();
    return qLower.split(/\s+/).every((tok) => !tok || haystack.includes(tok));
  }

  function buildHelpCard(chapter, item, showChapterLabel) {
    const card = createEl(
      "article",
      "glass-inset rounded-2xl border border-white/[0.08] p-4 transition hover:border-amber-400/30 sm:p-5"
    );

    const topRow = createEl("div", "flex flex-wrap items-center justify-between gap-2");
    const badgesWrap = createEl("div", "flex flex-wrap items-center gap-1.5");

    if (showChapterLabel) {
      badgesWrap.appendChild(
        createEl(
          "span",
          "rounded-full border border-white/10 bg-white/[0.06] px-2.5 py-0.5 text-[10px] font-bold text-zinc-300",
          tx(chapter.title_nb, chapter.title_en)
        )
      );
    }
    const tagTxt = tx(item.tag_nb, item.tag_en);
    if (tagTxt) {
      badgesWrap.appendChild(
        createEl(
          "span",
          "rounded-full border border-amber-400/35 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-extrabold text-amber-200",
          tagTxt
        )
      );
    }
    topRow.appendChild(badgesWrap);

    if (item.action) {
      const actBtn = createEl(
        "button",
        "inline-flex items-center gap-1 rounded-full border border-emerald-400/40 bg-emerald-500/15 px-3 py-1 text-[11px] font-extrabold text-emerald-200 transition hover:border-emerald-400 hover:bg-emerald-500/25",
        `${tx(item.action.label_nb, item.action.label_en)} →`
      );
      actBtn.type = "button";
      actBtn.addEventListener("click", () => runHelpCardAction(item.action));
      topRow.appendChild(actBtn);
    }
    card.appendChild(topRow);

    card.appendChild(
      createEl(
        "h4",
        "mt-2.5 text-sm font-extrabold text-white sm:text-base",
        tx(item.title_nb, item.title_en)
      )
    );
    card.appendChild(
      createEl(
        "p",
        "mt-1 text-xs leading-relaxed text-zinc-300 sm:text-[13px]",
        tx(item.summary_nb, item.summary_en)
      )
    );

    const steps = isEnglish() ? item.steps_en : item.steps_nb;
    if (Array.isArray(steps) && steps.length > 0) {
      const list = createEl(
        "ul",
        "mt-3 space-y-1.5 rounded-xl border border-white/[0.06] bg-black/30 px-3.5 py-3 text-xs leading-relaxed text-zinc-200"
      );
      steps.forEach((stepTxt) => {
        const li = createEl("li", "flex items-start gap-2");
        li.appendChild(createEl("span", "mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400", ""));
        li.appendChild(createEl("span", "", stepTxt));
        list.appendChild(li);
      });
      card.appendChild(list);
    }

    return card;
  }

  function renderHelpNav() {
    const nav = document.getElementById("help-chapters-nav");
    if (!nav) return;
    clearEl(nav);

    const isSearching = Boolean(searchQuery.trim());
    HELP_CHAPTERS.forEach((ch) => {
      const selected = !isSearching && ch.id === activeChapterId;
      const btn = createEl(
        "button",
        selected
          ? "inline-flex shrink-0 items-center gap-2.5 rounded-xl bg-white/15 px-3 py-2.5 text-left text-xs font-extrabold text-white shadow md:w-full"
          : "inline-flex shrink-0 items-center gap-2.5 rounded-xl px-3 py-2.5 text-left text-xs font-semibold text-zinc-400 transition hover:bg-white/[0.06] hover:text-white md:w-full"
      );
      btn.type = "button";
      btn.setAttribute("data-help-chapter", ch.id);

      const numBadge = createEl(
        "span",
        selected
          ? "rounded-md bg-amber-400 px-1.5 py-0.5 font-mono text-[10px] font-black text-zinc-950"
          : "rounded-md border border-white/10 bg-white/[0.04] px-1.5 py-0.5 font-mono text-[10px] font-bold text-zinc-400",
        ch.badge
      );
      btn.appendChild(numBadge);
      btn.appendChild(createEl("span", "truncate", tx(ch.title_nb, ch.title_en)));

      btn.addEventListener("click", () => {
        activeChapterId = ch.id;
        if (searchQuery) {
          searchQuery = "";
          const inp = document.getElementById("help-search-input");
          if (inp) inp.value = "";
        }
        renderHelpGuide();
        document.getElementById("help-content-pane")?.scrollTo({ top: 0, behavior: "smooth" });
      });
      nav.appendChild(btn);
    });
  }

  function renderHelpContent() {
    const pane = document.getElementById("help-content-pane");
    const clearBtn = document.getElementById("help-search-clear-btn");
    const countBadge = document.getElementById("help-search-count");
    if (!pane) return;
    clearEl(pane);

    const qTrim = searchQuery.trim();
    const qLower = qTrim.toLowerCase();
    if (clearBtn) clearBtn.classList.toggle("hidden", !qTrim);

    if (qLower) {
      const matches = [];
      HELP_CHAPTERS.forEach((ch) => {
        ch.items.forEach((item) => {
          if (itemMatchesQuery(ch, item, qLower)) {
            matches.push({ ch, item });
          }
        });
      });

      if (countBadge) {
        countBadge.textContent = tx(`${matches.length} treff`, `${matches.length} matches`);
        countBadge.classList.remove("hidden");
      }

      if (matches.length === 0) {
        const emptyBox = createEl(
          "div",
          "glass-inset rounded-2xl border border-white/10 p-6 text-center text-xs text-zinc-300"
        );
        emptyBox.appendChild(
          createEl(
            "p",
            "text-sm font-extrabold text-white",
            tx(`Ingen treff på «${qTrim}»`, `No results for “${qTrim}”`)
          )
        );
        emptyBox.appendChild(
          createEl(
            "p",
            "mt-1 text-zinc-400",
            tx(
              "Prøv et annet søkeord (f.eks. radio, lydbok, dvd, høyttalere, eq, lys, wireguard eller backup) eller velg et kapittel i menyen.",
              "Try another keyword (e.g. radio, audiobook, dvd, speakers, eq, lights, wireguard, or backup) or pick a chapter from the list."
            )
          )
        );
        pane.appendChild(emptyBox);
        return;
      }

      matches.forEach(({ ch, item }) => {
        pane.appendChild(buildHelpCard(ch, item, true));
      });
      return;
    }

    if (countBadge) countBadge.classList.add("hidden");

    const chapter = HELP_CHAPTERS.find((c) => c.id === activeChapterId) || HELP_CHAPTERS[0];
    const headerBox = createEl(
      "div",
      "rounded-2xl border border-amber-400/25 bg-amber-500/[0.07] px-4 py-3.5 sm:px-5"
    );
    const titleRow = createEl("div", "flex items-center gap-2");
    titleRow.appendChild(
      createEl(
        "span",
        "rounded-md bg-amber-400 px-1.5 py-0.5 font-mono text-[10px] font-black text-zinc-950",
        chapter.badge
      )
    );
    titleRow.appendChild(
      createEl("h3", "text-base font-black text-white", tx(chapter.title_nb, chapter.title_en))
    );
    headerBox.appendChild(titleRow);
    headerBox.appendChild(
      createEl("p", "mt-1 text-xs text-zinc-300", tx(chapter.intro_nb, chapter.intro_en))
    );
    pane.appendChild(headerBox);

    chapter.items.forEach((item) => {
      pane.appendChild(buildHelpCard(chapter, item, false));
    });
  }

  function renderHelpGuide() {
    renderHelpNav();
    renderHelpContent();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const openBtns = [
      "open-help-header-btn",
      "quick-open-help-btn",
      "admin-open-help-btn",
      "nordic-rail-help-btn"
    ];
    openBtns.forEach((id) => {
      document.getElementById(id)?.addEventListener("click", () => openHelpModal());
    });

    document.getElementById("help-close-btn")?.addEventListener("click", closeHelpModal);
    document.getElementById("help-guide-modal")?.addEventListener("click", (ev) => {
      if (ev.target && ev.target.id === "help-guide-modal") {
        closeHelpModal();
      }
    });

    const searchInput = document.getElementById("help-search-input");
    searchInput?.addEventListener("input", (ev) => {
      searchQuery = ev.target.value || "";
      renderHelpGuide();
    });

    document.getElementById("help-search-clear-btn")?.addEventListener("click", () => {
      searchQuery = "";
      if (searchInput) {
        searchInput.value = "";
        searchInput.focus();
      }
      renderHelpGuide();
    });

    // Oppdater språket i åpen hjelpemodal dersom brukeren klikker NO | EN
    document.querySelectorAll("[data-set-lang]").forEach((btn) => {
      btn.addEventListener("click", () => {
        setTimeout(() => {
          const modal = document.getElementById("help-guide-modal");
          if (modal && !modal.classList.contains("hidden")) {
            renderHelpGuide();
          }
        }, 30);
      });
    });

    // Tastatursnarvei: '?' åpner Hjelp & Bruksguide, 'Escape' lukker den
    document.addEventListener("keydown", (ev) => {
      const modal = document.getElementById("help-guide-modal");
      if (!modal) return;
      const isOpen = !modal.classList.contains("hidden");
      if (ev.key === "Escape" && isOpen) {
        closeHelpModal();
        return;
      }
      const tag = (ev.target && ev.target.tagName ? ev.target.tagName : "").toLowerCase();
      const inEditable =
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        Boolean(ev.target && ev.target.isContentEditable);
      if (!inEditable && !ev.ctrlKey && !ev.metaKey && !ev.altKey && ev.key === "?") {
        ev.preventDefault();
        openHelpModal();
      }
    });
  });

  window.MidioHelpGuide = {
    open: openHelpModal,
    close: closeHelpModal,
    render: renderHelpGuide
  };
})();
