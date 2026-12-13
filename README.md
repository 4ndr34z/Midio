<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Midio" width="112" height="112" />
</p>

<h1 align="center">Midio</h1>

<p align="center">
  <strong>Gjør en Raspberry Pi om til et komplett, selvhostet Hi-Fi-, Multi-rom- og TV-system for hele hjemmet og møterommet.</strong><br/>
  AirPlay 2 + Bluetooth + HDMI Multi-rom (Auto-Sync) &bull; Globale Radiopakker &bull; Apple Podcasts &bull; Spotify Connect &bull; WebRTC / AirPlay / Miracast TV &bull; Zero Trust Møteroms-Wi-Fi &bull; Let's Encrypt DNS-01
</p>

---

Har du gode høyttalere, en stereo-forsterker, en Bluetooth-høyttaler eller en TV du vil gjøre moderne og trådløs? **Midio** forvandler en Raspberry Pi (3, 4 eller 5) til en lynrask mediespiller som hele husstanden styrer rett fra mobilen, nettbrettet eller PC-en – helt uten apper fra App Store, brukerkontoer, skybinding, abonnementer eller reklame.

Grensesnittet er **tospråklig (Norsk & Engelsk)** med øyeblikkelig språkbytte (`NO | EN`) uten at musikken stopper.

<p align="center">
  <img src="docs/midio-arkitektur.jpg" alt="Midio – Slik henger alt sammen" width="100%" />
</p>

---

## Hva gjør Midio unikt?

Midio kombinerer ting kommersielle lukkede systemer (som Sonos, HomePod, Chromecast og vanlige streamere) enten låser inne i egne økosystemer eller rett og slett ikke støtter:

1. **Hybrid Multi-rom med sample-nøyaktig synkronisering & mikrofon-autokalibrering:**
   Par en hvilken som helst Bluetooth-høyttaler rett i nettleseren og **knytt den til et AirPlay 2-rom** (f.eks. *Kjøkken* eller *Soverom*), eller velg **HDMI TV-lyd** som egen høyttaler. Alle utganger (HDMI, lokal DAC, Bluetooth og AirPlay 2) drives over en felles PCM-buss med **OwnTone master-klokke** – og med innebygd **akustisk mikrofon-kalibrering (Auto-Sync)** kan du bruke mikrofonen på mobilen eller PC-en til å måle og nullstille lydforsinkelsen (ms) mellom rommene automatisk.
2. **Toveis Bluetooth med «nabo-sikring»:**
   Bruk Bluetooth **inn** for å spille fra telefonen til anlegget (usynlig til vanlig, åpnes kun i et 2-minutters paringsvindu når du selv trykker *Start paring*), eller bruk Bluetooth **ut** for å sende radio, podkast og FLAC trådløst til Bluetooth-høyttalere og hodetelefoner.
3. **Lytt direkte på mobilen eller PC-en du holder i hånden (*«Kun her»* / *«Begge»*):**
   Vil du ta med deg morgensendingen ut på terrassen med øreplugger på mobilen eller høre på laptopen på hjemmekontoret? Med ett klikk strømmes lyden direkte til nettleseren på enheten du bruker – enten *kun der* (demper stua) eller *samtidig* med resten av huset.
4. **Nasjonalitetsbevisst Radio & Podkast for 25+ land:**
   Innebygde, kvalitetssjekkede kanalpakker for **Norge** (40+ NRK riks/distrikt med sanntids programinfo, P4, Radio Norge, lokalradio), **Storbritannia (UK)** (BBC, Classic FM, LBC), **USA** (NPR, KEXP, SomaFM, Jazz24), **Australia** (ABC, Triple J) og **Canada** (CBC) – pluss automatiske Topp-24-pakker for over **20 andre land** og åpent verdensomspennende radiosøk. Midio gjenkjenner land/tidssone i nettleseren og tilpasser både radioforslag og Apple Podcasts-katalogen.
5. **Ekte HTTPS-sertifikat på lukket hjemmenett (Domeneshop.no, Cloudflare m.fl. uten åpne porter):**
   Innebygd Let's Encrypt DNS-01-klient henter og fornyer gyldige TLS-sertifikater automatisk via DNS-API (**Domeneshop.no**, **Cloudflare**, **Hetzner**, **DigitalOcean**, **Porkbun**, **deSEC** og **DuckDNS**) – helt uten å åpne én eneste port i brannmuren/ruteren hjemme.
6. **Erstatter lydstreamer, TV-dongle, møteromsløsning *og* gjeste-AP i én boks (0 ekstra klient-software):**
   Koblet til HDMI gir samme Raspberry Pi trådløs skjerm- og lyddeling fra **Mac/iPhone/iPad** (AirPlay TV med kjernebasert **Bluetooth LE nærhetsfyr** så enheten oppdages automatisk når du går inn i rommet), **Windows 10/11 (`Win + K`) & Linux GNOME** (lav-latens **Miracast / MS-MICE** over lokalnettet), samt en dedikert **`/cast` møteromsside** med **sanntids LAN WebRTC** (GStreamer `webrtcbin` + automatisk lav-latens HTTP-fallback), **HDMI «Nå spilles»-kunstvisning**, **OLED-sikret og tilpassbar velkomstskjerm med QR-koder og roterende 4-sifret Rom-PIN** – pluss valgfritt **5 GHz Møteroms-Wi-Fi via USB-dongle** med Internett-deling og **Zero Trust LAN-isolasjon**, samt **nettverkslås for bedriftsnett** (`wlan0` / `eth0`) slik at hovedsiden ikke står åpen for resten av kontoret.
7. **Nytt liv til eldre maskinvare (Raspberry Pi 3 &rarr; Pi 5):**
   Automatisk maskinvaretest ved oppstart tilpasser minnebruk, lydbuffere, database og videooppløsning slik at selv en Raspberry Pi 3 fra 2016 med 1 GB RAM kjører stabilt døgnet rundt.

---

## Full funksjonsoversikt

### Radio, Podkast, Bibliotek & Trådløse Kilder
- **Direkteradio med sanntids låtmetadata & automatisk albumcover:** Viser sanntids **artist, låttittel, program og høyoppløselig albumcover** (med glidende rulletekst på lange titler) fra både NRK, kommersielle kanaler (Radio Norge, Radio Rock, Vinyl, NRJ, BBC, KEXP m.fl.) og universelle ICY-strømmer – inkludert ferdige landspakker, kategorifilter, lynraskt søk, ett-klikks import fra Radio-Browser (30 000+ kanaler globalt), egendefinerte strømme-URL-er og **Husets favoritter** (`★`) festet øverst.
- **Apple Podcasts & RSS-podkaster:** Søk direkte i hele Apple Podcasts-katalogen eller lim inn en delingslenke fra iPhone. Støtter `-15s` / `+30s` spoling, fremdriftslinje og *«Fortsett der du slapp»* på tvers av rom.
- **Lokalt Hi-Fi Musikkbibliotek:** Spill tapsfri musikk (`FLAC`, `ALAC`, `WAV`, `MP3`) fra lokal mappe, USB-lagring eller nettverksdisk (NAS).
- **AirPlay 2, Spotify Connect & Bluetooth A2DP (inn – med videresending til hele huset):** Spill rett fra iPhone, iPad, Android, Mac og Windows til Midio – lyden rutes automatisk videre i sanntid til alle valgte **AirPlay 2-rom og Bluetooth-høyttalere** (eller lokal DAC). *«Sist startet kilde vinner»* – ingen manuell bytting av inngang.

### Fast Spillerpanel, Multi-rom, Auto-Sync & Lydkontroll
- **Alltid tilgjengelig bunnpanel & fullskjerms «Nå spilles»-visning (PWA-klar):** Uansett hvor langt ned du blar i kanaler eller episoder, ligger nåværende spor, stopp/spoling, mastervolum, **Høyttalere** og **Lyd & Timer** fast nederst på skjermen – med støtte for låseskjerm-knapper på mobil og PC (Media Session API). Klikk på sporet i bunnpanelet for å åpne **fullskjermsvisningen** med stort albumbilde, ambient bakgrunnsglød, interaktiv tidslinje for fri spoling (`-1m` / `-15s` / `+30s` / `+1m` eller dra i tidslinjen), **sveip ned for å lukke** og full iOS/Android standalone PWA-tilpasning (safe-area-marginer og rene app-ikoner).
- **Samlet «Høyttalere»-meny inkl. valgbar HDMI TV-høyttaler:** Ett klikk åpner oversikten over **HDMI TV-lyd**, lokal DAC, alle **AirPlay 2-rom** (inkl. automatisk RAOP-oppsett for flere Midio-/Shairport-Sync-enheter uten lydsløyfe), **Bluetooth-høyttalere** (med innebygd søk, paring og *Knytt til rom*), lagrede **Rom-scener** og **Denne telefonen / PC-en** – med tydelig fremdriftsindikator mens høyttalere vekkes og synkroniseres.
- **Unified PCM Master Clock & Akustisk Mikrofon-autokalibrering (Auto-Sync):** HDMI, lokal DAC, Bluetooth og AirPlay 2 drives synkront fra samme master-klokke. Bruk innebygd **Auto-Sync med mobilens/PC-ens mikrofon** (inkludert sanntids dBFS-nivåmåler og mikrofonforsterkning/gain) eller manuelle ms-skyvebrytere for å kalibrere eksakt forsinkelse på tvers av ulike høyttalertyper.
- **DSP / EQ-lydprofiler:** Bytt sømløst mellom *Direkte (Pure Hi-Fi)*, *Varm*, *Tale* (løfter stemmer i nyheter og podkast), *Nattmodus* (jevner ut dynamikk sent på kvelden) og *Fylde*.

### Trådløs TV, Møteromsmodus & Direkte Møteroms-Wi-Fi
- **Sanntids LAN WebRTC (`/cast`) med automatisk lav-latens HTTP-fallback:** Del skjerm og lyd direkte fra enhver nettleser (Linux Wayland/X11, Windows, Mac) til TV-en over lokalt **WebRTC** (GStreamer `webrtcbin` direkte til `kmssink`) for minimal forsinkelse uten skytjenester – med automatisk fallback til lav-latens HTTP-strømming (80 ms chunks over UNIX-socket) og *«Frys bilde på TV»*.
- **AirPlay TV & lav-latens Miracast / MS-MICE:** Støtter Mac/iPhone/iPad via AirPlay TV (bevarer eksakt sideforhold/pillarbox, kjernebasert BLE-nærhetsfyr `0x004C` og øyeblikkelig retur til velkomstskjerm når deling stopper) samt Windows (`Win + K`) og Linux GNOME via optimalisert Miracast/MS-MICE med live hastighetsinnhenting.
- **HDMI «Nå spilles»-kunstvisning & OLED-sikret velkomstskjerm:** Viser fullskjerms **«Nå spilles»-HUD** med stort albumcover, ambient bakgrunn og sanntids låtmetadata på TV-en når radio, podkast, AirPlay eller Spotify spiller, og går automatisk tilbake til brenningsbeskyttet velkomstskjerm når musikken stopper. Automatisk HDMI EDID hotplug-deteksjon og trygg 1080p60-modus på 4K/120Hz TV-er.
- **Direkte Møteroms-Wi-Fi (USB-dongle + Zero Trust Internett):** Plugg inn en ekstern USB Wi-Fi-dongle for å opprette et dedikert **5 GHz** møteroms-AP (velger automatisk ikke-DFS kanal uten konflikt med uplink, med 2,4 GHz fallback; rører aldri innebygd `wlan0`). Deler Internett og `midio.local`, viser **skannbar Wi-Fi QR-kode** og lettlest WPA2-passord (`xxxx-xxxx`) rett på TV-en, og sperrer med **Zero Trust `nftables`-isolasjon** gjester fra å nå øvrige enheter på hjemme- eller bedriftsnettet.
- **Tilpassbare tekster på TV-velkomstskjerm & `/cast` (Admin):** Rediger alle overskrifter, instruksjonskort, QR-/PIN-etiketter og bunntekster rett fra nettleseren (støtter `{room}` og `{url}`; la et felt stå tomt for å skjule linjen), med ett-klikks tilbakestilling til standard.
- **Nettverkslås for bedriftsnett (PIN-beskyttelse for hovedsiden):** Under **Innstillinger &rarr; Sikkerhet** kan Admin låse hovedsiden (`/`) og spiller-API-et for klienter fra **kun `wlan0`**, **bedriftsnett (`wlan0` + `eth0`, unntatt lokalt USB Møteroms-Wi-Fi)** eller **alle nettverk** – med valgfri **separat Tilgangs-PIN** (vanlig bruk uten Admin-rettigheter, mens Admin-PIN alltid fungerer). Låste klienter møter en ren PIN-låseskjerm med direktelenke til møteromssiden (`/cast`), som fortsatt fungerer med TV-ens roterende 4-sifrede Rom-PIN.

### Hjemmeautomasjon, Vekkerklokke & Drift
- **Vekkerklokke med Rom-valg & Offline-reserve:** Planlegg alarmer per ukedag med myk volum-opptoning (*fade-in*) til valgt radiokanal og rom-scene (inkludert kombinerte AirPlay + Bluetooth-rom). Skulle internett falle ut om natten, slår en innebygd lokal vekketone automatisk inn etter 10 sekunder.
- **Sleep-timer:** Innsovningstimer (15–90 min) som fader lyden mykt ned før den stopper.
- **Apple HomeKit, HDMI-CEC & Fysisk volumhjul:** Eksponerer favorittkanaler som brytere i Apple Hjem, kan vekke TV/forsterker automatisk over HDMI-CEC, og støtter fysiske USB-/Bluetooth-volumhjul og GPIO dreiehjul (rotary encoder).
- **Ett-klikks OTA-oppgradering med automatisk Rollback:** Sjekk og installer nye versjoner direkte fra GitHub under *Innstillinger* (eller aktiver nattlig auto-oppdatering kl. 04:10). Systemet tar automatisk sikkerhetskopi og ruller tilbake dersom helsesjekken (`/healthz`) ikke består.

---

## Kom i gang på 5 minutter

Du trenger **verken skjerm, mus eller tastatur** koblet til Raspberry Pi-en.

### Alternativ 1: Ferdig «Sett i strøm»-kort (Windows & Linux – anbefalt!)

Midio har en automatisk SD-kortbygger som laster ned Raspberry Pi OS Lite (64-bit), forhåndskonfigurerer Wi-Fi, land/tidssone og legger inn hele Midio-oppsettet på kortet.

1. Sett et microSD-kort (minst 8 GB) i kortleseren på PC-en.
2. Start veiviseren:
   - **Windows 10 / 11:** Dobbeltklikk på **`deploy\pi\prepare_sd_image.bat`** *(åpner PowerShell med administratorrettigheter)*.
   - **Linux:** Kjør `sudo bash deploy/pi/prepare_sd_image.sh` i terminalen.
3. Svar på spørsmålene i veiviseren:
   - Enhetsnavn (f.eks. `midio`, `stue` eller `kjokken` &rarr; gir adressen `http://navn.local`)
   - Landskode (f.eks. `NO`, `GB`, `US`, `AU`, `SE`, `DE` – setter riktig radiopakke, tidssone og Wi-Fi-frekvenser)
   - Wi-Fi-navn (SSID), Wi-Fi-passord og ønsket Admin-PIN
   - *Innebygd skrivesikring:* Veiviseren blokkerer automatisk systemdisker og store USB-harddisker, og lar deg gjenkjenne riktig SD-kort ved innsetting.
4. Sett SD-kortet i Raspberry Pi-en og koble til strøm.
   - Første gangs klargjøring tar ca. **6–10 minutter** i bakgrunnen.
5. Åpne **`http://midio.local`** (eller navnet du valgte) på mobil, nettbrett eller PC!

---

### Alternativ 2: Fra Mac (eller manuelt med Raspberry Pi Imager)

1. Skriv **Raspberry Pi OS Lite (64-bit)** til SD-kortet med **[Raspberry Pi Imager](https://www.raspberrypi.com/software/)**.
2. Velg **Edit Settings** før skriving:
   - **Hostname:** `midio`
   - **Username:** `pi` + ønsket passord
   - **Wireless LAN:** Wi-Fi-navn, passord og landskode (f.eks. `NO`)
   - **Services:** Kryss av for **Enable SSH**
3. Sett kortet i Pi-en, sett i strøm og vent 1–2 minutter. Kjør deretter fra Midio-mappen i **Terminal**:
   ```bash
   tar --exclude="./build" --exclude="./node_modules" --exclude="./.git" -czf - . | ssh pi@midio.local "sudo mkdir -p /opt/midio && sudo tar -C /opt/midio -xzf - && sudo bash /opt/midio/deploy/pi/setup_pi.sh"
   ```
4. Åpne **`http://midio.local`** når installasjonen er fullført!

> **Tips – få Midio som app på telefonen:** Åpne Midio i Safari (iOS) eller Chrome (Android) og velg **«Legg til på Hjem-skjerm»**. Da starter Midio i fullskjerm med eget Hi-Fi-ikon akkurat som en innebygd app.

---

## Bruksguide – slik bruker du alle funksjonene

### 1. Velge høyttalere, Multi-rom, Auto-Sync og Rom-scener
- Trykk på **«Høyttalere»**-knappen nederst til høyre på det faste spillerpanelet – den er alltid ett trykk unna mens du blar.
- Skru ønskede **AirPlay 2-rom**, **HDMI TV-lyd**, lokal DAC og/eller **Bluetooth-høyttalere** av eller på uten at musikken stopper, og finjuster volumet individuelt per høyttaler.
- **Akustisk Auto-Sync (Mikrofonkalibrering):** Opplever du ørlite ekko mellom f.eks. TV/HDMI, en Bluetooth-høyttaler og et AirPlay 2-rom? Åpne synkroniseringsverktøyet i **Høyttalere**-menyen, hold mobilen (eller PC-en) mellom høyttalerne og start **Auto-Sync**. Midio sender korte testpulser, måler tidsforskjellen via mikrofonen (med sanntids dBFS-nivåmåler og justerbar forsterkning) og lagrer nøyaktig forsinkelseskompensasjon (ms) automatisk – eller du kan finjustere manuelt med ms-sliderne.
- **Lagre en Rom-scene:** Når du har skrudd på en kombinasjon du liker (f.eks. *Kjøkken + Terrasse Bluetooth*), trykk **`+ Lagre aktive rom`** og gi den et navn. Da får du en hurtigknapp øverst i menyen (og kan bruke scenen i vekkerklokker!). Trykk **`Kun Pi`** for å samle lyden tilbake til selve boksen.

### 2. Koble til en Bluetooth-høyttaler og knytte den til et rom
1. Sett Bluetooth-høyttaleren (eller hodetelefonene) i **paringsmodus** (blinkende Bluetooth-lampe).
2. Åpne **«Høyttalere»** nederst til høyre og trykk **`+ Koble til Bluetooth-høyttaler`**.
3. Når høyttaleren dukker opp i listen:
   - Velg gjerne **«Knytt til rom»** i nedtrekksmenyen (f.eks. *Kjøkken* eller *Soverom*) hvis du vil at Bluetooth-høyttaleren automatisk skal starte og stoppe sammen med AirPlay-høyttaleren i det rommet – eller la den stå som *Frittstående*.
   - Trykk **`Koble til`**. Du kan når som helst endre rom-koblingen senere rett på høyttalerkortet.

### 3. Spille lyd *inn* til Midio fra mobil/PC (AirPlay 2, Spotify & Bluetooth)
- **AirPlay 2 / Spotify Connect:** Velg **Midio** direkte i AirPlay-menyen på iPhone/iPad/Mac eller i enhetslisten i Spotify.
- **Bluetooth fra telefon til Midio:** Første gang du skal pare en ny telefon, trykk på **Lyd & Timer &rarr; Bluetooth** (eller **Innstillinger &rarr; Lyd & Bluetooth &rarr; Start paring (2 min)**). Velg *Midio* på telefonen. Etter første paring er telefonen klarert og kan koble til når som helst, mens Bluetooth forblir usynlig for uvedkommende.

### 4. Høre lyden på telefonen eller PC-en du bruker nå
- Åpne **«Høyttalere»**-menyen nederst til høyre og se under **Denne telefonen / PC-en**:
  - **`Av`:** Lyden spilles kun på Pi-en / valgte rom.
  - **`Kun her`:** Demper Pi-en og spiller lyden direkte i nettleseren på mobilen/PC-en din.
  - **`Begge`:** Spiller både på enheten du holder i hånden *og* på Pi-en / valgte rom.

### 5. Bytte språk og radioland (Norge, UK, USA, Australia m.fl.)
- **Språk (`NO | EN`):** Klikk **`NO`** eller **`EN`** øverst til høyre for å bytte hele brukergrensesnittet umiddelbart.
- **Radioland & kanalsøk:** Hvis nettleseren din har et annet land enn boksen, foreslår Midio automatisk å bytte kanalpakke øverst på radiosiden. Du kan når som helst bytte land, søke i 30 000+ internasjonale kanaler eller legge inn egne strømme-URL-er under **Innstillinger &rarr; Kanaler & Import** – dine stjernemerkede favoritter og alarmer tas alltid vare på.

### 6. TV, Møteromsmodus (Nærhet + PIN), WebRTC & Direkte Møteroms-Wi-Fi
1. Koble Raspberry Pi til TV eller projektor med HDMI og trykk på **`TV`**-fanen øverst (HDMI EDID hotplug oppdages automatisk, og 4K/120Hz TV-er settes trygt til 1080p60 for stabil visning).
2. **Bytt mellom Hjemmemodus og Møteromsmodus:**
   - **Hjemmemodus (Uten PIN):** Åpen deling i stua for familiens enheter. Under musikk- og radioavspilling viser TV-en automatisk en fullskjerms **«Nå spilles»-HUD** med stort albumcover og låtinfo.
   - **Møteromsmodus (Med PIN & Velkomstskjerm):** Viser en mørk, brenningsbeskyttet velkomstskjerm på HDMI-TV-en med romnavn, klokke, QR-kode(r) og en **4-sifret Rom-PIN** som byttes automatisk etter hver presentasjon (slik at kun personer som fysisk ser TV-skjermen i rommet kan starte visning via AirPlay eller `/cast`).
3. **Tre måter å dele bilde + lyd uten ekstra programvare:**
   - **Mac, iPhone & iPad:** Velg **`Midio TV`** i *Skjermdublering* – oppdages automatisk ved fysisk nærhet via det kjernebaserte **Bluetooth LE-fyrtårnet (`0x004C`)**, selv på gjestenett uten mDNS! Bevarer eksakt sideforhold og returnerer umiddelbart til velkomstskjermen når delingen avsluttes.
   - **Windows 10/11 & Linux GNOME:** Trykk **`Win + K`** på Windows (eller åpne *Trådløse skjermer* i Linux) og velg **`Midio TV`** (lav-latens **Miracast / MS-MICE**).
   - **Alle Linux (KDE/Sway/Hyprland/Wayland/X11), Windows & Mac:** Åpne **`https://midio.local/cast`** (eller skann QR-koden på TV-en), tast 4-sifret Rom-PIN og klikk **`Del skjerm nå`**. Bruker **sanntids LAN WebRTC** (GStreamer `webrtcbin`) med automatisk HTTP-fallback og inkluderer *«Frys bilde på TV»*-knapp mens du jobber privat på laptopen.
4. **Direkte Møteroms-Wi-Fi med Zero Trust Internett (valgfritt via USB Wi-Fi-dongle):**
   - Plugg en ekstern USB Wi-Fi-dongle (helst 5 GHz med AP-støtte) rett inn i Raspberry Pi-en – innebygd Wi-Fi (`wlan0`) forblir urørt som uplink.
   - Under **`TV`**-fanen (som innlogget Admin) styrer du SSID, genererer nytt lettlest WPA2-passord (`Ny kode`) og lar **Zero Trust LAN-isolasjon** stå aktivert slik at gjester får Internett + Midio-tilgang (`midio.local`) uten å kunne nå resten av hjemme- eller bedriftsnettet.
   - Når hotspoten er aktiv, vises en **skannbar Wi-Fi QR-kode** direkte på TV-ens velkomstskjerm slik at gjester kobler seg på med mobilkameraet på to sekunder.
5. **Tilpass tekster på TV-velkomstskjerm og `/cast` (Admin):**
   - Logg inn som Admin via **Innstillinger**, gå til **`TV`**-fanen og utvid **«Tilpass tekster på TV-velkomstskjerm og /cast (Admin)»** for å skreddersy overskrifter, korttekster, QR-/PIN-etiketter og bunntekst for møterommet eller stua (støtter `{room}` og `{url}`; tøm et felt for å skjule linjen helt).
6. **Lås hovedsiden i et bedriftsnett (Nettverkslås & Brute-Force-vern):**
   - Gå til **Innstillinger &rarr; Sikkerhet &rarr; Nettverkslås** og velg **Av**, **Kun `wlan0`**, **Bedriftsnett (`wlan0` + `eth0`, unntatt lokalt USB Møteroms-Wi-Fi)** eller **Alle nettverk**. Panelet viser aktive nettverksgrensesnitt og hvilket nettverk du selv er tilkoblet via.
   - Sett eventuelt en egen **Tilgangs-PIN** (forskjellig fra Admin-PIN) dersom brukere skal kunne åpne hovedsiden uten full Admin-tilgang (**Admin-PIN fungerer alltid** som opplåsing). Opplåste brukere kan når som helst trykke **Lås side** i topplinjen.
   - Klienter på det låste nettverket ser en ren PIN-låseskjerm med direktelenke til **`/cast`** (som fortsatt fungerer med TV-ens roterende 4-sifrede Rom-PIN), mens `/api/player/*` og øvrige ruter sperres med Zero Trust-vakt.
   - Alle PIN-koder (Admin-PIN, Tilgangs-PIN og Rom-PIN) er beskyttet med **progressiv brute-force-sperre** lagret i PostgreSQL: **30 sek** etter 2 feil på rad, **1 min** etter 3 feil, **5 min** etter 4 feil og **10 min** etter 5+ feil – med live nedtelling i grensesnittet og automatisk nullstilling ved gyldig PIN.
7. **YouTube / HLS / DLNA / Lokale filmer:** Lim inn en videolenke i adressefeltet og trykk **`Spill på TV`**, bruk DLNA fra VLC/Android, eller start lokale `.mp4` / `.mkv`-filer fra `/var/lib/midio/owntone-media`. All presentasjons- og videolyd spilles automatisk ut på rommets valgte høyttalere (HDMI, DAC, AirPlay 2 og/eller Bluetooth).

### 7. Gyldig HTTPS-sertifikat med DNS-API (f.eks. Domeneshop.no eller Cloudflare)
Vil du slippe nettleseradvarsel på lokal `https://` for PWA og skjermdeling – uten å åpne porter inn til hjemmenettet?
1. Opprett en DNS `A`-peker for et underdomene du eier (f.eks. `midio.dittdomene.no`) som peker direkte til Pi-ens lokale LAN-IP (f.eks. `192.168.1.50`), enten hos DNS-leverandøren eller som *Local DNS Record* i ruteren/UniFi.
2. Gå til **Innstillinger &rarr; Sikkerhet &rarr; HTTPS-sertifikat (Let's Encrypt DNS-API)**.
3. Velg leverandør (**Domeneshop.no**, **Cloudflare**, **Hetzner**, **DigitalOcean**, **Porkbun**, **deSEC** eller **DuckDNS**), skriv inn domenenavn og API-nøkkel, og trykk **`Hent / Forny sertifikat nå`**. Midio bekrefter eierskapet via DNS TXT-post, laster inn sertifikatet i Nginx uten nedetid og fornyer det automatisk før utløp.

### 8. Systemoppdatering & Egne mediefiler
- **Oppdater fra nettleseren:** Gå til **Innstillinger &rarr; System &rarr; Sjekk oppdatering / Oppgrader nå**, eller slå på *Automatisk nattlig oppdatering*.
- **Legg til egen musikk/video:** Kopier filer (eller monter en SMB/NFS-deling fra NAS) til `/var/lib/midio/owntone-media` og trykk **Skann bibliotek på nytt** under *Innstillinger*.

---

## Hvilken Raspberry Pi passer?

Midio profilerer maskinvaren automatisk ved oppstart:

| Modell | Trådløst nett (Wi-Fi) | Kapasitet i Midio |
| :--- | :--- | :--- |
| **Raspberry Pi 4 eller 5** (2–8 GB) | **2,4 GHz og 5 GHz** | Full pakke inkl. 1080p HDMI-video, AirPlay TV og raskest respons |
| **Raspberry Pi 3 Model B+** (1 GB) | **2,4 GHz og 5 GHz** | All lyd, radio, podkast, AirPlay 2 + Bluetooth multi-rom og 720p TV |
| **Raspberry Pi 3 Model B** *(2016)* **& Zero 2 W** | **Kun 2,4 GHz** *(WPA2)* | All lyd, radio, podkast, AirPlay 2 + Bluetooth multi-rom og 720p TV |

- **Støttede lydutganger på Pi:** I2S Hi-Fi DAC HAT (HiFiBerry, IQaudio, Allo), USB Audio DAC, HDMI til receiver/lydplanke/TV, 3,5 mm analog AUX og trådløs Bluetooth A2DP-høyttaler.
- **Tips for eldre RPi 3 Model B (uten `+`):** Denne modellen har kun 2,4 GHz-radio. Bruk et 2,4 GHz Wi-Fi-nett (eller Ethernet-kabel) for best mulig samspill mellom Wi-Fi og Bluetooth.

---

## Test Midio lokalt på PC eller Mac (Simulator-modus)

Med **Docker** installert kan du kjøre hele Midio – inkludert simulert AirPlay 2- og Bluetooth-multirom, landspakker og avspilling direkte i nettleseren – på din egen maskin på under ett minutt:

```bash
docker compose -f docker-compose.dev.yml up -d --build
```

- Åpne **`http://127.0.0.1:8080`** i nettleseren.
- Åpne **Høyttalere** nederst til høyre og velg **`Kun her`** under *Denne telefonen / PC-en* for å lytte til ekte radiostrømmer og podkaster direkte på maskinen.
- Standard Admin-PIN i utviklingsmodus er **`1234`**.
- Stopp miljøet med `docker compose -f docker-compose.dev.yml down`.

---

## Arkitektur, Personvern & Sikkerhet

- **100 % selvhostet og offline-uavhengig UI:** Ingen skykontoer, ingen telemetri og null eksterne CDN-er, fonter eller tredjepartsskript – alt av Tailwind CSS, ikoner og kanallogoer bygges og caches lokalt.
- **Herdet Zero-Trust-design:**
  - Isolerte, `read_only` Docker-containere uten root-rettigheter (`cap_drop: ALL`, `no-new-privileges`), adskilte interne Docker-nettverk (`db_net` uten internett-tilgang) og Nginx med streng `Content-Security-Policy` (`'self'`).
  - Parameteriserte PostgreSQL-spørringer, CSRF-beskyttelse på alle endringer, SSRF-validering på eksterne strømmer, Fernet-krypterte DNS-API-nøkler, progressiv brute-force-sperre på alle PIN-koder (30 sek etter 2 feil, 1 min etter 3, 5 min etter 4, 10 min etter 5+) og kjernebasert **`nftables` Zero Trust LAN-isolasjon** (kompatibel med Docker `DOCKER-USER` / DNAT) for USB Møteroms-Wi-Fi via smal, root-eid sudoers-hook (`manage_hotspot.py`).
  - Dedikert `midio-hostd` vertstjeneste som styrer PipeWire, BlueZ (`btmgmt` / A2DP / BLE-fyr), `mpv` IPC, `shairport-sync` (AirPlay 2), `librespot` (Spotify Connect), `OwnTone` (AirPlay 2 multi-rom master-klokke & utsender), GStreamer `webrtcbin`/`kmssink` (sanntids LAN WebRTC `/cast`), direkte `/dev/fb0` + DRM/KMS-koordinering, `UxPlay` / `gmediarender` (TV), `NetworkManager` USB Hotspot og `HAP-python` (HomeKit) over en lokal UNIX-socket.
