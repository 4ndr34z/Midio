<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Midio" width="112" height="112" />
</p>

<h1 align="center">Midio</h1>

<p align="center">
  <strong>Gjør en Raspberry Pi om til et komplett, selvhostet Hi-Fi-, Multi-rom- og TV-system for hele hjemmet og møterommet.</strong><br/>
  AirPlay 2 + Bluetooth + HDMI Multi-rom (Auto-Sync) &bull; NRK Podkast &amp; Apple Podcasts &bull; 10-bånds Studio-EQ per utgang &bull; Midio-flåte &amp; LAN-kloning &bull; HDMI-CEC TV-fjernkontroll &bull; Yr / iCal / Foto TV-kort &bull; WebRTC / AirPlay / Miracast TV &bull; Zero Trust 5 GHz Møteroms-Wi-Fi &bull; Let's Encrypt DNS-01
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

1. **Hybrid Multi-rom med sample-nøyaktig synkronisering & mikrofon-autokalibrering:**
   Par en hvilken som helst Bluetooth-høyttaler rett i nettleseren og **knytt den til et AirPlay 2-rom** (f.eks. *Kjøkken* eller *Soverom*), eller velg **HDMI TV-lyd** som egen høyttaler. Alle utganger (HDMI, lokal DAC, Bluetooth og AirPlay 2) drives over en felles PCM-buss med **OwnTone master-klokke** – og med innebygd **akustisk mikrofon-kalibrering (Auto-Sync)** måler og nullstiller du lydforsinkelsen (ms) mellom rommene automatisk med mobilens mikrofon.
2. **10-bånds Studio-EQ per lydutgang + automatisk Kvelds-Loudness (for *alle* lydkilder):**
   Finjuster **10 ISO-frekvensbånd** (`31 Hz – 16 kHz`, `±12 dB`) med sanntids akustisk responsgraf og automatisk anti-clipping preamp – lagret **individuelt per lydutgang** (HDMI TV, I2S Hi-Fi DAC, USB DAC, 3,5 mm AUX og hver enkelt Bluetooth-høyttaler!). Fordi EQ-motoren kjører som en ekte C-basert biquad filter-kjede direkte i **PipeWire**, virker lyden og **automatisk Fletcher-Munson Kvelds-Loudness** (ved lavt kveldsvolum) like sømløst på AirPlay 2 inn, Spotify Connect og Bluetooth fra telefonen som på radio og podkast – helt klikkfritt og uten å påvirke Auto-Sync.
3. **Samlet søk i NRK Radio & Podkast + Apple Podcasts med ett-klikks *«Spill nå»*:**
   Søk direkte i hele **NRKs podkast- og radiokatalog (`psapi.nrk.no`)** side om side med **Apple Podcasts** – både etter serier *og* enkeltsendinger. Start en NRK-episode på ett sekund med **`▶ Spill nå`** uten å måtte abonnere først, utforsk **Populære fra NRK**, forhåndsvis episoder rett i søket, eller lim inn lenker direkte fra `radio.nrk.no` og Apple Podcasts.
4. **Midio-flåte på lokalnettet, `.local`-navnebytte i nettleseren & direkte LAN-kloning:**
   Har du flere Midio-bokser i huset eller på jobben (f.eks. `midio.local` og `kieran.local`)? Topplinjen oppdager dem automatisk via mDNS, viser hva som spilles på hver boks og lar deg **flytte musikken eller podkasten videre mellom rom** (*«Flytt hit»* / *«Spill også der»* – med eksakt podkast-tidspunkt!), styre volumet på naboboksen, **endre `.local`-enhetsnavn direkte fra Innstillinger**, ta ett-klikks Backup (`.json`) eller **klone favorittkanaler, podkaster, EQ-kurver og alarmer rett over nettverket** til en ny boks uten at målboksens eget `.local`-navn eller sikkerhetsnøkler overskrives.
5. **Styr musikken med TV-fjernkontrollen (HDMI-CEC) + Levende TV-hvileskjerm (Yr, Kalender & Foto):**
   Trykk pil venstre/høyre på den vanlige TV-fjernkontrollen for å hente frem en **visuell 6-sekunders favoritt-kanalstripe** nederst på TV-skjermen (`OK` starter kanalen, `CH+ / CH−` bytter direkte, `Play/Pause/Stop` styrer avspilling og valgfri volumsynk styrer lyden). Når TV-en står i hvilemodus – både hjemme i stua og på møterommet – kan skjermen vise **Yr / MET-værvarsel**, **iCal-kalenderstatus** (*LEDIG* / *OPPTATT NÅ*) og **1080p Fotokarusell** (opplastet fra mobilen eller automatisk lest fra en USB-minnepenn med mappen `MidioPhotos`).
6. **Erstatter lydstreamer, TV-dongle, møteromsløsning *og* 5 GHz gjeste-AP i én boks:**
   Koblet til HDMI gir samme Raspberry Pi trådløs skjerm- og lyddeling fra **Mac/iPhone/iPad** (AirPlay TV med kjernebasert **Bluetooth LE nærhetsfyr**), **Windows 10/11 (`Win + K`) & Linux GNOME** (lav-latens **Miracast / MS-MICE**), samt dedikert **`/cast` møteromsside** med maskinvareakselerert **sanntids LAN WebRTC** (`H.264` lav-latens til `kmssink` + automatisk HTTP-fallback), **3-lags Midio oppstarts- og vedlikeholdsskjerm** (HDMI `/dev/fb0` + Nginx + PWA) og valgfritt **5 GHz Møteroms-Wi-Fi via USB-dongle** (med valg mellom **WPA2-passord** og **Åpent gjestenett**, begge med streng **Zero Trust `nftables` LAN-isolasjon**).
7. **Toveis Bluetooth med «nabo-sikring» & Lytt direkte på mobilen (*«Kun her»* / *«Begge»*):**
   Spill Bluetooth *inn* fra telefonen (usynlig til vanlig, åpnes kun i et 2-minutters vindu ved behov), send lyd *ut* til Bluetooth-høyttalere, eller ta med deg sendingen direkte i nettleseren på mobilen/PC-en du holder i hånden med ett klikk.
8. **Ekte HTTPS-sertifikat på lukket lokalnett + Nytt liv til eldre maskinvare (RPi 3 &rarr; RPi 5):**
   Innebygd Let's Encrypt DNS-01-klient (**Domeneshop.no**, **Cloudflare**, **Hetzner**, **DigitalOcean**, **Porkbun**, **deSEC**, **DuckDNS**) gir gyldig TLS uten én eneste åpen brannmurport, og automatisk maskinvareprofilering gjør at alt fra en Raspberry Pi 3 (1 GB RAM) til Pi 5 kjører fjellstabilt døgnet rundt.

---

## Full funksjonsoversikt

### Radio, NRK Podkast, Apple Podcasts, Bibliotek & Trådløse Kilder
- **Direkteradio for 25+ land med sanntids låtmetadata & albumcover:** Viser sanntids **artist, låttittel, program og høyoppløselig albumcover** (med glidende rulletekst på lange titler) fra NRK (40+ riks- og distriktskanaler), kommersielle kanaler (P4, Radio Norge, Radio Rock, Vinyl, BBC, NPR, KEXP, ABC, CBC m.fl.) og universelle ICY-strømmer – inkludert ferdige landspakker, kategorifilter, lynraskt søk i 30 000+ globale kanaler (Radio-Browser), egendefinerte strømme-URL-er og **Husets favoritter** (`★`) festet øverst.
- **Samlet NRK Radio/Podkast (`psapi.nrk.no`) & Apple Podcasts:**
  - Kildefilter i Podkast-fanen (**Alle kilder** &bull; **NRK Radio & Podkast** &bull; **Apple Podcasts**) samt utstillingshylle med **Populære fra NRK**.
  - Søker samtidig etter **NRK-serier** og **enkeltepisoder** – trykk **`▶ Spill nå`** for øyeblikkelig avspilling uten abonnement, **`Se episoder`** for å bla rett i serien, eller **`+ Følg`** for å legge serien i ditt faste bibliotek (støtter både NRK MP3-podkaster og AAC HLS-radioprogrammer).
  - Lim inn delingslenker direkte fra **`radio.nrk.no/podkast/...`**, **`radio.nrk.no/serie/...`**, **Apple Podcasts** eller ren **RSS-URL**. Full støtte for `-15s` / `+30s` spoling, interaktiv fremdriftslinje og *«Fortsett der du slapp»* på tvers av rom og Midio-bokser.
- **Lokalt Hi-Fi Musikkbibliotek:** Spill tapsfri musikk (`FLAC`, `ALAC`, `WAV`, `MP3`) fra lokal mappe, USB-lagring eller nettverksdisk (NAS).
- **AirPlay 2, Spotify Connect & Bluetooth A2DP (inn – med videresending til hele huset):** Spill rett fra iPhone, iPad, Android, Mac og Windows til Midio – lyden rutes automatisk gjennom 10-bånds EQ og videre i sanntid til alle valgte **AirPlay 2-rom og Bluetooth-høyttalere** (eller lokal DAC). *«Sist startet kilde vinner»*.

### Fast Spillerpanel, 10-bånds Studio-EQ, Multi-rom & Midio-flåte
- **Skandinavisk Hi-Fi UI/UX & Fullskjerms «Nå spilles»-visning (PWA-klar):** Fast bunnpanel med nåværende spor, spoling, mastervolum, **Høyttalere** og **Lyd & EQ** – med låseskjerm-kontroller (Media Session API). Klikk på sporet for fullskjermsvisning med stort albumcover, ambient glød, fri tidslinjespoling og *sveip ned for å lukke*.
- **10-bånds Grafisk/Parametrisk EQ per utgang + Kvelds-Loudness:**
  - **10 ISO-bånd** (`31, 62, 125, 250, 500, 1k, 2k, 4k, 8k, 16k Hz`) med sanntids SVG-frekvenskurve, anti-clipping preamp og hurtigvalg (*Direkte / Pure Hi-Fi*, *Varm Stue*, *Tale & Podkast*, *Nattmodus*, *Ekstra Fylde* og *Tilpasset*).
  - **Individuelt minne per lydutgang:** Hver fysiske utgang (`TV / HDMI`, `I2S DAC`, `USB DAC`, `3,5 mm AUX`) og hver paret `Bluetooth-høyttaler` husker sin egen EQ-kurve automatisk når du bytter utgang.
  - **Automatisk Fletcher-Munson Kvelds-Loudness:** Løfter dypbass og luft forsiktig kun når mastervolumet senkes under 46 %, og flater automatisk ut til referanselyd når du skrur opp.
- **Samlet «Høyttalere»-meny & Akustisk Auto-Sync:** Styr **HDMI TV-lyd**, lokal DAC, **AirPlay 2-rom**, **Bluetooth-høyttalere** (med rom-kobling), lagrede **Rom-scener** og **Denne telefonen / PC-en** (*Av* / *Kun her* / *Begge*), og synkroniser rommene på millisekundet med innebygd mikrofonbasert **Auto-Sync**.
- **Midio-flåte i topplinjen:** Oppdager alle Midio-bokser på lokalnettet automatisk (`_midio._tcp`), lar deg pare bokser én gang med målboksens Admin-PIN (utveksler 256-bit HMAC-SHA256-nøkkel), **sende aktiv radio eller podkast videre til/fra andre rom med ett klikk**, finjustere volum på tvers av bokser og hoppe rett mellom boksenes grensesnitt.

### Trådløs TV, HDMI-CEC Fjernkontroll, TV-kort & Møteroms-Wi-Fi
- **HDMI-CEC TV-fjernkontroll inn:** Bruk TV-ens egen fjernkontroll over HDMI-kabelen uten ekstra mottaker (`cec-ctl` på `/dev/cec0`):
  - **Piltaster** åpner en elegant **6-sekunders favoritt-kanalstripe** nederst på TV-en; **`OK / Select`** starter valgt kanal.
  - **`CH+ / CH−`** zapper direkte mellom favorittkanaler.
  - **`Play / Pause / Stop / Tilbake`** styrer radio, podkast og video – og avslutter aktiv skjermdeling ved *Stop*.
  - Valgfri **CEC-volumsynkronisering** (`Vol+ / Vol− / Mute`) som kan skrus av/på i *Innstillinger &rarr; Maskinvare* dersom du foretrekker at TV-fjernkontrollen kun styrer forsterkeren/TV-høyttaleren lokalt.
- **Tre levende TV-hvileskjerm-kort (fungerer i både Hjemmemodus og Møteromsmodus):**
  - **Været fra Yr / MET Norway (med fullt stedssøk og Namsos som standard):** Fritekstsøk i hele Norges offisielle stedsnavnregister (Kartverket / samme kildedata som Yr.no – byer, tettsteder, bygder, øyer og fjell) + internasjonale byer, med **Namsos** som forhåndsvalgt standard, skarpe vektor-værikoner og 45 min skånsom mellomlagring.
  - **iCal-kalender (`.ics`):** Koble til en privat `https://`-kalenderlenke (Google, Outlook/M365, Nextcloud, Apple iCloud) for sanntids møteroms- eller familiestatus (*`LEDIG`*, *`LEDIG TIL 14:00 · Neste: ...`* eller *`OPPTATT NÅ`*).
  - **1080p Fotokarusell + USB `MidioPhotos` Plug-and-Play:** Last opp bilder rett fra mobilen/PC-en (skaleres automatisk til knivskarpe 1920×1080 JPEG lokalt med 16:9-forhåndsvisning i Admin), eller stikk inn en vanlig USB-minnepenn med en mappe kalt **`MidioPhotos`** for øyeblikkelig bildevisning med myk tekstkontrast og OLED-pikselshift.
- **Sanntids LAN WebRTC (`/cast`), AirPlay TV & Miracast / MS-MICE:** Maskinvareakselerert/flertrådet `H.264` WebRTC direkte til DRM/KMS (`kmssink`) med automatisk HTTP-fallback og *Frys bilde*, AirPlay TV med kjernebasert BLE-nærhetsfyr (`0x004C`) og Windows/Linux Miracast (`Win + K`).
- **3-lags Midio Oppstarts- og Vedlikeholdsskjerm:** Viser Midios mørke Hi-Fi-velkomstskjerm på **HDMI (`/dev/fb0`)** allerede sekunder etter strømtilkobling, i **nettleseren via Nginx** under tjenesteomstart/OTA-oppdatering (med automatisk videresending så snart `/healthz` svarer), og som **PWA-oppstartsskjerm** på mobil.
- **Direkte 5 GHz Møteroms-Wi-Fi (WPA2 eller Åpent gjestenett + Zero Trust):** Ekstern USB Wi-Fi-dongle oppretter et dedikert 5 GHz AP (2,4 GHz fallback) med valg mellom **WPA2-passord (`xxxx-xxxx`)** og **Åpent møteromsnett** – komplett med skannbar Wi-Fi QR-kode på TV-en og kjernebasert **`nftables` Zero Trust LAN-isolasjon**.
- **Tilpassbare TV-tekster & Nettverkslås for bedriftsnett:** Skreddersy alle tekster på TV-en og `/cast`, og lås hovedsiden på bedriftsnett (`wlan0` / `eth0`) med separat Tilgangs-PIN og progressiv brute-force-sperre mens `/cast` forblir tilgjengelig via TV-ens roterende 4-sifrede Rom-PIN.

### Enhetsidentitet, Backup/Kloning, Automasjon & Drift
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

### 1. Søke i og spille podkaster fra NRK og Apple Podcasts
1. Åpne **`Podkast`**-fanen øverst.
2. **Utforsk eller søk:**
   - Bla direkte i **Utforsk populære fra NRK**, eller skriv et programnavn, tema eller lim inn en lenke fra **`radio.nrk.no`** / **Apple Podcasts** i søkefeltet.
   - Bruk kildepillene (**`Alle kilder`**, **`NRK Radio & Podkast`**, **`Apple Podcasts`**) for å avgrense treffene.
3. **Spill med ett klikk eller følg serien:**
   - Treff på **enkeltepisoder fra NRK** kan spilles umiddelbart med **`▶ Spill nå`** uten at du trenger å abonnere først.
   - På en **NRK-serie** kan du trykke **`Se episoder`** for å åpne hele episodelisten på stedet, eller **`+ Følg`** for å lagre serien fast under *Dine abonnementer* med synkronisert *«Fortsett der du slapp»*-fremdrift.

### 2. 10-bånds Studio-EQ per lydutgang & Automatisk Kvelds-Loudness
1. Trykk på **`Lyd & Timer`** (lydikonet) på spillerpanelet nederst til høyre.
2. Velg hvilken **lydutgang** du vil justere øverst i lydpanelet (aktiv utgang velges automatisk – f.eks. *TV (HDMI)*, *I2S Hi-Fi DAC* eller en tilkoblet *Bluetooth-høyttaler*).
3. Velg en ferdig klangprofil (*Direkte*, *Varm*, *Tale*, *Natt*, *Fylde*) eller dra i de **10 vertikale frekvensspakene (`31 Hz – 16 kHz`)** mens du ser den akustiske responsgrafen oppdatere seg live og hører endringen umiddelbart uten lydkutt.
4. Skru gjerne på **`Automatisk Kvelds-Loudness`** – da bevarer lyden fylde og varme når du spiller lavt om kvelden, mens kurven automatisk blir lineær ved normalt lyttevolum.

### 3. Velge høyttalere, Multi-rom, Auto-Sync, Bluetooth & Lytt i nettleser
- **Multi-rom & Rom-scener:** Trykk **`Høyttalere`** nederst til høyre for å aktivere **AirPlay 2-rom**, **HDMI TV-lyd**, lokal DAC og **Bluetooth-høyttalere** (knytt gjerne en Bluetooth-høyttaler fast til et AirPlay-rom, og lagre favorittkombinasjoner med **`+ Lagre aktive rom`**).
- **Akustisk Auto-Sync:** Åpne synkroniseringsverktøyet i *Høyttalere*-menyen og hold mobilen mellom rommene – Midio måler og kompenserer forsinkelsen (ms) automatisk via mikrofonen.
- **Lytt på telefonen/PC-en du holder i hånden:** Velg **`Kun her`** (demper anlegget) eller **`Begge`** under *Denne telefonen / PC-en* i *Høyttalere*-menyen.
- **Spill lyd *inn* fra telefon/PC:** Velg Midio i AirPlay-menyen eller Spotify, eller åpne et 2-minutters Bluetooth-paringsvindu under *Lyd & Timer &rarr; Bluetooth*.

### 4. Flere Midio-bokser: Midio-flåte, `.local`-navnebytte & LAN-kloning
- **Midio-flåte i topplinjen:** Så snart to eller flere Midio-bokser er på samme lokalnett, vises **Flåte-knappen** øverst i topplinjen:
  - Klikk **`Koble til`** første gang og oppgi målboksens Admin-PIN for å opprette en kryptert HMAC-kobling mellom boksene.
  - Bruk **`Spill også der`** / **`Flytt hit`** for å sende radiokanalen eller podkastepisoden (inkludert eksakt spilletidspunkt!) direkte over til en annen Midio-boks, eller juster volumet på tvers av etasjer/rom.
- **Endre `.local`-adresse på en boks (f.eks. når du setter opp en ekstra Pi):**
  1. Logg inn som Admin under **`Innstillinger`** og åpne **`System`**.
  2. Under **Enhetsidentitet & `.local`-adresse** skriver du inn nytt vertsnavn (f.eks. `kieran` eller `hytta` &rarr; `kieran.local`) og visningsnavn, og klikker **`Bytt navn`**. Nettleseren videresendes automatisk til det nye `.local`-navnet i løpet av få sekunder.
- **Backup til fil eller direkte Kloning over LAN:**
  - Under **`Innstillinger &rarr; System &rarr; Sikkerhetskopi & Kloning`** kan du laste ned en komplett `.json`-sikkerhetskopi, gjenopprette fra fil eller velge en sammenkoblet Midio-boks og trykke **`Klon til valgt enhet`** – målboksens eget `.local`-navn, Admin-PIN og TLS-sertifikater beskyttes alltid automatisk.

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
  - Dedikert `midio-hostd` vertstjeneste som styrer PipeWire (`libpipewire-module-filter-chain` 10-bånds biquad EQ & sanntidsruting), BlueZ (`btmgmt` / A2DP / BLE-fyr), `cec-ctl` (`/dev/cec0` TV-fjernkontroll inn & strømstyring), `mpv` IPC, `shairport-sync` (AirPlay 2), `librespot` (Spotify Connect), `OwnTone` (AirPlay 2 multi-rom master-klokke & utsender), GStreamer `webrtcbin`/`kmssink` (sanntids `H.264` LAN WebRTC `/cast`), direkte `/dev/fb0` + DRM/KMS-koordinering, `UxPlay` / `gmediarender` (TV), `NetworkManager` USB Hotspot, Avahi (`_midio._tcp`) og `HAP-python` (HomeKit) over en lokal UNIX-socket.
