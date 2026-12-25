<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Midio" width="112" height="112" />
</p>

<h1 align="center">Midio</h1>

<p align="center">
  <strong>Gjør en Raspberry Pi om til et komplett, selvhostet Hi-Fi-, Multi-rom-, Lydbok-, Kino/DVD-, Vinyl-, CD-, DAB+/FM-, Veggpanel-, Smarthjem- og WireGuard-Gateway-system for hele hjemmet, hytta og møterommet.</strong><br/>
  5 Signaturtemaer &amp; Modulær Startside &bull; Midio TrueRoom &amp; 2.1 Linkwitz-Riley Subwoofer-delefilter &bull; Analoge VU-metere, 24-bånds/3D RTA &amp; Live Lyrics &bull; Lydbok-arkiv (`.m4b`, Profiler, Offline-mobil &amp; CD&rarr;M4B) &bull; Film- &amp; USB DVD-kino (TV/Mobil-strømming, DVD&rarr;MKV &amp; Kinolys) &bull; Vinyl-ID &amp; Vinyl-Studio (LP&rarr;FLAC) &bull; USB CD-spiller &amp; Auto-FLAC-Ripper &bull; DAB+/FM Offline-beredskap (RTL-SDR) &bull; 20 FPS Musikklys (Home Assistant, Hue, Twinkly &amp; WLED) + Nordiske Lydlandskap &bull; Hus-Intercom (Lokal Norsk TTS) &amp; «Følg meg i huset» &bull; WireGuard VPN-klient &amp; LAN-Gateway &bull; Multi-Pi Fleet Audio
</p>

---

Har du gode høyttalere, en stereo-forsterker, en Bluetooth-høyttaler eller en TV du vil gjøre moderne og trådløs? **Midio** forvandler en Raspberry Pi (3, 4 eller 5) til en lynrask mediespiller og hjemmesentral med skandinavisk Hi-Fi-grensesnitt som hele husstanden styrer rett fra mobilen, nettbrettet, PC-en – eller med den vanlige **TV-fjernkontrollen** – helt uten apper fra App Store, brukerkontoer, skybinding, abonnementer eller reklame.

Grensesnittet er **tospråklig (Norsk & Engelsk)** med øyeblikkelig språkbytte (`NO | EN`) uten at avspillingen stopper, og kommer med **5 gjennomarbeidede signaturtemaer** (*Spatial Audio*, *Nordic Minimal*, *Vintage Hi-Fi Rack*, *Roon-stil* og *Bento Dashboard*) samt fritt tilpassbar startside og bunnmeny per skjerm.

<p align="center">
  <img src="docs/midio-arkitektur.jpg" alt="Midio – Slik henger alt sammen" width="100%" />
</p>

---

## Hva gjør Midio unikt?

Midio kombinerer funksjoner kommersielle lukkede systemer (som Sonos, HomePod, Apple TV, Chromecast og vanlige streamere) enten låser inne i egne økosystemer eller rett og slett ikke støtter:

1. **Hybrid Multi-rom + Synchronized Fleet Audio («Grupper Midio + Kieran») & mikrofonbasert Auto-Sync:**
   Par en hvilken som helst Bluetooth-høyttaler rett i nettleseren og **knytt den til et AirPlay 2-rom**, velg **HDMI TV-lyd**, eller trykk **`🔗 Grupper alle bokser`** i Flåte-menyen for å koble flere Midio-bokser på lokalnettet (f.eks. `midio.local` + `kieran.local`) inn på én felles, sample-synkronisert **OwnTone RAOP master-klokke** med **felles gruppevolum** – akkurat som Sonos, helt lokalt. Innebygd **akustisk mikrofon-kalibrering (Auto-Sync)** nullstiller i tillegg lydforsinkelsen (ms) mellom rommene automatisk med mobilens mikrofon.
2. **«Midio TrueRoom» Akustisk Romkorreksjon + Ekte 24 dB/okt Linkwitz-Riley 2.1 Subwoofer-delefilter i PipeWire:**
   Trykk **`Kalibrer rommet (12 sek)`**, hold telefonen der du pleier å sitte mens høyttalerne spiller et 12-sekunders logaritmisk Farina-frekvenssveip (`28 Hz – 17,5 kHz`), og la Midio automatisk beregne en skreddersydd **10-bånds PipeWire biquad korreksjonskurve** per lydutgang. Har du en egen utgang til aktiv subwoofer (f.eks. 3,5 mm AUX eller ekstra USB-DAC)? PipeWire kjører et ekte **24 dB/okt Linkwitz-Riley (`LR4`) 2.1 delefilter (`40–120 Hz`)** som avlaster bokhyllehøyttalerne med høypass og sender lavpass med **`0° / 180°` fasevender**, separat nivå og individuell **TrueRoom sub-romkorreksjon** til subwooferen.
3. **5 Signaturtemaer, Tilpassbar Modulær Startside, Analoge VU-metere, 24-bånds/3D RTA & `Live Lyrics`:**
   Velg visuell stil (*Spatial*, *Nordic*, *Hi-Fi Rack*, *Roon* eller *Bento*), bestem selv hvilke moduler og faner hver telefon eller kjøkken-iPad skal vise (med automatisk skjuling av frakoblede fysiske kilder), og bytt mellom varmt bakgrunnsbelyste **analoge stereo nåle-VU-metere**, **24-bånds / 3D sanntids frekvensspekter (RTA)** og **rullende sangtekster (`Live Lyrics`)** på mobil og TV.
4. **Komplett Lydbok-arkiv (`.m4b` & NAS) med Husstandsprofiler, Offline-flymodus på mobil & Flerplate CD&rarr;M4B-ripper:**
   Lytt til kapitteldelte `.m4b`- og mappebaserte lydbøker med egne profiler per familiemedlem, *Smart Auto-Rewind*, hastighetsvalg og sleep-timer ved *«Slutten av kapittelet»*. Last ned lydbøker for **100 % offline avspilling på iPhone/Android/iPad** på flyet eller fjellet med automatisk bokmerkesynk når du er hjemme igjen – eller ripp fysiske lydbok-CD-er (flere plater) rett til én kapitteldelt `.m4b`-bok!
5. **Komplett Film- & USB DVD-kino på TV og Mobil – med DVD&rarr;MKV-ripping og Automatisk Kinolys:**
   Spill filmer og serier (`.mkv`, `.mp4`, `.avi`, `.mpg`, DVD-mapper) fra lokal lagring eller SMB/NFS NAS både på **HDMI-TV** og direkte i **nettleseren på mobil/nettbrett** (med HLS/remux og WebVTT-undertekster). Sett en fysisk DVD i et USB DVD-drev for direkte visning eller **tapsfri ripping med kapitler til `.mkv`**, mens Midio automatisk demper stuebelysningen til kinomodus!
6. **Platespiller («Vinyl-ID» & `LP -> FLAC` Studio), USB CD-spiller, RTL-SDR DAB+/FM & Direkte SMB/NFS NAS:**
   - **Platespiller + Vinyl-ID + Vinyl-Studio:** Automatisk nål-ned oppstart (`-42 dBFS`), 8-sekunders **Chromaprint/AcoustID** LP-gjenkjenning med cover og sangtekst på TV-en, samt **Vinyl/Kassett-Studio** som tar opp hele platesider til tapsfri FLAC med automatisk sporoppdeling.
   - **USB CD-spiller:** MusicBrainz DiscID + Cover Art Archive – spill direkte i hele huset (`16-bit / 44.1 kHz`) eller ripp automatisk til FLAC (lokalt eller rett til skrivbar SMB/NFS NAS).
   - **NRK sanntids programkort, «⟲ Fra start» & DAB+/FM Offline-beredskap (`RTL2832U`):** Start pågående NRK-sending fra første sekund (3-timers HLS DVR), eller motta ekte luftbåren DAB+ og FM helt uten internett – inkludert automatisk nød-fallback ved nettbortfall.
7. **20 FPS Levende Musikklys (Home Assistant, Philips Hue, Twinkly & WLED), Lydlandskap, Hus-Intercom & «Følg meg»:**
   Ett-trykks **Rom-stemninger** i topplinjen, 20 FPS takt-synkronisert musikkbelysning med automatisk Home Assistant LAN-oppdagelse og visuell lampevelger, offline **Nordiske Lydlandskap** (*Peis*, *Kystregn*, *Nattskog*, *Vinylvarme*), **Hus-Intercom** med lokal norsk **Piper TTS**-talesyntese, og **«Følg meg i huset»** (Bluetooth nærhets-handoff).
8. **Innebygd WireGuard VPN-klient & Zero Trust LAN-Gateway + 5 GHz Møteroms-Wi-Fi & DNS-01 HTTPS:**
   Last inn en ferdig WireGuard `.conf`-fil rett i nettleseren for å koble Midio til ditt eget hjemme-/hytte-VPN eller en VPN-leverandør – og aktiver valgfritt **LAN-Gateway** (med Kill-Switch, DNS-videresending og modus for *«Kun Gateway for andre enheter»*) slik at Apple TV, Smart-TV, PC eller mobil på lokalnettet kan bruke WireGuard-tunnelen helt uten egen VPN-app!

---

## Full funksjonsoversikt

### 1. Utseende, 5 Signaturtemaer & Modulær Startside
- **5 gjennomarbeidede temaer:** Bytt øyeblikkelig mellom **Spatial Audio** (mørkt glass og dybde), **Nordic Minimal** (lys/dempet skandinavisk ro), **Vintage Hi-Fi Rack** (børstet metall og varme VU-detaljer), **Roon-stil** (redaksjonell typografi og fokus på albumkunst) og **Bento Dashboard** (oversiktlige kortruter).
- **Tilpassbar startside og bunnmeny (`Tilpass Hjem & Dock`):**
  - Velg ferdige oppsett (*Rolig standard*, *Minimal radio*, *Kjøkken & Familie*, *Hi-Fi-entusiast*) eller skru enkeltmoduler av/på i valgfri rekkefølge med **Full** eller **Halv** bredde (*Spiller nå*, *Fortsett der du slapp*, *Favorittkanaler*, *Tilkoblede lydkilder*, *Analogt Stereo VU-meter*, *Stemning & Romlys*, *Podkasthylle*, *Klokke/Yr/Kalender* og *Hurtig-Intercom*).
  - Velg hvilke faner som vises i bunnmenyen per enhet (lagres lokalt på skjermen, eller som felles husstandsstandard av Admin), og skjul automatisk frakoblede fysiske kilder (CD, DVD, Vinyl, DAB+, NAS) når de ikke er i bruk.

### 2. Radio, NRK «Spill fra start», DAB+/FM (RTL-SDR) & Podkaster
- **Direkteradio for 25+ land med sanntids låtmetadata & albumcover:** Viser sanntids **artist, låttittel, program og høyoppløselig albumcover** fra NRK (40+ riks- og distriktskanaler), kommersielle kanaler (P4, Radio Norge, Radio Rock, Vinyl, BBC, NPR, KEXP, ABC, CBC m.fl.) og universelle ICY-strømmer – inkludert ferdige landspakker, søk i 30 000+ globale kanaler (Radio-Browser), egne strømme-URL-er, låthistorikk og **Husets favoritter** (`★`).
- **NRK sanntids programvisning & «⟲ Start programmet fra begynnelsen»:** Se direkte på NRK-kortene hva som sendes *akkurat nå* med klokkeslett og fremdriftslinje, og trykk **`⟲ Fra start`** for å spille pågående sending fra første sekund (via NRK `psapi` On-Demand eller 3-timers HLS DVR-buffer).
- **Luftbåren DAB+ og FM uten internett (USB RTL-SDR):** Med en rimelig `RTL2832U` USB-antennepinne mottar Midio ekte DAB+ (`welle-cli`) og FM (`rtl_fm`) lokalt, med kanalsøk og valgfri **automatisk nød-fallback** dersom internettforbindelsen faller ut.
- **Samlet NRK Radio/Podkast (`psapi.nrk.no`) & Apple Podcasts:** Søk i serier og enkeltepisoder, bla i *Populære fra NRK*, lim inn delingslenker fra `radio.nrk.no`, Apple Podcasts eller RSS, og fortsett sømløst der du slapp.

### 3. Lydbok-arkiv (`.m4b`), Profiler, Offline-mobil & CD&rarr;M4B
- **Dedikert Lydbok-bibliotek:** Støtter kapitteldelte `.m4b`-filer og flerfils lydbokmapper (`.mp3`, `.m4a`, `.flac`, `.opus` med `metadata.opf` / innebygde omslag og beskrivelser) fra både lokal lagring og montert SMB/NFS NAS.
- **Individuelle lytteprofiler & Smart Auto-Rewind:** Hvert familiemedlem har sin egen fremdrift, bokmerker og avspillingshastighet (`0.75x – 2.0x`). Etter lengre pauser spoler Midio automatisk noen sekunder tilbake så du finner tråden, og sleep-timeren har eget valg for **«Ved slutten av kapittelet»**.
- **Offline-modus på reise (`✈️ På farten`):** Last ned lydbøker direkte til nettleserens lokale lagring (IndexedDB + Service Worker HTTP 206 Range-strømming, med automatisk AAC-kompatibilitet for iOS Safari). Lytt helt uten dekning på fly eller hytte – lytteposisjon og bokmerker synkroniseres automatisk tilbake (nyeste tidsstempel vinner) når du er på Wi-Fi igjen.
- **Fysisk Lydbok-CD til `.m4b`-ripper:** Sett inn én eller flere CD-plater fra en lydbokboks – Midio ripper platene etter tur og syr dem sammen til én ferdig kapitteldelt `.m4b`-lydbok i arkivet.

### 4. Film- & USB DVD-kino (HDMI-TV, Mobilstrømming, DVD&rarr;MKV & Kinolys)
- **Multi-format film- og seriekatalog:** Indekserer `.mkv`, `.mp4`, `.m4v`, `.avi`, `.mpg`/`.mpeg`, `.webm` og DVD-mapper fra lokal lagring og SMB/NFS NAS – med smart filnavn- og serie/sesong-tolkning (`S01E02`), `.nfo`-lesing, automatisk plakathenting og per-profil *«Fortsett der du slapp»*.
- **Spill på HDMI-TV eller direkte på mobil/nettbrett/PC:**
  - På **HDMI-TV** avspilles filmen maskinvareakselerert i fullskjerm med valg av lydspor, undertekster og kapitler rett fra mobilen eller TV-fjernkontrollen (HDMI-CEC).
  - I **nettleseren** strømmes filmen direkte via sanntids `ffmpeg` remux/transkode og adaptiv HLS for iOS/Android – komplett med konverterte **WebVTT-undertekster** (fra `.srt`, `.ass` og innebygde spor) som følger spoling på sekundet.
- **USB DVD-ROM-spiller & DVD&rarr;MKV-ripper:** Oppdager innsatt DVD automatisk på Hjem- og TV-skjermen (med tittel-/kapitteloversikt via `lsdvd` + `libdvdnav`/`libdvdcss`), lar deg spille platen direkte på TV eller i nettleser, eller **rippe hovedfilmen / valgt tittel tapsfritt med kapitler til `.mkv`** (lokalt eller direkte til NAS).
- **Kinolys & Action-effekter:** Kan automatisk dempe tilkoblede smarthjem-lys til varm kinobelysning ved filmstart, heve lyset mykt ved pause og gi valgfrie sanntids lysimpulser ved eksplosjoner og actionscener.

### 5. Vinyl-ID, Vinyl/Kassett-Studio (`LP -> FLAC`), USB CD & Nettverkslagring (SMB/NFS)
- **Platespiller / USB Line-In med Vinyl-ID & Vinyl-Studio:**
  - Passiv signalstart (`-42 dBFS`) vekker valgt **Rom-scene** automatisk når stiften treffer platen, identifiserer utgivelsen via **Chromaprint (`fpcalc` / AcoustID)** med LP-cover og sangtekst, og stopper ved stillhet.
  - **Vinyl/Kassett-Studio:** Digitaliser LP-plater og kassetter til tapsfri FLAC i biblioteket med automatisk sporoppdeling ved rillestillhet.
- **USB CD-spiller & Auto-FLAC-Ripper:** Slår opp CD-en via MusicBrainz DiscID + Cover Art Archive for direkte avspilling (inkl. shuffle/repeat og valg av enkeltspor via HDMI-CEC) eller tapsfri `cdparanoia` &rarr; FLAC-ripping til lokal disk eller NAS.
- **Direkte SMB/CIFS & NFS-montering + Navidrome/Subsonic/Jellyfin & Squeezelite:**
  - Monter delte nettverksmapper (SMB med gjest eller passord, samt NFS) separat for **Musikk**, **Lydbøker** og **Filmer & Serier** under *Innstillinger &rarr; Lagring* – med automatisk selvreparasjon av nettverksmonteringer, planlagt/manuell medieskanning og mulighet til å flytte eller slette mediefiler mellom lokal lagring og NAS.
  - Full støtte for direkte oppslag i **Navidrome / OpenSubsonic / Subsonic / Jellyfin** samt innebygd **Squeezelite**-mottaker for Lyrion Music Server.

### 6. Spillerpanel, Midio TrueRoom, 2.1 Delefilter, Multi-rom & Fleet Audio
- **Midio TrueRoom (12 sek) + 10-bånds Studio-EQ per utgang + Kvelds-Loudness:** Fasevennlig 10-bånds PipeWire-korreksjon (`31 Hz – 16 kHz`) med individuelt minne per lydutgang (`HDMI`, `I2S DAC`, `USB DAC`, `AUX`, hver `Bluetooth-høyttaler`), sanntids SVG-kurve og automatisk Fletcher-Munson kvelds-loudness.
- **24 dB/okt Linkwitz-Riley (`LR4`) 2.1 Subwoofer-delefilter:** Ekte høypass/lavpass-deling (`40–120 Hz`), `0° / 180°` fasevender og egen TrueRoom-kalibrering for separat aktiv subwoofer-utgang.
- **Multi-rom, Akustisk Auto-Sync & Synchronized Fleet Audio:** Kombiner AirPlay 2-høyttalere (med persistent volumminne per høyttaler), Bluetooth-høyttalere, HDMI TV, lokal DAC, avspilling direkte på egen telefon/PC (*Kun her* / *Begge*) og sample-synkronisert gruppering av flere Midio-bokser på LAN (`_midio._tcp`).

### 7. Levende Atmosfære (20 FPS Musikklys & Lydlandskap), Intercom & «Følg meg»
- **1-trykks Rom-stemninger & 20 FPS Sanntids Musikklys:**
  - Velg romstemning rett fra topplinjen (*Peiskos*, *Regnværsro*, *Nattskog*, *Vinyl Lounge*, *Følg musikken*, *Fest & Rytme* m.fl.).
  - Styrer **Home Assistant-lys** (med automatisk LAN-oppdagelse, visuell lampevelger, Zigbee-batching med `transition=0` og taktsynkronisert farge-/hvitpuls uten utvasking), **Philips Hue Bridge**, **Twinkly** (20 FPS romlig UDP sanntidsstrømming) og **WLED** via adaptiv AGC- og bass/rytme-detektor.
- **Offline Nordiske Lydlandskap:** Innebygd prosedyregenerert og sømløs natur-/peislyd som kan spilles alene eller sendes synkront til AirPlay 2-rom.
- **Hus-Intercom (med lokal norsk Piper TTS) & «Følg meg i huset»:** Send talemeldinger (innspilt fra mikrofon eller lest opp lokalt med norsk talesyntese) til dette rommet eller alle sammenkoblede Midio-bokser med myk lyd-ducking, og la Bluetooth nærhetsmåling flytte musikken automatisk etter deg i huset.

### 8. WireGuard VPN-klient & Zero Trust LAN-Gateway
- **Last inn ferdig WireGuard `.conf`-fil på sekunder:**
  - Last opp en `.conf`-fil eller lim inn konfigurasjonen direkte under **`Innstillinger -> Sikkerhet & VPN -> WireGuard VPN-klient & LAN-Gateway`**.
  - Kompatibel med standard WireGuard-profiler fra bl.a. PiVPN, `wg-easy`, UniFi, pfSense/OPNsense, MikroTik, Fritz!Box, Tailscale/Headscale-eksport, Mullvad og ProtonVPN (både IPv4, dual-stack IPv4/IPv6, full-tunnel `0.0.0.0/0` og split-tunnel).
  - **Streng Zero Trust `.conf`-vask:** Eventuelle `PreUp`/`PostUp`/`PreDown`/`PostDown`/`SaveConfig`-skript strippes automatisk før tunnelen startes slik at opplastede filer aldri kan kjøre vilkårlige shell-kommandoer, og `PrivateKey`/`PresharedKey` lagres kun med `0600`-rettigheter og eksponeres aldri tilbake til API eller nettleser.
- **Bruk Midio som WireGuard-Gateway for andre enheter på lokalnettet:**
  - Slå på **`Aktiver LAN-Gateway`** for å dele WireGuard-forbindelsen med Apple TV, Smart-TV, spillkonsoll, Mac/PC eller mobil på lokalnettet – helt uten å installere VPN-klient på hver enkelt enhet.
  - Sett kun **Ruter / Standard Gateway** (og **DNS**) på ønsket enhet til Midios lokale IP-adresse (vises ferdig i et eget oppsettkort med ett-klikks kopiering). Midio håndterer kjerne-videresending, `nftables` Masquerade/NAT, automatisk TCP MSS-tilpasning (`rt mtu` mot MTU-heng), `DOCKER-USER`-integrasjon og automatisk DNS-videresending gjennom tunnelen.
  - **To fleksible rutingsmoduser:**
    1. **Hele boksen + Gateway:** Både Midio selv og enheter som bruker Midio som Gateway rutes gjennom WireGuard (perfekt f.eks. i feriehus i utlandet koblet mot norsk WireGuard hjemme slik at både Midios NRK-radio og Apple TV får norsk tilkobling).
    2. **Kun Gateway for andre enheter:** Midios egen trafikk (NRK Radio, AirPlay 2, NAS, Home Assistant) går direkte på lokalnettet helt utenom VPN, mens kun enheter på lokalnettet som peker sin Gateway til Midio rutes gjennom WireGuard-tunnelen (via dedikert kjerne-rutetabell `51821` og `fwmark`).
  - **Innebygd Gateway Kill-Switch & Innkommende vern:** Blokkerer automatisk ukryptert WAN- og IPv6-lekkasje fra Gateway-klienter dersom VPN-tunnelen skulle falle ned, og blokkerer uønskede innkommende tilkoblinger fra kommersielle VPN-nett som standard (med eget valg for å tillate innkommende tilgang over ditt eget Hjemme-/Hytte-VPN).

### 9. Veggpanel (`/panel`), Fest-Jukebox (`/jukebox`), Trådløs TV (`/cast`), 5 GHz Hotspot & Drift
- **Veggpanel (`/panel`) & Fest-Jukebox (`/jukebox`):** Høy-kontrast berøringspanel med klokke, Yr-vær (Namsos standard + hele Kartverkets stedsnavnregister), iCal-kalender, VU-meter, Intercom og automatisk nattdemping – samt sosial selskapsmodus med QR-kode på TV-en hvor gjester stemmer frem låter i køen.
- **Trådløs Møteroms- & Stue-TV (`/cast`), AirPlay TV, Miracast & 5 GHz USB Hotspot:** Sanntids `H.264` LAN WebRTC til `kmssink`, AirPlay TV med BLE-nærhetsfyr, Windows/Linux Miracast (`Win + K`), 1080p fotokarusell (`MidioPhotos` USB Plug-and-Play), HDMI-CEC fjernkontroll inn, og valgfritt **5 GHz Møteroms-Wi-Fi** via USB-dongle med `nftables` Zero Trust LAN-isolasjon.
- **MQTT / Home Assistant Auto-Discovery, DNS-01 HTTPS, Backup/Kloning & OTA Rollback:** Lokal MQTT-bro uten YAML, gyldig Let's Encrypt TLS på lukket LAN via DNS-01 (**Domeneshop.no**, **Cloudflare**, **Hetzner**, **DigitalOcean**, **Porkbun**, **deSEC**, **DuckDNS**), `.local`-navnebytte, direkte LAN-kloning, Nettverkslås med progressiv brute-force-sperre og ett-klikks GitHub OTA-oppdatering med automatisk tilbakerulling og Docker-opprydding.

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

> **Tips – få Midio som app på telefonen (med offline-lydbøker):** Åpne Midio over `https://` i Safari (iOS) eller Chrome (Android) og velg **«Legg til på Hjem-skjerm»**. Da starter Midio i fullskjerm med eget Hi-Fi-ikon, oppstartssplash og lokal offline-avspilling av nedlastede lydbøker.

---

## Bruksguide – slik bruker du de viktigste funksjonene

### 1. Tilpass Tema, Startside & Bunnmeny
- Trykk **`Tilpass Hjem`** øverst på startsiden (eller gå til **`Innstillinger -> Utseende & Startside`**) for å bytte mellom de **5 signaturtemaene**, velge hurtigoppsett eller slå enkeltmoduler og faner i bunnmenyen av/på for akkurat denne skjermen.

### 2. WireGuard VPN-klient & LAN-Gateway for andre enheter
1. Åpne **`Innstillinger -> Sikkerhet & VPN`** og finn kortet **WireGuard VPN-klient & LAN-Gateway**.
2. **Last inn konfigurasjon:** Velg en ferdig `.conf`-fil fra VPN-serveren eller leverandøren din (eller lim inn teksten direkte), gi profilen et valgfritt navn og trykk **`Last inn WireGuard-konfigurasjon`**.
3. **Del forbindelsen som LAN-Gateway (valgfritt):**
   - Huk av for **`Aktiver LAN-Gateway`**, velg om **Hele boksen + Gateway** eller **Kun Gateway for andre enheter** skal rutes gjennom tunnelen, og trykk **`Lagre ruting & Gateway`**.
   - På enheten på lokalnettet som skal bruke VPN-forbindelsen (f.eks. en Apple TV, Smart-TV, PC eller mobil): bytt IP-oppsett fra DHCP til **Manuelt / Statisk**, behold en ledig IP på lokalnettet, og sett både **Ruter / Standard Gateway** og **DNS** til Midios lokale IP-adresse som vises i det grønne veiledningskortet.

### 3. Lydbøker, Offline-nedlasting & Flerplate CD&rarr;M4B
- **Spill & last ned offline:** Åpne **`Lydbok`**-fanen, velg lytteprofil øverst, og trykk på en bok for kapitteloversikt, hastighet eller **`Last ned for offline-bruk`** på mobilen.
- **Koble til NAS eller ripp Lydbok-CD:** Under **`Innstillinger -> Lagring (SMB & NAS)`** kan du koble til en delt SMB/NFS-lydbokmappe, og når en CD står i USB-drevet kan du rippe én eller flere plater direkte til en kapitteldelt `.m4b`-lydbok.

### 4. Filmer, Serier & USB DVD-kino
- **Koble til filmmappe eller sett inn DVD:** Gå til **`TV -> 🎬 Filmer & DVD`** (og koble gjerne til en SMB/NFS-filmmappe under *Innstillinger -> Lagring*). Sett inn en fysisk DVD i et USB DVD-drev for å spille platen direkte på **HDMI-TV** eller **i nettleseren**, eller trykk **`Ripp DVD til MKV`** for å lagre filmen med kapitler i biblioteket.

### 5. «Midio TrueRoom», 2.1 Subwoofer-delefilter, Multi-rom & Rom-stemninger
- **Romkorreksjon & EQ:** Åpne **`Lyd & Timer -> Studio-EQ, Romkorreksjon & 2.1 Delefilter`** for 12-sekunders **TrueRoom**-måling, 10-bånds grafisk EQ per utgang og 24 dB/okt Linkwitz-Riley subwoofer-deling.
- **20 FPS Musikklys & Rom-stemninger:** Koble til **Home Assistant**, **Philips Hue**, **Twinkly** eller **WLED** under **`Innstillinger -> Smarthjem`**, og bytt stemning eller aktiver takt-synkronisert musikklys med ett trykk fra stemningsknappen i topplinjen.
- **Multi-rom & Flåte-gruppering:** Trykk **`Høyttalere`** for AirPlay 2, Bluetooth, HDMI TV og *Auto-Sync*, eller bruk **Flåte-knappen** i topplinjen for sample-synkronisert avspilling og Hus-Intercom på tvers av flere Midio-bokser.

### 6. TV-fjernkontroll (HDMI-CEC), Yr/Kalender/Foto-kort, WebRTC (`/cast`), 5 GHz Hotspot & HTTPS
- **TV-hvileskjerm & Skjermdeling:** Under **`TV`**-fanen styrer du Yr-vær (Namsos standard), iCal-kalender, 1080p fotokarusell (`MidioPhotos` på USB), **Hjemmemodus / Møteromsmodus** (roterende 4-sifret PIN), `/cast` WebRTC, AirPlay TV, Miracast og **5 GHz Møteroms-Wi-Fi** via USB-dongle.
- **Gyldig HTTPS uten åpne porter:** Gå til **`Innstillinger -> Sikkerhet & VPN -> HTTPS-sertifikat (Let's Encrypt DNS-API)`**, velg DNS-leverandør (f.eks. **Domeneshop.no** eller **Cloudflare**) og hent ekte TLS-sertifikat for ditt lokale domene.

---

## Hvilken Raspberry Pi passer?

Midio profilerer maskinvaren automatisk ved oppstart:

| Modell | Trådløst nett (Wi-Fi) | Kapasitet i Midio |
| :--- | :--- | :--- |
| **Raspberry Pi 4 eller 5** (2–8 GB) | **2,4 GHz og 5 GHz** | Full pakke inkl. 1080p HDMI-kino/DVD, mobil HLS-videostrømming, 1080p fotokarusell, WebRTC/AirPlay TV, WireGuard LAN-Gateway med høy ytelse, lokal Piper TTS og 10-bånds PipeWire-EQ |
| **Raspberry Pi 3 Model B+** (1 GB) | **2,4 GHz og 5 GHz** | All lyd, radio, NRK/Apple podkast, lydbøker, 10-bånds EQ, AirPlay 2 + Bluetooth multi-rom, WireGuard VPN/Gateway og 720p TV |
| **Raspberry Pi 3 Model B** *(2016)* **& Zero 2 W** | **Kun 2,4 GHz** *(WPA2)* | All lyd, radio, NRK/Apple podkast, lydbøker, 10-bånds EQ, AirPlay 2 + Bluetooth multi-rom, WireGuard VPN/Gateway og 720p TV |

- **Støttede lydutganger på Pi (hver med sitt eget 10-bånds TrueRoom/EQ-minne):** I2S Hi-Fi DAC HAT (HiFiBerry, IQaudio, Allo), USB Audio DAC, HDMI til receiver/lydplanke/TV, 3,5 mm analog AUX (også som dedikert 2.1 subwoofer-utgang) og trådløse Bluetooth A2DP-høyttalere.

---

## Test Midio lokalt på PC eller Mac (Simulator-modus)

Med **Docker** installert kan du kjøre hele Midio – inkludert de 5 signaturtemaene, NRK/Apple-podkastsøk, lydbøker, filmkatalog, 10-bånds Studio-EQ, TV-kort, simulert WireGuard VPN-klient/Gateway, AirPlay 2/Bluetooth-multirom og avspilling direkte i nettleseren – på din egen maskin på under ett minutt:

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
  - CSRF-beskyttelse (`X-CSRF-Token` + `Sec-Fetch-Site`) på alle tilstandsendringer, streng SSRF-validering på eksterne strømmer, iCal-kalendere, smarthjem-broer og bilde-proxyer, HMAC-SHA256 med replay-vern for Midio-flåte på LAN, Fernet-krypterte API-/NAS-nøkler, progressiv brute-force-sperre på alle PIN-koder og kjernebasert **`nftables` Zero Trust brannmurstyring** via smale, root-eide sudoers-hooks (`manage_wireguard.py`, `manage_hotspot.py`, `manage_audiobook_nas.py`, `rename_device.py`) uten shell-ekspansjon (inkl. automatisk stripping av `PreUp`/`PostUp`-skript i opplastede WireGuard `.conf`-filer).
  - Dedikert `midio-hostd` vertstjeneste som styrer PipeWire (`libpipewire-module-filter-chain` 10-bånds TrueRoom/biquad EQ, 24 dB/okt Linkwitz-Riley 2.1 Subwoofer-delefilter, sanntids Stereo VU/24-bånds RTA & USB Line-In nål-ned-ruting), `ffmpeg`/HLS film- og lydbokmotor, `lsdvd`/`libdvdnav`/`libdvdcss` (DVD-spiller & MKV-ripper), Chromaprint `fpcalc` (`Vinyl-ID` & `LP -> FLAC`), `cdparanoia` (CD-spiller, FLAC-ripper & `CD -> M4B`), `rtl_fm` & `welle-cli` (DAB+/FM), lokal norsk `piper-tts` (Intercom), 20 FPS musikklysmotor (Home Assistant, Hue, Twinkly UDP & WLED), `squeezelite`, BlueZ (`btmgmt` / A2DP / BLE-nærhet), `cec-ctl` / `cec-follower` (`/dev/cec0`), innebygd stdlib MQTT v3.1.1-bro, `mpv` IPC, `shairport-sync` (AirPlay 2), `librespot` (Spotify Connect), `OwnTone` (AirPlay 2 & Multi-Pi RAOP master-klokke), GStreamer `webrtcbin`/`kmssink` (`/cast`), `UxPlay` / `gmediarender`, `NetworkManager` USB Hotspot, **WireGuard (`wg` / `wg-quick` + `nftables` LAN-Gateway)**, Avahi (`_midio._tcp`) og `HAP-python` (HomeKit) over en lokal UNIX-socket.
