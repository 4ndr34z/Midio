<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Midio" width="112" height="112" />
</p>

<h1 align="center">Midio</h1>

<p align="center">
  <strong>Gjør en Raspberry Pi om til et komplett, selvhostet Hi-Fi-, Multi-rom-, Vinyl-, CD-, DAB+/FM-, Veggpanel- og TV-system for hele hjemmet, hytta og møterommet.</strong><br/>
  Midio TrueRoom &amp; 2.1 Linkwitz-Riley Subwoofer-delefilter &bull; Analoge VU-metere, 24-bånds RTA &amp; Live Lyrics &bull; Vinyl-ID &amp; Vinyl/Kassett-Studio (Auto-LP&rarr;FLAC) &bull; USB CD-spiller &amp; Auto-FLAC-Ripper &bull; DAB+/FM Offline-beredskap (RTL-SDR) &bull; Levende Atmosfære (WLED Rytmelys + Offline Nordisk Lydlandskap) &bull; Hus-Intercom &amp; «Følg meg i huset» (Bluetooth Nærhets-Handoff) &bull; Navidrome / Subsonic / Jellyfin &amp; Squeezelite &bull; Fest-Jukebox (`/jukebox`) &bull; Veggpanel (`/panel`) &bull; MQTT + Home Assistant &bull; Multi-Pi Fleet Audio
</p>

---

Har du gode høyttalere, en stereo-forsterker, en Bluetooth-høyttaler eller en TV du vil gjøre moderne og trådløs? **Midio** forvandler en Raspberry Pi (3, 4 eller 5) til en lynrask mediespiller med skandinavisk Hi-Fi-grensesnitt som hele husstanden styrer rett fra mobilen, nettbrettet, PC-en – eller med den vanlige **TV-fjernkontrollen** – helt uten apper fra App Store, brukerkontoer, skybinding, abonnementer eller reklame.

Grensesnittet er **tospråklig (Norsk & Engelsk)** med øyeblikkelig språkbytte (`NO | EN`) uten at musikken stopper.

<p align="center">
  <img src="docs/midio-arkitektur.jpg" alt="Midio – Slik henger alt sammen" width="100%" />
</p>

---

## Hva gjør Midio unikt?

Midio kombinerer ting kommersielle lukkede systemer (som Sonos, HomePod, Chromecast og vanlige streamere) enten låser inne i egne økosystemer eller rett og slett ikke støtter:

1. **Hybrid Multi-rom + Synchronized Fleet Audio («Grupper Midio + Kieran») & mikrofonbasert Auto-Sync:**
   Par en hvilken som helst Bluetooth-høyttaler rett i nettleseren og **knytt den til et AirPlay 2-rom**, velg **HDMI TV-lyd**, eller trykk **`🔗 Grupper alle bokser`** i Flåte-menyen for å koble flere Midio-bokser på lokalnettet (f.eks. `midio.local` + `kieran.local`) inn på én felles, sample-synkronisert **OwnTone RAOP master-klokke** med **felles gruppevolum** – akkurat som Sonos, helt lokalt. Innebygd **akustisk mikrofon-kalibrering (Auto-Sync)** nullstiller i tillegg lydforsinkelsen (ms) mellom rommene automatisk med mobilens mikrofon.
2. **«Midio TrueRoom» Akustisk Romkorreksjon + Ekte 24 dB/okt Linkwitz-Riley 2.1 Subwoofer-delefilter i PipeWire:**
   Trykk **`Kalibrer rommet (12 sek)`**, hold telefonen der du pleier å sitte mens høyttalerne spiller et 12-sekunders logaritmisk Farina-frekvenssveip (`28 Hz – 17,5 kHz`), og la Midio automatisk beregne en skreddersydd **10-bånds PipeWire biquad korreksjonskurve** per lydutgang. Har du en egen utgang til aktiv subwoofer (f.eks. 3,5 mm AUX eller ekstra USB-DAC)? PipeWire kjører et ekte **24 dB/okt Linkwitz-Riley (`LR4`) 2.1 delefilter (`40–120 Hz`)** som avlaster bokhyllehøyttalerne med høypass og sender lavpass med **`0° / 180°` fasevender**, separat nivå og individuell **TrueRoom sub-romkorreksjon** til subwooferen.
3. **Klassiske analoge Stereo VU-metere, 24-bånds Spektrumanalysator & Rullende Sangtekster (`Live Lyrics`):**
   Trykk på albumcoveret i fullskjerm – eller velg tema for TV-ens «Nå spilles»-skjerm – for å vise varmt bakgrunnsbelyste **analoge stereo nåle-VU-metere**, et silkemykt **24-bånds sanntids frekvensspekter (RTA)** eller **tidsstemplede, rullende sangtekster (`Live Lyrics` via LRCLIB & lokale `.lrc`-filer)** med rolig typografi på TV-en – uansett om musikken kommer fra radio, vinyl (`Vinyl-ID`), CD, NAS, Spotify Connect eller AirPlay 2.
4. **NRK sanntids programkort, «⟲ Start fra begynnelsen» & DAB+ / FM Offline-beredskap (USB RTL-SDR):**
   Se direkte på favorittkortene hva som går *akkurat nå* på NRK P1, P2, P3, Jazz, Klassisk m.fl. og start pågående sending fra første sekund med **`⟲ Fra start`** (3-timers HLS DVR / On-Demand). Plugger du i en rimelig **`RTL2832U` USB-antennepinne**, tar Midio også inn ekte **luftbåren DAB+ og FM 100 % uten internett** – perfekt på hytte uten dekning, eller som **automatisk nød-fallback til NRK P1 på DAB+/FM** dersom fiberen faller ut!
5. **Platespiller med «Vinyl-ID» + USB CD-spiller («Spill direkte eller Rip automatisk til FLAC») + Direkte NAS:**
   - **Platespiller + Vinyl-ID:** Når du senker stiften på vinylplaten (`-42 dBFS`), vekker Midio valgt rom-scene automatisk, lytter i 8 sekunder med **Chromaprint (`fpcalc` / AcoustID)** og henter riktig LP-cover, artist, låtnavn og sangtekst rett opp på TV-skjermen ved siden av de analoge VU-meterne!
   - **USB CD-spiller:** Sett en CD i et rimelig USB CD-drev – Midio slår opp platen via **MusicBrainz DiscID + Cover Art Archive** og lar deg enten spille CD-en trådløst i hele huset (`16-bit / 44.1 kHz`) eller **rippe den automatisk til tapsfri FLAC** inn i musikkbiblioteket (og løse ut platen når den er ferdig).
   - **Direktekobling mot NAS (Navidrome / OpenSubsonic / Subsonic / Jellyfin) & Squeezelite:** Bla lynraskt i titusenvis av tapsfrie FLAC-album og spillelister rett i Bibliotek-fanen, eller aktiver innebygd **Squeezelite**-mottaker for Lyrion Music Server (Qobuz / TIDAL).
6. **Sosial «Jukebox / Fest-kø» (`/jukebox`) med QR på TV-en, Veggpanel (`/panel`) & MQTT / Home Assistant:**
   - **Fest-Jukebox (`/jukebox`):** Aktiver selskapsmodus under `TV`-fanen – gjester i stua skanner QR-koden på TV-skjermen, ser hva som spilles, stemmer frem favoritter (`▲`) og legger låter/podkaster i kveldens felles kø **uten å avbryte sangen som spiller nå**.
   - **`/panel` Veggpanel / Kiosk-visning:** Høy-kontrast berøringsrute med ur, Namsos Yr-vær, kalenderstatus (*LEDIG / OPPTATT NÅ*), VU-metere, 6 favorittfliser og automatisk nattdemping.
   - **HDMI-CEC TV-fjernkontroll & 100 % lokal MQTT + Home Assistant Auto-Discovery** (12 entiteter + CEC-hendelser uten én linje YAML).
7. **Erstatter lydstreamer, TV-dongle, møteromsløsning *og* 5 GHz gjeste-AP i én boks:**
   Koblet til HDMI gir samme Raspberry Pi trådløs skjerm- og lyddeling fra **Mac/iPhone/iPad** (AirPlay TV med kjernebasert **Bluetooth LE nærhetsfyr**), **Windows 10/11 (`Win + K`) & Linux GNOME** (lav-latens **Miracast / MS-MICE**), samt dedikert **`/cast` møteromsside** med maskinvareakselerert **sanntids LAN WebRTC** (`H.264` lav-latens til `kmssink` + automatisk HTTP-fallback), **3-lags Midio oppstarts- og vedlikeholdsskjerm** (HDMI `/dev/fb0` + Nginx + PWA) og valgfritt **5 GHz Møteroms-Wi-Fi via USB-dongle** (med valg mellom **WPA2-passord** og **Åpent gjestenett**, begge med streng **Zero Trust `nftables` LAN-isolasjon**).
8. **Toveis Bluetooth med «nabo-sikring», Lytt direkte på mobilen & Ekte HTTPS-sertifikat på lukket LAN:**
   Spill Bluetooth *inn* fra telefonen (2-minutters paringsvindu), send lyd *ut* til Bluetooth-høyttalere, ta med deg sendingen direkte i nettleseren på mobilen (*«Kun her»* / *«Begge»*), bytt `.local`-enhetsnavn og klon oppsett direkte over LAN, og hent gyldig Let's Encrypt TLS via DNS-01 (**Domeneshop.no**, **Cloudflare**, **Hetzner**, **DigitalOcean**, **Porkbun**, **deSEC**, **DuckDNS**) uten åpne porter – fjellstabilt fra Raspberry Pi 3 til Pi 5.

---

## Full funksjonsoversikt

### Radio, NRK «Spill fra start», Podkast, Platespiller / USB Line-In & Trådløse Kilder
- **Direkteradio for 25+ land med sanntids låtmetadata & albumcover:** Viser sanntids **artist, låttittel, program og høyoppløselig albumcover** (med glidende rulletekst på lange titler) fra NRK (40+ riks- og distriktskanaler), kommersielle kanaler (P4, Radio Norge, Radio Rock, Vinyl, BBC, NPR, KEXP, ABC, CBC m.fl.) og universelle ICY-strømmer – inkludert ferdige landspakker, kategorifilter, lynraskt søk i 30 000+ globale kanaler (Radio-Browser), egendefinerte strømme-URL-er og **Husets favoritter** (`★`) festet øverst.
- **NRK sanntids programvisning på kanalkortene & «⟲ Start programmet fra begynnelsen»:**
  - Viser direkte på NRK-kortene i Radio-fanen hva som sendes *akkurat nå* på bl.a. NRK P1, P2, P3, Jazz, Klassisk, Alltid Nyheter og mP3 – komplett med klokkeslett og sanntids fremdriftslinje under kortet før du trykker play.
  - **`⟲ Fra start`** på kanalkortet, i fullskjermsvisningen og på `/panel` henter pågående NRK-sending fra første sekund (sømløst via NRK `psapi` On-Demand eller NRKs 3-timers rullerende Akamai/DNA HLS DVR-direktebuffer).
- **Platespiller / Line-In via USB med automatisk nål-ned signalstart:**
  - Oppdager fysiske USB-platespillere (phono-forforsterkere), USB-lydkort og optiske USB-innganger automatisk via PipeWire `Audio/Source` og ALSA (`arecord -l`).
  - Passiv støygulv-detektor (`threshold_dbfs`, standard `-42 dBFS`) starter automatisk avspilling og vekker valgt **Rom-scene** når du senker stiften på platen, ruter lyden gjennom 10-bånds TrueRoom EQ til hele huset (AirPlay 2, Bluetooth, HDMI og synkronisert Midio-flåte) og stopper automatisk ved stillhet (`45 sek`).
- **Samlet NRK Radio/Podkast (`psapi.nrk.no`) & Apple Podcasts:**
  - Kildefilter i Podkast-fanen (**Alle kilder** &bull; **NRK Radio & Podkast** &bull; **Apple Podcasts**) samt utstillingshylle med **Populære fra NRK**.
  - Søker samtidig etter **NRK-serier** og **enkeltepisoder** – trykk **`▶ Spill nå`** for øyeblikkelig avspilling uten abonnement, **`Se episoder`** for å bla rett i serien, eller **`+ Følg`** for å legge serien i ditt faste bibliotek (støtter både NRK MP3-podkaster og AAC HLS-radioprogrammer).
  - Lim inn delingslenker direkte fra **`radio.nrk.no/podkast/...`**, **`radio.nrk.no/serie/...`**, **Apple Podcasts** eller ren **RSS-URL**. Full støtte for `-15s` / `+30s` spoling, interaktiv fremdriftslinje og *«Fortsett der du slapp»* på tvers av rom og Midio-bokser.
- **Lokalt Hi-Fi Musikkbibliotek:** Spill tapsfri musikk (`FLAC`, `ALAC`, `WAV`, `MP3`) fra lokal mappe, USB-lagring eller nettverksdisk (NAS).
- **AirPlay 2, Spotify Connect & Bluetooth A2DP (inn – med videresending til hele huset):** Spill rett fra iPhone, iPad, Android, Mac og Windows til Midio – lyden rutes automatisk gjennom 10-bånds EQ og videre i sanntid til alle valgte **AirPlay 2-rom og Bluetooth-høyttalere** (eller lokal DAC). *«Sist startet kilde vinner»*.

### Spillerpanel, Midio TrueRoom, Analoge VU-metere, Multi-rom & Synchronized Fleet Audio
- **Skandinavisk Hi-Fi UI/UX, Analoge VU-metere & 24-bånds Spektrumanalysator (PWA-klar):**
  - Fast bunnpanel med nåværende spor, spoling, mastervolum, **Høyttalere** og **Lyd & EQ** – med låseskjerm-kontroller (Media Session API).
  - Klikk på sporet for fullskjerms «Nå spilles»-visning – og **trykk én gang på albumcoveret** (eller på visningspillene **`Cover` / `Analog VU` / `24-bånds Spekter`**) for å bytte til varmt opplyste **analoge stereo VU-metere (L/R)** eller et sanntids **24-bånds RTA-frekvensspekter** drevet direkte fra PipeWire-bussen (`0,0 %` CPU i hvile).
- **«Midio TrueRoom» Akustisk Romkorreksjon + 10-bånds Studio-EQ per utgang + Kvelds-Loudness:**
  - **Midio TrueRoom (12 sek):** Spiller et rosa-vektet logaritmisk Farina-sveip (`28 Hz – 17,5 kHz`) med rå, ufiltrert mikrofonfangst i nettleseren (`echoCancellation/noiseSuppression/autoGainControl: false`), måler stående bølger med 4096-punkts FFT og setter en skånsom, fasevennlig 10-bånds korreksjonskurve for valgt utgang.
  - **10 ISO-bånd** (`31, 62, 125, 250, 500, 1k, 2k, 4k, 8k, 16k Hz`) med sanntids SVG-frekvenskurve, anti-clipping preamp og hurtigvalg (*Direkte / Pure Hi-Fi*, *Varm Stue*, *Tale & Podkast*, *Nattmodus*, *Ekstra Fylde* og *Tilpasset*).
  - **Individuelt minne per lydutgang:** Hver fysiske utgang (`TV / HDMI`, `I2S DAC`, `USB DAC`, `3,5 mm AUX`) og hver paret `Bluetooth-høyttaler` husker sin egen TrueRoom-/EQ-kurve automatisk.
  - **Automatisk Fletcher-Munson Kvelds-Loudness:** Løfter dypbass og luft forsiktig kun når mastervolumet senkes under 46 %, og flater automatisk ut til referanselyd når du skrur opp.
- **Samlet «Høyttalere»-meny & Akustisk Auto-Sync:** Styr **HDMI TV-lyd**, lokal DAC, **AirPlay 2-rom**, **Bluetooth-høyttalere** (med rom-kobling), lagrede **Rom-scener** og **Denne telefonen / PC-en** (*Av* / *Kun her* / *Begge*), og synkroniser rommene på millisekundet med innebygd mikrofonbasert **Auto-Sync**.
- **Midio-flåte & Synchronized Fleet Audio i topplinjen:**
  - Oppdager alle Midio-bokser på lokalnettet automatisk (`_midio._tcp`) med ett-klikks PIN-paring (256-bit HMAC-SHA256).
  - **`🔗 Grupper alle bokser` / per-boks `🔗 Synk` + Felles gruppevolum:** Kobler naboboksenes `shairport-sync`-mottakere direkte inn på master-boksens synkroniserte `OwnTone` RAOP-klokke slik at flere Raspberry Pi-er spiller 100 % sample-synkront i hele huset med ett trykk – i tillegg til *«Flytt hit»* og *«Spill også der»*.

### Veggpanel (`/panel`), Trådløs TV, HDMI-CEC, TV-kort & Møteroms-Wi-Fi
- **Dedikert Veggpanel- / Kiosk-visning (`/panel`):**
  - Egen berøringsvennlig rute (`https://midio.local/panel`, også tilgjengelig fra topplinjen) for eldre iPad eller fastmontert veggskjerm på kjøkkenet, i gangen eller utenfor møterommet.
  - Stort ur, Yr-vær (Namsos standard), kalenderstatus (*LEDIG / OPPTATT NÅ*), trykkbart albumcover / analogt stereo VU-meter, NRK **`⟲ Fra start`**-knapp, 6 store favorittfliser med sanntids NRK-programlinje, hurtigknapper for Rom-scener / Flåte-gruppering / Platespiller, bred volumglider og automatisk nattdemping (`22:30–06:30`, vekkes ved berøring).
- **TV «Nå spilles»-visualisering + HDMI-CEC TV-fjernkontroll inn:**
  - Velg under `TV`-fanen om TV-ens «Nå spilles»-skjerm skal vise **Albumcover**, **Analoge Stereo VU-metere** eller **24-bånds Spektrumanalysator**.
  - Bruk TV-ens vanlige fjernkontroll over HDMI-kabelen (`/dev/cec0`): **piltaster** åpner 6-sekunders favoritt-kanalstripe (`OK` starter kanalen), **`CH+ / CH−`** bytter direkte, **`Play / Pause / Stop / Tilbake`** styrer avspilling, med valgfri **CEC-volumsynkronisering**.
- **Tre levende TV-hvileskjerm-kort (fungerer i både Hjemmemodus og Møteromsmodus):**
  - **Været fra Yr / MET Norway (med fullt stedssøk og Namsos som standard):** Fritekstsøk i hele Norges offisielle stedsnavnregister (Kartverket / samme kildedata som Yr.no – byer, tettsteder, bygder, øyer og fjell) + internasjonale byer, med **Namsos** som forhåndsvalgt standard, skarpe vektor-værikoner og 45 min skånsom mellomlagring.
  - **iCal-kalender (`.ics`):** Koble til en privat `https://`-kalenderlenke (Google, Outlook/M365, Nextcloud, Apple iCloud) for sanntids møteroms- eller familiestatus (*`LEDIG`*, *`LEDIG TIL 14:00 · Neste: ...`* eller *`OPPTATT NÅ`*).
  - **1080p Fotokarusell + USB `MidioPhotos` Plug-and-Play:** Last opp bilder rett fra mobilen/PC-en (skaleres automatisk til knivskarpe 1920×1080 JPEG lokalt med 16:9-forhåndsvisning i Admin), eller stikk inn en vanlig USB-minnepenn med en mappe kalt **`MidioPhotos`** for øyeblikkelig bildevisning med myk tekstkontrast og OLED-pikselshift.
- **Sanntids LAN WebRTC (`/cast`), AirPlay TV & Miracast / MS-MICE:** Maskinvareakselerert/flertrådet `H.264` WebRTC direkte til DRM/KMS (`kmssink`) med automatisk HTTP-fallback og *Frys bilde*, AirPlay TV med kjernebasert BLE-nærhetsfyr (`0x004C`) og Windows/Linux Miracast (`Win + K`).
- **3-lags Midio Oppstarts- og Vedlikeholdsskjerm:** Viser Midios mørke Hi-Fi-velkomstskjerm på **HDMI (`/dev/fb0`)** allerede sekunder etter strømtilkobling, i **nettleseren via Nginx** under tjenesteomstart/OTA-oppdatering (med automatisk videresending så snart `/healthz` svarer), og som **PWA-oppstartsskjerm** på mobil.
- **Direkte 5 GHz Møteroms-Wi-Fi (WPA2 eller Åpent gjestenett + Zero Trust):** Ekstern USB Wi-Fi-dongle oppretter et dedikert 5 GHz AP (2,4 GHz fallback) med valg mellom **WPA2-passord (`xxxx-xxxx`)** og **Åpent møteromsnett** – komplett med skannbar Wi-Fi QR-kode på TV-en og kjernebasert **`nftables` Zero Trust LAN-isolasjon**.
- **Tilpassbare TV-tekster & Nettverkslås for bedriftsnett:** Skreddersy alle tekster på TV-en og `/cast`, og lås hovedsiden på bedriftsnett (`wlan0` / `eth0`) med separat Tilgangs-PIN og progressiv brute-force-sperre mens `/cast` forblir tilgjengelig via TV-ens roterende 4-sifrede Rom-PIN.

### Enhetsidentitet, MQTT / Home Assistant, Backup/Kloning & Drift
- **Innebygd MQTT + Home Assistant Auto-Discovery (100 % lokalt):** Skriv kun inn IP-adressen til din lokale MQTT-broker under *Innstillinger &rarr; Maskinvare &rarr; MQTT & Home Assistant* – Midio publiserer automatisk 12 Home Assistant-entiteter (avspilling, mute, loudness, volum, favorittkanal-velger, rom-scene/flåte-velger, EQ-profil, NRK «Spill fra start»-knapp, USB Line-In-knapp, aktiv kilde, «Nå spilles»-sensor og TV-skjermdelingsstatus) samt fysiske HDMI-CEC fjernkontroll-hendelser (`midio/<node>/event/cec`) og LWT-tilgjengelighet uten eksterne avhengigheter eller YAML.
- **Endre `.local`-enhetsnavn rett fra Admin:** Bytt vertsnavn (f.eks. fra `midio.local` til `stue.local` eller `kieran.local`) og visningsnavn atomisk på tvers av Avahi/mDNS, AirPlay, Spotify Connect, DLNA, OwnTone, oppstartsskjerm og lokalt selvsignert TLS-sertifikat (uten å røre aktive Let's Encrypt- eller MDM-sertifikater), med automatisk omdirigering til ny adresse.
- **Ett-klikks Backup (`.json`) & Direkte LAN-kloning:** Eksporter eller importer hele oppsettet som én fil, eller klon valgte kategorier (*Radiokanaler + egne logoer*, *Podkaster + lytteposisjon*, *10-bånds EQ-kurver*, *Vekkerklokker & Rom-scener*) direkte til en annen Midio-boks på nettverket.
- **Vekkerklokke med Offline-reserve, Sleep-timer, Apple HomeKit & Fysisk volumhjul:** Planlegg ukedagsalarmer med *fade-in* og innebygd lokal vekketone ved nettbortfall, innsovningstimer, HomeKit-brytere og støtte for USB-/Bluetooth-/GPIO-volumhjul.
- **Ett-klikks OTA-oppgradering med automatisk Rollback & Docker-opprydding:** Oppgrader direkte fra GitHub under *Innstillinger &rarr; System* (eller nattlig kl. 04:10) med automatisk sikkerhetskopi, `/healthz`-verifisering, rollback ved feil og automatisk opprydding av byggecache.

---

## Kom i gang på 5 minutter

Du trenger **verken skjerm, mus eller tastatur** koblet til Raspberry Pi-en.

### Alternativ 1: Ferdig «Sett i strøm»-kort (Windows & Linux – anbefalt!)

Midio har en automatisk SD-kortbygger som laster ned Raspberry Pi OS Lite (64-bit), forhåndskonfigurerer unikt enhetsnavn (`.local`), Wi-Fi, land/tidssone og legger inn hele Midio-oppsettet på kortet.

1. Sett et microSD-kort (minst 8 GB) i kortleseren på PC-en.
2. Start veiviseren:
   - **Windows 10 / 11:** Dobbeltklikk på **`deploy\pi\prepare_sd_image.bat`** *(åpner PowerShell med administratorrettigheter)*.
   - **Linux:** Kjør `sudo bash deploy/pi/prepare_sd_image.sh` i terminalen.
3. Svar på spørsmålene i veiviseren:
   - Enhetsnavn (f.eks. `midio`, `kieran`, `stue` eller `kjokken` &rarr; gir adressen `http://navn.local` allerede fra første oppstart)
   - Landskode (f.eks. `NO`, `GB`, `US`, `AU`, `SE`, `DE` – setter riktig radiopakke, tidssone og Wi-Fi-frekvenser)
   - Wi-Fi-navn (SSID), Wi-Fi-passord og ønsket Admin-PIN
   - *Innebygd skrivesikring:* Veiviseren blokkerer automatisk systemdisker og store USB-harddisker, og synkroniserer alle partisjoner trygt før utløsing.
4. Sett SD-kortet i Raspberry Pi-en og koble til strøm.
   - Midio viser oppstartsfremdriften direkte på HDMI-skjermen (hvis tilkoblet), og første gangs klargjøring tar ca. **6–10 minutter**.
5. Åpne **`http://midio.local`** (eller navnet du valgte) på mobil, nettbrett eller PC!

---

### Alternativ 2: Fra Mac (eller manuelt med Raspberry Pi Imager)

1. Skriv **Raspberry Pi OS Lite (64-bit)** til SD-kortet med **[Raspberry Pi Imager](https://www.raspberrypi.com/software/)**.
2. Velg **Edit Settings** før skriving:
   - **Hostname:** `midio` (eller ønsket romnavn – kan også endres når som helst senere i Midio Admin)
   - **Username:** `pi` + ønsket passord
   - **Wireless LAN:** Wi-Fi-navn, passord og landskode (f.eks. `NO`)
   - **Services:** Kryss av for **Enable SSH**
3. Sett kortet i Pi-en, sett i strøm og vent 1–2 minutter. Kjør deretter fra Midio-mappen i **Terminal**:
   ```bash
   tar --exclude="./build" --exclude="./node_modules" --exclude="./.git" -czf - . | ssh pi@midio.local "sudo mkdir -p /opt/midio && sudo tar -C /opt/midio -xzf - && sudo bash /opt/midio/deploy/pi/setup_pi.sh"
   ```
4. Åpne **`http://midio.local`** når installasjonen er fullført!

> **Tips – få Midio som app på telefonen:** Åpne Midio i Safari (iOS) eller Chrome (Android) og velg **«Legg til på Hjem-skjerm»**. Da starter Midio i fullskjerm med eget Hi-Fi-ikon og oppstartssplash akkurat som en innebygd app.

---

## Bruksguide – slik bruker du alle funksjonene

### 1. NRK sanntids programkort, «⟲ Start fra begynnelsen» & Podkaster
1. **Se hva som går på NRK akkurat nå & start fra begynnelsen:**
   - På NRK-kortene i **`Radio`**-fanen vises pågående sending, klokkeslett og fremdriftsstrek automatisk i sanntid.
   - Trykk **`⟲ Fra start`** på NRK-kortet (eller **`⟲ Start programmet fra begynnelsen`** i fullskjerm / på `/panel`) for å høre det pågående programmet helt fra første sekund.
2. **Søk i NRK Radio & Podkast + Apple Podcasts:**
   - Åpne **`Podkast`**-fanen for å bla i **Utforsk populære fra NRK** eller søke fritt på tvers av **NRK (`psapi.nrk.no`)** og **Apple Podcasts** – spill episoder umiddelbart med **`▶ Spill nå`** eller abonner med **`+ Følg`**.

### 2. «Midio TrueRoom» Romkorreksjon, 10-bånds Studio-EQ & Analoge VU-metere
1. **Akustisk romkorreksjon på 12 sekunder (`Midio TrueRoom`):**
   - Åpne **`Lyd & Timer`** (lydikonet nederst til høyre) på mobilen (over `https://`), velg lydutgangen du vil kalibrere, trykk **`Kalibrer rommet (12 sek)`** og hold mobilen i vanlig lytteposisjon mens sveipet måler stua og setter optimal 10-bånds korreksjonskurve automatisk.
2. **Manuell 10-bånds EQ & Automatisk Kvelds-Loudness:**
   - Finjuster de **10 vertikale frekvensspakene (`31 Hz – 16 kHz`)** eller velg ferdig profil (*Direkte*, *Varm*, *Tale*, *Natt*, *Fylde*), og aktiver gjerne **`Automatisk Kvelds-Loudness`**.
3. **Analoge Stereo VU-metere & 24-bånds Spektrumanalysator:**
   - Klikk på sporet nederst for å åpne fullskjerms «Nå spilles», og **trykk én gang på albumcoveret** (eller velg **`Cover` / `Analog VU` / `24-bånds Spekter`**) – eller velg standard TV-visualisering under **`TV`**-fanen.

### 3. Platespiller / USB Line-In, Multi-rom, Auto-Sync & Synchronized Fleet Audio
- **Platespiller / USB Line-In til hele huset:** Koble en USB-platespiller eller et USB-lydkort i Raspberry Pi-en. Under **`Innstillinger &rarr; Maskinvare &rarr; Platespiller / USB Line-In`** velger du ønsket **Rom-scene** og terskel (`-42 dBFS` standard) – så snart du legger stiften på vinylplaten våkner hele huset automatisk!
- **Multi-rom, Rom-scener & Auto-Sync:** Trykk **`Høyttalere`** nederst til høyre for å aktivere **AirPlay 2-rom**, **HDMI TV-lyd**, lokal DAC, **Bluetooth-høyttalere** og **Denne telefonen / PC-en** (*Kun her* / *Begge*), og bruk **Auto-Sync** for å synkronisere forsinkelse (ms).
- **Synchronized Fleet Audio («Grupper Midio + Kieran»):** Åpne **Flåte-knappen** øverst i topplinjen og trykk **`🔗 Grupper alle bokser`** (eller **`🔗 Synk`** på en enkelt naboboks) for å spille sample-synkront på tvers av flere Midio-bokser med **felles gruppevolum** – eller bruk *«Flytt hit»* / *«Spill også der»*, `.local`-navnebytte og direkte LAN-kloning under *Innstillinger &rarr; System*.

### 4. Dedikert Veggpanel (`/panel`) & Innebygd MQTT + Home Assistant
- **Veggpanel / Kiosk-skjerm (`/panel`):** Åpne **`https://midio.local/panel`** (eller trykk veggpanel-ikonet i topplinjen) på en iPad eller berøringsskjerm på veggen for høy-kontrast ur, Namsos Yr-vær, møteromsstatus, VU-meter, 6 store favorittfliser, rom-scener og automatisk nattdemping.
- **MQTT + Home Assistant Auto-Discovery:** Gå til **`Innstillinger &rarr; Maskinvare &rarr; MQTT & Home Assistant`**, huk av for aktivering og skriv inn IP-adressen til din lokale MQTT-broker – alle 12 entiteter og CEC-hendelser dukker opp automatisk i Home Assistant.

### 5. TV-fjernkontroll (HDMI-CEC), Yr/Kalender/Foto-kort, WebRTC & Møteroms-Wi-Fi
1. **Bruk TV-ens fjernkontroll til hverdagsradio (HDMI-CEC):**
   - Pek med din vanlige TV-fjernkontroll mot TV-en og trykk **pil venstre / høyre** for å åpne **favoritt-kanalstripen** nederst på skjermen – trykk **`OK`** for å spille, eller bruk **`CH+ / CH−`** og **`Play / Pause / Stop`**.
   - Under **`Innstillinger &rarr; Maskinvare &rarr; HDMI-CEC`** kan du slå fjernkontrollstyring og **CEC-volumsynk** av/på etter ønske.
2. **Aktiver Vær fra Yr, Kalender og Fotokarusell på TV-en:**
   - Gå til **`TV`**-fanen (som Admin) og finn kortet **TV-hvileskjerm: Vær, Kalender & Fotokarusell**:
     - **Yr-vær:** Slå på (**Namsos** er forhåndsvalgt som standard) og søk fritt etter ethvert norsk by-, bygde- eller stedsnavn direkte i søkefeltet (eller velg fra hurtiglisten).
     - **iCal-kalender:** Lim inn en privat `https://...ics`-adresse for å vise live *LEDIG / OPPTATT NÅ*-status og neste avtale på skjermen.
     - **Fotokarusell:** Last opp bilder rett fra telefonen/PC-en, eller sett inn en USB-minnepenn med en mappe kalt **`MidioPhotos`** i Raspberry Pi-en – bildene vises automatisk i full 1080p med diskret kontrastslør bak klokke og tekst.
3. **Trådløs skjermdeling & 5 GHz Møteroms-Wi-Fi:**
   - Velg mellom **Hjemmemodus** (åpen deling + *Nå spilles*-kunstvisning) og **Møteromsmodus** (roterende 4-sifret Rom-PIN + QR-velkomstskjerm).
   - Del skjerm og lyd via **AirPlay TV** (Mac/iPhone/iPad med BLE-nærhetsfyr), **Miracast / MS-MICE** (`Win + K` på Windows / Linux GNOME) eller **`https://midio.local/cast`** (sanntids `H.264` LAN WebRTC fra enhver nettleser, med *Frys bilde*).
   - Med en ekstern USB Wi-Fi-dongle kan Admin aktivere **5 GHz Møteroms-Wi-Fi** under `TV`-fanen – velg mellom **WPA2-passord** eller **Åpent gjestenett**, begge med skannbar Wi-Fi QR-kode på TV-en og **Zero Trust `nftables` LAN-isolasjon**.
4. **Nettverkslås for bedriftsnett & Tilpassbare TV-tekster:**
   - Tilpass alle overskrifter og etiketter på TV-velkomstskjermen under `TV`-fanen, og aktiver om ønskelig **Nettverkslås** (*Innstillinger &rarr; Sikkerhet*) med egen Tilgangs-PIN og progressiv brute-force-sperre.

### 6. Gyldig HTTPS-sertifikat med DNS-API (Domeneshop.no, Cloudflare m.fl.)
Vil du slippe nettleseradvarsel på lokal `https://` for PWA og skjermdeling – uten å åpne porter i ruteren?
1. Opprett en DNS `A`-peker for et underdomene du eier (f.eks. `midio.dittdomene.no`) mot Pi-ens lokale LAN-IP.
2. Gå til **`Innstillinger &rarr; Sikkerhet &rarr; HTTPS-sertifikat (Let's Encrypt DNS-API)`**, velg leverandør (**Domeneshop.no**, **Cloudflare**, **Hetzner**, **DigitalOcean**, **Porkbun**, **deSEC** eller **DuckDNS**), legg inn API-nøkkel og trykk **`Hent / Forny sertifikat nå`**.

---

## Hvilken Raspberry Pi passer?

Midio profilerer maskinvaren automatisk ved oppstart:

| Modell | Trådløst nett (Wi-Fi) | Kapasitet i Midio |
| :--- | :--- | :--- |
| **Raspberry Pi 4 eller 5** (2–8 GB) | **2,4 GHz og 5 GHz** | Full pakke inkl. 1080p HDMI-video, 1080p fotokarusell, WebRTC/AirPlay TV, 10-bånds PipeWire-EQ og raskest respons |
| **Raspberry Pi 3 Model B+** (1 GB) | **2,4 GHz og 5 GHz** | All lyd, radio, NRK/Apple podkast, 10-bånds EQ, AirPlay 2 + Bluetooth multi-rom og 720p TV |
| **Raspberry Pi 3 Model B** *(2016)* **& Zero 2 W** | **Kun 2,4 GHz** *(WPA2)* | All lyd, radio, NRK/Apple podkast, 10-bånds EQ, AirPlay 2 + Bluetooth multi-rom og 720p TV |

- **Støttede lydutganger på Pi (hver med sitt eget 10-bånds EQ-minne):** I2S Hi-Fi DAC HAT (HiFiBerry, IQaudio, Allo), USB Audio DAC, HDMI til receiver/lydplanke/TV, 3,5 mm analog AUX og trådløse Bluetooth A2DP-høyttalere.

---

## Test Midio lokalt på PC eller Mac (Simulator-modus)

Med **Docker** installert kan du kjøre hele Midio – inkludert NRK/Apple-podkastsøk, 10-bånds Studio-EQ, TV-kort, simulert AirPlay 2- og Bluetooth-multirom og avspilling direkte i nettleseren – på din egen maskin på under ett minutt:

```bash
docker compose -f docker-compose.dev.yml up -d --build
```

- Åpne **`http://127.0.0.1:8080`** i nettleseren.
- Åpne **Høyttalere** nederst til høyre og velg **`Kun her`** under *Denne telefonen / PC-en* for å lytte til ekte radiostrømmer og NRK-podkaster direkte på maskinen.
- Standard Admin-PIN i utviklingsmodus er **`1234`**.
- Stopp miljøet med `docker compose -f docker-compose.dev.yml down`.

---

## Arkitektur, Personvern & Sikkerhet

- **100 % selvhostet og offline-uavhengig UI:** Ingen skykontoer, ingen telemetri og null eksterne CDN-er, fonter eller tredjepartsskript – alt av Tailwind CSS, ikoner, kanallogoer og forhåndsvisninger bygges og leveres lokalt under streng `Content-Security-Policy` (`'self'`).
- **Herdet Zero-Trust-design:**
  - Isolerte, `read_only` Docker-containere uten root-rettigheter (`cap_drop: ALL`, `no-new-privileges`), adskilt internt databasenettverk (`db_net` uten internett-tilgang) og parameteriserte PostgreSQL-spørringer.
  - CSRF-beskyttelse på alle tilstandsendringer, streng SSRF-validering på alle eksterne strømmer, iCal-kalendere og bilde-proxyer, HMAC-SHA256 med ±150 sekunders replay-vern for Midio-flåte på LAN, Fernet-krypterte DNS-API-nøkler, progressiv brute-force-sperre på alle PIN-koder og kjernebasert **`nftables` Zero Trust LAN-isolasjon** via smale, root-eide sudoers-hooks (`manage_hotspot.py`, `rename_device.py`) uten shell-ekspansjon.
  - Dedikert `midio-hostd` vertstjeneste som styrer PipeWire (`libpipewire-module-filter-chain` 10-bånds TrueRoom/biquad EQ, 24 dB/okt Linkwitz-Riley 2.1 Subwoofer-delefilter, sanntids `pw-record` Stereo VU/24-bånds RTA & automatisk USB Line-In nål-ned-ruting), Chromaprint `fpcalc` (`Vinyl-ID` AcoustID), Linux CD-ROM `ioctl` / `cdparanoia` (MusicBrainz DiscID CD-spiller & tapsfri FLAC-ripper), `rtl_fm` & `welle-cli` (offline luftbåren DAB+/FM & automatisk nød-beredskap), `squeezelite`, BlueZ (`btmgmt` / A2DP / BLE-fyr), `cec-ctl` / `cec-follower` (`/dev/cec0` + `vc4-hdmi` `rc_core` TV-fjernkontroll inn & strømstyring), innebygd stdlib MQTT v3.1.1-bro (Home Assistant Auto-Discovery), `mpv` IPC, `shairport-sync` (AirPlay 2), `librespot` (Spotify Connect), `OwnTone` (AirPlay 2 & Multi-Pi RAOP master-klokke & utsender), GStreamer `webrtcbin`/`kmssink` (sanntids `H.264` LAN WebRTC `/cast`), direkte `/dev/fb0` + DRM/KMS-koordinering, `UxPlay` / `gmediarender` (TV), `NetworkManager` USB Hotspot, Avahi (`_midio._tcp`) og `HAP-python` (HomeKit) over en lokal UNIX-socket.
